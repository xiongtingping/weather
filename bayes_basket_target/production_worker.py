"""唯一的 Bayes × basket target ``production_no_live`` worker。

该 worker 是 resident system-domain daemon 的 target 内部组件，不是第四个
launchd 服务。它只读取 target SSOT，使用唯一 compiler，必要时把候选写入
隔离的 target ledger；任何路径都不调用 gateway、不接收 live submit 授权。

``prepared`` 候选是 no-live 的非交易所事实。按站点×目标日最多保留一个未
结算 prepared cycle，避免 resident 每次盘口变化都追加无用 intent/reservation
而耗尽资本或磁盘。已有 submitting/submitted/reconcile_required 则直接
fail closed，等待人工/对账流程结束。
"""


import hashlib
import json
import os
import signal
import random
import sqlite3
import subprocess
import sys
import tempfile
import time
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from datetime import time as dt_time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Collection, Iterator, Mapping, Sequence
from zoneinfo import ZoneInfo

from . import sqlite_busy
from .fleet import expected_station_count
from .activation import assert_target_database_owner, load_activation
from .atomic_ledger import AtomicLedgerError, ledger_span, ledger_span_profile, note_ledger_span, settle_live_cycle_after_terminal_intents, note_writer_lock_sample, reset_ledger_spans, reset_writer_lock_profile, writer_lock_profile
from .canonical_contract import FORMAL_TRUTH_LANES_SQL
from .contracts import MIN_USABLE_FRESHNESS_SECONDS, ContractError, ProbabilityEnvelope, content_sha256, shift_timestamp_utc, timestamp_lt
from .database import DEFAULT_TARGET_DB, DEFAULT_TARGET_WS_MANIFEST, ROOT, hot_runtime_file, resolve_target_database, resolve_target_ws_manifest
from .market_ws_store import attach_market_ws_store
from .regional_point_store import attach_regional_point_store
from .et_history import event_day_window
from .station_season import station_season_bin
from .execution_reconciliation import VENUE_SHARE_QUANTUM, fill_is_complete, record_order_event, resolve_cancelled_after_partial_fill, resolve_reconciliation
from .order_submission import fill_from_gateway_response, fill_quantities
from .probability_bridge import materialize_probability_bridge
from .observed_high_floor import dead_buckets_for_upper_bounds, observed_high_floor_enabled
from .resident_canonical import load_resident_formal_observations
from .resource_bounds import (
    ResourceBoundError,
    assert_connection_target_capacity,
    assert_process_memory_budget,
    load_bounded_json,
    load_verified_file_cached,
    write_bounded_json,
    write_bounded_json_if_changed,
)
from .nwp_rotation_state import (
    build_rotation_state,
    load_rotation_state,
    persist_rotation_state,
    scope_key as nwp_rotation_scope_key,
)
from .cycle_stack_sampler import (
    CycleStackSampler,
    sampler_enabled,
    summarize_samples,
)
from .market_registry import (
    export_shared_live_registry,
    ingest_target_market_registry,
    load_started_registry_rows,
    registry_eligible_scopes,
    registry_scope_timezone_triples,
    registry_scope_timezone_lanes,
)
from . import follow_run
from . import nwp_arrival_probe
from .official_nwp_capture_scheduler import MAX_DISCOVERED_SCOPES, registry_capture_scopes
from .open_meteo_ensemble import (
    SCHEMA as OPEN_METEO_FORWARD_PACKET_SCHEMA,
    capture_scope as capture_open_meteo_ensemble_scope,
)
from .official_native_forward_packet import (
    SCHEMA as OFFICIAL_NATIVE_FORWARD_PACKET_SCHEMA,
)
from .native_ensemble_contract import P0_PROBABILITY_PATHWAY
from .native_ensemble_oos import FORWARD_ACCUMULATION_MIN_HOLDOUT_DAYS, FORWARD_ACCUMULATION_MIN_TRAIN_DAYS, build_native_ensemble_oos, persist_native_ensemble_oos
from .native_ensemble_p0 import (
    DEFAULT_FRESH_SECONDS as NATIVE_P0_COMPILE_FRESH_SECONDS,
    compile_native_ensemble_p0,
    persist_native_ensemble_forward_prediction,
    seated_evidence_received_at,
)
from .native_ensemble_authority import (
    DEFAULT_NATIVE_OOS_SNAPSHOT_MANIFEST,
    NativeOosSnapshot,
    load_native_oos_snapshot_manifest,
)
from .native_ensemble_store import ingest_forward_packet
from .dwd_icon_eps_archive import (
    RUN_CYCLE_HOUR_BY_LEAD as ICON_RUN_CYCLE_HOUR_BY_LEAD,
)
from .account_equity import ACCOUNT_EQUITY_CAPTURE_INTERVAL_SECONDS, capture_account_equity, ensure_account_equity_table, ensure_positions_prefetch
from .portfolio_allocator import allocate_portfolio_quota
from .p0_preselection import load_market_registry_snapshot
from .probability_packet import build_probability_envelope
from .probability_evidence_store import insert_probability_update_proof
from .ssot import production_ssot_schema_status
from .settlement_truth import materialize_settled_station_truth, registry_scope_still_eligible
from .settlement_time import settlement_day_window
from .station_registry import coordinate_registry_manifest, station_coordinates
from .forward_observation_store import DEFAULT_STORE_PATH, DEFAULT_STORE_ROOT, MAX_BATCH_ROWS as MAX_FORWARD_STORE_BATCH_ROWS, resolve_forward_store_path
from .fleet import expected_station_count


SCHEMA = "bayes_basket_target_production_worker_v2"
# Live as of the 2026-08-30 go-live migration: the operator armed
# live_intent_v1, the migration widened the intents CHECK, minted the live
# activation and runtime, and raised the capital policy's three boundaries.
# What still stops an order from reaching the exchange is data/live_paused.flag,
# which is the operator's and no code's -- but it is no longer a second thing
# the operator has to remember.  Since 2026-09-02 the dashboard LIVE switch
# owns it in both directions (scripts/live_control_server.set_live): arming
# lifts the flag after writing the intent, disarming places it before, so
# every intermediate state is a stopped one and the switch means what it
# says.  A hand `touch` is still an immediate e-stop for every lane.
PRODUCTION_EXECUTION_MODE = "production_live"
NO_LIVE_EXECUTION_MODE = "production_no_live"
LIVE_PAUSE_FLAG_PATH = Path(__file__).resolve().parents[1] / "data" / "live_paused.flag"
LIVE_INTENT_PATH = Path(__file__).resolve().parents[1] / "config" / "trading" / "live_intent_v1.json"


def _live_strategy_on() -> bool:
    """Whether this cycle runs the strategy stages (user 2026-11-02 「live未举旗，实盘关闭后
    不考虑策略的生产周期问题」「实盘关闭就跳过策略环节」): the dashboard switch armed
    (``live_intent_v1.live_enabled``) and the gateway pause flag down -- the two
    operator gates ``live_control_server.set_live`` moves together.  Either one
    off, or the intent unreadable, is off.  ``PM_STRATEGY_STAGES=always`` keeps
    the strategy stages on regardless (tests, replays)."""

    if str(os.environ.get("PM_STRATEGY_STAGES", "")).strip().lower() == "always":
        return True
    if LIVE_PAUSE_FLAG_PATH.exists():
        return False
    try:
        intent = json.loads(LIVE_INTENT_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(intent, Mapping) and intent.get("live_enabled") is True


def _skipped_housekeeping(reason: str) -> dict[str, Any]:
    """The housekeeping receipts for a cycle that did not run it (yet)."""

    base = {"state": reason, "calls_order_gateway": False, "places_orders": False}
    return {
        "account_equity": dict(base),
        "intent_reconcile": {**base, "schema": "bayes_basket_target_intent_reconcile_v1", "closed": 0},
        "resting_reprice": {**base, "schema": "bayes_basket_target_resting_reprice_v1"},
        "intent_retire": {**base, "schema": "bayes_basket_target_intent_retire_v1", "retired": 0},
        "live_cycle_settle": {**base, "schema": "bayes_basket_target_live_cycle_settle_v1", "settled": 0},
        "cash_phase_forward_observations": {
            **base, "observation_count": 0, "written": False, "orders_submitted": 0,
            "live_submit_authorized": False,
        },
    }
MAX_PREPARED_CYCLES_PER_SCOPE = 1
# What the ledger accepting a scope looks like.  Four of these write no
# rows at all -- the decision they would write is already on file -- and
# they are accepted for the same reason the committing one is: the cycle
# asked the ledger and the ledger answered with a standing decision.
# ``retained_existing_prepared_candidate`` was missing, so a cycle whose
# every scope was that legitimate zero-write retain reported itself as a
# total outage.
COMMITTED_SCOPE_STATES = frozenset({
    "committed",
    "already_committed",
    "already_committed_decision",
    "already_committed_decision_scope",
    "retained_existing_authority_decision",
    "retained_existing_prepared_candidate",
})


#: Refusals that mean the system did not manage, not that it declined.
#:
#: A scope refused because its book expired, because a replay had not been
#: compiled, or because the database was locked, is a scope the objective
#: never got to judge -- rerun it with nothing about the market changed and
#: it should go through.  A scope refused on ``delta_v2_support_empty`` or
#: ``p1_entry_window_not_open`` is the objective answering; rerunning it
#: changes nothing.
#:
#: They shared one counter, and that is how 2026-09-07 read as "90
#: candidates, 88 blocked" -- a sentence that sounds like a fleet with
#: nothing to trade, when in fact 83 of the 88 were books that went stale
#: while the cycle was busy.  One of those numbers belongs in an SLO and
#: the other belongs in a business report, so they are counted apart.
#:
#: Matched as substrings, because reason codes carry scope suffixes.
INCAPACITY_REASON_MARKERS: tuple[str, ...] = (
    "quote_expired",
    "replay_required",
    "database is locked",
    "_locked",
    "stale_fail_closed",
    "manifest_stale",
    "timeout",
    "not_materialized",
    "envelope_missing",
    "scope_missing",
    "unavailable",
    "budget_spent",
)


def classify_scope_refusal(reason_code: str) -> str:
    """``incapacity`` when the system did not manage, else ``verdict``."""

    text = str(reason_code or "").strip().lower()
    if not text:
        return "verdict"
    return (
        "incapacity"
        if any(marker in text for marker in INCAPACITY_REASON_MARKERS)
        else "verdict"
    )


def split_refusals_by_capability(
    reasons: Mapping[str, int],
) -> dict[str, Any]:
    """Split a refusal tally into what was declined and what was missed."""

    incapacity: dict[str, int] = {}
    verdict: dict[str, int] = {}
    for code, count in (reasons or {}).items():
        bucket = (
            incapacity if classify_scope_refusal(code) == "incapacity"
            else verdict
        )
        bucket[str(code)] = int(count)
    incapacity_total = sum(incapacity.values())
    verdict_total = sum(verdict.values())
    total = incapacity_total + verdict_total
    return {
        "schema": "bayes_basket_target_refusal_split_v1",
        "incapacity_count": incapacity_total,
        "incapacity_reasons": dict(sorted(incapacity.items())),
        "verdict_count": verdict_total,
        "verdict_reasons": dict(sorted(verdict.items())),
        # The SLO number.  "Of the scopes we refused, how many did we
        # never actually judge?"
        "incapacity_share": (
            round(incapacity_total / total, 4) if total else 0.0
        ),
    }


#: Exception classes that mean a RULE refused this scope.  A contract, a
#: ledger invariant, a designed resource guard: the system working.
SCOPE_RULE_REFUSAL_CLASSES = frozenset({
    "ContractError",
    "AtomicLedgerError",
    "ResourceBoundError",
    "ExecutionVersionVectorError",
})
#: Classes that mean the machine underneath was busy or full, which is
#: neither a rule nor a defect and wants its own line.
SCOPE_INFRASTRUCTURE_REFUSAL_CLASSES = frozenset({
    "OperationalError",
    "DatabaseError",
    "InterfaceError",
    "TimeoutError",
    "OSError",
})




# Measured on 1022 observed station-days: the daily high landed inside these
# local hours 80% of the time.  It peaks at 15:00 but only 17.6% there, so
# the useful signal is the window rather than a distance from any one hour.
# The measured distribution of when the daily high is actually set, as the
# share of 1022 observed station-days whose high landed in each local hour.
# It is not flat and it is not symmetric: 15:00 carries seven times 10:00's
# share, and the afternoon tail is fatter than the morning approach.  Using
# it directly is what keeps stations inside the window ordered against each
# other, instead of tying at a plateau and falling through to the alphabet.
_WARM_HOUR_SHARE: tuple[tuple[float, float], ...] = (
    (0.0, 0.034), (1.0, 0.006), (7.0, 0.004), (8.0, 0.008),
    (9.0, 0.023), (10.0, 0.026), (11.0, 0.043), (12.0, 0.093),
    (13.0, 0.127), (14.0, 0.158), (15.0, 0.176), (16.0, 0.106),
    (17.0, 0.118), (18.0, 0.044), (19.0, 0.017), (20.0, 0.004),
    (21.0, 0.001), (22.0, 0.003), (23.0, 0.010),
)
_WARM_HOUR_PEAK_SHARE = max(share for _hour, share in _WARM_HOUR_SHARE)


# How far a scope's score may be lifted by waiting.  Twelve hours is enough
# for the quietest station to outrank a busy one, and bounded so that a scope
# left behind by an outage cannot accumulate unbounded priority and then
# monopolise the rotation when service resumes.
ROTATION_AGEING_CAP_HOURS = 12.0
# No open event day may go longer than this without a capture.  The paper
# ledger refuses a book more than thirty minutes older than the decision it
# prices, so a day starved past that window produces decisions nothing can
# be filled against; half of it leaves room for the cycle to land.
EVENT_DAY_CAPTURE_BOUND_SEC = 900.0

# The fleet, derived.  It was the literal 45 and survived the 2026-10-04
# move to 48: the forward P0 compile takes the stations with a live cross
# activation ``ORDER BY station_id LIMIT`` this, so once the three new
# stations held activations the last three alphabetically (ZSQD, ZUCK, ZUUU)
# fell off the end and their D+1/D+2 P0 stopped at the 12Z run.
MAX_FORWARD_P0_STATIONS = expected_station_count()
# Packets kept in the republisher forward inbox.  This has to stay under what
# ``MAX_JSON_OUTPUT_BYTES`` permits, not merely be "a large number": each
# packet carries every registered ensemble system, ~65KiB of JSON and up to
# 95KiB, so the previous cap of 256 allowed roughly 16.6MiB against a 16MiB
# write limit.  The two bounds disagreed and the byte bound won by throwing --
# the inbox filled to 99.7% of the limit and then every capture failed with
# ``target_json_output_bytes_exceeded``.
#
# 45 stations x three open event days is what the horizon prune below leaves
# behind, and at the observed packet size that is ~13MiB with headroom.
MAX_REPUBLISHER_INBOX_PACKETS = expected_station_count() * 3
# Both inboxes read together at ingress (the republisher one above and the
# official one, which the capture prunes to the same three open days).  This
# was a literal 256, under the 2 x 48 x 3 = 288 the two caps allow between
# them: it held only while the official capture rarely had every station's
# D+2.  2026-11-08 11:5xZ the post-rebuild capture filled all three days
# (124 + 143 = 267) and every production cycle failed closed on
# ``combined_native_forward_inbox_limit_exceeded``.
MAX_COMBINED_FORWARD_INBOX_PACKETS = 2 * MAX_REPUBLISHER_INBOX_PACKETS
# Capture states that mean an official packet is on its way for this scope.
#
# The republisher is a fallback for scopes the official archives cannot serve,
# not a hedge against one being slow.  Official capture is asynchronous: the
# cycle that starts it returns SUBMITTED and the packet lands minutes later, at
# which point it takes precedence and the republisher packet it raced is
# discarded.  Paying for that packet anyway is what exhausted the aggregator's
# daily quota -- the ensemble endpoint bills per member, so one republisher
# capture costs ~409 units against a 10,000/day allowance, and the catalogue is
# 270 scopes.
#
# THROTTLED counts as pending: that state exists because an attempt was made
# within the retry window, so the answer for this scope is already being
# decided.  The cost is that a scope whose official capture keeps failing gets
# no aggregator fallback until its throttle expires, which is the intended
# trade -- official first, and the fallback reserved for scopes officially
# unavailable rather than officially late.
OFFICIAL_NATIVE_CAPTURE_PENDING_STATES = frozenset({
    "SUBMITTED",
    "IN_FLIGHT",
    "DEFERRED_CAPTURE_SLOTS_BUSY",
    "THROTTLED",
})
# Open scopes are station-*days*, not stations.  Several event days are open at
# once -- discovery admits a day from 72h before its local start until it
# closes -- so a station appears once per open day.  Bounding them at the
# station count made "more than one day is open" an error, which is how the
# lane came to depend on something upstream pinning it to a single date.
MAX_FORWARD_P0_STATION_DAYS = MAX_FORWARD_P0_STATIONS * 4
# How little lease may remain on a day's books before its next scope is
# compiled against a re-read instead.
#
# Not a cadence.  A cadence measured from when the evidence was written was
# never due, because the books arrive already old: measured 2026-08-31, the
# publisher's own book age is a median 34 seconds across both days, so a
# 60-second lease has about 26 seconds left the moment it is stored.  What
# matters is what is left, not how long ago we wrote it.
#
# Twelve seconds is under that remaining headroom and above the cost of the
# read that answers it, so a day about to run out refreshes once, and a day
# with room does not pay for a read it does not need.
QUOTE_EVIDENCE_REFRESH_SECONDS = 12.0
# How many times one event day may restate its books inside one cycle.
#
# The bound exists because a day with nothing to restate used to ask on every
# scope: 44 refreshes in one cycle, none renewing anything, and the cycle went
# from eight to fourteen minutes.  The answer to that was "ask once, believe
# the answer", which overcorrected -- one ineffective pass disabled the day's
# refresh for the whole cycle, and the compile loop then ran for another four
# minutes against a sixty-second lease.  Measured 2026-09-01: one attempt,
# judged ineffective, and twenty-one scopes died on production_quote_expired
# behind it.
#
# A count is the right shape for that bound.  Six passes covers a six-minute
# loop at roughly one renewal per lease, and a day whose publisher has gone
# silent still stops after six rather than after forty-four.
MAX_QUOTE_EVIDENCE_REFRESHES_PER_DAY = 6


def quote_refresh_admitted_v1(
    *,
    lease_left_seconds: float,
    refresh_interval_seconds: float = QUOTE_EVIDENCE_REFRESH_SECONDS,
    day_is_ineffective: bool,
    unproductive_attempts: int,
    max_unproductive: int = MAX_QUOTE_EVIDENCE_REFRESHES_PER_DAY,
) -> bool:
    """Whether this scope may renew its day's quote lease.

    Three guards, and each answers a different failure (2026-09-08 ruling
    that they must not be conflated):

    * the lease has to be nearly spent, or there is nothing to renew;
    * ``day_is_ineffective`` -- one pass that wrote nothing disables the
      day.  This is the guard the 44-refreshes-in-one-cycle incident needed,
      and it fires after a single attempt;
    * ``unproductive_attempts`` -- attempts that renewed NOTHING, which is
      what a bounded number of tries is still for: an erroring refresh
      leaves the previous books in place and the latch above never sees it,
      because the latch asks whether a pass wrote and an exception did not.

    What it deliberately does NOT bound is a refresh that renews.  That
    attempt is doing exactly its job, and the day it is done for is healthy.
    The cap used to count every attempt, so a long decision loop on a live
    publisher exhausted it: measured 2026-09-08, six attempts, all
    committed, zero failures, zero ineffective days -- then 43 of the 44
    remaining scopes died on ``production_quote_expired``, on the day that
    settled that afternoon.
    """

    if float(lease_left_seconds) > float(refresh_interval_seconds):
        return False
    if day_is_ineffective:
        return False
    return int(unproductive_attempts) < int(max_unproductive)


# How long a renewed lease is expected to keep a scope compilable after the
# refresh that renewed it: the ~26 s a book has left when the publisher hands
# it over (``QUOTE_EVIDENCE_REFRESH_SECONDS``' own note: a median 34 s old
# against a 60 s lease) less the 12 s threshold at which the next scope asks
# again.
QUOTE_REFRESH_REACH_SECONDS = 14.0
# Seconds a decision-loop position costs before any loop has been measured.
QUOTE_REFRESH_DEFAULT_POSITION_SECONDS = 0.45
# "0": every refresh restates the whole day again, as before 2026-10-03.
QUOTE_REFRESH_WITHIN_REACH = (
    os.environ.get("PM_QUOTE_REFRESH_WITHIN_REACH", "1").strip().lower()
    not in {"0", "off", "false", "no"}
)


def quote_refresh_reach_v1(
    *,
    seconds_per_position: float | None,
    reach_seconds: float = QUOTE_REFRESH_REACH_SECONDS,
) -> int:
    """How many decision-loop positions one renewed lease will cover.

    A mid-loop refresh used to restate every station of the day.  The books
    it writes all come off one catalog read, so each has the same ~26 s left
    whenever it is written, and the loop reaches them one compile at a time:
    at 0.45 s a position a refresh covers ~31 scopes, and the rest of the
    day -- plus every scope already compiled -- was written for nothing.
    Under load that turned into a spiral (2026-10-03 13:22Z): four seconds a
    compile, so three scopes per renewal, while restating all 44 took 17-57 s
    -- longer than the lease it was renewing.  25 refreshes, 1,100 station
    writes, 437 s, for 119 compiles.  Restating only the positions inside the
    reach costs one station write per scope that needs one and never writes
    a book that will lapse before it is read.
    """

    per = (
        float(seconds_per_position)
        if seconds_per_position is not None and float(seconds_per_position) > 0
        else QUOTE_REFRESH_DEFAULT_POSITION_SECONDS
    )
    return max(1, int(float(reach_seconds) // per))


def quote_refresh_stations_v1(
    rows: Sequence[tuple[Any, Any]],
    *,
    position: int,
    reach: int,
    skip: Collection[tuple[str, str]] = (),
) -> list[str]:
    """The stations one mid-loop refresh restates: the scope at ``position``
    and every scope of its day in the ``reach`` positions from there that the
    loop will still compile (not in ``skip``), in loop order, each once."""

    station, day = str(rows[position][0]), str(rows[position][1])
    skipped = {(str(item[0]), str(item[1])) for item in skip}
    stations: list[str] = []
    for ahead_station, ahead_day in rows[position:position + max(1, int(reach))]:
        key = (str(ahead_station), str(ahead_day))
        if key[1] != day or key[0] in stations:
            continue
        if key[0] == station or key not in skipped:
            stations.append(key[0])
    return stations


# How long one cycle's decision loop may wait for the publisher's next book
# generation, once a refresh of a day renewed nothing.
#
# A refresh can only renew a lease with books newer than the ones it holds,
# and those come from the publisher's full resubscription every ~30 s.  When
# that stalls the loop used to keep asking: 2026-10-04 15:51:41-45Z, four
# refreshes in four seconds against one unchanged manifest, the per-day cap
# of six spent, and the 19 scopes behind them died together on
# production_quote_expired (23 that cycle, 15 more at 15:43:47Z the same way;
# 41 of 70 on the board's cycle).  Waiting for the generation instead turns a
# publisher gap into seconds of loop time rather than a cycle of dead
# scopes.  Sixty is one whole lease: a publisher silent longer than that is
# not a hiccup, and the loop then fails the remaining scopes as before.
QUOTE_PUBLISHER_WAIT_BUDGET_SECONDS = 60.0
QUOTE_PUBLISHER_POLL_SECONDS = 1.0
# "0": a refresh that renewed nothing is retried at once, as before
# 2026-10-04.
QUOTE_REFRESH_AWAIT_PUBLISHER = (
    os.environ.get("PM_QUOTE_REFRESH_AWAIT_PUBLISHER", "1").strip().lower()
    not in {"0", "off", "false", "no"}
)


def publisher_book_floor_v1(manifest: Mapping[str, Any]) -> datetime | None:
    """The oldest book in one resident scope manifest, or None.

    A snapshot is stamped with its scope's oldest book, so this is the
    stamp a refresh would write now.  None when the scope carries no
    quotes or any quote carries no clock: nothing to wait for.
    """

    quotes = manifest.get("quotes_by_token")
    if not isinstance(quotes, Mapping) or not quotes:
        return None
    floor: datetime | None = None
    for quote in quotes.values():
        if not isinstance(quote, Mapping):
            return None
        text = str(quote.get("book_observed_at") or quote.get("created_at") or "")
        try:
            stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        if stamp.tzinfo is None:
            return None
        floor = stamp if floor is None or stamp < floor else floor
    return floor
# Charter 48: a listed day not served for this long takes the next cycle
# regardless of the alternation -- the guard against a restart storm.
LISTING_SCOPE_TURN_STARVATION_SEC = 900.0
# The stages that are not inputs to the current action.
#
# Each already says so at its own call site -- closed-day truth, an OOS
# evaluation that is "isolated_from_probability_and_execution", settlement
# labels the code calls "maintenance work, not inputs to the current
# action" -- and the answer so far has been to move them later in the
# cycle.  That fixes the order and not the arithmetic: the decision path
# compiles against a book with ``max_quote_age_seconds`` of life, so what
# it is racing is the length of the whole cycle, not its own position in
# it.  Measured 2026-09-07: 1436.6s of stages ran before the books were
# even read, and 86 of 90 scopes then died on ``production_quote_expired``.
#
# So they keep their writer, their heartbeat and their watchdog -- the
# reasons they were brought inside the cycle in the first place -- and give
# up only the right to take unbounded time from a decision.  Naming them
# here rather than judging each call site separately is the point: what a
# cycle pays for maintenance is one number.
MAINTENANCE_STAGES: tuple[str, ...] = (
    "truth_increment",
    "native_ensemble_oos",
    "delta_v2_settlement",
)
# Every stage's deadline tier, declared rather than implied.
#
# The rule the whole cycle turns on is one sentence -- **a tier may never
# make a tighter tier late** -- and until now it was expressed nowhere.  It
# was approximated instead, over and over, by reordering stages inside one
# serial body and by tuning constants: settlement was moved after the
# decision loop, the quote-refresh cap went 44 -> 1 -> 6, the dashboard
# render was moved to its own process.  Each of those fixed the case in
# front of it and left the rule unstated, so the next stage added inherited
# nothing.
#
# The tiers are deadlines, not module boundaries:
#
#   R0  the quote lease.  Books have ``max_quote_age_seconds`` of life and
#       a decision compiled against an expired one is thrown away, so
#       everything between reading the book and committing is R0 -- plus
#       the stages a commit is not allowed to happen without.
#   R1  an arrival.  Model runs, TAF issuances and observations land on
#       someone else's clock and some of their windows are not refetchable;
#       late by a cycle is a cost, late by an hour is a loss.
#   R2  a period.  Closed-day truth, OOS evaluation, settlement labels:
#       nothing downstream of the current action reads them, so they may be
#       deferred, and MAINTENANCE_STAGES is exactly this tier's gated set.
#   R3  a day.  Retraining, retention, rendering -- these already live
#       outside the cycle entirely and are named here so the table is the
#       whole picture rather than the part that happens to be in one file.
#
# A stage absent from this table is treated as R0, which is the safe
# default: it means a new stage delays a decision until someone classifies
# it, rather than being silently deferrable.
STAGE_TIER_R0_DECISION = 0
STAGE_TIER_R1_ARRIVAL = 1
STAGE_TIER_R2_PERIODIC = 2
STAGE_TIER_R3_DAILY = 3
STAGE_TIER: dict[str, int] = {
    # R0 -- between reading the book and committing against it.
    "activation": STAGE_TIER_R0_DECISION,
    # Four lanes under one mark, and one of them -- settling live cycles --
    # is a precondition for committing anything at all.
    "intent_reconcile": STAGE_TIER_R0_DECISION,
    "cash_phase_flush": STAGE_TIER_R0_DECISION,
    "registry_ingress": STAGE_TIER_R0_DECISION,
    # P1 resolves each observation's truth-revision hash at compile time,
    # and the envelope table is append-only: a report identified after that
    # compile is one this cycle can never carry.
    "live_observation_identity": STAGE_TIER_R0_DECISION,
    # Charter 148: reports that landed during the previous cycle are turned
    # into P1 at the head of this one, ahead of the NWP arrival stages.
    "early_p1": STAGE_TIER_R0_DECISION,
    # ... and again right before the decision loop, when something new landed.
    "fast_lane_before_decisions": STAGE_TIER_R0_DECISION,
    # Charter 165: the same checkpoint re-armed at the heavy stage
    # boundaries (and, as a span, inside the decision loop).
    "fast_lane_after_native_p0_replay_compile": STAGE_TIER_R0_DECISION,
    "fast_lane_after_native_ensemble_oos": STAGE_TIER_R0_DECISION,
    "fast_lane_after_regime": STAGE_TIER_R0_DECISION,
    "fast_lane_after_forward_p0_loop": STAGE_TIER_R0_DECISION,
    "fast_lane_after_market_ingress": STAGE_TIER_R0_DECISION,
    # Charter 165's in-loop checkpoint is RETIRED (2026-09-21).  Measured on
    # the 14:43:01Z cycle: five in-loop passes cost 560s of a 1767s cycle,
    # one of them 264s on its own, and the decision loop's own quote
    # refreshes went from 12 (86s) to 31 (573s) in the same step -- a pass
    # that takes minutes INSIDE the loop expires the quote lease the loop is
    # holding, so the next scope re-reads the book, which lengthens the loop,
    # which expires more leases.  The five checkpoints at the stage
    # BOUNDARIES have no such coupling and stay.  The label is kept so an
    # older cycle's receipt still reads.
    "fast_lane_in_decision_loop": STAGE_TIER_R0_DECISION,
    "probability_p0": STAGE_TIER_R0_DECISION,
    "probability_p1": STAGE_TIER_R0_DECISION,
    "regime": STAGE_TIER_R0_DECISION,
    "ws_scope_catalog": STAGE_TIER_R0_DECISION,
    # Bookkeeping, but on the decision path by necessity: it records the
    # verdict that decides whether this cycle serves a scope at all, and a
    # verdict recorded a tier later is a verdict recorded after the cycle
    # that acted on it.
    "ws_scope_serving_state": STAGE_TIER_R0_DECISION,
    "market_ingress": STAGE_TIER_R0_DECISION,
    "post_fill_recompute": STAGE_TIER_R0_DECISION,
    "committed_scope_sweep": STAGE_TIER_R0_DECISION,
    "decision_loop": STAGE_TIER_R0_DECISION,
    # R1 -- arrivals.  The forward loop is here because a forward book
    # missed is not refetchable, and the replay compile because it writes
    # the inbox P0 reads on the same pass.
    "native_inbox_ingest": STAGE_TIER_R1_ARRIVAL,
    "native_p0_replay_compile": STAGE_TIER_R1_ARRIVAL,
    "forward_p0_loop": STAGE_TIER_R1_ARRIVAL,
    # R2 -- periodic, and the only tier the cycle currently defers.
    "oos_candidate_scan": STAGE_TIER_R2_PERIODIC,
    "native_ensemble_oos": STAGE_TIER_R2_PERIODIC,
    "truth_increment": STAGE_TIER_R2_PERIODIC,
    "delta_v2_settlement": STAGE_TIER_R2_PERIODIC,
    "settlement_lane": STAGE_TIER_R2_PERIODIC,
}
# What one cycle may spend on all of them together, when the activation
# cannot be read for the real figure.
#
# The live budget is the R0 deadline itself -- ``max_quote_age_seconds``
# off the activation's quote freshness policy -- because that is the whole
# statement of the rule: a tier may spend, at most, the life of the thing
# the tighter tier is racing.  Writing 60.0 here and 60.0 in the policy
# would be two copies of one number that must agree, and the copy in the
# policy is the one production enforces.  This is only the fallback for a
# cycle whose activation did not parse, where deferring more rather than
# less is the safe direction.
MAINTENANCE_BUDGET_SEC = 60.0
# Minimum cooldown between periodic R2 maintenance runs (truth_increment /
# delta_v2_settlement) so healthy 15-second production cycles do not spend 40s
# every round rescanning closed days and market_registry.
MAINTENANCE_MIN_INTERVAL_SEC = 600.0
# Minimum interval between unchanged actionable heartbeat rewrites in
# basket_target_ws_scope_serving_state (state transitions always write immediately).
WS_SCOPE_SERVING_HEARTBEAT_SEC = 600.0
# Non-D2 P0 input fingerprint cache TTL (still invalidates immediately on any
# new NWP packet sha, P0 NGR refit, or UTC hour rollover).
P0_INPUT_FINGERPRINT_MAX_AGE_SEC = 1800.0
# When basket compile is retired, throttle SSOT market snapshot persistence so
# active live lanes (which read SSD market_ws JSON directly) are not blocked.
RETIRED_BASKET_MARKET_INGRESS_INTERVAL_SEC = 600.0
# Order housekeeping (account equity HTTP + intent reconcile + cash-phase flush)
# cooldown when no new order intents/reconciliations landed and no resting orders
# are active.
ORDER_HOUSEKEEPING_IDLE_INTERVAL_SEC = 300.0
# Hot SSD persistence path for P0 compiled fingerprints so daemon restarts
# skip redundant cold-start recompiles of unchanged station-days.
P0_FINGERPRINTS_CACHE_PATH = Path("/Users/xiong/weather_hot/p0_compiled_fingerprints.json")
# ...and how long one stage may go unserved before it takes a cycle
# regardless of the budget.  Without this the fixed order starves the tail,
# which is the failure LISTING_SCOPE_TURN_STARVATION_SEC exists for and the
# one the rotation cursor alone does not close.
MAINTENANCE_STARVATION_SEC = 1800.0
MAX_RESIDENT_NWP_SCOPES_PER_CYCLE = 4
MAX_NATIVE_ENSEMBLE_TRUTH_CASES_PER_STATION = 64
MAX_RESIDENT_CANDIDATE_PREFETCH_SCOPES_PER_CYCLE = 1
MAX_POST_FILL_RECOMPUTES_PER_PASS = 128
# A single resident pass can legitimately expose multiple committed envelope
# generations for a station/day (P0/P1 corrections and replay-safe lineage).
# The 45-station scope currently expands to 265 envelopes; keep a bounded
# ceiling above that real shape while retaining a hard upper bound for the
# resource guard.
MAX_REGIME_ARTIFACTS_PER_PASS = 512
MAX_FORWARD_DECISIONS_PER_PASS = MAX_FORWARD_STORE_BATCH_ROWS
MAX_FORWARD_DECISION_JSON_BYTES = 262_144
MAX_FORWARD_SCAN_BYTES = 16 * 1024 * 1024
DELTA_V2_LABEL_SCAN_INTERVAL_SECONDS = 900.0
# While the last pass stopped at its page cap with labels still owed, the
# next one does not wait the idle interval (2026-10-16: a truth revision batch
# on 10-14 19-23Z re-stamped 10-05..10-11 -- observation lists grew, no high
# changed -- and the ~29,000 facts of those days waited for relabels at 256 a
# pass, one pass per 900 s: 375 station-days owed, the oldest 10-05).
DELTA_V2_LABEL_BACKLOG_SCAN_INTERVAL_SECONDS = 120.0
# The forward-store projection's page cap (a page there re-reads the store,
# ~3.4 s); it is replayable and catches up behind the authority pages.
MAX_DELTA_V2_LABEL_PAGES_PER_PASS = 8
# The authority label pages' cap (2026-11-05, user 「加快消化」): the lane is a
# maintenance stage, so a busy cycle serves it only through the starvation
# arm, once per MAINTENANCE_STARVATION_SEC -- at 8 pages, 256 labels a half
# hour, which left 5,800 facts of 10-30..11-03 queued for ~11 hours after the
# live-off skip.  A page measured ~1.2 s, so 64 stay near 80 s, inside one
# slot; a pass with nothing owed still stops at its first page.  Not gated on
# "the last pass was capped": that flag lives in memory, and the resident was
# restarted four times in a day, each time handing the backlog back to 8.
MAX_DELTA_V2_LABEL_AUTHORITY_PAGES_PER_PASS = 64
TARGET_SCOPE_KEYS = ("season_bin", "maturity_bin", "liquidity_bin", "strategy_version")
MULTI_SCOPE_WS_MANIFEST_SCHEMA = (
    "bayes_basket_target_resident_multi_scope_ws_manifest_v1"
)
# Three concurrent event days per station is the steady state now that the
# catalog subscribes at listing: the listing day, today and tomorrow all
# carry scopes at once.  The publisher's own cap (MAX_TARGET_SCOPES) moved to
# 45x3 for the same reason; a reader stricter than the writer turns a bigger
# catalog into a global WS-path outage.
MAX_RESIDENT_WS_SCOPES = expected_station_count() * 3






def insert_probability_envelope(
    conn: sqlite3.Connection,
    envelope: ProbabilityEnvelope,
    *,
    created_at_utc: str,
) -> dict[str, Any]:
    """Single resident write seam: envelope and X-S-B projection atomically.

    ``created_at`` is when the row was actually committed -- the wall clock
    at this write -- never earlier than the logical instant the caller hands
    in.  The callers hand in their decision clocks, which are logical: a P1
    new-high step is dated at its report's commit, a confirmation at its
    TAF's arrival, and a replay a millisecond past a root minted at the cycle
    clock.  Stored as ``created_at`` those claimed the row existed from then
    on, and a strict as-of reader could not tell: the 2026-09-13 review found
    fourteen P1 rows that appeared between two reads of the same window with
    ``created_at`` equal to a decision already inside it (EDDM decided
    08:52:42Z, written after 08:56Z), and the paper ledger pairs a checkpoint
    with every book from its decision on.  The logical clock stays on the
    envelope as ``decision_at_utc``; this one says when anyone could read it
    (``probability_knowable_at``).  Equal replays return before either clock
    is written, so a row keeps the commit time of its first write.
    """

    wall_clock = datetime.now(timezone.utc).isoformat(
        timespec="milliseconds"
    ).replace("+00:00", "Z")
    return materialize_probability_bridge(
        conn,
        envelope,
        created_at_utc=(
            wall_clock
            if timestamp_lt(str(created_at_utc), wall_clock)
            else str(created_at_utc)
        ),
    )


def _stored_probability_envelope(
    conn: sqlite3.Connection,
    *,
    checkpoint_id: str,
) -> ProbabilityEnvelope:
    row = conn.execute(
        "SELECT stage,checkpoint_id,station_id,event_date,"
        "settlement_timezone,decision_at_utc,fresh_until_utc,"
        "bucket_ordinals_json,probabilities_json,posterior_version,"
        "posterior_sha256,bridge_sha256,lineage_json "
        "FROM basket_probability_envelope WHERE checkpoint_id=?",
        (checkpoint_id,),
    ).fetchone()
    if row is None:
        raise ContractError("resident_p0_existing_checkpoint_missing")
    return ProbabilityEnvelope.from_mapping({
        "stage": row[0],
        "checkpoint_id": row[1],
        "station_id": row[2],
        "event_date": row[3],
        "settlement_timezone": row[4],
        "decision_at_utc": row[5],
        "fresh_until_utc": row[6],
        "bucket_ordinals": json.loads(str(row[7])),
        "probabilities": json.loads(str(row[8])),
        "posterior_version": row[9],
        "posterior_sha256": row[10],
        "bridge_sha256": row[11],
        "lineage": json.loads(str(row[12])),
    })


def _p0_bridge_only_semantic_equivalent(
    existing: ProbabilityEnvelope,
    candidate: ProbabilityEnvelope,
) -> bool:
    """Recognize the one-time catalog-root to scope-bridge correction."""

    return (
        existing.stage == candidate.stage == "P0"
        and existing.station_id == candidate.station_id
        and existing.event_date == candidate.event_date
        and existing.settlement_timezone == candidate.settlement_timezone
        and existing.decision_at_utc == candidate.decision_at_utc
        and existing.fresh_until_utc == candidate.fresh_until_utc
        and existing.bucket_ordinals == candidate.bucket_ordinals
        and set(existing.probabilities) == set(candidate.probabilities)
        and all(
            abs(
                float(existing.probabilities[bucket])
                - float(candidate.probabilities[bucket])
            )
            <= 1e-12
            for bucket in existing.probabilities
        )
        and existing.posterior_version == candidate.posterior_version
        and existing.lineage == candidate.lineage
        and existing.bridge_sha256 != candidate.bridge_sha256
    )


# ``database is locked`` is the same message for two unrelated faults, and
# telling them apart decides whether waiting longer can ever help.  The
# distinction itself lives in ``sqlite_busy`` -- the capture lanes need the
# same answer and a second copy of it would drift -- and what stays here is
# the vocabulary production reports it under: a blocked scope names the
# writer it could not take, so ``target_writer_`` prefixes the shared kind.
#
# Measured: with a pinned cursor and a competing committer, BEGIN IMMEDIATE
# fails in 0.000s with 517 while busy_timeout is 60000.  Production blocked
# ten to fifteen stations at a time roughly six times a day under the shared
# message, with nothing in the record to say which fault it was.
WRITER_LOCK_RETRY_ATTEMPTS = 3
SQLITE_BUSY_PRIMARY = sqlite_busy.SQLITE_BUSY_PRIMARY
SQLITE_BUSY_SNAPSHOT = sqlite_busy.SQLITE_BUSY_SNAPSHOT
#: The one kind retrying cannot fix; spelled from the shared name so the
#: branch below cannot drift away from the classifier that produces it.
WRITER_STALE_READ_SNAPSHOT = f"target_writer_{sqlite_busy.STALE_READ_SNAPSHOT}"


def _sqlite_busy_kind(exc: BaseException) -> tuple[str, int] | None:
    """Name a lock failure by its extended result code, or None if unrelated."""

    kind = sqlite_busy.busy_kind(exc)
    if kind is None:
        return None
    name, code = kind
    return (f"target_writer_{name}", code)


def _begin_writer_lock(
    conn: sqlite3.Connection,
    *,
    savepoint: str,
) -> None:
    """Take the file's write lock, retrying only the fault retrying can fix."""

    # Retrying must not extend the wait, only split it.  The connection's
    # busy_timeout is the budget the caller already chose; three attempts at
    # the full budget would turn one lock event into three times the stall,
    # and a cycle is under three minutes.  So the budget is divided by the
    # attempts and each attempt gets its share.  Total wait is unchanged and
    # the lock is contested three times instead of once, which is strictly
    # better: a holder that commits mid-wait is caught at the next attempt
    # instead of only at the one deadline.
    try:
        inherited_timeout_ms = int(
            conn.execute("PRAGMA busy_timeout").fetchone()[0] or 0
        )
    except sqlite3.Error:
        inherited_timeout_ms = 0
    attempt_timeout_ms = max(
        1, inherited_timeout_ms // WRITER_LOCK_RETRY_ATTEMPTS
    ) if inherited_timeout_ms > 0 else 0
    if attempt_timeout_ms:
        try:
            conn.execute(f"PRAGMA busy_timeout={attempt_timeout_ms}")
        except sqlite3.Error:
            attempt_timeout_ms = 0

    def _restore_timeout() -> None:
        if not attempt_timeout_ms:
            return
        try:
            conn.execute(f"PRAGMA busy_timeout={inherited_timeout_ms}")
        except sqlite3.Error:
            pass

    last: sqlite3.OperationalError | None = None
    for attempt in range(1, WRITER_LOCK_RETRY_ATTEMPTS + 1):
        try:
            conn.execute("BEGIN IMMEDIATE")
            # A retry that wins needs no counter of its own: the caller times
            # the lock from before the first attempt, so ``wait_ms`` in the
            # writer-lock profile already reports the full busy_timeout the
            # earlier attempts burned.
            _restore_timeout()
            return
        except sqlite3.OperationalError as exc:
            kind = _sqlite_busy_kind(exc)
            if kind is None:
                _restore_timeout()
                raise
            name, code = kind
            if name == WRITER_STALE_READ_SNAPSHOT:
                # Deterministic until the caller's read ends; retrying would
                # only burn the cycle.  Name it and let the scope block.
                _restore_timeout()
                raise ContractError(
                    f"{name}:{savepoint}:sqlite_errorcode={code}"
                ) from exc
            last = exc
            if attempt < WRITER_LOCK_RETRY_ATTEMPTS:
                continue
            _restore_timeout()
            raise ContractError(
                f"{name}:{savepoint}:sqlite_errorcode={code}"
                f":attempts={attempt}"
            ) from exc
    if last is not None:  # pragma: no cover - loop always returns or raises
        raise last


@contextmanager
def _writer_transaction(
    conn: sqlite3.Connection,
    *,
    savepoint: str,
) -> Iterator[None]:
    """Use one fail-closed transaction without disturbing an outer writer."""

    own_transaction = not conn.in_transaction
    # Only an outermost transaction acquires the file's single write lock; a
    # savepoint nests inside one already held, so timing it would count the
    # same lock twice.  Reported under the savepoint name because that is
    # what identifies the call site.
    lock_started_ns = time.perf_counter_ns()
    if own_transaction:
        _begin_writer_lock(conn, savepoint=savepoint)
    else:
        conn.execute(f"SAVEPOINT {savepoint}")
    acquired_ns = time.perf_counter_ns()
    try:
        yield
        if own_transaction:
            # Split the hold: statements the transaction ran, versus the
            # commit that flushes them.  On a starved page cache and a near
            # full disk these are different problems with different fixes,
            # and a single "held for 19s" cannot tell them apart.
            body_ns = time.perf_counter_ns()
            note_ledger_span(
                f"txn_body:{savepoint}",
                (body_ns - acquired_ns) / 1_000_000.0,
            )
            with ledger_span(f"txn_commit:{savepoint}"):
                conn.commit()
            note_writer_lock_sample(
                savepoint,
                wait_ms=(acquired_ns - lock_started_ns) / 1_000_000.0,
                hold_ms=(time.perf_counter_ns() - acquired_ns) / 1_000_000.0,
            )
        else:
            conn.execute(f"RELEASE {savepoint}")
    except Exception:
        if own_transaction:
            conn.rollback()
        else:
            conn.execute(f"ROLLBACK TO {savepoint}")
            conn.execute(f"RELEASE {savepoint}")
        raise

# One constant decides both the mode and the contract that has to agree with
# it; they cannot drift apart into a worker running one and validating the
# other.
DEFAULT_TARGET_ACTIVATION = (
    Path(__file__).resolve().parents[1]
    / "config"
    / "trading"
    / (
        "bayes_basket_target_production_live_activation_v1.json"
        if PRODUCTION_EXECUTION_MODE == "production_live"
        else "bayes_basket_target_production_no_live_activation_v1.json"
    )
)
DEFAULT_TARGET_MARKET_MANIFEST = DEFAULT_TARGET_WS_MANIFEST
DEFAULT_TARGET_NATIVE_OOS_SNAPSHOT_MANIFEST = DEFAULT_NATIVE_OOS_SNAPSHOT_MANIFEST
OFFICIAL_NATIVE_FORWARD_INBOX_SCHEMA = "native_ensemble_forward_inbox_v1"
# One rotation step captures one scope.  A station whose cycle simply has not
# published yet must not re-download on every cycle, and the retained archives
# are shared and reused within their own TTL, so a modest retry floor is enough
# to keep the whole 45-station rotation moving within an event day.
OFFICIAL_NATIVE_CAPTURE_RETRY_SEC = 1800.0
# Bounded by the capture command's own MIN/MAX_TIMEOUT_SECONDS contract.
OFFICIAL_NATIVE_CAPTURE_TIMEOUT_SEC = 45.0
# A capture downloads whole GEFS/ECMWF archives and takes minutes, while the
# rotation must sweep ~77 scopes well inside the P0 freshness TTL (~6h) or every
# scope goes stale and the mainline fail-closes on
# `resident_target_ws_actionable_scope_missing`.  Capturing on every rotation
# step did exactly that: it monopolised the single forecast worker and the
# cursor advanced roughly one scope per six hours.  A global floor keeps the
# fast republisher path sweeping and lets native coverage accrue in the gaps.
#
# Deliberately not a multiple of the NWP poll interval: at exactly one poll
# period the floor expires on the way into every poll, so each poll paid the
# capture deadline again.  A prime-ish offset lets most polls run pure
# republisher and spreads captures across different scopes over time.
# Captures run off the rotation thread, so the limit that matters is how
# many archive fetches may be in flight at once -- not how rarely one may
# start.  Official coverage is what gates P0, so this is sized to grow it
# quickly while staying bounded against the external archives.
OFFICIAL_NATIVE_CAPTURE_MAX_CONCURRENCY = 4
# ICON is the one family a capture pass can lose for good: DWD keeps only the
# newest run of each cycle, so a fetch that fails on a day's pass is lost once
# the next day's run overwrites it.  The capture receipt names it under this
# transport id when it held.
ICON_TRANSPORT_PROVIDER_ID = "DWD_OPENDATA_ICON_EPS"
# DWD's 00Z t_2m objects landed from 02:37Z on 2026-09-14; four hours after init
# clears the last lead a local day needs.  Before that an ICON hold is the run
# not being out yet, which the rotation's next lap picks up.
ICON_RUN_PUBLICATION_LAG_SEC = 4 * 3600.0
# Charter 192: the follow-run lane's bounds.  Half a pass's ICON connections,
# so a follow capture beside a pass's own ICON fetch stays under DWD's ~24
# connection ceiling.  The wall clock is sized on the lane's first capture
# (2026-09-21 15:09Z: ICON D 12Z, 29 stations, 244MB in about eight minutes,
# ~0.5MB/s at eight connections): a job asked for three new runs after a
# restart pulls up to ~1GB, so half an hour could kill it mid-way.  A killed
# job loses nothing -- each run is written when fetched and the next job
# ingests what it finds retained -- but it wastes the fetch in flight.
FOLLOW_ICON_DOWNLOAD_WORKERS = 8
FOLLOW_RUN_CAPTURE_DEADLINE_SEC = 3600.0
# Capture threads finish concurrently; the follow lane's pool and queue are
# created and read under one lock.
_FOLLOW_LANE_LOCK = threading.Lock()
ECMWF_GCS_REPLICA_BASE_URL = "https://storage.googleapis.com/ecmwf-open-data"
# User ruling 2026-10-22 「按照建议做前三条」 (the replica fallback): 2026-10-20
# 05:39-07:49Z every pass for the day just listed waited out the breaker's 300 s
# on ``nwp_transport_outage:storage.googleapis.com`` -- the replica was down,
# ECMWF's own S3 was not -- and the day's first P0 came three hours after
# listing.  The child reports that on its stdout receipt with rc 2 and an
# empty stderr, so the worker saw an ordinary failure and the next pass went
# to the replica again.  Now a pass whose failure names the replica's outage
# reruns the same rung on S3 at once, and every capture (the main pass and
# the follow jobs) reads S3 for this long after.
ECMWF_S3_BASE_URL = "https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com"
ECMWF_GCS_OUTAGE_HOLD_SEC = 1800.0
_ECMWF_GCS_HOST = "storage.googleapis.com"


def _gcs_replica_outage(text: Any) -> bool:
    """Whether a capture's failure text names the GCS replica's transport outage."""

    value = str(text or "")
    return "nwp_transport_outage" in value and _ECMWF_GCS_HOST in value
# Charter 195 (二): captures start when the arrival probe sees a run on the
# server (``run_arrival_triggered_captures``), off the rotation cursor and the
# 10-minute NWP poll, and past the retry floor -- once per (family, run,
# event date).  The ladder drops rungs the probe says have not landed.  "0"
# restores the clock ladder and the rotation-only start exactly; the probe
# itself keeps recording either way (``PM_NWP_ARRIVAL_PROBE``).
ARRIVAL_TRIGGER_ENABLED = (
    os.environ.get("PM_NWP_ARRIVAL_TRIGGER", "1").strip().lower()
    not in {"0", "off", "false", "no", ""}
)
# An arrival older than this is left to the rotation: after a restart the
# in-memory "already triggered" set is empty, and replaying three days of
# sightings would only re-read retained archives.
ARRIVAL_TRIGGER_WINDOW_SEC = 3 * 3600.0
# Charter 263: a station-day the registry lists but the official inbox holds no
# packet for starts its capture on the next forecast refresh
# (``run_listing_triggered_captures``), not when the rotation cursor reaches
# it.  Charter 195 (三) already runs a listed scope's pass once, past the
# held-run retirement and the retry floor -- but only from the rotation step
# that visits the scope: 393 scopes, 66 a poll, a poll every ten minutes, so
# the ~05:00Z listing batch waited 4-28 minutes (median 12 over
# 2026-09-26..10-09) for its first capture and a production cycle more for
# its first P0.  "0" leaves the rotation as the only listing trigger.
LISTING_TRIGGER_ENABLED = (
    os.environ.get("PM_NWP_LISTING_TRIGGER", "1").strip().lower()
    not in {"0", "off", "false", "no", ""}
)
# Charter 267 (一): the ~05:00Z batch lists two days ahead while ECMWF's run
# of that morning is hours from publication and the day's D-3 18Z bank is
# still being topped up by the follow job queued beside the pass, so the
# first listing pass of every batch failed whole on the required family
# (2026-10-09/10/11: ``official_native_forward_required_family_unavailable:
# ECMWF``) and the stations waited for an unrelated later listing, the
# reseat or the rotation.  Such a failure re-arms the day's listing trigger:
# its stations leave the attempted record and the pass is asked again every
# refresh once the floor has passed, a bounded number of times.
LISTING_RETRY_FAILURE_MARK = "official_native_forward_required_family_unavailable"
LISTING_RETRY_AFTER_SEC = 45.0
LISTING_RETRY_MAX = 20
# Which of an ICON/ECCC run's leads the main pass reads as the lead's own
# cycle (``RUN_CYCLE_HOUR_BY_LEAD`` in both archive modules); any other cycle
# is a followed run and belongs to the follow lane (charter 192).
_ARRIVAL_OWN_CYCLE_BY_LEAD = {0: 0, 1: 0, 2: 12}
# Charter 195 (四): a pass that failed on the network is not a run that is not
# published.  It keeps neither the ladder walk nor the 30-minute floor; the day
# waits 60s, 120s, ... up to 10 minutes (+-20% jitter) and is re-queued at once
# when the egress answers again (``supply_watch.json`` or a direct HEAD).
NETWORK_BACKOFF_MIN_SEC = 60.0
NETWORK_BACKOFF_MAX_SEC = 600.0
NETWORK_BACKOFF_JITTER = 0.2
# The direct egress check the recovery lane makes at most this often.
EGRESS_RECHECK_SEC = 60.0
EGRESS_PROBE_URLS = (
    "https://storage.googleapis.com/ecmwf-open-data/",
    "https://noaa-gefs-pds.s3.amazonaws.com/",
)
# Text a failed pass leaves (the child's stderr tail, a held family's reason)
# that means the path, not the object: the breaker's marker, the families'
# own transport-failure codes, and the transport error classes.
_NETWORK_FAILURE_MARKERS = (
    "nwp_transport_outage",
    "_transport_failed",
    "ConnectError", "ConnectTimeout", "PoolTimeout", "ProxyError",
    "ReadError", "ReadTimeout", "WriteError", "WriteTimeout",
    "RemoteProtocolError", "SSLError", "SSLEOFError",
    "EOF occurred in violation of protocol", "URLError",
    "Connection refused", "Connection reset",
)
# The families a recovery pass holds on what they have, so ECMWF and GEFS are
# merged and compiled first; the next pass takes these.
RECOVERY_HOLD_FAMILIES = ("ECCC_DD_WEATHER", "DWD_OPENDATA_ICON_EPS")
# Every capture attempt, rung by rung, one JSON line each; rotated to ``.1``
# past this size.
CAPTURE_ATTEMPT_LOG_NAME = "official_native_capture_attempts.jsonl"
CAPTURE_ATTEMPT_LOG_MAX_BYTES = 16 * 1024 * 1024
_CAPTURE_ATTEMPT_LOG_LOCK = threading.Lock()

# Hard wall-clock ceiling on one capture, enforced by killing the child.  The
# command's own ``--timeout-seconds`` bounds individual archive requests only;
# total runtime is unbounded.
#
# A capture is latency-bound: ~1300 bounded range requests at a measured 2.4-4.6s
# round trip.  With the archive download pools at 24 workers that lands near
# ~140s, so this leaves roughly a 1.7x margin.  It sits on the background capture
# pool and no longer blocks the rotation, which is what makes a ceiling this
# large safe; a wedged child still gets killed and frees its slot.
# Four archives share one capture, and that capture now reads a whole model run
# for every station the day lists rather than one station at a time.  The bytes
# barely move -- global fields are downloaded once either way, and only the
# union of local-day forecast steps widens -- but the per-station extraction and
# decode do add up across forty-five stations, and a run that is captured once
# has no second attempt to fall back on within the cycle.  Sized for the whole
# pass to finish rather than be killed just short of it; a wedged child still
# gets killed and frees its pool slot.
#
# 2400s was not the whole pass.  Measured on 2026-09-02/03: the d1 pass for
# 2026-09-03 banked ECMWF/ECCC/ICON at 08:11Z and GEFS only at 10:34Z -- the
# first attempt was killed at 40 minutes inside GEFS and a second attempt
# (after the 1800s throttle) finished it -- and the d2 pass for 2026-09-04 was
# killed at 40 minutes on every attempt across two days, so that day never
# got a packet or a P0.  The capture now banks each family as it lands, so a
# kill no longer discards the pass, and the ceiling is sized for a whole d2
# pass through the proxy rather than for the d1 pass the comment above timed.
OFFICIAL_NATIVE_CAPTURE_DEADLINE_SEC = 7200.0
# METAR trajectory training is fold-driven: a station gains at most one fold
# per settled day, so sweeping more often than a few times a day only reruns a
# gate against unchanged evidence.  The chain stays as offline scripts --
# packet build, OOS fit, gated persist -- and this pass merely runs them when
# a station's newest settled day is not yet covered by an artifact.  Nothing
# here can promote: the OOS gate inside the fit decides, and a rejected
# candidate is persisted as evidence without ever becoming resolvable
# authority.
# Floor between two OOS station scans.  Deliberately far below the cycle it
# rides inside: the cycle is the real pacing, and this only stops a very fast
# cycle from re-scanning the same station back to back.

NATIVE_ENSEMBLE_OOS_SCAN_MIN_INTERVAL_SEC = 60.0
METAR_TRAJECTORY_TRAINING_RETRY_SEC = 6 * 3600.0
METAR_TRAJECTORY_TRAINING_DEADLINE_SEC = 600.0
# NIGHT is deliberately absent: a fold anchored at the bucket start would
# require a report that cannot exist before local midnight, and the
# anchor-to-first-report variant is a separate decision.
# NIGHT joins the three daytime buckets (user ruling, 2026-08-18): a scope
# that is never trained has no artifact to promote or to fall back to, so the
# gate was not what kept it out -- nothing was ever fitted for it.  P1 seats
# taken in local night are not rare, and they were the ones with no evidence
# at all: ZUCK 2026-08-17 entered at 01:41 local, where this lane had never
# produced a single artifact for any station.
METAR_TRAJECTORY_TRAINING_BUCKETS = (
    "NIGHT", "MORNING", "AFTERNOON", "EVENING",
)
METAR_TRAJECTORY_ARTIFACT_VALID_DAYS = 14
# The AWC date-addressed endpoint serves 30 days and no more; past that it
# answers 400 with "Data is available for up to 30 days for date".  A day not
# captured while it is inside that window is gone for good, so this cannot be
# a backfill run when someone needs the evidence -- it has to be a standing
# daily pass.
#
# One anchor per day is also not one decision per day.  A TAF confirms a
# prediction only if it arrived after it, and predictions are made against the
# same day at several leads, so a single anchor answers only for decisions made
# before it.  These four are the settlement-relative offsets that match TAF's
# roughly six-hourly issue cycle.
# Corrected reports arrive continuously, and each one raises a halt that the
# settled-truth gate will not clear without a review receipt.  The policy that
# resolves them has existed since the last outage but was only ever run by
# hand, so the halts simply accumulated again -- six stations stopped settling
# and nothing said why.  Running it on a schedule is what makes the clearing
# automatic rather than a thing someone has to remember.
CORRECTION_AUTO_CLEAR_RETRY_SEC = 6 * 3600.0
CORRECTION_AUTO_CLEAR_DEADLINE_SEC = 900.0
# Far enough back to pick up a halt raised while the pass was down, without
# reopening months of settled history on every run.
# Charter 100 (2026-09-06): wide enough that a halt cannot age out of reach.
# At 21 days the 2026-07-17 halts were unreachable for good, and a halt the
# pass never sees is a station-day whose running maximum never advances again.
CORRECTION_AUTO_CLEAR_WINDOW_DAYS = 120


# How far back the in-cycle pre-clear looks for unreviewed corrections.
# The live halts worth clearing before P1 compiles are on open or
# just-closed days; the six-hour pass and the hosted sweep keep the deep
# twenty-one-day window.
CORRECTION_PRECLEAR_WINDOW_DAYS = 3
# The pre-clear runs inside the production cycle, so its deadline is sized
# for the cycle, not for a maintenance pass: the policy run itself measured
# 1.3 seconds on 2026-08-30, and a pre-clear that cannot finish in three
# minutes should yield to the cycle and leave the halt for the backstops.
CORRECTION_PRECLEAR_DEADLINE_SEC = 180.0
# The in-cycle truth increment: how far back it looks and how many scopes
# one cycle may materialize.  Newly closed days sit at the window's edge;
# the hosted sweep keeps the forty-five-day deep window, so this cap is a
# per-cycle work bound, not a coverage bound -- an unusually large backlog
# drains over consecutive cycles, oldest first.
TRUTH_INCREMENT_WINDOW_DAYS = 3
TRUTH_INCREMENT_MAX_SCOPES = 12


# The count below, kept incremental.  The observation table has no index
# its predicate can seek (and the resident never applies schema), so the
# statement read every report ever archived to find the few flagged in the
# window: 218,000 wide rows, 2.9 s warm, twice a cycle (2026-10-03).  The
# archive only inserts reports -- no production statement updates or deletes
# one -- so the flagged rows are remembered per archive file with the rowid
# they were read up to, and a call reads the rows past it.  A store with no
# file, or "0", asks the statement as before.
CORRECTION_COUNT_INCREMENTAL = (
    os.environ.get("PM_CORRECTION_COUNT_INCREMENTAL", "1").strip().lower()
    not in {"0", "off", "false", "no"}
)
_CORRECTION_SUSPECTS: dict[str, tuple[int, dict[str, str]]] = {}
_CORRECTION_SUSPECTS_LOCK = threading.Lock()


_CORRECTION_SUSPECTS_WATERMARK_PATH = (
    ROOT / "data" / "runtime" / "correction_suspects_watermark_v1.json"
)
_CORRECTION_SUSPECTS_LAST_FLUSH_MONO: float = 0.0


def forget_correction_suspects() -> None:
    """Drop the remembered flagged reports (tests)."""
    with _CORRECTION_SUSPECTS_LOCK:
        _CORRECTION_SUSPECTS.clear()


def _pending_correction_review_count_incremental(
    conn: "sqlite3.Connection", *, database_file: str, since: str,
) -> int:
    global _CORRECTION_SUSPECTS_LAST_FLUSH_MONO
    use_disk_cache = (
        not os.environ.get("PYTEST_CURRENT_TEST")
        and bool(database_file)
        and Path(database_file).is_file()
    )
    with _CORRECTION_SUSPECTS_LOCK:
        mark, suspects = _CORRECTION_SUSPECTS.get(database_file, (0, {}))
        ceiling = int(conn.execute(
            "SELECT COALESCE(MAX(rowid),0) FROM reported_trajectory_observations"
        ).fetchone()[0])
        if mark == 0 and ceiling > 0 and use_disk_cache and _CORRECTION_SUSPECTS_WATERMARK_PATH.is_file():
            try:
                cached = json.loads(_CORRECTION_SUSPECTS_WATERMARK_PATH.read_text(encoding="utf-8"))
                if (
                    isinstance(cached, Mapping)
                    and str(cached.get("database_file") or "") == database_file
                    and int(cached.get("mark") or 0) > 0
                    and int(cached.get("mark") or 0) <= ceiling
                    and isinstance(cached.get("suspects"), Mapping)
                ):
                    cand_mark = int(cached["mark"])
                    cand_anchor = str(cached.get("anchor_observation_id") or "")
                    anchor_row = conn.execute(
                        "SELECT observation_id FROM reported_trajectory_observations WHERE rowid=?",
                        (cand_mark,),
                    ).fetchone()
                    if anchor_row is not None and str(anchor_row[0]) == cand_anchor:
                        mark = cand_mark
                        suspects = {str(k): str(v) for k, v in cached["suspects"].items()}
                        _CORRECTION_SUSPECTS[database_file] = (mark, suspects)
            except (OSError, ValueError, TypeError, sqlite3.Error):
                mark, suspects = 0, {}
        if ceiling < mark:
            # Not the table that was read: start again.
            mark, suspects = 0, {}
        if ceiling > mark:
            suspects = dict(suspects)
            for row in conn.execute(
                "SELECT observation_id,canonical_committed_at"
                " FROM reported_trajectory_observations"
                " WHERE rowid>? AND rowid<=? AND correction_suspected=1",
                (mark, ceiling),
            ):
                suspects[str(row[0])] = str(row[1])
            _CORRECTION_SUSPECTS[database_file] = (ceiling, suspects)
            now_m = time.monotonic()
            if use_disk_cache and (now_m - _CORRECTION_SUSPECTS_LAST_FLUSH_MONO) >= 30.0:
                try:
                    anchor_row = conn.execute(
                        "SELECT observation_id FROM reported_trajectory_observations WHERE rowid=?",
                        (ceiling,),
                    ).fetchone()
                    if anchor_row is not None:
                        retain_since = (
                            datetime.now(timezone.utc) - timedelta(days=max(30, CORRECTION_PRECLEAR_WINDOW_DAYS * 2))
                        ).isoformat().replace("+00:00", "Z")
                        kept_suspects = {
                            obs_id: ts for obs_id, ts in suspects.items() if ts >= retain_since
                        }
                        _CORRECTION_SUSPECTS_WATERMARK_PATH.parent.mkdir(parents=True, exist_ok=True)
                        tmp_p = _CORRECTION_SUSPECTS_WATERMARK_PATH.with_name(
                            f".{_CORRECTION_SUSPECTS_WATERMARK_PATH.name}.{os.getpid()}.tmp"
                        )
                        tmp_p.write_text(
                            json.dumps(
                                {
                                    "schema": "correction_suspects_watermark_v1",
                                    "database_file": database_file,
                                    "mark": ceiling,
                                    "anchor_observation_id": str(anchor_row[0]),
                                    "suspects": kept_suspects,
                                },
                                ensure_ascii=False,
                            ),
                            encoding="utf-8",
                        )
                        os.replace(tmp_p, _CORRECTION_SUSPECTS_WATERMARK_PATH)
                        _CORRECTION_SUSPECTS_LAST_FLUSH_MONO = now_m
                except (OSError, ValueError, TypeError, sqlite3.Error):
                    pass
    # The statement's own window test, on the same text it compares.
    in_window = [
        observation_id
        for observation_id, committed_at in suspects.items()
        if committed_at >= since
    ]
    if not in_window:
        return 0
    reviewed = {
        str(row[0])
        for row in conn.execute(
            "SELECT triggering_observation_id"
            " FROM reported_trajectory_station_halt_reviews"
        )
    }
    return sum(1 for observation_id in in_window if observation_id not in reviewed)


def pending_correction_review_count(
    conn: "sqlite3.Connection",
    *,
    as_of_utc: str,
    window_days: int = CORRECTION_PRECLEAR_WINDOW_DAYS,
) -> int:
    """Corrections in the live window with no review receipt at all.

    This is the exact condition under which a station-day's P1 will raise
    ``correction_review_required``, asked cheaply (281ms measured against
    the live archive) before P1 compiles instead of discovered as a
    blocker after it.  Counting rows rather than fetching them keeps the
    read bounded; the policy subprocess re-derives its own scope list.
    """

    since = (
        datetime.fromisoformat(as_of_utc.replace("Z", "+00:00"))
        .astimezone(timezone.utc)
        - timedelta(days=window_days)
    ).isoformat().replace("+00:00", "Z")
    try:
        database_file = ""
        if CORRECTION_COUNT_INCREMENTAL:
            for entry in conn.execute("PRAGMA database_list"):
                if str(entry[1]) == "main":
                    database_file = str(entry[2] or "")
        if database_file:
            return _pending_correction_review_count_incremental(
                conn, database_file=database_file, since=since,
            )
        row = conn.execute(
            "SELECT COUNT(*) FROM reported_trajectory_observations o"
            " WHERE o.correction_suspected=1"
            " AND o.canonical_committed_at>=?"
            " AND NOT EXISTS ("
            "  SELECT 1 FROM reported_trajectory_station_halt_reviews r"
            "  WHERE r.triggering_observation_id=o.observation_id)",
            (since,),
        ).fetchone()
    except sqlite3.OperationalError:
        # A missing table means a fresh archive with nothing to clear.
        return 0
    return int(row[0] or 0)


def correction_review_pending(blockers: Any) -> bool:
    """Whether a P1 blocker list names a station-day awaiting a review.

    The blocker is the cheapest precise signal that the auto-clear pass has
    work: it costs nothing to read and it only appears when a correction is
    genuinely unresolved at this decision clock.
    """

    return any(
        "correction_review_required" in str(item.get("reason") or "")
        for item in (blockers or [])
        if isinstance(item, Mapping)
    )


HISTORICAL_TAF_CAPTURE_RETRY_SEC = 24 * 3600.0
HISTORICAL_TAF_CAPTURE_DEADLINE_SEC = 3600.0
# How long the cycle will wait for the live window's reports to be
# canonically identified before giving up on this round.  The pass measures
# 22.8 seconds end to end; this is a stall bound, not a budget.
LIVE_OBSERVATION_IDENTITY_DEADLINE_SEC = 240.0
# Charter 186: how old the resting lane's "still resting" reading of an
# order may be for the unresolved-intent lane to leave that order to it.
RESTING_LANE_HANDOFF_MAX_AGE_SEC = 600.0
# Charter 189 (user, 2026-09-21: 「乙」): the native-ensemble OOS pass runs in
# its own process.  It is measurement -- "isolated_from_probability_and_
# execution" says its own receipt -- and it was 12.6s median, 17% of every
# cycle (12:04-12:44Z): ~12s of reads and Python to score one station, then
# a short write.  In a separate process the reads and the Python overlap the
# cycle instead of lengthening it (a thread would share the GIL, which on
# this machine multiplies every fetch the cycle makes), and only the write
# meets the cycle, at SQLite's lock.  The one step that writes what serving
# reads -- replaying P0 for a station whose activation just passed -- stays
# in the cycle: the worker hands the station over in a small file and the
# cycle replays it at the place it always did.
MAINTENANCE_WORKER_HEARTBEAT_PATH = hot_runtime_file(
    "maintenance_worker_heartbeat.json",
    legacy=ROOT / "data" / "runtime" / "maintenance_worker_heartbeat.json",
)
MAINTENANCE_OOS_HANDOFF_PATH = hot_runtime_file(
    "maintenance_oos_handoff.json",
    legacy=ROOT / "data" / "runtime" / "maintenance_oos_handoff.json",
)
# A heartbeat older than this is a worker that is not there, and the cycle
# runs the pass itself, exactly as before -- the lane cannot starve.
MAINTENANCE_WORKER_STALE_SEC = float(
    os.environ.get("PM_MAINTENANCE_WORKER_STALE_SEC", "") or 300.0
)
# On a fresh cycle process, how far back a handed-off activation is still
# replayed: a worker may have handed one over while the cycle restarted.
MAINTENANCE_HANDOFF_RESTART_WINDOW_SEC = 1800.0
MAINTENANCE_HANDOFF_KEEP = 200


def maintenance_worker_alive(
    *,
    path: Path | None = None,
    lane: str = "native_ensemble_oos",
    now_epoch: float | None = None,
) -> dict[str, Any]:
    """Charter 189: is a maintenance worker serving ``lane`` right now?

    Alive means a heartbeat no older than MAINTENANCE_WORKER_STALE_SEC, from
    a pid that still exists, naming the lane.  Anything unreadable is not
    alive, and the cycle serves the lane itself.
    """

    heartbeat_path = Path(path or MAINTENANCE_WORKER_HEARTBEAT_PATH)
    try:
        beat = json.loads(heartbeat_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"alive": False, "reason": "no_heartbeat"}
    if not isinstance(beat, Mapping):
        return {"alive": False, "reason": "heartbeat_invalid"}
    now = time.time() if now_epoch is None else float(now_epoch)
    try:
        age = now - float(beat.get("updated_epoch") or 0.0)
        pid = int(beat.get("pid") or 0)
    except (TypeError, ValueError):
        return {"alive": False, "reason": "heartbeat_invalid"}
    if lane not in (beat.get("lanes") or ()):
        return {"alive": False, "reason": "lane_not_served"}
    if age > MAINTENANCE_WORKER_STALE_SEC or age < -60.0:
        return {"alive": False, "reason": "heartbeat_stale", "age_sec": round(age, 1)}
    if pid <= 0:
        return {"alive": False, "reason": "heartbeat_invalid"}
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return {"alive": False, "reason": "worker_gone", "pid": pid}
    except PermissionError:
        pass  # exists, owned elsewhere
    return {
        "alive": True,
        "pid": pid,
        "age_sec": round(age, 1),
        "last_state": str(beat.get("last_state") or ""),
        "last_station": str(beat.get("last_station") or ""),
    }


def _read_oos_handoff(path: Path | None = None) -> list[dict[str, Any]]:
    try:
        entries = json.loads(
            Path(path or MAINTENANCE_OOS_HANDOFF_PATH).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return []
    return [entry for entry in entries if isinstance(entry, dict)] if isinstance(entries, list) else []


def append_oos_handoff(
    entry: Mapping[str, Any], *, path: Path | None = None,
) -> dict[str, Any]:
    """Charter 189: hand one passed station to the cycle (atomic replace).

    Only the maintenance worker writes this file, one step at a time, so a
    read-modify-replace is enough; the cycle only reads it.
    """

    target = Path(path or MAINTENANCE_OOS_HANDOFF_PATH)
    entries = _read_oos_handoff(target)
    seq = max((int(item.get("seq") or 0) for item in entries), default=0) + 1
    record = {**dict(entry), "seq": seq}
    entries = (entries + [record])[-MAINTENANCE_HANDOFF_KEEP:]
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=str(target.parent), prefix=".oos_handoff.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(entries, stream, ensure_ascii=False, sort_keys=True)
        os.replace(temporary, target)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return record
# Charter 181: how long a run of station-subset identity passes may go before
# a full one.  A station's facts are a function of its own archive rows, and
# a subset pass re-derives exactly the stations whose rows moved -- the full
# pass is the net under whatever that misses.  Of what it was there for, a
# pass the single-instance guard turned away is answered by (三) (the subset
# snapshot moves only on a stage the pass itself wrote), and a projection or
# registry change is now asked about directly (``_identity_inputs_
# fingerprint``) and answered by a full pass at once.  So the period is the
# net under what nobody has named, and since 2026-10-04 it is an hour, not ten
# minutes: the full pass took 45-105 s a time on a busy morning, every ten
# minutes, for facts the subsets had already staged.
LIVE_OBSERVATION_IDENTITY_FULL_PASS_SEC = float(
    os.environ.get("PM_LIVE_OBSERVATION_IDENTITY_FULL_PASS_SEC", "") or 3600.0
)
_IDENTITY_SWEEP_SCRIPT = ROOT / "scripts" / "pr12_awc_observation_sweep.sh"
# Charter 181(七): the subset bookkeeping, kept where a restart finds it --
# the sweep's own work directory.  Only the resident's production worker
# sets ``identity_pass_state_path``; every other worker keeps it in memory.
IDENTITY_PASS_STATE_PATH = hot_runtime_file(
    "identity_pass_state.json",
    legacy=ROOT / "data" / "runtime" / "pr12_awc_observation" / "identity_pass_state.json",
)
IDENTITY_PASS_STATE_SCHEMA = "live_observation_identity_pass_state_v1"


# Every archive table the identity export reads by station, with the lane
# filter the export applies where the table has a lane.  Origins land in the
# same transaction as their report; halts and reviews land on their own.
_IDENTITY_STATION_TABLES: tuple[tuple[str, str], ...] = (
    ("reported_trajectory_observations", " AND source_lane='awc'"),
    ("reported_trajectory_observation_origins", " AND source_lane='awc'"),
    ("reported_trajectory_station_halts", ""),
    ("reported_trajectory_station_halt_reviews", ""),
)
HISTORICAL_TAF_DECISION_ANCHOR_HOURS = (1, 7, 13, 19)
# Two days back, not one: the settlement day has to be closed in the station's
# own timezone before its truth can be read, and the capture refuses an open
# day outright.
HISTORICAL_TAF_CAPTURE_LAG_DAYS = 2
# Enough overlap that a few days of downtime still heal, while staying far
# inside the retention window.
HISTORICAL_TAF_CAPTURE_WINDOW_DAYS = 7
# Open-Meteo supplies UKMO, GOOGLE_WEATHERNEXT and NOAA_AIGEFS -- three
# independence families with no official native archive, so this republisher is
# their only route to a d2 member set.  Like ICON it is forward-only: members
# are retained about five days and a backward query returns the current run's
# hindcast rather than the d2 forecast issued then, so a missed day is lost.
# 135 small JSON requests, far lighter than ICON's ~543MiB of GRIB.
OPEN_METEO_D2_CAPTURE_DEADLINE_SEC = 600.0
OPEN_METEO_D2_CAPTURE_RETRY_SEC = 900.0
OPEN_METEO_D2_CAPTURE_LEAD_DAYS = 2
OPEN_METEO_D2_SYSTEM_IDS = (
    "UKMO_GLOBAL_ENS", "GOOGLE_WEATHERNEXT2_ENS", "NOAA_AIGEFS_025",
)
# Markets for a future date are listed progressively, so a snapshot must be
# redone often enough to pick up stations added after it was taken.
REGISTRY_EXPORT_MAX_AGE_SEC = 1800.0
OPEN_METEO_D2_EXTRACTION_VERSION = (
    "open_meteo_forward_d2_daily_tmax_member_v1"
)
CANONICAL_TARGET_STATIONS = tuple(
    coordinate_registry_manifest()["station_ids"]
)
DEFAULT_TARGET_TAF_INBOX = (
    Path(__file__).resolve().parents[1]
    / "data" / "bayes_basket_target_taf_revision_inbox.json"
)
DEFAULT_TARGET_P0_INBOX = (
    Path(__file__).resolve().parents[1]
    / "data" / "bayes_basket_target_p0_inbox.json"
)
DEFAULT_TARGET_NWP_RUNTIME_ROOT = (
    Path(__file__).resolve().parents[1]
    / "data" / "runtime" / "bayes_basket_target_nwp"
)
DEFAULT_CASH_PHASE_FORWARD_OBSERVATIONS = DEFAULT_STORE_PATH


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# When a cycle overruns, the stack says only that SQLite is reading btree
# pages -- true of every slow query and useful for none of them.  Twice now
# production has stalled for tens of minutes with nothing in the record to
# name the statement, and the second time the diagnosis was three rounds of
# ``sample`` plus timing candidate queries by hand.
#
# The heartbeat thread keeps writing status.json while the cycle thread is
# parked inside ``sqlite3_step``, so the probe only has to record what each
# thread started and when, and clear it on return.
#
# It does that in Python, around ``execute``, and NOT with sqlite3's own
# trace or progress callbacks.  Those were tried first and deadlocked the
# resident within 34 seconds: a native callback has to take the GIL while
# SQLite holds the connection mutex, every connection here is opened
# ``check_same_thread=False`` and shared across the cycle, forecast and
# heartbeat threads, and a second thread holding the GIL and entering the
# same connection needs that mutex.  Six threads were parked in ``take_gil``
# with two more in ``__psynch_mutexwait`` and nothing running.  A Python
# wrapper takes no lock SQLite knows about and cannot invert that order.
#
# The cost is one dict store before the call and one after, on a path that
# is about to enter SQLite anyway.
_STATEMENT_PROBE: dict[int, dict[str, Any]] = {}
_STATEMENT_PROBE_SQL_CHARS = 400
# Charter 177: per-thread statement ledger.  The probe already sees every
# statement a thread runs; it now also keeps, per statement text, how many
# times it ran and how long its execute and its fetches took, so a cycle can
# say which SQL it spent its time in instead of leaving that to sampled
# stacks -- on 2026-09-21 three stack samples in a row landed on queries that
# turned out to cost 1-2ms, while the two that cost 75ms and 72ms per call
# were found only by profiling one stage offline.  Bounded: past this many
# distinct texts the rest are pooled under one key.
_STATEMENT_LEDGER_MAX_KEYS = 2000
_STATEMENT_LEDGER_KEY_CHARS = 240
_STATEMENT_LEDGER_OTHER = "<other statements>"


def _ledger_key(sql: str) -> str:
    return " ".join(str(sql).split())[:_STATEMENT_LEDGER_KEY_CHARS]


def _ledger_charge(slot: dict[str, Any], key: str, *, execute_ns: int = 0,
                   fetch_ns: int = 0, count: int = 0) -> None:
    ledger = slot.get("ledger")
    if ledger is None:
        return
    entry = ledger.get(key)
    if entry is None:
        if len(ledger) >= _STATEMENT_LEDGER_MAX_KEYS:
            key = _STATEMENT_LEDGER_OTHER
            entry = ledger.get(key)
        if entry is None:
            entry = [0, 0, 0]
            ledger[key] = entry
    entry[0] += count
    entry[1] += execute_ns
    entry[2] += fetch_ns


def begin_statement_ledger() -> None:
    """Start (or restart) this thread's statement ledger."""
    _probe_slot()["ledger"] = {}


def statement_ledger_top(limit: int = 15) -> list[dict[str, Any]]:
    """This thread's ledger, costliest statement texts first."""
    ledger = _probe_slot().get("ledger") or {}
    rows = sorted(
        ledger.items(), key=lambda item: -(item[1][1] + item[1][2])
    )[: max(0, int(limit))]
    return [
        {
            "sql": key,
            "count": int(entry[0]),
            "total_ms": round((entry[1] + entry[2]) / 1_000_000.0, 1),
            "execute_ms": round(entry[1] / 1_000_000.0, 1),
            "fetch_ms": round(entry[2] / 1_000_000.0, 1),
        }
        for key, entry in rows
    ]


def _probe_slot() -> dict[str, Any]:
    ident = threading.get_ident()
    slot = _STATEMENT_PROBE.get(ident)
    if slot is None:
        slot = {
            "statement_count": 0, "sql": None, "started_ns": None,
            "drain_sql": None, "drain_started_ns": None, "drain_rows": 0,
        }
        _STATEMENT_PROBE[ident] = slot
    return slot


def _clear_drain() -> None:
    """A cursor that ran out of rows is no longer being drained."""

    slot = _probe_slot()
    slot["drain_sql"] = None
    slot["drain_started_ns"] = None
    slot["drain_rows"] = 0


RESTING_REPRICE_RECEIPT_PATH = Path(
    os.environ.get("PM_RESTING_REPRICE_RECEIPT_PATH", "")
    or (Path(__file__).resolve().parents[1] / "data" / "resting_reprice_latest.json")
)




class _ProbedCursor(sqlite3.Cursor):
    """A cursor that says which statement it is inside while it is inside."""

    def execute(self, sql, parameters=(), /):  # type: ignore[override]
        slot = _probe_slot()
        slot["sql"] = sql[:_STATEMENT_PROBE_SQL_CHARS]
        started_ns = time.perf_counter_ns()
        slot["started_ns"] = started_ns
        slot["statement_count"] += 1
        if slot.get("ledger") is not None:
            self._ledger_key = _ledger_key(sql)
        try:
            return super().execute(sql, parameters)
        except sqlite3.Error as exc:
            # The cycle's outermost handler turns every SQLite fault into one
            # sentence -- "OperationalError:database is locked" -- with no way
            # back to the statement.  Keep the statement here so the handler
            # can name it.
            slot["failed_sql"] = sql[:_STATEMENT_PROBE_SQL_CHARS]
            slot["failed_error"] = f"{type(exc).__name__}:{exc}"
            raise
        finally:
            # Cleared on return, so an idle thread never reads as a stalled
            # one.  The statement moves to the drain slot instead of
            # vanishing: rows pulled from the returned cursor were the honest
            # boundary of v2, and on 2026-09-09 the cycle spent an hour on
            # the far side of it -- 196,202 statements all returned,
            # ``in_flight`` empty, the process in uninterruptible IO, and the
            # last statement already blanked here.  A query that returns
            # instantly and is then dragged row by row is exactly the shape
            # this codebase keeps finding, so it has to be nameable too.
            if slot.get("ledger") is not None:
                _ledger_charge(
                    slot, getattr(self, "_ledger_key", _ledger_key(sql)),
                    count=1, execute_ns=time.perf_counter_ns() - started_ns,
                )
            slot["sql"] = None
            slot["started_ns"] = None
            slot["drain_sql"] = sql[:_STATEMENT_PROBE_SQL_CHARS]
            slot["drain_started_ns"] = time.perf_counter_ns()
            slot["drain_rows"] = 0

    def _drained(self, rows: int) -> None:
        slot = _probe_slot()
        if slot.get("drain_started_ns") is not None:
            slot["drain_rows"] = int(slot.get("drain_rows") or 0) + rows

    def _charge_fetch(self, started_ns: int) -> None:
        key = getattr(self, "_ledger_key", None)
        if key is None:
            return
        slot = _probe_slot()
        if slot.get("ledger") is not None:
            _ledger_charge(slot, key, fetch_ns=time.perf_counter_ns() - started_ns)

    def __next__(self):  # type: ignore[override]
        started_ns = time.perf_counter_ns()
        try:
            row = super().__next__()
        except StopIteration:
            self._charge_fetch(started_ns)
            _clear_drain()
            raise
        self._charge_fetch(started_ns)
        self._drained(1)
        return row

    def fetchone(self):  # type: ignore[override]
        started_ns = time.perf_counter_ns()
        row = super().fetchone()
        self._charge_fetch(started_ns)
        if row is None:
            _clear_drain()
        else:
            self._drained(1)
        return row

    def fetchmany(self, size=None):  # type: ignore[override]
        started_ns = time.perf_counter_ns()
        rows = super().fetchmany() if size is None else super().fetchmany(size)
        self._charge_fetch(started_ns)
        self._drained(len(rows))
        if not rows:
            _clear_drain()
        return rows

    def fetchall(self):  # type: ignore[override]
        started_ns = time.perf_counter_ns()
        rows = super().fetchall()
        self._charge_fetch(started_ns)
        self._drained(len(rows))
        _clear_drain()
        return rows


class _ProbedConnection(sqlite3.Connection):
    """Route ``Connection.execute`` through the probing cursor."""

    def cursor(self, factory=_ProbedCursor):  # type: ignore[override]
        return super().cursor(factory)

    def execute(self, sql, parameters=(), /):  # type: ignore[override]
        return self.cursor().execute(sql, parameters)


def last_failed_statement() -> dict[str, Any] | None:
    """The last statement that raised on this thread, if one has."""

    slot = _STATEMENT_PROBE.get(threading.get_ident())
    if not slot or not slot.get("failed_sql"):
        return None
    return {
        "sql": slot.get("failed_sql"),
        "error": slot.get("failed_error"),
    }


def statement_probe_snapshot(*, min_elapsed_ms: float = 1000.0) -> dict[str, Any]:
    """Name the longest statement now executing, or say none is."""

    now_ns = time.perf_counter_ns()
    running: list[dict[str, Any]] = []
    draining: list[dict[str, Any]] = []
    total = 0
    for thread_ident, slot in list(_STATEMENT_PROBE.items()):
        total += int(slot.get("statement_count") or 0)
        started = slot.get("started_ns")
        if started is not None:
            elapsed_ms = (now_ns - int(started)) / 1_000_000.0
            if elapsed_ms >= min_elapsed_ms:
                running.append({
                    "thread_ident": thread_ident,
                    "elapsed_ms": round(elapsed_ms, 1),
                    "sql": slot.get("sql"),
                })
        # A statement that returned and is still handing back rows.  Reported
        # separately because it is a different fault with the same symptom:
        # ``in_flight`` empty while the cycle does not return.
        drain_started = slot.get("drain_started_ns")
        if drain_started is None:
            continue
        drain_ms = (now_ns - int(drain_started)) / 1_000_000.0
        if drain_ms < min_elapsed_ms:
            continue
        draining.append({
            "thread_ident": thread_ident,
            "elapsed_ms": round(drain_ms, 1),
            "rows": int(slot.get("drain_rows") or 0),
            "sql": slot.get("drain_sql"),
        })
    running.sort(key=lambda item: -float(item["elapsed_ms"]))
    draining.sort(key=lambda item: -float(item["elapsed_ms"]))
    return {
        "schema": "basket_target_statement_probe_v3",
        "statement_count": total,
        "threads_traced": len(_STATEMENT_PROBE),
        "min_elapsed_ms": min_elapsed_ms,
        "in_flight": running[:4],
        "draining": draining[:4],
    }


def open_target_read_only(path: Path) -> sqlite3.Connection:
    """Open target SSOT in SQLite read-only mode; never create a database."""

    resolved = resolve_target_database(path)
    conn = sqlite3.connect(
        f"file:{resolved}?mode=ro",
        uri=True,
        timeout=60.0,
        isolation_level=None,
        check_same_thread=False,
        factory=_ProbedConnection,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=60000")
    conn.execute("PRAGMA synchronous=FULL")
    attach_market_ws_store(conn, read_only=True)
    attach_regional_point_store(conn, read_only=True)
    conn.execute("PRAGMA query_only=ON")
    return conn


def open_target_writer_if_enabled(path: Path, *, activation_path: Path) -> sqlite3.Connection | None:
    """Open the isolated M5 writer only for the explicit no-live deployment.

    The environment variable is a service-domain wiring flag, not a live
    authorization. It is accepted only when the resident execution mode is
    exactly ``production_no_live`` and the file activation contract proves
    every live boundary false.
    """

    enabled = str(os.environ.get("PM_TARGET_PRODUCTION_WRITER", "") or "").strip().lower()
    if enabled not in {"1", "true", "yes", "on"}:
        return None
    mode = str(os.environ.get("PM_TARGET_EXECUTION_MODE", "") or "").strip()
    if mode and mode != PRODUCTION_EXECUTION_MODE:
        raise RuntimeError("target_writer_execution_mode_mismatch")
    # load_activation, not load_target_activation: the schema-dispatching
    # loader.  The go-live flip pointed DEFAULT_TARGET_ACTIVATION at the live
    # contract while this line still called the no-live-only loader, which
    # refused the live schema on sight -- target_activation_schema_invalid,
    # writer gate shut, production blocked_fail_closed for seven hours
    # (2026-08-30T18:33 to 2026-08-31T01:57) before anybody looked at the
    # production block of the status file.  The monitor that was watching for
    # the first live intent could not see it: an intent needs a writer.
    activation = load_activation(activation_path)
    if activation.get("execution_mode") != PRODUCTION_EXECUTION_MODE:
        raise RuntimeError("target_writer_activation_mode_mismatch")
    # Each mode asserts its own boundaries rather than one mode asserting all
    # of them false.  Two stay false in both -- the target lane does not write
    # the shared production database and does not mutate production in either
    # mode -- and a live contract that let those through would be claiming a
    # reach this lane has never had.
    if PRODUCTION_EXECUTION_MODE == "production_live":
        must_be_true = (
            "live_decision_write_authorized",
            "live_order_authorized",
            "live_submit_authorized",
            "places_orders",
            "calls_order_gateway",
            "network_access",
        )
        must_be_false = ("writes_production_db", "production_mutation")
        if any(activation.get(key) is not True for key in must_be_true):
            raise RuntimeError("target_writer_activation_live_boundary_invalid")
    else:
        must_be_false = (
            "live_decision_write_authorized",
            "live_order_authorized",
            "live_submit_authorized",
            "places_orders",
            "writes_production_db",
            "calls_order_gateway",
            "network_access",
        )
    if any(activation.get(key) is not False for key in must_be_false):
        raise RuntimeError("target_writer_activation_live_boundary_invalid")
    resolved = resolve_target_database(path)
    conn = sqlite3.connect(
        resolved,
        timeout=60.0,
        isolation_level=None,
        check_same_thread=False,
        factory=_ProbedConnection,
    )
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=60000")
        conn.execute("PRAGMA synchronous=FULL")
        attach_market_ws_store(conn, read_only=False)
        attach_regional_point_store(conn, read_only=False)
        if resolved == DEFAULT_TARGET_DB.resolve():
            journal_mode = str(
                conn.execute("PRAGMA journal_mode").fetchone()[0] or ""
            ).strip().lower()
            if journal_mode != "wal":
                raise RuntimeError(
                    "target_writer_journal_mode_not_wal:"
                    f"{journal_mode or 'unknown'}"
                )
        assert_connection_target_capacity(
            conn,
            recover_oversized_wal=True,
        )
        status = production_ssot_schema_status(conn)
        if status.get("ok") is not True or status.get("ledger_schema_ok") is not True:
            raise RuntimeError(
                "target_writer_schema_not_ready:"
                + json.dumps(status, ensure_ascii=False, sort_keys=True)
            )
        assert_target_database_owner(conn)
        return conn
    except Exception:
        conn.close()
        raise


def _blocked(reason: str, *, station_id: str | None = None, event_date: str | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {
        "schema": SCHEMA,
        "ok": False,
        "state": "blocked_fail_closed",
        "reason": reason,
        "execution_mode": PRODUCTION_EXECUTION_MODE,
        "places_orders": False,
        "calls_order_gateway": False,
        "live_submit_authorized": False,
        "orders_submitted": 0,
    }
    if station_id:
        result["station_id"] = station_id
    if event_date:
        result["event_date"] = event_date
    return result


_ENSEMBLE_CANDIDATE_MEMBER_TABLES = (
    "calibration_republisher_ensemble_member_run",
    # Retained pre-migration Open-Meteo rows stay explicitly republisher
    # lineage.  They are read here to finish closed-day historical OOS
    # evidence and may serve the separate no-live P0 fallback contract; native
    # arrival/P1 authority remains independently fail-closed.
    "calibration_native_ensemble_member_run",
)

_ENSEMBLE_CANDIDATE_BUCKET_TABLES = (
    "calibration_republisher_ensemble_member_bucket",
    "calibration_native_ensemble_member_bucket",
)


def _existing_ensemble_candidate_tables(
    conn: sqlite3.Connection,
    *,
    tables: Sequence[str],
) -> tuple[str, ...]:
    """Return only installed candidate tables from the fixed SSOT allowlist."""

    present = {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    return tuple(table for table in tables if table in present)


def _candidate_ensemble_station_ids(
    conn: sqlite3.Connection,
    *,
    limit: int,
) -> list[str]:
    """List bounded OOS candidates from both republisher and legacy lanes."""

    tables = _existing_ensemble_candidate_tables(
        conn,
        tables=_ENSEMBLE_CANDIDATE_MEMBER_TABLES,
    )
    if not tables:
        return []
    source = " UNION ".join(
        "SELECT station_id FROM " + table
        + " WHERE authority_scope='PRODUCTION_NO_LIVE_CANDIDATE'"
        for table in tables
    )
    return [
        str(row[0])
        for row in conn.execute(
            "SELECT DISTINCT station_id FROM ("
            + source
            + ") ORDER BY station_id LIMIT ?",
            (limit,),
        )
    ]


def _native_ensemble_artifact_vintage_by_station(
    conn: sqlite3.Connection,
) -> dict[str, str]:
    """Latest system-calibration vintage per station, for staleness-first picks.

    A station with no artifact at all maps to "" and therefore sorts ahead
    of every dated vintage: never-fitted is the hungriest state there is.
    """

    # Charter 183: the table is append-only by trigger, so the answer moves
    # only when a row is added -- which moves its newest rowid.  The group-by
    # walked all ~82k artifact rows every cycle (1.4s warm, 2-7s in cycle).
    try:
        top = conn.execute(
            "SELECT MAX(rowid) FROM calibration_native_ensemble_system_artifact"
        ).fetchone()[0]
        database = _connection_database_name(conn)
        cached = _ARTIFACT_VINTAGE_MEMO.get(database) if database else None
        if cached is not None and cached[0] == top:
            return dict(cached[1])
        vintage = {
            str(row[0]): str(row[1] or "")
            for row in conn.execute(
                "SELECT station_id, MAX(valid_from_utc)"
                " FROM calibration_native_ensemble_system_artifact"
                # System and station lists let the (system, station, ...,
                # valid_from_utc) index answer it alone, instead of reading
                # all 161k artifacts (query-plan guard, 2026-10-15): 4.8 s ->
                # 0.06 s, identical.  Named, because the planner otherwise
                # takes the station index, which does not carry valid_from.
                " INDEXED BY calibration_native_system_artifact_scope_idx"
                " WHERE ensemble_system_id IN"
                " (SELECT ensemble_system_id FROM calibration_native_ensemble_system)"
                " AND station_id IN (SELECT station_id FROM calibration_station_registry)"
                " GROUP BY station_id"
            )
        }
    except sqlite3.OperationalError:
        return {}
    if database:
        _ARTIFACT_VINTAGE_MEMO[database] = (top, dict(vintage))
    return vintage


# database -> (newest system-artifact rowid, vintage by station), charter 183.
_ARTIFACT_VINTAGE_MEMO: dict[str, tuple[Any, dict[str, str]]] = {}


def _connection_database_name(conn: sqlite3.Connection) -> str:
    """The file behind the connection's main database ('' if none)."""

    known = getattr(conn, "_worker_database_name", None)
    if isinstance(known, str):
        return known
    database = str(conn.execute("PRAGMA database_list").fetchone()[2] or "")
    try:
        conn._worker_database_name = database  # type: ignore[attr-defined]
    except (AttributeError, TypeError):
        pass
    return database


def _candidate_ensemble_scopes_without_truth(
    conn: sqlite3.Connection,
    *,
    limit: int,
) -> list[tuple[str, str, str]]:
    """Return bounded candidate station-days still lacking accepted AWC truth."""

    tables = _existing_ensemble_candidate_tables(
        conn,
        tables=_ENSEMBLE_CANDIDATE_MEMBER_TABLES,
    )
    if not tables:
        return []
    source = " UNION ".join(
        "SELECT station_id,target_local_date FROM " + table
        + " WHERE authority_scope='PRODUCTION_NO_LIVE_CANDIDATE'"
        for table in tables
    )
    rows = conn.execute(
        "WITH candidate_scopes AS ("
        + source
        + ") SELECT DISTINCT m.station_id,m.target_local_date,"
        "r.settlement_timezone FROM candidate_scopes m "
        "JOIN basket_target_market_registry r "
        "ON r.station_id=m.station_id "
        "AND r.event_date=m.target_local_date "
        "AND r.source_eligible=1 "
        "WHERE NOT EXISTS ("
        "SELECT 1 FROM calibration_station_daily_high_truth t "
        "WHERE t.station_id=m.station_id "
        "AND t.local_date=m.target_local_date "
        "AND t.source_lane IN " + FORMAL_TRUTH_LANES_SQL + " "
        "AND t.qc_status='ACCEPTED'"
        ") ORDER BY m.target_local_date,m.station_id LIMIT ?",
        (limit,),
    ).fetchall()
    return [
        (str(station), str(event_date), str(settlement_timezone))
        for station, event_date, settlement_timezone in rows
    ]


def _open_meteo_packet_bucket_exists(
    conn: sqlite3.Connection,
    *,
    ensemble_system_id: str,
    station_id: str,
    event_date: str,
    member_set_sha256: str,
    bucket_contract_sha256: str,
) -> bool:
    """Check new republisher storage first, then immutable legacy rows."""

    for table in _existing_ensemble_candidate_tables(
        conn,
        tables=_ENSEMBLE_CANDIDATE_BUCKET_TABLES,
    ):
        exists = conn.execute(
            "SELECT 1 FROM " + table + " "
            "WHERE ensemble_system_id=? AND station_id=? "
            "AND target_local_date=? AND member_set_sha256=? "
            "AND bucket_contract_sha256=? "
            "AND source_role='aggregator_republisher' "
            "AND authority_scope='PRODUCTION_NO_LIVE_CANDIDATE' LIMIT 1",
            (
                ensemble_system_id,
                station_id,
                event_date,
                member_set_sha256,
                bucket_contract_sha256,
            ),
        ).fetchone()
        if exists is not None:
            return True
    return False


def _preferred_forward_packets_for_p0(
    packets: Sequence[Mapping[str, Any]],
) -> tuple[
    dict[tuple[str, str], Mapping[str, Any]],
    dict[tuple[str, str], Mapping[str, Any]],
    dict[tuple[str, str], Mapping[str, Any]],
]:
    """Choose official packets per scope, retaining governed fallback scope.

    This function only resolves input precedence.  It does not grant the
    Open-Meteo packet P0 authority: ``compile_native_ensemble_p0`` later
    requires its own closed-AWC historical strict-OOS proof and activation.
    """

    official_by_scope: dict[tuple[str, str], Mapping[str, Any]] = {}
    republisher_by_scope: dict[tuple[str, str], Mapping[str, Any]] = {}
    for packet in packets:
        schema = str(packet.get("schema") or "")
        if schema not in {
            OPEN_METEO_FORWARD_PACKET_SCHEMA,
            OFFICIAL_NATIVE_FORWARD_PACKET_SCHEMA,
        }:
            continue
        scope = (
            str(packet.get("station_id") or "").strip().upper(),
            str(packet.get("event_date") or ""),
        )
        if not all(scope):
            raise ContractError("native_forward_scope_invalid")
        target = (
            official_by_scope
            if schema == OFFICIAL_NATIVE_FORWARD_PACKET_SCHEMA
            else republisher_by_scope
        )
        current = target.get(scope)
        if current is not None and current != packet:
            raise ContractError(
                "native_forward_scope_content_conflict:"
                + ("official" if target is official_by_scope else "republisher")
            )
        target[scope] = packet
    # An official packet always wins its station-day.  A republisher packet is
    # retained only for scopes with no native packet at this evidence instant.
    selected = dict(republisher_by_scope)
    selected.update(official_by_scope)
    return selected, official_by_scope, republisher_by_scope


def _forward_packet_in_cycle_scope(
    packet: Mapping[str, Any],
    *,
    station_allowlist: Sequence[str] = (),
    event_date_allowlist: Sequence[str] = (),
) -> bool:
    """Keep only packets owned by the current resident cycle scope."""

    station = str(packet.get("station_id") or "").strip().upper()
    event_date = str(packet.get("event_date") or "").strip()
    allowed_stations = {
        str(value or "").strip().upper()
        for value in station_allowlist
        if str(value or "").strip()
    }
    allowed_event_dates = {
        str(value or "").strip()
        for value in event_date_allowlist
        if str(value or "").strip()
    }
    return (
        bool(station)
        and bool(event_date)
        and (
            not allowed_stations
            or station in allowed_stations
        )
        and (
            not allowed_event_dates
            or event_date in allowed_event_dates
        )
    )


def _compile_native_ensemble_p0_runtime(
    conn: sqlite3.Connection,
    *,
    forward_packet: Mapping[str, Any],
    decision_at_utc: str,
    native_oos_snapshot: NativeOosSnapshot | Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compile P0 with the immutable native pointer when production enables it.

    The optional keyword is omitted for isolated unit/research callers so
    existing compiler fixtures remain independent of the production cutoff
    file.  The resident production writer always supplies a validated
    snapshot (or an invalid sentinel, which the compiler rejects fail closed).
    """

    kwargs: dict[str, Any] = {
        "forward_packet": forward_packet,
        "decision_at_utc": decision_at_utc,
    }
    if native_oos_snapshot is not None:
        kwargs["native_oos_snapshot"] = native_oos_snapshot
    return compile_native_ensemble_p0(conn, **kwargs)


def _compile_native_p0_with_republisher_fallback(
    conn: sqlite3.Connection,
    *,
    scope: tuple[str, str],
    preferred_packet: Mapping[str, Any],
    official_packet: Mapping[str, Any] | None,
    republisher_packet: Mapping[str, Any] | None,
    decision_at_utc: str,
    native_oos_snapshot: NativeOosSnapshot | Mapping[str, Any] | None = None,
    republisher_fallback_activation: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], str]:
    """Compile only the official-native P0 candidate for one scope.

    Republisher cross-selection is historical no-live evidence, not a native
    forward packet or P0 authority.  The retired fallback argument remains a
    typed no-op only until all historical callers are deleted; it can never
    route Open-Meteo data into the native compiler.
    """

    # Prefer the separately indexed official packet rather than trusting the
    # caller's convenience ``preferred_packet``.  This matters when a caller
    # has already tentatively selected an Open-Meteo packet: a fresh official
    # packet for the same station-day must still compile first.  Conversely,
    # a stale official packet is intentionally attempted and recorded before
    # the governed republisher retry; it must not be treated as fresh merely
    # because this function is running now.
    preferred_schema = str(preferred_packet.get("schema") or "")
    official_candidate = official_packet
    if (
        official_candidate is None
        and preferred_schema == OFFICIAL_NATIVE_FORWARD_PACKET_SCHEMA
    ):
        official_candidate = preferred_packet
    del republisher_packet, republisher_fallback_activation

    candidates: list[tuple[str, Mapping[str, Any]]] = []

    def append_candidate(
        source_class: str,
        packet: Mapping[str, Any] | None,
    ) -> None:
        if packet is None or any(
            existing_packet == packet
            for _existing_source, existing_packet in candidates
        ):
            return
        candidates.append((source_class, packet))

    append_candidate("official_native", official_candidate)
    if not candidates:
        return None, [{
            "station_id": scope[0],
            "event_date": scope[1],
            "source_class": (
                "aggregator_republisher"
                if preferred_schema == OPEN_METEO_FORWARD_PACKET_SCHEMA
                else "official_native"
            ),
            "schema": preferred_schema,
            "reason": "republisher_no_live_selection_not_forward_p0_authority",
        }], ""

    failures: list[dict[str, Any]] = []
    for source_class, packet in candidates:
        try:
            compiled = _compile_native_ensemble_p0_runtime(
                conn,
                forward_packet=packet,
                decision_at_utc=decision_at_utc,
                native_oos_snapshot=native_oos_snapshot,
            )
            if (
                not isinstance(compiled, Mapping)
                or compiled.get("schema")
                != "calibrated_native_cross_ensemble_p0_packet_v1"
            ):
                raise ContractError("native_p0_compiler_result_invalid")
            return dict(compiled), failures, source_class
        except Exception as exc:
            failures.append({
                "station_id": scope[0],
                "event_date": scope[1],
                "source_class": source_class,
                "schema": str(packet.get("schema") or ""),
                "reason": f"{type(exc).__name__}:{exc}",
            })
    return None, failures, ""


def _native_ensemble_truth_signatures(
    conn: sqlite3.Connection,
    *,
    max_stations: int = MAX_FORWARD_P0_STATIONS,
    max_cases_per_station: int = (
        MAX_NATIVE_ENSEMBLE_TRUTH_CASES_PER_STATION
    ),
) -> dict[str, str]:
    """Hash accepted truth identity for every native or republisher scope."""

    tables = _existing_ensemble_candidate_tables(
        conn,
        tables=_ENSEMBLE_CANDIDATE_MEMBER_TABLES,
    )
    if not tables:
        return {}
    source = " UNION ".join(
        "SELECT station_id,target_local_date FROM " + table
        + " WHERE authority_scope='PRODUCTION_NO_LIVE_CANDIDATE'"
        for table in tables
    )

    rows = conn.execute(
        "WITH candidate_scopes AS ("
        + source
        + "), matched AS ("
        "SELECT DISTINCT m.station_id,t.local_date,t.content_sha256 "
        "FROM candidate_scopes m "
        "JOIN calibration_station_daily_high_truth t "
        "ON t.station_id=m.station_id "
        "AND t.local_date=m.target_local_date "
        "AND t.source_lane IN " + FORMAL_TRUTH_LANES_SQL + " "
        "AND t.qc_status='ACCEPTED'"
        "), selected_stations AS ("
        "SELECT DISTINCT station_id FROM matched "
        "ORDER BY station_id LIMIT ?"
        "), ranked AS ("
        "SELECT matched.station_id,matched.local_date,"
        "matched.content_sha256,"
        "ROW_NUMBER() OVER ("
        "PARTITION BY matched.station_id "
        "ORDER BY matched.local_date DESC,matched.content_sha256"
        ") AS truth_rank "
        "FROM matched JOIN selected_stations "
        "ON selected_stations.station_id=matched.station_id"
        ") "
        "SELECT station_id,local_date,content_sha256 "
        "FROM ranked WHERE truth_rank<=? "
        "ORDER BY station_id,local_date,content_sha256",
        (max_stations, max_cases_per_station),
    ).fetchall()
    identities_by_station: dict[str, list[dict[str, str]]] = {}
    for station_id, local_date, truth_sha in rows:
        station = str(station_id)
        identities_by_station.setdefault(station, []).append({
            "local_date": str(local_date),
            "truth_content_sha256": str(truth_sha),
        })
    return {
        station: content_sha256({
            "station_id": station,
            "accepted_truths": identities,
        })
        for station, identities in sorted(
            identities_by_station.items()
        )
    }


# The P0 inbox is read, merged and rewritten by two threads of this process:
# the production cycle's replay compile and the forecast lane's arrival
# drain.  The writer turn used to keep those from overlapping; now that the
# forecast lane runs beside production, the merge is serialised here instead,
# so neither thread rewrites the file over packets the other just added.
_P0_INBOX_MERGE_LOCK = threading.Lock()


def _is_d2_or_later_scope(
    event_date: str,
    settlement_timezone: str,
    now_utc: str,
) -> bool:
    """True when ``event_date`` is at least two local calendar days ahead (D+2+).

    Fails closed to False on any malformed date/timezone so the caller never
    silently skips an unparseable scope.
    """

    try:
        tz_name = str(settlement_timezone or "").strip()
        if not tz_name:
            return False
        local_today = (
            datetime.fromisoformat(str(now_utc).replace("Z", "+00:00"))
            .astimezone(ZoneInfo(tz_name))
            .date()
        )
        target_day = date.fromisoformat(str(event_date or "").strip())
        return (target_day - local_today).days >= 2
    except Exception:
        return False


def _p0_ngr_artifact_signature(nwp_runtime_root: Path) -> str:
    """Cheap stat signature of active P0 NGR fit artifact (pointer or legacy fit) so daily refits re-trigger D2."""

    try:
        from . import p0_ngr as _p0_ngr_mod

        root_p = Path(nwp_runtime_root)
        default_root = _p0_ngr_mod.ACTIVE_POINTER_PATH.parent
        if root_p.resolve() == default_root.resolve():
            active_path = _p0_ngr_mod.resolve_active_fit_artifact_path()
            if not active_path.is_file():
                active_path = root_p / "p0_ngr_fit.json"
        else:
            ptr = root_p / _p0_ngr_mod.ACTIVE_POINTER_PATH.name
            active_path = (
                _p0_ngr_mod.resolve_active_fit_artifact_path(pointer_path=ptr)
                if ptr.is_file()
                else (root_p / "p0_ngr_fit.json")
            )
        st = active_path.stat()
        sig = f"{active_path.name}:{st.st_mtime_ns}:{st.st_size}"
        led_cand = root_p / _p0_ngr_mod.ANALOG_LEDGER_PATH_V17.name
        if not led_cand.is_file() and root_p.resolve() == default_root.resolve():
            led_cand = _p0_ngr_mod.ANALOG_LEDGER_PATH_V17
        if led_cand.is_file():
            try:
                lst = led_cand.stat()
                sig = f"{sig}|led:{lst.st_mtime_ns}:{lst.st_size}"
            except OSError:
                pass
        return sig
    except OSError:
        return ""


def _regional_point_db_signature(db_path: Path | None = None) -> str:
    """Cheap stat watermark of ``regional_point_runs.sqlite`` + WAL so fresh WN3/regional runs invalidate P0 cache (P0-9(1))."""
    target = Path(db_path) if db_path is not None else (Path.home() / "weather_hot" / "regional_point_runs.sqlite")
    parts: list[str] = []
    for p in (target, Path(f"{target}-wal")):
        try:
            st = p.stat()
            parts.append(f"{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            parts.append("0:0")
    return "|".join(parts)


def _regional_point_scope_signatures(
    scopes: Collection[tuple[str, str]],
    *,
    db_path: Path | None = None,
    as_of_utc: str | None = None,
) -> dict[tuple[str, str], str] | None:
    """Covering-index per-``(station_id, event_date)`` regional/WN3 watermark.

    ``_regional_point_db_signature`` detects that *some* scope wrote to the
    shared ``regional_point_runs.sqlite`` WAL, while this helper isolates which
    exact ``(station_id, event_date)`` scopes actually changed so a single-station
    HRRR/ICON-EU/WN3 commit does not force all ~138 active scopes to recompile
    every few minutes.  Returns ``None`` on any missing/unreadable DB so callers
    fail closed back to the global ``reg_sig``.
    """
    if not scopes:
        return {}
    target = Path(db_path) if db_path is not None else (Path.home() / "weather_hot" / "regional_point_runs.sqlite")
    if not target.is_file():
        return None
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"file:{target}?mode=ro", uri=True, timeout=2.0)
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA busy_timeout = 2000")
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            if r and r[0]
        }
        if "calibration_regional_point_run" not in tables:
            return None
        quantile_systems: list[str] = []
        if "calibration_regional_point_run_quantiles" in tables:
            quantile_systems = [
                str(r[0])
                for r in conn.execute(
                    "WITH RECURSIVE q(sys_id) AS ("
                    " SELECT (SELECT MIN(ensemble_system_id)"
                    " FROM calibration_regional_point_run_quantiles)"
                    " UNION ALL SELECT (SELECT MIN(ensemble_system_id)"
                    " FROM calibration_regional_point_run_quantiles"
                    " WHERE ensemble_system_id > q.sys_id)"
                    " FROM q WHERE q.sys_id IS NOT NULL)"
                    " SELECT sys_id FROM q WHERE sys_id IS NOT NULL ORDER BY 1"
                )
                if r and r[0]
            ]
        out: dict[tuple[str, str], str] = {}
        for raw_station, raw_date in sorted(set(scopes)):
            st_id = str(raw_station or "").strip().upper()
            ev_dt = str(raw_date or "").strip()
            if not st_id or not ev_dt:
                continue
            try:
                prev_dt = (date.fromisoformat(ev_dt) - timedelta(days=1)).isoformat()
            except ValueError:
                prev_dt = ev_dt
            if as_of_utc:
                r1 = conn.execute(
                    "SELECT COUNT(*), COALESCE(MAX(archive_query_at_utc),''), COALESCE(MAX(knowable_at_utc),'') "
                    "FROM calibration_regional_point_run "
                    "WHERE station_id=? AND target_local_date IN (?, ?) "
                    "AND (knowable_at_utc IS NULL OR knowable_at_utc='' OR knowable_at_utc<=?)",
                    (st_id, ev_dt, prev_dt, str(as_of_utc)),
                ).fetchone()
                c_cnt = int(r1[0] or 0) if r1 else 0
                max_aq = str(r1[1] or "") if r1 else ""
                max_kn = str(r1[2] or "") if r1 else ""
            else:
                r1 = conn.execute(
                    "SELECT COUNT(*), COALESCE(MAX(archive_query_at_utc),''), COALESCE(MAX(knowable_at_utc),'') "
                    "FROM calibration_regional_point_run "
                    "WHERE station_id=? AND target_local_date IN (?, ?)",
                    (st_id, ev_dt, prev_dt),
                ).fetchone()
                c_cnt = int(r1[0] or 0) if r1 else 0
                max_aq = str(r1[1] or "") if r1 else ""
                max_kn = str(r1[2] or "") if r1 else ""
            q_parts: list[str] = []
            for qsys in quantile_systems:
                rq = conn.execute(
                    "SELECT COUNT(*), COALESCE(MAX(run_init_utc),'') "
                    "FROM calibration_regional_point_run_quantiles "
                    "WHERE ensemble_system_id=? AND station_id=? AND target_local_date=?",
                    (qsys, st_id, ev_dt),
                ).fetchone()
                q_cnt = int(rq[0] or 0) if rq else 0
                q_init = str(rq[1] or "") if rq else ""
                if q_cnt > 0 or q_init:
                    q_parts.append(f"{qsys}:{q_cnt}:{q_init}")
            out[(st_id, ev_dt)] = f"r={c_cnt}:{max_aq}:{max_kn}|q={','.join(q_parts)}"
        return out
    except (OSError, sqlite3.Error):
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass


_P0_SEMANTIC_PROB_TOL = 1e-5


def _p0_inbox_semantically_unchanged(
    incumbent: Mapping[str, Any],
    candidate: Mapping[str, Any],
) -> bool:
    """True when a recompiled P0 row carries identical seated freshness & probabilities.

    Recompiling the exact same seated NWP + regional evidence a few minutes later
    stamps a newer ``decision_at_utc`` with ~1e-8 floating-point noise while
    ``fresh_until_utc`` stays identical to the microsecond.  Keeping the incumbent
    avoids minting a no-op ``checkpoint_id`` that needlessly supersedes active P1
    roots (``mos_p0_root_superseded_fail_closed``).
    """
    inc_pkt = incumbent.get("packet")
    cand_pkt = candidate.get("packet")
    if not isinstance(inc_pkt, Mapping) or not isinstance(cand_pkt, Mapping):
        return False
    if str(inc_pkt.get("stage") or "P0") != "P0" or str(cand_pkt.get("stage") or "P0") != "P0":
        return False
    inc_env = inc_pkt.get("native_probability_envelope")
    cand_env = cand_pkt.get("native_probability_envelope")
    if not isinstance(inc_env, Mapping) or not isinstance(cand_env, Mapping):
        return False
    if (
        str(inc_env.get("stage") or "") != "P0"
        or str(cand_env.get("stage") or "") != "P0"
        or str(inc_env.get("station_id") or "") != str(cand_env.get("station_id") or "")
        or str(inc_env.get("event_date") or "") != str(cand_env.get("event_date") or "")
        or str(inc_env.get("settlement_timezone") or "") != str(cand_env.get("settlement_timezone") or "")
        or str(inc_env.get("posterior_version") or "") != str(cand_env.get("posterior_version") or "")
    ):
        return False
    inc_fresh = str(inc_env.get("fresh_until_utc") or "")
    cand_fresh = str(cand_env.get("fresh_until_utc") or "")
    if not inc_fresh or inc_fresh != cand_fresh:
        return False
    if inc_env.get("bucket_ordinals") != cand_env.get("bucket_ordinals"):
        return False
    inc_lin = inc_env.get("lineage")
    cand_lin = cand_env.get("lineage")
    if isinstance(inc_lin, Mapping) and isinstance(cand_lin, Mapping):
        if inc_lin.get("seated_systems_json") != cand_lin.get("seated_systems_json"):
            return False
    inc_probs = inc_env.get("probabilities")
    cand_probs = cand_env.get("probabilities")
    if (
        not isinstance(inc_probs, Mapping)
        or not isinstance(cand_probs, Mapping)
        or not inc_probs
        or set(inc_probs) != set(cand_probs)
    ):
        return False
    try:
        return all(
            abs(float(inc_probs[b]) - float(cand_probs[b])) <= _P0_SEMANTIC_PROB_TOL
            for b in inc_probs
        )
    except (TypeError, ValueError):
        return False


def _forecast_physics_table_signature(conn: sqlite3.Connection) -> str:
    """Fast table watermark for `calibration_station_forecast_physics` (6h radiation/cloud/wind refresh)."""
    try:
        r = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(rowid), 0) FROM calibration_station_forecast_physics"
        ).fetchone()
        if not r or int(r[0] or 0) == 0:
            return "0:0"
        tail = conn.execute(
            "SELECT COALESCE(local_date,''), COALESCE(shortwave_radiation_sum, -1.0) "
            "FROM calibration_station_forecast_physics WHERE rowid=?",
            (int(r[1]),),
        ).fetchone()
        t_str = f"{tail[0]}:{float(tail[1]):.2f}" if tail else ""
        return f"{int(r[0])}:{int(r[1])}:{t_str}"
    except sqlite3.Error:
        return ""


def _awc_metar_station_watermarks(
    obs_conn: sqlite3.Connection | None,
    stations: Collection[str],
    *,
    as_of_utc: str,
) -> dict[str, str]:
    """Indexed per-station latest AWC METAR timestamp `<= as_of_utc` for `v17.4` real-time airmass cache invalidation."""
    if obs_conn is None or not stations:
        return {}
    out: dict[str, str] = {}
    try:
        for st_raw in sorted({str(s or "").strip().upper() for s in stations if s}):
            row = obs_conn.execute(
                "SELECT valid_at FROM reported_trajectory_observations "
                "WHERE station_id=? AND source_lane='awc' AND valid_at<=? "
                "AND raw_text IS NOT NULL AND raw_text!='' "
                "ORDER BY valid_at DESC LIMIT 1",
                (st_raw, str(as_of_utc)),
            ).fetchone()
            if row and row[0]:
                out[st_raw] = str(row[0])
    except sqlite3.Error:
        return {}
    return out


def _d2_p0_input_fingerprint(
    packet: Mapping[str, Any],
    *,
    ngr_sig: str,
    reg_sig: str = "",
    phys_sig: str = "",
    prev_day_sig: str = "",
) -> str:
    """Input fingerprint for D2 P0 gating (user 2026-11-29: D2 only updates
    when new NWP input arrives, regional_point_runs commits, physics updates,
    prev-day D+1 anchor updates, or P0 NGR refits). Empty string means uncacheable."""

    schema = str(packet.get("schema") or "").strip()
    packet_sha = str(
        packet.get("snapshot_content_sha256")
        or packet.get("content_sha256")
        or ""
    ).strip()
    if not schema or not packet_sha:
        return ""
    fp = f"{schema}|{packet_sha}|{ngr_sig}|{reg_sig}"
    if phys_sig:
        fp = f"{fp}|ph={phys_sig}"
    if prev_day_sig:
        fp = f"{fp}|pd={prev_day_sig}"
    return fp


def _upsert_native_p0_inbox(
    path: Path,
    *,
    compiled_packets: Sequence[Mapping[str, Any]],
    generated_at_utc: str,
) -> dict[str, Any]:
    """Merge bounded compiled native P0 packets by station-day identity."""

    with _P0_INBOX_MERGE_LOCK:
        return _upsert_native_p0_inbox_unlocked(
            path,
            compiled_packets=compiled_packets,
            generated_at_utc=generated_at_utc,
        )


def _upsert_native_p0_inbox_unlocked(
    path: Path,
    *,
    compiled_packets: Sequence[Mapping[str, Any]],
    generated_at_utc: str,
) -> dict[str, Any]:
    # This is a transient handoff inbox, not a historical evidence store.
    # Retaining an expired packet makes a later, otherwise admissible
    # station-day P0 fail as a whole.  Official native packets and the
    # separately-labelled, strict-OOS republisher fallback are retained.
    # Legacy/unknown minimal packets without an envelope remain usable in
    # no-op replay tests; ``materialize_resident_p0`` is the strict validator
    # before SSOT writes.  The fallback never inherits native authority.
    generated_at = datetime.fromisoformat(
        generated_at_utc.replace("Z", "+00:00")
    ).astimezone(timezone.utc)

    def retain_existing(row: Mapping[str, Any]) -> bool:
        packet = row.get("packet")
        if not isinstance(packet, Mapping):
            return False
        envelope = packet.get("native_probability_envelope")
        if not isinstance(envelope, Mapping):
            return True
        lineage = envelope.get("lineage")
        if not isinstance(lineage, Mapping):
            return False
        provider = str(lineage.get("native_transport_provider") or "")
        if provider in {
            "OFFICIAL_NATIVE_SAME_CYCLE_SNAPSHOT",
            "OFFICIAL_NATIVE_MIXED_CYCLE_SNAPSHOT",
        }:
            pass
        elif (
            provider == "OPEN_METEO"
            and str(
                lineage.get("aggregator_fallback_p0_eligible") or ""
            ).lower() == "true"
            and str(
                lineage.get("republisher_fallback_p0_eligible") or ""
            ).lower() == "true"
            and str(lineage.get("transport_lineage_class") or "")
            == "aggregator_republisher"
            and str(
                lineage.get("native_arrival_index_eligible") or ""
            ).lower() == "false"
            and str(lineage.get("native_formal_p0_eligible") or "")
            .lower() == "false"
        ):
            pass
        else:
            return False
        fresh_until_raw = str(envelope.get("fresh_until_utc") or "")
        if not fresh_until_raw:
            # Test/replay fixtures without a real envelope timestamp remain
            # subject to the downstream validator.  Real compiled packets
            # always carry this field and are pruned above on expiry.
            return True
        try:
            fresh_until = datetime.fromisoformat(
                fresh_until_raw.replace("Z", "+00:00")
            ).astimezone(timezone.utc)
        except (TypeError, ValueError):
            return False
        return fresh_until > generated_at

    existing_rows: list[dict[str, Any]] = []
    existing_raw_packets: list[Any] | None = None
    existing_generated_at_utc = ""
    if path.is_file():
        existing = load_bounded_json(path)
        identity = {
            key: value
            for key, value in existing.items()
            if key != "content_sha256"
        }
        if (
            existing.get("schema")
            != "bayes_basket_target_p0_inbox_v1"
            or not isinstance(existing.get("packets"), list)
            or str(existing.get("content_sha256") or "")
            != content_sha256(identity)
        ):
            raise ContractError("native_p0_inbox_invalid")
        existing_raw_packets = list(existing["packets"])
        existing_generated_at_utc = str(existing.get("generated_at_utc") or "")
        existing_rows = [
            dict(item)
            for item in existing["packets"]
            if isinstance(item, Mapping)
            and item.get("source_class")
            == "calibrated_native_cross_ensemble"
            and retain_existing(item)
        ]
    merged_by_scope = {
        (
            str((row.get("packet") or {}).get("station_id") or "")
            .strip()
            .upper(),
            str((row.get("packet") or {}).get("event_date") or ""),
        ): row
        for row in existing_rows
    }
    def source_priority(row: Mapping[str, Any]) -> int:
        packet = row.get("packet")
        if not isinstance(packet, Mapping):
            return 0
        envelope = packet.get("native_probability_envelope")
        if not isinstance(envelope, Mapping):
            # Keep the deliberately minimal legacy handoff fixture usable;
            # real packets always carry an envelope and are validated below
            # before any SSOT write.
            return 2 if "native_probability_envelope" not in packet else 0
        lineage = envelope.get("lineage")
        if not isinstance(lineage, Mapping):
            return 0
        provider = lineage.get("native_transport_provider")
        if provider in {
            "OFFICIAL_NATIVE_SAME_CYCLE_SNAPSHOT",
            "OFFICIAL_NATIVE_MIXED_CYCLE_SNAPSHOT",
        }:
            return 2
        if (
            provider == "OPEN_METEO"
            and str(
                lineage.get("aggregator_fallback_p0_eligible") or ""
            ).lower() == "true"
            and str(
                lineage.get("republisher_fallback_p0_eligible") or ""
            ).lower() == "true"
            and str(lineage.get("transport_lineage_class") or "")
            == "aggregator_republisher"
            and str(
                lineage.get("native_arrival_index_eligible") or "")
            .lower() == "false"
            and str(lineage.get("native_formal_p0_eligible") or "")
            .lower() == "false"
        ):
            return 1
        return 0

    accepted_count = 0
    for compiled in compiled_packets:
        if compiled.get("schema") != (
            "calibrated_native_cross_ensemble_p0_packet_v1"
        ):
            continue
        packet = compiled.get("packet")
        if not isinstance(packet, Mapping):
            raise ContractError("native_p0_compiled_packet_invalid")
        scope = (
            str(packet.get("station_id") or "").strip().upper(),
            str(packet.get("event_date") or ""),
        )
        if not all(scope):
            raise ContractError("native_p0_compiled_scope_missing")
        candidate_row = {
            "source_class": compiled["source_class"],
            "packet_content_sha256": compiled[
                "packet_content_sha256"
            ],
            "packet": dict(packet),
        }
        if source_priority(candidate_row) == 0:
            # Aggregator/re-publisher data remains excluded unless the
            # compiler attached an activated strict-OOS fallback proof.  Such
            # a packet is still lower authority than official native data and
            # is never admitted to hard-NO/P1 or native-arrival indexes.
            continue
        current = merged_by_scope.get(scope)

        def _decided_at(row: Mapping[str, Any]) -> str:
            envelope = (row.get("packet") or {}).get(
                "native_probability_envelope"
            )
            if not isinstance(envelope, Mapping):
                return ""
            return str(envelope.get("decision_at_utc") or "")

        if (
            current is None
            or source_priority(candidate_row) > source_priority(current)
            or (
                # SAME and MIXED are one official authority tier.  Within the
                # tier the newer decision wins: a replayed older packet
                # carries an older decision instant and stays out, which is
                # all the previous keep-the-incumbent tie rule was protecting
                # -- but that rule also discarded genuinely newer compiles,
                # so a P0-M confirm could never supersede the P0 it confirms.
                # Suppress only pure clock-drift re-stamps where seated
                # freshness, lineage and probabilities are unchanged.
                source_priority(candidate_row)
                == source_priority(current)
                and _decided_at(candidate_row) > _decided_at(current)
                and not _p0_inbox_semantically_unchanged(current, candidate_row)
            )
        ):
            merged_by_scope[scope] = candidate_row
        accepted_count += 1
    rows = [
        merged_by_scope[key]
        for key in sorted(
            merged_by_scope,
            key=lambda item: (item[1], item[0]),
        )
    ][-256:]
    effective_generated_at = (
        existing_generated_at_utc
        if existing_raw_packets is not None
        and existing_generated_at_utc
        and rows == existing_raw_packets
        else generated_at_utc
    )
    inbox_identity = {
        "schema": "bayes_basket_target_p0_inbox_v1",
        "generated_at_utc": effective_generated_at,
        "packets": rows,
    }
    wrote = write_bounded_json_if_changed(path, {
        **inbox_identity,
        "content_sha256": content_sha256(inbox_identity),
    })
    return {
        "state": "COMMITTED" if accepted_count else "NO_COMPILED_P0",
        "accepted_count": accepted_count,
        "packet_count": len(rows),
        "wrote": wrote,
        "calls_order_gateway": False,
        "orders_submitted": 0,
        "live_submit_authorized": False,
    }


def _load_native_forward_inbox(
    path: Path,
    *,
    error_code: str,
) -> list[Mapping[str, Any]]:
    # One verification per file, not per read: the NWP rotation reads this
    # inbox two or three times a call, sixty-odd calls a poll (see
    # ``load_verified_file_cached``).  The error code is the caller's name for
    # a failure, and failures are never stored, so it stays out of the key.
    def _verified(resolved: Path) -> list[Mapping[str, Any]]:
        inbox = load_bounded_json(resolved)
        identity = {
            key: value
            for key, value in inbox.items()
            if key != "content_sha256"
        }
        if (
            inbox.get("schema") != "native_ensemble_forward_inbox_v1"
            or not isinstance(inbox.get("packets"), list)
            or len(inbox["packets"]) > 256
            or str(inbox.get("content_sha256") or "")
            != content_sha256(identity)
        ):
            raise ContractError(error_code)
        return [
            packet
            for packet in inbox["packets"]
            if isinstance(packet, Mapping)
        ]

    return load_verified_file_cached(
        path, _verified, namespace="native_forward_inbox_v1"
    )


def _p0_preselection_scope_version(market_snapshot: Mapping[str, Any]) -> str:
    """The inventory/order-state version for one preselection quote.

    Keyed to the quote, because the evidence it describes is keyed to the
    quote: a later quote observes a later instant and is a different row.
    A version shared across quotes made the reader's lookup ambiguous by
    construction.
    """

    base = str(market_snapshot.get("inventory_version") or "").strip()
    quote_version = str(market_snapshot.get("quote_version") or "").strip()
    if not quote_version:
        return base
    return f"{base}:{quote_version}" if base else quote_version




def _forward_market_evidence_rows(
    market_snapshot: Mapping[str, Any],
    *,
    quote_freshness_policy_sha256: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Build the quote/inventory/order-state trio for one forward scope.

    A forward day has no resident ingress writing this trio, so the
    preselection path writes it itself.  One builder, because the bundle is
    deduplicated by snapshot id and refuses a second row whose content hash
    disagrees: a scope that recorded its book on a refused compile and then
    compiled cleanly against the same quote must produce the same bytes, or
    the successful pass would fail on its own earlier evidence.
    """

    quote_raw = dict(market_snapshot)
    quote_raw["quote_freshness_policy_sha256"] = quote_freshness_policy_sha256
    buckets = tuple(market_snapshot.get("buckets") or ())
    zero_by_bucket = {
        str(entry.get("bucket") or ""): 0.0
        for entry in buckets
    }
    # The inventory the snapshot was priced on (charter 83: the ledger's
    # settled live fills, read by the preselection builder).  Until
    # 2026-09-05 this row was written held-zero whatever the ledger said,
    # so a forward day that had filled two legs of three compiled its next
    # decision against nothing.  The empty case keeps its exact bytes: the
    # bundle deduplicates by snapshot id and refuses a second row whose
    # content disagrees, and a book unchanged across this change must still
    # match the row it already wrote.
    filled_by_bucket = {
        str(entry.get("bucket") or ""): float(entry.get("filled_shares") or 0.0)
        for entry in buckets
    }
    filled_cost_by_bucket = {
        str(entry.get("bucket") or ""): float(
            entry.get("filled_cost_usdc") or 0.0
        )
        for entry in buckets
    }
    holds_anything = any(value > 1e-9 for value in filled_by_bucket.values())
    inventory_json = (
        {
            "filled_by_bucket": filled_by_bucket,
            "filled_cost_by_bucket": filled_cost_by_bucket,
            "source": "target_reconciliation_ledger_fills",
            "ledger_holdings_sha256": str(
                market_snapshot.get("ledger_holdings_sha256") or ""
            ),
        }
        if holds_anything
        else {"filled_by_bucket": zero_by_bucket}
    )
    evidence_scope = {
        "station_id": str(market_snapshot.get("station_id") or ""),
        "event_date": str(market_snapshot.get("event_date") or ""),
        "settlement_timezone": str(
            market_snapshot.get("settlement_timezone") or ""
        ),
        "observed_at": str(market_snapshot.get("quote_observed_at") or ""),
    }
    inventory_raw = {
        **evidence_scope,
        "inventory_snapshot_id": (
            "p0presel-inv-"
            + str(market_snapshot.get("quote_version") or "")
        ),
        # The snapshot id already varies per quote -- a new quote is a new
        # observation, with its own observed_at -- but the version did not,
        # so every quote added a row that the reader, which resolves by
        # (station, day, version), then found two of.  That is the ambiguity
        # that blocked eleven of thirteen forward scopes; the version has to
        # move with the observation it names.
        "inventory_version": _p0_preselection_scope_version(market_snapshot),
        "complete": 1,
        "inventory_json": inventory_json,
    }
    order_state_raw = {
        **evidence_scope,
        "order_state_snapshot_id": (
            "p0presel-ord-"
            + str(market_snapshot.get("quote_version") or "")
        ),
        # Same reasoning as the inventory version above: keyed to the quote
        # it observes.
        "order_state_version": _p0_preselection_scope_version(
            market_snapshot
        ),
        "known": 1,
        "order_state_json": {
            "pending_by_bucket": zero_by_bucket,
        },
    }
    # The quote row names the version the reader will look the inventory up
    # by, so it has to carry the same quote-keyed value the rows were written
    # under, not the shared one it was copied with.
    quote_raw["inventory_version"] = _p0_preselection_scope_version(
        market_snapshot
    )
    quote_raw["order_state_version"] = _p0_preselection_scope_version(
        market_snapshot
    )
    return quote_raw, inventory_raw, order_state_raw


def _resolve_target_remaining_budget() -> float:
    """Resolve only the target-owned no-live budget.

    An explicit target environment override is allowed for a controlled
    rehearsal.  With no override, only the target-owned runtime config is
    authoritative.  The resident daemon config and activation ``basket``
    fields are intentionally not fallback sources: doing so could borrow a
    live-line bankroll into the target lane.
    """

    # One resolver for the dial (``runtime_config``), shared with the account
    # read in ``production_io``: the override, then the config the mode
    # selects.  After the go-live migration this still read the no-live
    # file; the two happened to carry the same number, which is the only
    # reason it went unnoticed -- a live system taking its budget from a
    # contract that says live_submit_authorized: false is wrong even on the
    # day the numbers agree.
    from .runtime_config import resolve_target_remaining_budget  # noqa: PLC0415

    return resolve_target_remaining_budget(execution_mode=PRODUCTION_EXECUTION_MODE)






#: Scope discovery's probability read.  Bounded below by event date; see
#: ``_decision_scopes`` and ``_decision_scope_event_date_floor``.
DECISION_SCOPE_PROBABILITY_SQL = (
    "SELECT DISTINCT station_id,event_date,settlement_timezone,{stage_projection}"
    " FROM basket_probability_envelope"
    " WHERE station_id<>'' AND event_date<>''"
    " AND state='COMMITTED' AND event_date>=?"
)
#: Days before the decision clock's UTC date that scope discovery still reads.
DECISION_SCOPE_EVENT_DATE_MARGIN_DAYS = 2


def _decision_scope_event_date_floor(as_of_utc: str) -> str:
    """The earliest event date that can still be open or not started."""

    try:
        clock = datetime.fromisoformat(str(as_of_utc).replace("Z", "+00:00"))
    except ValueError:
        # An unreadable clock must not narrow what is read.
        return "0000-00-00"
    if clock.tzinfo is None:
        return "0000-00-00"
    return (
        clock.astimezone(timezone.utc).date()
        - timedelta(days=DECISION_SCOPE_EVENT_DATE_MARGIN_DAYS)
    ).isoformat()


def _settlement_day_open_in_every_zone(
    event_date: str, zones: Collection[str], as_of: datetime
) -> bool:
    """Whether every named timezone still has ``event_date`` open at ``as_of``.

    The truth materializer skips a scope while ``as_of`` is before the end of
    its settlement day in the registry's timezone.  This answers the same
    comparison for every timezone the registry has ever named for the scope,
    and only says "open" when all of them agree -- a scope with no usable zone,
    or one zone saying closed, is left for the materializer to decide.
    """

    usable = [zone for zone in zones if zone]
    if not usable:
        return False
    for zone in usable:
        try:
            end = datetime.fromisoformat(
                str(settlement_day_window(event_date, zone)["target_day_end_utc"])
                .replace("Z", "+00:00")
            )
        except Exception:  # noqa: BLE001 - undecidable here; the materializer decides
            return False
        if as_of >= end:
            return False
    return True










#: Set on an evidence-pass exception to the ``(STATION, DATE)`` pairs of the
#: groups that raised it; read by ``_confine_blocked_scopes``.
EVIDENCE_GROUP_SCOPES_ATTR = "evidence_group_scopes"












def _active_registry_scopes(path: Path, *, horizon: date) -> set[tuple[str, str]]:
    """Return the still-open (station, event_date) scopes the market lists.

    The forward market registry is the authority on which scopes exist at all,
    so it is the correct bound on the official inbox.  Deriving that bound from
    another inbox instead makes coverage self-limiting: a scope missing from
    that inbox can never accept the very packet meant to cover it.
    """

    if not path.is_file():
        return set()
    try:
        root = load_bounded_json(path)
    except Exception:
        return set()
    if not isinstance(root, Mapping) or not isinstance(root.get("rows"), list):
        return set()
    scopes: set[tuple[str, str]] = set()
    for row in root["rows"]:
        if not isinstance(row, Mapping):
            continue
        event_date = str(row.get("event_date") or "").strip()
        parsed = _event_date_or_none(event_date)
        if parsed is not None and parsed < horizon:
            continue
        station_id = str(row.get("station_id") or "").strip().upper()
        if station_id and event_date:
            scopes.add((station_id, event_date))
    return scopes


def _fitted_lead_buckets(
    conn: sqlite3.Connection | None, *, as_of_utc: str
) -> set[tuple[str, str]] | None:
    """``(station, lead_bucket)`` pairs that currently have fitted weights.

    None when unavailable, which the caller reads as "do not filter".
    """

    if conn is None:
        return None
    # A skip scan over (station, kind, season, lead): one index seek per
    # distinct combination, then one seek for a valid CROSS row.  The bare
    # DISTINCT went through the artifact_kind index and read every CROSS
    # activation row -- 337 s in the first cycle after the 11:03Z restart
    # on 2026-10-02 with the machine swapping, 9 s on a quiet one.  The same
    # pairs: every key column is NOT NULL, so no row escapes the row-value
    # comparison.
    cross = "CROSS_NATIVE_ENSEMBLE"
    past_every_kind = "\U0010ffff"
    pairs: set[tuple[str, str]] = set()
    key: tuple[str, str, str, str] = ("", "", "", "")
    try:
        while True:
            row = conn.execute(
                "SELECT station_id,artifact_kind,season_bin,lead_bucket "
                "FROM calibration_native_ensemble_activation "
                "WHERE (station_id,artifact_kind,season_bin,lead_bucket)"
                ">(?,?,?,?) "
                "ORDER BY station_id,artifact_kind,season_bin,lead_bucket "
                "LIMIT 1",
                key,
            ).fetchone()
            if row is None:
                return pairs
            station, kind, season, lead = (str(value) for value in row)
            if kind < cross:
                key = (station, cross, "", "")
                continue
            if kind > cross:
                key = (station, past_every_kind, "", "")
                continue
            if conn.execute(
                "SELECT 1 FROM calibration_native_ensemble_activation "
                "WHERE station_id=? AND artifact_kind=? AND season_bin=? "
                "AND lead_bucket=? AND valid_until_utc>? "
                "AND authority_scope='PRODUCTION_NO_LIVE_ONLY' "
                "AND valid_from_utc<=? LIMIT 1",
                (station, kind, season, lead, as_of_utc, as_of_utc),
            ).fetchone() is not None:
                pairs.add((station, lead))
            key = (station, kind, season, lead)
    except Exception:
        return None


def _merge_official_native_inbox(
    inbox_path: Path,
    *,
    staging_path: Path,
    as_of_utc: str,
    allowed_scopes: set[tuple[str, str]] | None = None,
    fitted_lead_buckets: set[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Merge a freshly captured packet into the shared official-native inbox.

    The capture command emits an inbox holding only the scope it fetched.  This
    replaces the matching ``(station_id, event_date)`` entry and keeps every
    other packet, so rotating through stations accumulates coverage instead of
    overwriting it.  Packets whose event day is certainly over everywhere are
    dropped, which bounds the file without needing a separate retention job.
    """

    staged = load_bounded_json(staging_path)
    if not isinstance(staged, Mapping):
        raise ContractError("official_native_staging_inbox_invalid")
    staged_packets = staged.get("packets")
    if not isinstance(staged_packets, list) or not staged_packets:
        raise ContractError("official_native_staging_packets_missing")

    existing_packets: list[Any] = []
    if inbox_path.is_file():
        existing = load_bounded_json(inbox_path)
        if isinstance(existing, Mapping) and isinstance(existing.get("packets"), list):
            existing_packets = list(existing["packets"])

    horizon = _utc_date(as_of_utc) - timedelta(days=1)

    def _scope_of(packet: Any) -> tuple[str, str] | None:
        if not isinstance(packet, Mapping):
            return None
        return (
            str(packet.get("station_id") or "").strip().upper(),
            str(packet.get("event_date") or "").strip(),
        )

    def _freshness_of(packet: Any) -> tuple[int, float]:
        """How fresh this packet's evidence is; unreadable counts as oldest.

        Captures run concurrently, so a slow older-run fetch can finish after
        a fresher one for the same day.  The inbox holds one packet per
        station-day, so without this the later-finishing capture would win on
        arrival order and quietly replace fresher evidence with an older run.

        Freshness is the newest run the packet carries, not its lead label.
        The label used to be a calendar day count and now is an hour bucket,
        and a comparator parsing the old spelling read every new packet as
        "oldest" -- a freshly captured 06Z packet lost the merge to the 00Z
        packet it had just superseded.  The run identity is spelling-proof and
        is the same fact the supersedence probe already compares.  Packets
        stating no run fall back to the calendar label, so republisher-era
        entries keep their old ordering among themselves.
        """

        if not isinstance(packet, Mapping):
            return (0, float("-inf"))
        run_init = _native_packet_run_init(packet)
        if run_init is not None:
            # Tier 1: a stated run always outranks a mere label.
            return (1, run_init.timestamp())
        bucket = str(packet.get("lead_bucket") or "").strip().lower()
        if bucket.startswith("d") and bucket[1:].isdigit():
            # Smaller lead = fresher; negate so bigger-is-fresher throughout.
            return (0, -float(int(bucket[1:])))
        return (0, float("-inf"))

    def _servable(packet: Any) -> bool:
        """Whether P0 has fitted weights for this packet's own training group."""

        if fitted_lead_buckets is None:
            return True
        if not isinstance(packet, Mapping):
            return False
        return (
            str(packet.get("station_id") or "").strip().upper(),
            str(packet.get("lead_bucket") or "").strip(),
        ) in fitted_lead_buckets

    staged_rank_by_scope: dict[
        tuple[str, str], tuple[bool, tuple[int, float]]
    ] = {}
    staged_best_by_scope: dict[tuple[str, str], Any] = {}
    for packet in staged_packets:
        scope = _scope_of(packet)
        if scope is None:
            continue
        rank = (_servable(packet), _freshness_of(packet))
        held = staged_rank_by_scope.get(scope)
        if held is None or rank > held:
            staged_rank_by_scope[scope] = rank
            staged_best_by_scope[scope] = packet
    merged: list[Any] = []
    pruned = 0
    superseded: set[tuple[str, str]] = set()
    # Charter 193 (三), per system: the freshness key above is the slower
    # required family, so a packet that kept ECMWF/GEFS level while one other
    # family went back (or advanced one required family while the other went
    # back to an older run than the one in service) could still win.  A
    # staged packet in which any system shared with the in-service packet
    # carries an older run is not merged; the in-service packet stays.
    refused_older_systems: dict[str, list[str]] = {}
    for packet in existing_packets:
        scope = _scope_of(packet)
        if scope is None:
            continue
        event_day = _event_date_or_none(scope[1])
        if event_day is not None and event_day < horizon:
            pruned += 1
            continue
        staged_rank = staged_rank_by_scope.get(scope)
        if staged_rank is not None:
            # Servable first, then freshest.  The lead bucket is per station
            # and derived from the run, so following a new publication cycle
            # can land a station in a training group its own history never
            # populated -- reading 06Z for the first time moved thirteen
            # American station-days into ``h12_24``, where nothing had ever
            # been fitted because 06Z had never been read.  A fresher run
            # there serves no P0 at all, so freshness cannot be the outer key.
            # The archive still ingests every run, so the empty group fills
            # and this preference dissolves on its own once weights exist.
            #
            # Ties go to the staged packet: a fresh capture of the same run is
            # a re-read whose members may have been incomplete before.
            if staged_rank >= (_servable(packet), _freshness_of(packet)):
                older = _systems_on_older_run(
                    staged_best_by_scope.get(scope), packet
                )
                # A servable packet still replaces one no P0 can be fitted
                # for, as the outer key above already rules.
                if not older or (staged_rank[0] and not _servable(packet)):
                    continue
                refused_older_systems[f"{scope[0]}|{scope[1]}"] = older
            superseded.add(scope)
        merged.append(packet)
    merged.extend(
        packet
        for packet in staged_packets
        if _scope_of(packet) not in superseded
    )
    if allowed_scopes is not None:
        # An official packet upgrades an already-active scope from republisher
        # to native evidence; it must not widen the scope set.  P0 compilation
        # caps the union of both inboxes at MAX_FORWARD_P0_STATIONS
        # (station-day pairs, not stations), so accumulating official scopes
        # the republisher never had silently pushes that union over the bound
        # and fail-closes the whole mainline.
        merged = [
            packet
            for packet in merged
            if not isinstance(packet, Mapping)
            or _scope_of(packet) is None
            or _scope_of(packet) in allowed_scopes
        ]
    merged.sort(
        key=lambda packet: (
            str((packet or {}).get("event_date") or ""),
            str((packet or {}).get("station_id") or ""),
        )
        if isinstance(packet, Mapping)
        else ("", "")
    )

    identity = {"schema": OFFICIAL_NATIVE_FORWARD_INBOX_SCHEMA, "packets": merged}
    write_bounded_json(
        inbox_path,
        {**identity, "content_sha256": content_sha256(identity)},
    )
    return {
        "packet_count": len(merged),
        "pruned": pruned,
        **(
            {"refused_older_systems": dict(sorted(refused_older_systems.items()))}
            if refused_older_systems
            else {}
        ),
    }


def _packet_runs_by_system(packet: Any) -> dict[str, datetime]:
    """Each system's run in a packet; systems with no readable run are left out."""

    if not isinstance(packet, Mapping):
        return {}
    raw = packet.get("run_init_utc_by_system")
    if not isinstance(raw, Mapping):
        return {}
    runs: dict[str, datetime] = {}
    for system_id, value in raw.items():
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            continue
        if parsed.tzinfo is None:
            continue
        runs[str(system_id)] = parsed.astimezone(timezone.utc)
    return runs


def _systems_on_older_run(staged: Any, in_service: Any) -> list[str]:
    """Systems the staged packet carries on an older run than the one in service."""

    staged_runs = _packet_runs_by_system(staged)
    service_runs = _packet_runs_by_system(in_service)
    return sorted(
        system_id
        for system_id in staged_runs.keys() & service_runs.keys()
        if staged_runs[system_id] < service_runs[system_id]
    )


def _utc_date(value: str) -> date:
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(
        timezone.utc
    ).date()


# The two families the capture fails closed without; see
# ``_served_run_init_utc``.
REQUIRED_CAPTURE_FAMILIES = ("NOAA_GEFS_PDS_S3", "ECMWF_OPEN_DATA_S3")


def _held_run_from_capture_archives(
    capture_root: Path, event_date: str
) -> str | None:
    """The run a date holds, read from its per-lead GEFS/ECMWF archives.

    Each family's newest run across the ladder's leads, then the slower of the
    two -- the same reading ``_served_run_init_utc`` takes of a pass receipt.
    ``None`` when either family has no readable archive for the date.
    """

    newest: dict[str, datetime] = {}
    leads = sorted({int(lead) for lead, _cycle in OFFICIAL_NATIVE_LADDER_RUNGS})
    for family, prefix in (
        ("NOAA_GEFS_PDS_S3", "gefs"),
        ("ECMWF_OPEN_DATA_S3", "ecmwf"),
    ):
        for lead in leads:
            path = Path(capture_root) / f"{prefix}_{event_date}_d{lead}.json"
            if path.is_symlink() or not path.is_file():
                continue
            try:
                payload = load_bounded_json(path)
                if str(payload.get("event_date") or "") != str(event_date):
                    continue
                run = datetime.fromisoformat(
                    str(payload.get("run_init_utc") or "").replace("Z", "+00:00")
                ).astimezone(timezone.utc)
            except Exception:  # noqa: BLE001 - unreadable is absent
                continue
            if family not in newest or run > newest[family]:
                newest[family] = run
    if len(newest) != len(REQUIRED_CAPTURE_FAMILIES):
        return None
    return min(newest.values()).isoformat().replace("+00:00", "Z")


def _capture_stdout_reason(stdout: Any) -> str:
    """The reason a capture printed on its stdout receipt, if it printed one."""

    text = str(stdout or "").strip()
    if not text:
        return ""
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        if isinstance(payload, Mapping):
            return str(payload.get("reason") or payload.get("state") or "")[:300]
    return text[-200:]


def _served_run_init_utc(receipt: Mapping[str, Any]) -> str | None:
    """The run a capture pass actually advanced the date to.

    A pass succeeds as long as every required family produced an archive,
    and a family that cannot serve the requested cycle keeps the run it
    already holds (``_advance_or_hold``).  So "the pass exited zero" and
    "the date now holds the rung that was asked for" are different claims,
    and the worker was recording the second.  On 2026-09-03 that cost the
    whole 2026-09-04 fleet: the 12Z rung was attempted at 15:4xZ, no family
    could serve it, all four held 2026-09-03T00Z, and the date was recorded
    as holding 12Z -- which retired every rung at or below it, so the 06Z
    run that was published and working (the 2026-09-03 scopes were already
    reading it) could never be asked for.  Thirty-two station-days blocked
    on a P0 that expired at 15:29Z.

    The rung means something only to the two families the capture requires.
    ECCC and ICON resolve their own run from their per-lead contracts and
    ignore the cycle asked for, so a rung their publishers do not serve
    costs them nothing -- and reading them here would let one of them speak
    for a rung nobody fetched.  Among the two that do answer it, the date
    has advanced only as far as the slower one: at 2026-09-03T15:5xZ GEFS
    could serve 12Z and ECMWF could not (its 12Z was 404 while its 06Z was
    200), so calling the date 12Z would strand ECMWF -- 51 of the
    ensemble's members -- on 00Z until 18Z published.
    """

    by_family = receipt.get("run_init_utc_by_family")
    if not isinstance(by_family, Mapping):
        return None
    served = [
        str(by_family[family])
        for family in REQUIRED_CAPTURE_FAMILIES
        if str(by_family.get(family) or "").strip()
    ]
    return min(served) if served else None


# The ladder's rungs as (lead days, cycle hour or None for the lead's
# default), one table (charter 195): a hold rung beyond D-2 -- the charter
# 193 amendment's ECMWF D-3 18Z, should it ever ride the ladder rather than
# the follow lane -- is one more entry here, not a rewrite of the walk.
OFFICIAL_NATIVE_LADDER_RUNGS: tuple[tuple[int, int | None], ...] = (
    (0, 18),
    (0, 12),
    (0, 6),
    (0, None),
    (1, 18),
    (1, 12),
    (1, 6),
    (1, None),
    (2, None),
    (2, 12),
    (2, 6),
    (2, 0),
)
# Bounded, but wide enough to always reach a servable rung (see below).
OFFICIAL_NATIVE_LADDER_MAX_RUNGS = 4
# Charter 195 (二): a probe state older than this is not read at all.
ARRIVAL_PROBE_FRESH_SEC = 600.0
_LADDER_REQUIRED_PROBE_FAMILIES = (
    nwp_arrival_probe.ECMWF_FAMILY,
    nwp_arrival_probe.GEFS_FAMILY,
)


def _capture_text_is_network(text: Any) -> bool:
    """Charter 195 (四): whether a failure names the network, not the run."""

    value = str(text or "")
    return any(marker in value for marker in _NETWORK_FAILURE_MARKERS)


def _probe_run_publishing(
    probe_state: Mapping[str, Any] | None,
    *,
    family: str,
    run_init: datetime,
    event_date: str,
    now: datetime,
) -> bool:
    """Charter 195 (四): the probe watches this run land and it has not yet.

    True only on a positive reading -- a fresh state listing the day, the run
    inside the probe's window for the family, and no sighting yet -- so a
    probe that cannot speak never stops a ladder walk.
    """

    if family not in nwp_arrival_probe.SPECS:
        return False
    if not _arrival_probe_state_fresh(probe_state, now=now, event_date=event_date):
        return False
    spec = nwp_arrival_probe.SPECS[family]
    if int(run_init.hour) not in spec.cycles:
        return False
    age_h = (now - run_init).total_seconds() / 3600.0
    if not (
        spec.earliest_after_init_hours[int(run_init.hour)]
        <= age_h
        <= spec.give_up_after_init_hours
    ):
        return False
    key = nwp_arrival_probe.ready_key(
        family, nwp_arrival_probe.DOWNLOAD_SOURCE[family], run_init, event_date
    )
    return key not in ((probe_state or {}).get("ready") or {})


def _arrival_probe_state_fresh(
    probe_state: Mapping[str, Any] | None, *, now: datetime, event_date: str
) -> bool:
    """Whether this probe state may speak for this date at all."""

    if not isinstance(probe_state, Mapping):
        return False
    try:
        updated = datetime.fromisoformat(
            str(probe_state.get("updated_at_utc") or "").replace("Z", "+00:00")
        ).astimezone(timezone.utc)
    except ValueError:
        return False
    if abs((now - updated).total_seconds()) > ARRIVAL_PROBE_FRESH_SEC:
        return False
    listed = (probe_state.get("last_round") or {}).get("listed_dates") or ()
    return str(event_date) in {str(day) for day in listed}


def _probe_keeps_rung(
    probe_state: Mapping[str, Any],
    *,
    event_date: str,
    run_init: datetime,
    now: datetime,
) -> bool:
    """Charter 195 (二): whether a rung is worth a capture pass.

    Kept when either required family has landed this run for this date,
    or when the run is past the probe's window for a family (published long
    ago; the probe no longer asks).  Dropped when it is inside the window
    and landed for neither -- the blind try that used to fail and cost the
    date its 30-minute floor.  A state that cannot speak keeps every rung.
    """

    if not _arrival_probe_state_fresh(probe_state, now=now, event_date=event_date):
        return True
    ready = probe_state.get("ready") or {}
    for family in _LADDER_REQUIRED_PROBE_FAMILIES:
        key = nwp_arrival_probe.ready_key(
            family,
            nwp_arrival_probe.DOWNLOAD_SOURCE[family],
            run_init,
            event_date,
        )
        if key in ready:
            return True
        spec = nwp_arrival_probe.SPECS[family]
        age_h = (now - run_init).total_seconds() / 3600.0
        if age_h > spec.give_up_after_init_hours:
            return True
    return False


def _listing_pass_needs_retry(outcome: Mapping[str, Any]) -> bool:
    """Charter 267 (一): a listing pass that failed only because a required
    family's newest run is not on the server yet and nothing is banked for the
    day.  Read off the rung trace: the outcome's own reason keeps only the
    tail of the capture's message, which cuts the family mark off."""

    if str(outcome.get("state") or "") != "FAILED":
        return False
    if not str(outcome.get("trigger") or "").startswith("listing:"):
        return False
    rungs = outcome.get("rung_trace") or ()
    return any(
        LISTING_RETRY_FAILURE_MARK in str((rung or {}).get("stdout_reason") or "")
        for rung in rungs
        if isinstance(rung, Mapping)
    )


def _official_native_run_ladder(
    *,
    event_date: str,
    as_of_utc: str,
    probe_state: Mapping[str, Any] | None = None,
) -> list[tuple[int, int | None, datetime]]:
    """Published runs that could serve this event date, newest first.

    The scope names an event; which run serves it is decided at capture time,
    by freshness.  The lead label on the scope used to decide the run outright
    -- d1 meant "the run day's 00Z" no matter what had been published since --
    so a rotation could serve a P0 from a 30-hour-old field while a 6-hour-old
    one sat unread.  This walks the runs the lanes publish, newest first,
    skipping any not yet due by the clock; the capture's own grid-coverage
    check still rejects a run that cannot cover a station's local day, so
    falling through the ladder is exactly the "newest covering run" the
    training side already speaks (its hour buckets never cared about d-labels).
    A failure on the freshest rung is ordinary -- the newest run is the last to
    finish uploading -- and the next rung answers instead.

    Resolved before any download, so the caller can ask the cheaper question
    first: whether the newest published run is one this date already holds.

    Charter 195 (二): with a fresh arrival-probe state (``probe_state``),
    "due by the clock" becomes "on the server": a rung neither required
    family has landed for this date is dropped instead of being tried
    blind (``_probe_keeps_rung``).  Without one -- probe off, stale, or not
    listing this date -- the ladder is the clock ladder it always was.
    The rungs themselves are ``OFFICIAL_NATIVE_LADDER_RUNGS``, one table, so
    a further hold rung (a lead-3 cycle, say) is one entry there.
    """

    event_day = date.fromisoformat(event_date)
    now_dt = datetime.fromisoformat(
        as_of_utc.replace("Z", "+00:00")
    ).astimezone(timezone.utc)
    ladder: list[tuple[int, int | None, datetime]] = []
    # Six-hourly, matching what ECMWF and GEFS actually publish.  The old
    # 00Z/18Z-only rungs followed half their cycles: 06Z and 12Z published
    # daily and were never read, which capped every station-day's training
    # archive at roughly two runs when the publishers were issuing four.
    # ECCC and ICON ignore the rung's cycle -- the capture resolves their run
    # from their own per-lead contracts -- so rungs their publishers do not
    # serve cost them nothing.
    #
    # Same-day rungs past 00Z serve whoever they can still cover.  The batch
    # is all-or-nothing across its stations, and a same-day 06Z rung once
    # died whole on ``native_family_temperature_curve_point_count_invalid``
    # because the easternmost stations had two 3-hourly points left; the
    # capture now excludes structurally uncoverable stations up front
    # (deterministic from run time and settlement timezone, before any
    # download), so a 06Z/12Z/18Z rung captures the western remainder of the
    # network instead of failing on its eastern edge.  Excluded stations
    # keep their previous packet -- the freshest run that can actually cover
    # them -- and the training archive accumulates every (run, station-day)
    # pair a cycle can legitimately describe.
    # The three deep d2 rungs exist for the easternmost stations.  The lead
    # bucket is measured to the station's local day start, so the same d2 18Z
    # run that lands at 28-40h (h24_48) for Europe and the Americas is only
    # 22h (h12_24) at UTC+8 -- east of roughly UTC+3, no rung above reaches
    # the 24-48h band at all, which left ZUUU's h24_48 training bucket with
    # no ECMWF/GEFS material ever.  Publication order gives each rung its own
    # capture window: a d2 06Z run is the newest published run for a few
    # hours, is captured then, and the fresher-run filter retires it once
    # 12Z lands.  Western stations read the same captures as extra samples in
    # buckets they already serve; coverage is never at risk on a deep rung
    # (the farthest case, a UTC-8 day end from a d2 00Z init, is 56h, inside
    # every family's horizon).
    for rung_lead, rung_cycle in OFFICIAL_NATIVE_LADDER_RUNGS:
        cycle_hour = (
            {2: 18, 1: 0, 0: 0}[rung_lead]
            if rung_cycle is None else rung_cycle
        )
        run_init = datetime.combine(
            event_day - timedelta(days=rung_lead),
            dt_time(hour=cycle_hour),
            tzinfo=timezone.utc,
        )
        if run_init < now_dt:
            ladder.append((rung_lead, rung_cycle, run_init))
    ladder.sort(key=lambda rung: rung[2], reverse=True)
    if probe_state is not None:
        ladder = [
            rung for rung in ladder
            if _probe_keeps_rung(
                probe_state,
                event_date=event_date,
                run_init=rung[2],
                now=now_dt,
            )
        ]
    # Bounded, but wide enough to always reach a servable rung.  At six-hourly
    # cycles with a ~7.5h publication delay, up to two of the newest rungs are
    # initialised but not yet published, and a same-day 06Z rung can still fail
    # coverage for the easternmost stations -- three misses ahead of the rung
    # that works.  A bound of three could spend itself entirely on those misses
    # and lock a scope out of the run it can actually have.
    return ladder[:OFFICIAL_NATIVE_LADDER_MAX_RUNGS]


def _icon_run_published_for(event_date: str, *, as_of_utc: str) -> bool:
    """Whether ICON's own run for this event date should be on DWD by now.

    The lead is the calendar distance from today, which is the lead ICON's
    contract resolves a run for; a date already behind today, or beyond the
    contract, has no run to ask for.
    """

    try:
        now_dt = datetime.fromisoformat(
            as_of_utc.replace("Z", "+00:00")
        ).astimezone(timezone.utc)
        event_day = date.fromisoformat(event_date)
    except (TypeError, ValueError):
        return False
    lead = (event_day - now_dt.date()).days
    cycle_hour = ICON_RUN_CYCLE_HOUR_BY_LEAD.get(lead)
    if cycle_hour is None:
        return False
    run_init = datetime.combine(
        event_day - timedelta(days=lead),
        dt_time(hour=int(cycle_hour)),
        tzinfo=timezone.utc,
    )
    return now_dt >= run_init + timedelta(seconds=ICON_RUN_PUBLICATION_LAG_SEC)


def _live_observation_watermark(
    conn: sqlite3.Connection | None,
) -> tuple[int, int, str] | None:
    """What the observation-identity pass reads, reduced to what can move.

    ``(newest AWC report rowid, newest ASOS substitute fill rowid, UTC date)``:
    the pass exports the AWC lane and stages substitute fills (observation
    ids ``asos_p1_*``), and nothing else in the archive table.  The madis
    high-frequency lane lands a row every few minutes and is read by neither
    -- counted in, it moved the watermark on every cycle and the skip never
    fired (2026-09-15, first hour after deploy).  None when the archive
    cannot be asked, and then the pass runs, as before.
    """

    if conn is None:
        return None
    try:
        awc = conn.execute(
            "SELECT MAX(rowid) FROM reported_trajectory_observations"
            " WHERE source_lane='awc'"
        ).fetchone()[0]
        substitute = conn.execute(
            "SELECT MAX(rowid) FROM reported_trajectory_observations"
            " WHERE observation_id >= 'asos_p1_'"
            " AND observation_id < 'asos_p1`'"
        ).fetchone()[0]
    except (sqlite3.Error, AttributeError, TypeError):
        return None
    if awc is None and substitute is None:
        return None
    return (
        int(awc or 0),
        int(substitute or 0),
        datetime.now(timezone.utc).date().isoformat(),
    )






# Charter 148 (2026-09-18, operator ruling "改"): a report's P1 is written at
# the head of the cycle after it lands instead of behind the NWP arrival
# stages.  Measured before the change over 1,370 reports (09-17 12Z..09-18):
# report committed -> first P1 carrying it, median 7.7 min, p90 19.6, of
# which 2.1 min at the median (5.7 at p90) was the next cycle's own stages
# ahead of P1 -- inbox ingest, the P0 replay compile, the OOS scan and the
# OOS evaluation.  P1 reads observations strictly as of the cycle clock and
# roots on the newest committed P0-M, so it needs neither of those to run
# first; only a root that this cycle itself rebuilds does, and those scopes
# get their P1 again right after P0-M, as before.  ``PM_EARLY_P1=0``
# restores the single P1 pass inside the chain.
EARLY_P1_ENABLED = (
    os.environ.get("PM_EARLY_P1", "1").strip().lower()
    not in {"0", "off", "false", "no", ""}
)

# Charter 285 + 2026-12-02 ruling (「已退役的旧 P1不再计算」):
# Production P1 is exclusively ``p0_mos_bayes_v10`` (computed asynchronously
# by ResidentMOS and drained into SSOT via ``_drain_mos_bayes_handoff``).
# Legacy joint-likelihood P1 (``p1_joint_likelihood_v49``) is retired and must
# not run in production cycles.  ``PM_LEGACY_P1=1`` is retained only for
# explicit offline/historical test harnesses.
LEGACY_P1_ENABLED = (
    os.environ.get("PM_LEGACY_P1", "0").strip().lower()
    not in {"0", "off", "false", "no", ""}
)

# 2026-12-02 user ruling (「去掉：_capture_open_meteo_d2_daily 每日抓取」):
# Live P0 serves 6 native global ensembles + p0_ngr_v9; Open-Meteo D+2
# republisher capture is retired by default.
OPEN_METEO_D2_CAPTURE_ENABLED = (
    os.environ.get("PM_OPEN_METEO_D2_CAPTURE", "0").strip().lower()
    not in {"0", "off", "false", "no", ""}
)

# 2026-12-02 user ruling (「彻底停掉篮子编译」):
# Basket lane is retired; active live lanes (Proper, Fade, Consensus,
# ObsVsFcShift, TailShort, CopyFollow, PairMaker) run independently on
# materialized P0/P1 + official WS market evidence.  ``PM_BASKET_COMPILE=1``
# is retained only for explicit offline/unit-test harnesses.
BASKET_COMPILE_ENABLED = (
    os.environ.get("PM_BASKET_COMPILE", "0").strip().lower()
    not in {"0", "off", "false", "no", ""}
)


# Checkpoints between the cycle's long stages (user, 2026-09-19: 「极限压低信息
# 到来到bayes概率更新的延迟」).  The head pass waits for the next cycle, and a
# cycle is ~200s; a report or TAF that lands during one waited up to that long.
# Right before the decision loop the two passes run again for what landed
# since, and only for it -- so decisions price the freshest update:
# P1 for the stations with new reports and the scopes a new P0-M re-rooted,
# P0-M only once the chain has settled the roots (before it, a P0-M pass is
# the chain's own re-root work done twice: measured on the first deploy, a
# checkpoint right after the P0 replay compile took 340s of a 1250s cycle).
# One checkpoint, not more: each pass that has a new report pays the report
# identity pass (~20s, a subprocess) before its P1, and two checkpoints
# stretched the cycle from ~200s to 230-265s, slowing every other stage.
# Nothing new costs one file hash and one indexed read.  ``PM_FAST_LANE_
# CHECKPOINTS=0`` keeps only the head pass.
# User ruling 2026-10-22 「zuuu最高优先级」「提高zuuu生产的优先级」: the
# stations named here lead every per-scope ordering of the production cycle
# -- the decision loop, the forward P0 pass and the resident evidence
# rotation -- ahead of everything else, held positions included.  The
# decision loop walked station-days in ICAO order, so ZUUU was always the
# last scope compiled: the first to lose its quote lease and the first cut
# when a long cycle ends partial (2026-10-21, ZUUU's last decision 09:5xZ
# while partial cycles kept deciding the head of the alphabet).  Ordering
# only: every scope is still visited exactly once.  ``PM_PRIORITY_STATIONS=``
# (empty) restores the previous order.
PRIORITY_STATIONS: frozenset[str] = frozenset(
    token.strip().upper()
    for token in os.environ.get("PM_PRIORITY_STATIONS", "ZUUU").split(",")
    if token.strip()
)


def _priority_station(station_id: Any) -> bool:
    return str(station_id or "").strip().upper() in PRIORITY_STATIONS




FAST_LANE_CHECKPOINTS_ENABLED = (
    os.environ.get("PM_FAST_LANE_CHECKPOINTS", "1").strip().lower()
    not in {"0", "off", "false", "no", ""}
)
# Charter 165 (2026-09-20): between the head and the pre-decision checkpoint
# a report waits through stages of 60-150s -- measured 2026-09-18..20 on 1,736
# reports, commit-to-P1 ran a 3.1 minute median with two P1 opportunities per
# ~6 minute cycle.  ``_fast_lane_checkpoint_if_due`` re-arms the checkpoint at
# the heavy stage boundaries and inside the decision loop, at most once per
# this many seconds.  Each check is a watermark read; the pass itself runs
# only for the stations with reports past the covered mark.
FAST_LANE_CHECKPOINT_MIN_INTERVAL_SEC = float(
    os.environ.get("PM_FAST_LANE_CHECKPOINT_INTERVAL_SEC", "").strip() or 45.0
)
#: Charter 257 补记三 (user ruling 2026-10-09 「提高跟单线的权重！加一个快速读取通道」):
#: the copy-follow lane at the cycle's checkpoints too -- at most every
#: COPY_FOLLOW_CHECK_INTERVAL_SEC when the fast feed brought a fill not seen
#: before, and at least every COPY_FOLLOW_IDLE_RECHECK_SEC otherwise (a take
#: whose ask was over the cap may come under it inside its window).
COPY_FOLLOW_CHECK_INTERVAL_SEC = 20.0
COPY_FOLLOW_IDLE_RECHECK_SEC = 120.0
#: ... and never more often than the last pass took.  Measured on the first
#: cycle that ran the re-armed checkpoints (2026-09-20T12:09:53Z): six of
#: them cost 403s of a 1366s cycle, one of them 242s on its own, against a
#: charter-165 acceptance of "no more than one extra batch of P1 (30-50s)".
#: A pass that costs 30 to 240 seconds cannot be re-armed every 45: the
#: interval has to scale with what the work actually costs, or the cycle
#: becomes mostly checkpoints and every OTHER stage -- including the
#: decision loop the freshness was for -- arrives later than before.
#:
#: So the wait is ``max(interval, how long the last pass took)``, measured
#: from when that pass ENDED.  At worst the lane spends half the wall clock
#: on checkpoints; when a pass is cheap, the interval governs and the P1
#: still lands within a minute of its report.
FAST_LANE_CHECKPOINT_DUTY_CYCLE = True
# How much of one cycle the mid-cycle checkpoints may take between them.
#
# The duty cycle above spaces the passes; it does not bound their sum.  On
# the first two cycles after the 2026-09-21 05:44Z restart the passes took
# 116s and 123s of 863s and 606s -- 70s for one pass after the regime stage
# -- because each one that found a new report ran the identity script and P1
# on a machine deep in swap.  In an ordinary cycle the sum is 11s (median,
# 2026-09-19).  So the checkpoints that are optional (``_if_due``) stop once
# the cycle has spent this much on them; the head of the cycle and the pass
# right before decisions are not optional and are not counted against it.  A
# report that lands after the budget is spent waits for that last pass or
# the next head, which is the behaviour before charter 165.
FAST_LANE_CHECKPOINT_CYCLE_BUDGET_SEC = float(
    os.environ.get("PM_FAST_LANE_CHECKPOINT_CYCLE_BUDGET_SEC", "").strip()
    or 90.0
)
# Charter 195 (一): a model run captured mid-cycle is compiled into P0 at the
# next fast-lane checkpoint instead of waiting for the next cycle's replay
# compile.  Measured 2026-09-14..21: capture finished -> P0 committed ran a
# 5-10 minute median, almost all of it the wait for the next cycle to reach
# ``native_p0_replay_compile``.  The checkpoint compiles only the official
# packets whose snapshot changed since the replay compile covered the inbox,
# then P0 -> P0-M -> P1 for the scopes they re-rooted, in the chain's order.
# "0" restores the pre-charter behaviour exactly (the replay compile is
# untouched either way).
FAST_LANE_NWP_P0_ENABLED = (
    os.environ.get("PM_FAST_LANE_NWP_P0", "1").strip().lower()
    not in {"0", "off", "false", "no", ""}
)
# The regime stage reads only the fresh scopes it still owes a read
# (``_regime_scopes_owed``).  "0": every fresh scope, every cycle.
REGIME_STAGE_INCREMENTAL = (
    os.environ.get("PM_REGIME_STAGE_INCREMENTAL", "1").strip().lower()
    not in {"0", "off", "false", "no"}
)


def _official_inbox_watermark(path: Any) -> tuple[int, str] | None:
    """``(size, sha256)`` of the official-native inbox bytes.

    Content, not modification time: the capture merge rewrites the file on
    passes that brought nothing new, so an mtime watermark would move on
    rounds that landed nothing.  A few MB hash in milliseconds.
    """

    try:
        data = Path(path).read_bytes()
    except (OSError, TypeError):
        return None
    return (len(data), hashlib.sha256(data).hexdigest())












def _native_forward_packet_is_stale(
    packet: Mapping[str, Any],
    *,
    as_of_utc: str,
    seated_system_ids: Sequence[str] | None = None,
) -> bool:
    """Whether the compiler would reject this packet for age.

    Mirrors the compiler's own window against the same evidence clock, so the
    probe and the compile agree on what is usable.  An unreadable or missing
    timestamp is not called stale here: the compiler owns that judgement and
    rejects it with a precise reason, which is more useful than this quietly
    deciding to re-download.

    ``seated_system_ids`` are the systems the station-day's latest P0 actually
    weighted.  The compiler's window runs from the newest receipt among those
    (``seated_evidence_received_at``), not from the packet's own clock, which
    is the newest receipt of any archive in it; a probe still reading the
    packet clock would call a packet fresh that the compiler refuses, and the
    scope would take the reuse path and never ask for the re-read that could
    renew it.  Measured 2026-09-06..12: 94% of the forward-day time the
    seated clock would have lost was time in which those systems' archives
    were re-read later the same day.  Without the seat set -- no committed P0
    yet, or a seated system missing from this packet -- the packet clock is
    all there is, and it is what the compiler's first guard reads too.

    The threshold is the compiler's: stale once less than a usable window is
    left, not only once the whole window has elapsed.
    """

    evidence = None
    if seated_system_ids:
        evidence = seated_evidence_received_at(
            packet.get("archive_query_at_utc_by_system"),
            seated_system_ids=list(seated_system_ids),
        )
    try:
        decision = datetime.fromisoformat(as_of_utc.replace("Z", "+00:00"))
        if evidence is None:
            captured_at = str(packet.get("received_at_utc") or "").strip()
            if not captured_at:
                return False
            evidence = datetime.fromisoformat(
                captured_at.replace("Z", "+00:00")
            )
    except (TypeError, ValueError):
        return False
    if evidence.tzinfo is None or decision.tzinfo is None:
        return False
    age_seconds = (
        decision.astimezone(timezone.utc) - evidence.astimezone(timezone.utc)
    ).total_seconds()
    return (
        NATIVE_P0_COMPILE_FRESH_SECONDS - age_seconds
        < MIN_USABLE_FRESHNESS_SECONDS
    )


def _official_inbox_packets_all_stale(
    inbox_path: Path,
    *,
    event_date: str,
    as_of_utc: str,
    station_id: str | None = None,
    seated_system_ids: Sequence[str] | None = None,
) -> bool:
    """Whether the day's official packets need re-reading before they serve.

    True only on a positive reading: the inbox has packets for the day and
    the compiler would refuse each of them for age.  No inbox, or no packet
    for the day, is not "stale" -- it is the held-run guard's ordinary case,
    and re-downloading on it would undo what that guard exists for.

    Also true when the station asking has a packet the compiler would refuse
    on its own seated clock.  Packets of one day share their archives, so
    under the packet clock they aged out together and "every one" and "the
    one asking" were the same question.  Under the seated clock they are not:
    ICON and GEM are re-read on their own lead contracts, and a station whose
    blend is those two can be unusable while its neighbours on ECMWF and GEFS
    are not.  Waiting for every packet left it dark until the others aged out
    too -- ICON+GEM was the blend in 15,815 of the 21,191 five-minute samples
    the seated clock would have lost, 2026-09-06..12.  The capture reuses archives still inside their own window,
    so asking for it re-reads only what has actually aged.
    """

    if not inbox_path.is_file():
        return False
    try:
        root = load_verified_file_cached(
            inbox_path, load_bounded_json, namespace="bounded_json"
        )
    except Exception:  # noqa: BLE001 -- the compiler names an unreadable inbox
        return False
    packets = root.get("packets") if isinstance(root, Mapping) else root
    if not isinstance(packets, list):
        return False
    same_day = [
        packet for packet in packets
        if isinstance(packet, Mapping)
        and str(packet.get("event_date") or "") == str(event_date)
    ]
    if not same_day:
        return False
    if all(
        _native_forward_packet_is_stale(packet, as_of_utc=as_of_utc)
        for packet in same_day
    ):
        return True
    station = str(station_id or "").strip().upper()
    if not station or not seated_system_ids:
        return False
    return any(
        str(packet.get("station_id") or "").strip().upper() == station
        and _native_forward_packet_is_stale(
            packet,
            as_of_utc=as_of_utc,
            seated_system_ids=seated_system_ids,
        )
        for packet in same_day
    )


def _is_republisher_daily_quota_exhausted(exc: BaseException) -> bool:
    """Whether this failure means the republisher is spent for the UTC day.

    A per-request 429 is transient and worth retrying on the next scope; a
    daily cap is not, and re-asking once per scope for the rest of the day is
    both pointless and rude to the provider.  Matched on the provider's own
    wording because the transport surfaces it verbatim and the two cases share
    a status code.
    """

    text = f"{exc}"
    return (
        "open_meteo_ensemble_rate_limited" in text
        and "daily api request limit exceeded" in text.lower()
    )


def _event_date_or_none(value: str) -> date | None:
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        return None


# The same two families as ``REQUIRED_CAPTURE_FAMILIES``, in the packet's
# own vocabulary.
REQUIRED_PACKET_SYSTEMS = ("NOAA_GEFS_05", "ECMWF_IFS_ENS_OPEN_PF50")


def _native_packet_run_init(packet: Mapping[str, Any]) -> datetime | None:
    """The run this packet's members came from, or None if it does not say.

    A packet that names no run is treated as unjudgeable, not as superseded
    -- that keeps an unreadable field from forcing a download.  A mixed
    packet is judged by the slower of its two required systems, for the
    reason given below; a packet naming neither falls back to its newest.
    """

    raw = packet.get("run_init_utc_by_system")
    if not isinstance(raw, Mapping) or not raw:
        return None
    parsed: dict[str, datetime] = {}
    for system_id, value in raw.items():
        try:
            parsed[str(system_id)] = datetime.fromisoformat(
                str(value).replace("Z", "+00:00")
            ).astimezone(timezone.utc)
        except (TypeError, ValueError):
            return None
    if not parsed:
        return None
    # The two required families answer the rung; the packet has advanced
    # only as far as the slower of them.  Judged by the freshest system, a
    # packet of GEFS 12Z over ECMWF 00Z read as "already on 12Z": the probe
    # reused it while ECMWF -- 51 of the members -- sat on a run six hours
    # older than the one published, and the merge would have preferred it
    # over a fresh capture that carried ECMWF 06Z.  2026-09-03T16:09Z,
    # twenty-nine 2026-09-04 scopes.  Same rule as the capture side's
    # ``_served_run_init_utc``; the two vocabularies name the same families.
    required = [
        parsed[system_id]
        for system_id in REQUIRED_PACKET_SYSTEMS
        if system_id in parsed
    ]
    return min(required) if required else max(parsed.values())


def _resident_open_event_dates(
    path: Path,
    *,
    as_of_utc: str | None = None,
) -> tuple[str, ...]:
    """Return the current open station-day dates from the resident WS handoff.

    The forward NWP inbox is intentionally append-only and may retain several
    observational dates.  A production cycle must therefore get its event-day
    scope from the resident market handoff, not from whichever dates happen to
    be present in that inbox.  This helper is deliberately conservative: a
    missing or malformed handoff yields no dates and lets the normal
    downstream fail-closed gates report the actual blocker.  Every open date a
    well-formed handoff names is returned; the result is reported, never used
    to narrow scope (see the note at the end).

    ``event_day_state`` inside the handoff is frozen at write time, so a stale
    manifest keeps advertising a day that closed long ago.  That is not a
    harmless staleness: the inferred date becomes the NWP capture event-date
    allowlist, every registry scope is filtered out, capture fail-closes, and
    without new model data there is no new P0, no new envelope, and no new
    manifest -- the handoff can never refresh itself.  Dates that are already
    closed in every timezone on earth are therefore dropped here regardless of
    what the snapshot claims, which lets the scope fall back to live registry
    discovery instead of deadlocking on a frozen date.
    """

    if not path.is_file():
        return ()
    try:
        root = load_bounded_json(path)
    except Exception:
        return ()
    if not isinstance(root, Mapping):
        return ()
    schema = str(root.get("schema") or "").strip()
    dates: set[str] = set()
    if schema == MULTI_SCOPE_WS_MANIFEST_SCHEMA:
        summaries = root.get("scopes")
        if not isinstance(summaries, list):
            return ()
        for summary in summaries:
            if not isinstance(summary, Mapping):
                continue
            if str(summary.get("event_day_state") or "").strip() != "open":
                continue
            event_date = str(summary.get("event_date") or "").strip()
            if event_date:
                dates.add(event_date)
    else:
        # Legacy resident handoffs carry one explicit target date.
        event_date = str(root.get("target_local_date") or "").strip()
        if event_date and str(root.get("event_day_state") or "open").strip() == "open":
            dates.add(event_date)
    # UTC offsets span UTC-12..UTC+14, so an event day is certainly over once
    # the clock is more than one day past it.  This needs no per-station
    # timezone -- which the handoff summaries do not carry anyway -- and only
    # ever discards dates, never invents one.
    reference = _utc_date(as_of_utc) if as_of_utc else datetime.now(timezone.utc).date()
    horizon = reference - timedelta(days=1)
    dates = {
        event_date
        for event_date in dates
        if _event_date_or_none(event_date) is None
        or _event_date_or_none(event_date) >= horizon
    }
    # Reported, never used to narrow scope.  The manifest lists scopes that
    # already have a probability, so it can only ever name dates the pipeline
    # has already processed.  Every version of "drop the manifest's date when
    # it looks stale" has been a special case that the next stale date walked
    # around: first "closed everywhere on earth", which is a day too late, then
    # "earlier than today", which does nothing when the frozen date *is* today
    # -- observed on 2026-08-08, where a manifest naming only that day held
    # capture to 16 stations while the registry already carried 45 for
    # 2026-08-09.
    #
    # The loop closes because a day with no P0 never appears in the manifest,
    # never enters the capture allowlist, never gets model data, and so never
    # gets a P0.  No filter on the manifest can open it, because the manifest
    # is downstream of the thing it would be gating.  Live registry discovery
    # is upstream and already bounded, so it owns the scope.
    return tuple(sorted(dates))


def _live_order_number(value: Any) -> float | None:
    """The venue sends sizes and prices as strings; unreadable is None."""

    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _recovered_post_ack_for_intent(
    conn: sqlite3.Connection,
    *,
    open_orders: list[Any],
    rival: int,
    intent_id: str,
    token_id: str,
    requested_size: float,
    limit_price: float,
    order_action: str,
    idempotency_key: str,
    as_of_utc: str,
) -> dict[str, Any]:
    """The handle an UNKNOWN_POST never got, when one order is the only one.

    An intent whose POST timed out carries no exchange order id, and
    the id is the handle both the lookup and the cancel need.  Without
    it the order is live on the exchange and invisible to every lane
    here -- it is not the resting lane's business (that lane selects on
    a non-empty id), and it was not this one's either.

    This is not a guess and must not become one.  The id is adopted
    only when nothing else on the books could account for the order:

    * the enumeration for this token, already known COMPLETE, holds
      exactly ONE live order.  Two live orders and a matching price no
      longer names which;
    * this intent is the only unresolved claimant on the token
      (``rival`` is zero), the same test the position branch applies;
    * this intent has no exchange order id yet, so nothing is being
      overwritten -- an intent that has one is already the resting
      lane's and is left alone;
    * no reconciliation row anywhere already carries that id, so the
      order is not another intent's, resolved or not; and
    * side, limit price and ORIGINAL size all match the intent.
      Original size, not remaining: a partly filled order still asked
      for what the intent asked for.

    Any one of those failing returns no event and says which, because
    an intent left unresolved with a reason is a smaller failure than
    an order credited to the wrong intent.

    The event written is POST_ACK and nothing more.  It claims only that
    the order was posted and is the exchange's, which is what the
    enumeration says; it claims no fill, and the ledger does not let it
    pretend otherwise -- ``record_order_event`` deliberately leaves a
    reconciliation that was ``unknown`` still ``unknown``, because an ack
    says nothing about what the order did.  What lands is the handle.

    That is enough: ``load_resting_maker_intents`` selects on the handle
    and admits ``unknown`` alongside ``pending``, so the order becomes the
    resting lane's business in the sense that lane can act on -- ask the
    exchange about it, record the fill, or cancel it.  The ambiguity is
    cleared by the answer, which is the only thing that can clear it.
    """

    out: dict[str, Any] = {"event": None}
    if len(open_orders) != 1:
        return {**out, "reason": f"live_orders_on_token:{len(open_orders)}"}
    if rival:
        return {**out, "reason": f"rival_unresolved_intents:{rival}"}
    row = open_orders[0]
    if not isinstance(row, Mapping):
        return {**out, "reason": "live_order_unreadable"}
    order_id = str(row.get("id") or row.get("orderID") or "").strip()
    if not order_id:
        return {**out, "reason": "live_order_without_id"}
    try:
        mine = conn.execute(
            "SELECT COALESCE(exchange_order_id,'')"
            " FROM basket_target_order_reconciliations"
            " WHERE order_intent_id=?",
            (intent_id,),
        ).fetchone()
        claimed = int(conn.execute(
            "SELECT COUNT(*) FROM basket_target_order_reconciliations"
            " WHERE exchange_order_id=?",
            (order_id,),
        ).fetchone()[0] or 0)
    except sqlite3.Error as exc:
        return {"failure": f"{type(exc).__name__}:{exc}"}
    if mine is not None and str(mine[0] or "").strip():
        return {**out, "reason": "intent_already_has_an_id"}
    if claimed:
        return {**out, "reason": "order_id_already_claimed"}
    if str(row.get("side") or "").strip().upper() != str(
        order_action or ""
    ).strip().upper():
        return {**out, "reason": f"side_mismatch:{row.get('side')!r}"}
    price = _live_order_number(row.get("price"))
    size = _live_order_number(row.get("original_size"))
    if price is None or size is None:
        return {**out, "reason": "live_order_price_or_size_unreadable"}
    if abs(price - float(limit_price or 0.0)) > 1e-6:
        return {**out, "reason": f"price_mismatch:{price}"}
    if abs(size - float(requested_size or 0.0)) > VENUE_SHARE_QUANTUM:
        return {**out, "reason": f"size_mismatch:{size}"}
    # Stamped with the VENUE's creation time, not this pass's clock.  The
    # next reader of a POST_ACK is the reprice rule, which measures how
    # long the rung has been sitting from exactly this field; stamping it
    # "now" would tell that rule an order resting since yesterday had just
    # been posted, and the rule would give it a full dwell all over again.
    # The exchange is the authority on when it created the order.
    created = _live_order_number(row.get("created_at"))
    posted_at = as_of_utc
    if created and created > 0:
        # A stamp after this pass is not a creation time -- it is a unit
        # error (milliseconds read as seconds lands tens of millennia out,
        # far enough that ``fromtimestamp`` itself refuses) or a skewed
        # clock.  Taking it would make dwell negative, which clamps to
        # zero, which reads as "just posted" on every pass forever.  Fall
        # back to this pass's clock and say in the payload which was used.
        try:
            stamp = datetime.fromtimestamp(created, timezone.utc)
            asked = datetime.fromisoformat(
                str(as_of_utc).replace("Z", "+00:00")
            )
        except (OSError, OverflowError, ValueError):
            stamp = asked = None
        if stamp is not None and asked is not None and stamp <= asked:
            posted_at = stamp.isoformat(
                timespec="seconds",
            ).replace("+00:00", "Z")
    return {"event": {
        "event_type": "POST_ACK",
        "exchange_order_id": order_id,
        "observed_at": posted_at,
        "matched_size": 0.0,
        "matched_notional_usdc": 0.0,
        "event_payload": {
            "idempotency_key": idempotency_key,
            "exchange_status": str(row.get("status") or ""),
            "recovered_by": "intent_reconcile_sole_live_order",
            "token_id": token_id,
            "live_orders_on_token": 1,
            "rival_unresolved_intents": 0,
            "open_order_enumeration_complete": True,
            "matched_side": str(row.get("side") or ""),
            "matched_price": price,
            "matched_original_size": size,
            # What the venue says is already filled.  Not recorded as a
            # fill here -- POST_ACK carries none -- but written down so
            # the resting lane's first sync can be checked against what
            # was true when the handle was adopted.
            "venue_size_matched": row.get("size_matched"),
            "venue_created_at": row.get("created_at"),
            "observed_at_source": (
                "venue_created_at" if posted_at != as_of_utc else "as_of_utc"
            ),
            "recovered_at": as_of_utc,
        },
    }}



def resting_dead_buckets(
    registry_conn: sqlite3.Connection,
    *,
    station_id: str,
    event_date: str,
    running_high: float | None,
) -> tuple[tuple[str, ...], float | None]:
    """Charter 135 (二): the buckets a resting buy may no longer stand on.

    Charter 125's predicate on the same running high the selection floor
    reads, over the bucket edges the scope's latest registry snapshot
    states -- the one source of bucket widths (charter 53).  ``((), None)``
    when the floor is switched off, the day has no formal observation yet,
    or the ladder cannot be read: no cancel on a fact nobody could state.

    One reader for the worker's resting pass and the paper ledger (user
    ruling 2026-09-24: 「账本对齐」); each hands in the running high it read
    (``observed_running_high_c``).
    """

    if not observed_high_floor_enabled() or running_high is None:
        return (), None
    latest = registry_conn.execute(
        "SELECT snapshot_sha256 FROM basket_target_market_registry"
        " WHERE station_id=? AND event_date=?"
        " ORDER BY refreshed_at DESC LIMIT 1",
        (station_id, event_date),
    ).fetchone()
    if latest is None:
        return (), running_high
    rows = [
        {
            "station_id": str(row[0]),
            "event_date": str(row[1]),
            "settlement_unit": str(row[2] or ""),
            "outcome": str(row[3]),
            "registry_json": row[4],
        }
        for row in registry_conn.execute(
            "SELECT station_id,event_date,settlement_unit,outcome,"
            " registry_json FROM basket_target_market_registry"
            " WHERE snapshot_sha256=? AND station_id=? AND event_date=?",
            (latest[0], station_id, event_date),
        ).fetchall()
    ]
    from .p0_producer import (  # noqa: PLC0415
        bucket_intervals_from_registry_rows,
    )

    try:
        intervals = bucket_intervals_from_registry_rows(rows)
    except ContractError:
        return (), running_high
    ordered = sorted(
        intervals,
        key=lambda bucket: (
            float("-inf") if intervals[bucket][0] is None
            else float(intervals[bucket][0])
        ),
    )
    dead = dead_buckets_for_upper_bounds(
        ordered_buckets=ordered,
        upper_bounds={
            bucket: (
                float("inf") if intervals[bucket][1] is None
                else float(intervals[bucket][1])
            )
            for bucket in ordered
        },
        running_high_c=running_high,
    )
    return tuple(dead), running_high


def run_script_group_bounded(
    command: Sequence[str],
    *,
    cwd: str,
    timeout: float,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess:
    """Run a shell script whose deadline binds every process it starts.

    ``subprocess.run(timeout=)`` kills only the child.  A bash script's own
    children -- the Python steps of ``pr12_awc_observation_sweep.sh`` -- are
    left running, orphaned, holding the captured stdout and stderr pipes, and
    the ``communicate()`` that follows the kill waits for those pipes to
    close: the deadline returns only when the orphan finishes.  Measured
    2026-09-24: the observation-identity pass's 240 s deadline held the
    production cycle 19 minutes and more while an orphaned
    ``build_pr12_awc_observation_contract.py`` scanned archive.db on a
    contended disk, and no basket decision was written from 14:11Z.

    So the script runs as the leader of its own session and the whole group
    is killed at the deadline; ``TimeoutExpired`` is raised as before.
    """

    proc = subprocess.Popen(
        list(command),
        cwd=cwd,
        env=None if env is None else dict(env),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.communicate()
        raise
    return subprocess.CompletedProcess(
        proc.args, proc.returncode, stdout, stderr,
    )


def station_edge_from_plan(
    compiled: Mapping[str, Any],
    *,
    station_id: str,
    minimum_clip_usdc: float,
) -> dict[str, Any] | None:
    """What a dollar bought one station, from one compiled forward plan.

    The allocator's edge row, pure: the worker reads the station's last
    committed preselection, the paper ledger its own (user ruling
    2026-09-24: 「账本对齐」).  None when the plan bought nothing to judge.
    """

    plan = compiled.get("plan") or {}
    solution = plan.get("target_solution") or {}
    # Charter 130 (amending 84 (七)): the dollar is judged on the
    # belief the seat was judged on -- the seated window's deflated
    # partition -- not the raw envelope.  The gates read lambda(a)*p;
    # an allocator reading p would fund a station the gate refuses.
    probabilities = (
        (plan.get("basket_support_selection") or {}).get("seated") or {}
    ).get("window_probabilities") or {}
    support = plan.get("final_support") or []
    # What a dollar bought is the *increment* the plan decided --
    # its gap rows and their cost -- not the whole inventory
    # re-judged at today's prices with its sunk cost.  Read whole,
    # a completion (charter 84) looks like a losing basket: ZGSZ
    # 2026-09-06 held 30°C and 31°C bought at 0.25 and 0.43, its
    # 12:51Z plan completed 32°C for 0.95, and the whole-basket
    # reading (payout 5 a rung against 4.35 sunk-plus-new, in-window
    # mass 0.77) came out at -0.51 -- so the allocator gave the
    # station a zero quota, the next compile had zero capital, and
    # the completion it had just seated could not be offered again.
    # For a fresh basket the increment is the whole basket, and the
    # reading is unchanged.
    gap = {
        str(bucket) for bucket in (plan.get("execution_gap_support") or [])
    }
    shares = {}
    for row in plan.get("targets") or ():
        if not isinstance(row, Mapping):
            continue
        bucket = str(row.get("bucket") or "")
        quantity = float(row.get("delta_shares") or 0.0)
        if bucket and quantity > 0.0 and (not gap or bucket in gap):
            shares[bucket] = quantity
    cost = float(plan.get("total_delta_notional_usdc") or 0.0)
    if cost <= 0.0:
        cost = sum(
            float(row.get("delta_shares") or 0.0)
            * float(row.get("candidate_price") or 0.0)
            for row in (plan.get("targets") or ())
            if isinstance(row, Mapping)
            and str(row.get("bucket") or "") in shares
        )
    if not shares or not probabilities or not support or cost <= 0.0:
        return None
    scenario = {
        bucket: float(shares.get(bucket) or 0.0) - cost
        for bucket in probabilities
    }
    mean = sum(
        float(probabilities[bucket]) * value
        for bucket, value in scenario.items()
    )
    variance = sum(
        float(probabilities[bucket]) * (value - mean) ** 2
        for bucket, value in scenario.items()
    )
    return {
        "station_id": station_id,
        "edge_per_usdc": mean / cost,
        "sigma_per_usdc": (variance ** 0.5) / cost,
        "minimum_basket_usdc": minimum_clip_usdc * len(support),
    }


def portfolio_quota_from(
    *,
    stations: Sequence[str],
    inventory: Mapping[str, Any],
    edges_for: Callable[[], list[dict[str, Any]]],
    blocks_by_station: Mapping[str, str],
    policy: Mapping[str, Any],
) -> tuple[dict[str, float], dict[str, Any] | None]:
    """The forward loop's per-station quota from one book, pure.

    A breached Tier-1 bound gives every asked station nothing; no edge
    evidence or no bankroll gives no split (the caller plans those stations
    at the flat budget); otherwise the allocator splits the budget-capped
    bankroll.  ``edges_for`` is asked only when a split is possible.  The
    worker hands in the real account's inventory, the paper ledger its own
    (user ruling 2026-09-24: 「账本对齐」).  The allocation carries the edge
    rows it split on under ``_edges``.
    """

    if not inventory["new_intents_allowed"]:
        return {station: 0.0 for station in stations}, None
    # Charter 141: the bankroll is the account the inventory read
    # (budget-capped), never the pool counter.
    bankroll = float(inventory["bankroll_usdc"])
    edges = edges_for()
    if not edges or bankroll <= 0.0:
        return {}, None
    allocation = allocate_portfolio_quota(
        station_edges=edges,
        blocks_by_station=blocks_by_station,
        bankroll_usdc=bankroll,
        risk_fraction=float(policy["portfolio_risk_fraction"]),
        station_cap_fraction=float(policy["station_cap_fraction"]),
    )
    return dict(allocation["quota_usdc_by_station"]), {**allocation, "_edges": edges}


_STATION_UNIQUE_SETTLEMENT_UNIT_CACHE: dict[tuple[str, str], str] = {}


def _registry_scope_settlement_units(
    ssot_conn: sqlite3.Connection,
    *,
    station_id: str,
    event_date: str,
) -> set[str]:
    """Resolve non-empty settlement_unit values for (station_id, event_date).

    ``basket_target_market_registry_scope_idx(station_id, event_date)`` does
    not cover ``settlement_unit``, so scanning a 13.8 GiB table 160x/cycle
    cost 25-33s/cycle.  ``basket_target_market_registry_unit_idx(station_id,
    settlement_unit)`` IS a covering index: if a station carries a single
    distinct non-empty unit across the covering index, every event_date of
    that station has that exact unit (exact mathematical equivalence); only
    a multi-unit or empty station falls back to the per-event_date scan.
    """
    st_key = str(station_id or "").strip()
    db_file = ""
    try:
        for row in ssot_conn.execute("PRAGMA database_list"):
            if str(row[1]) == "main":
                db_file = str(row[2] or "")
                break
    except sqlite3.Error:
        db_file = ""
    if db_file and st_key:
        cached = _STATION_UNIQUE_SETTLEMENT_UNIT_CACHE.get((db_file, st_key))
        if cached:
            return {cached}
    try:
        # Covering-index lookup on (station_id, settlement_unit).
        station_units = {
            str(r[0]).strip().upper()
            for r in ssot_conn.execute(
                "SELECT DISTINCT settlement_unit"
                " FROM basket_target_market_registry"
                " WHERE station_id=? AND settlement_unit IS NOT NULL"
                "   AND settlement_unit<>'' LIMIT 4",
                (station_id,),
            ).fetchall()
            if str(r[0] or "").strip()
        }
        if len(station_units) == 1:
            unit = next(iter(station_units))
            if db_file and st_key:
                if len(_STATION_UNIQUE_SETTLEMENT_UNIT_CACHE) >= 2048:
                    _STATION_UNIQUE_SETTLEMENT_UNIT_CACHE.clear()
                _STATION_UNIQUE_SETTLEMENT_UNIT_CACHE[(db_file, st_key)] = unit
            return {unit}
    except sqlite3.Error:
        pass
    try:
        unit_rows = ssot_conn.execute(
            "SELECT DISTINCT UPPER(COALESCE(settlement_unit,''))"
            " FROM basket_target_market_registry"
            " WHERE station_id=? AND event_date=?"
            "   AND COALESCE(settlement_unit,'')<>'' LIMIT 4",
            (station_id, event_date),
        ).fetchall()
        return {
            str(r[0]).strip().upper()
            for r in unit_rows
            if str(r[0] or "").strip()
        }
    except sqlite3.Error:
        return set()


def observed_running_high_c(
    ssot_conn: sqlite3.Connection,
    canonical_source_conn: sqlite3.Connection | None,
    *,
    station_id: str,
    event_date: str,
    as_of_utc: str,
) -> float | None:
    """The day's observed running high, or None when it has none yet.

    Charter 61's fact, read once for every stage that needs it rather
    than per stage: the read goes through the same strict canonical
    loader P1 uses -- route gates, as-of, corrections -- never a
    hand-written MAX(), and only FORMAL rows count, because the bound
    is a claim about the METAR series settlement follows.

    Charter 125 gives this a second consumer.  It used to exist only
    inside the P0-M bound below, which is reached only when a TAF
    revision arrives; the selection floor needs the same number on
    every cycle, including the ones where no forecast moved.

    One reader for the worker and the paper ledger (user ruling 2026-09-24:
    「账本对齐」): both hand in the SSOT and the canonical observation store.
    """

    # Charter 178: remembered per scope until the registry could have
    # changed it -- one call per decision compile walked the scope's ~880
    # snapshot rows (145 calls, 36.3s in the first ledger-measured cycle).
    registry_rows = [
        {
            "station_id": str(row[0]),
            "event_date": str(row[1]),
            "settlement_timezone": str(row[2]),
            "source_lane": str(row[3] or ""),
        }
        for row in registry_scope_timezone_lanes(
            ssot_conn,
            station_id=station_id,
            event_date=event_date,
        )
    ]
    if not registry_rows:
        return None
    if canonical_source_conn is None:
        return None
    try:
        observations = load_resident_formal_observations(
            canonical_source_conn,
            registry_rows=registry_rows,
            station_id=station_id,
            event_date=event_date,
            as_of_utc=as_of_utc,
        )
    except ContractError:
        return None
    units: set[str] = set()
    if ssot_conn is not None:
        units = _registry_scope_settlement_units(
            ssot_conn,
            station_id=station_id,
            event_date=event_date,
        )
    if units:
        is_f_market = any(u in {"F", "FAHRENHEIT"} for u in units)
    else:
        is_f_market = False
        try:
            from . import settlement_basis  # noqa: PLC0415

            cfg_doc = json.loads(
                settlement_basis.CONFIG_PATH.read_text(encoding="utf-8")
            )
            cities = (
                (cfg_doc.get("settlement_source_contract") or {}).get("cities")
                or {}
            )
            st_upper = str(station_id or "").strip().upper()
            for entry in cities.values():
                if not isinstance(entry, Mapping):
                    continue
                prev = entry.get("previous_station")
                prev_st = (
                    str(prev.get("station_id") or "").strip().upper()
                    if isinstance(prev, Mapping)
                    else ""
                )
                if (
                    str(entry.get("station_id") or "").strip().upper() == st_upper
                    or prev_st == st_upper
                ):
                    is_f_market = str(entry.get("unit") or "").strip().upper() in {
                        "F",
                        "FAHRENHEIT",
                    }
                    break
        except (OSError, ValueError, TypeError):
            is_f_market = False
    from .metar_precision import official_temperature_c  # noqa: PLC0415

    highs: list[float] = []
    for item in observations:
        if item.get("reported_temperature_c") is None:
            continue
        # SOFT_PATH carrier rows feed the path state only; a hard bound
        # is a claim about the METAR series settlement follows.
        if str(item.get("evidence_role") or "").upper() != "FORMAL":
            continue
        temp_c = float(item["reported_temperature_c"])
        raw_text = item.get("raw_text")
        if is_f_market and isinstance(raw_text, str) and raw_text.strip():
            _, res_c = official_temperature_c(
                raw_text, whole_degree_c=round(temp_c)
            )
            if res_c >= 0.5:
                temp_c = temp_c - 0.5
        highs.append(temp_c)
    if not highs:
        return None
    return max(highs)


class TargetProductionWorker:
    """Resident target compiler and target-local no-live ledger writer."""

    #: Charter 181(七); set by the resident on its production worker only.
    identity_pass_state_path: Path | None = None

    def __init__(
        self,
        db_path: Path,
        *,
        commit_conn: sqlite3.Connection | None = None,
        commit_error: str | None = None,
        activation_path: Path | None = None,
        market_manifest_path: Path | None = None,
        native_oos_snapshot_path: Path | None = None,
        canonical_source_db_path: Path | None = None,
        taf_inbox_path: Path | None = None,
        p0_inbox_path: Path | None = None,
        nwp_runtime_root: Path | None = None,
        cash_phase_forward_store_path: Path | None = None,
        station_allowlist: Sequence[str] | None = None,
        event_date_allowlist: Sequence[str] | None = None,
    ) -> None:
        self.db_path = resolve_target_database(db_path)
        self.activation_path = Path(
            activation_path
            or os.environ.get("PM_TARGET_ACTIVATION", str(DEFAULT_TARGET_ACTIVATION))
        ).expanduser().resolve()
        self.market_manifest_path = resolve_target_ws_manifest(
            market_manifest_path
            or os.environ.get("PM_TARGET_MARKET_MANIFEST", str(DEFAULT_TARGET_MARKET_MANIFEST))
        )
        self.native_oos_snapshot_path = Path(
            native_oos_snapshot_path
            or os.environ.get(
                "PM_TARGET_NATIVE_OOS_SNAPSHOT_MANIFEST",
                str(DEFAULT_TARGET_NATIVE_OOS_SNAPSHOT_MANIFEST),
            )
        ).expanduser()
        self.native_oos_snapshot: NativeOosSnapshot | Mapping[str, Any] | None = None
        self.native_oos_snapshot_error: str | None = None
        writer_requested = str(
            os.environ.get("PM_TARGET_PRODUCTION_WRITER", "") or ""
        ).strip().lower() in {"1", "true", "yes", "on"}
        production_no_live_runtime = (
            writer_requested
            or str(os.environ.get("PM_TARGET_EXECUTION_MODE", "") or "").strip()
            == PRODUCTION_EXECUTION_MODE
        )
        # A pointer snapshot only speaks for the stations it attests.  This
        # one is a hand-generated audit artifact: it froze 5 of 45 stations on
        # 2026-08-03, and every selection sha has moved since, so it rejected
        # the 40 stations it never covered outright and mis-bound the 5 it
        # did.  Fail-closed is right when the snapshot is the authority; it is
        # not an authority once it has stopped tracking the fleet, and the
        # append-only activation rows it was guarding carry their own OOS gate,
        # authority scope and generation order.  Opt in by path, so a replay
        # can still pin a snapshot deliberately and nothing loads a stale one
        # by default.
        snapshot_requested = bool(
            native_oos_snapshot_path
            or os.environ.get("PM_TARGET_NATIVE_OOS_SNAPSHOT_MANIFEST")
        )
        if production_no_live_runtime and snapshot_requested:
            try:
                self.native_oos_snapshot = load_native_oos_snapshot_manifest(
                    self.native_oos_snapshot_path
                )
            except Exception as exc:
                # Preserve a non-None invalid sentinel so every official
                # compiler attempt fails closed instead of silently falling
                # back to the newest append-only DB activation.
                self.native_oos_snapshot_error = (
                    f"{type(exc).__name__}:{exc}"
                )
                self.native_oos_snapshot = {
                    "schema": "invalid_native_oos_snapshot",
                    "load_error": self.native_oos_snapshot_error,
                }
        # Serialises the read-modify-write of the shared native inbox.  Built
        # here rather than beside the capture pool, because it is not a pool:
        # a Lock starts no threads, so there is nothing to be lazy about, and
        # the laziness is what broke it.  The lock used to be created inside
        # ``if self._official_native_capture_pool is None``, and the Open-Meteo
        # D2 lane creates that same pool without it -- so a generation where
        # D2 captured first found the pool already made, skipped the block,
        # and every native merge afterwards raised
        # ``AttributeError: no attribute '_official_native_capture_merge_lock'``
        # for the life of the process.  Measured 2026-09-01: every native
        # capture MERGE_FAILED from 04:03Z, no P0 envelope was written for
        # 5.3 hours, and because P0 and P0-M have no staleness allowance --
        # only P1 does -- every station-day whose newest envelope was one of
        # them fail-closed on ``latest_stage_stale_fail_closed``: 21 scopes in
        # a single cycle.
        self._official_native_capture_merge_lock = threading.Lock()
        self.conn: sqlite3.Connection | None = None
        self.open_error: str | None = None
        # Which of the two opens was in flight when the last reopen
        # failed: "read_only", "writer", or None if neither has failed.
        self.open_failed_stage: str | None = None
        try:
            self.conn = open_target_read_only(self.db_path)
        except Exception as exc:
            self.open_failed_stage = "read_only"
            self.open_error = f"{type(exc).__name__}:{exc}"
        self.taf_inbox_path = Path(
            taf_inbox_path
            or os.environ.get(
                "PM_TARGET_TAF_INBOX",
                str(DEFAULT_TARGET_TAF_INBOX),
            )
        ).expanduser().resolve()
        self.p0_inbox_path = Path(
            p0_inbox_path
            or os.environ.get(
                "PM_TARGET_P0_INBOX",
                str(DEFAULT_TARGET_P0_INBOX),
            )
        ).expanduser().resolve()
        self.nwp_runtime_root = Path(
            nwp_runtime_root
            or os.environ.get(
                "PM_TARGET_NWP_RUNTIME_ROOT",
                str(DEFAULT_TARGET_NWP_RUNTIME_ROOT),
            )
        ).expanduser().resolve()
        raw_station_allowlist: Sequence[str]
        if station_allowlist is None:
            raw_station_allowlist = tuple(
                value
                for value in str(
                    os.environ.get("PM_TARGET_STATION_ALLOWLIST", "")
                    or ""
                ).split(",")
                if value.strip()
            )
            if (
                not raw_station_allowlist
                and self.db_path == DEFAULT_TARGET_DB.resolve()
            ):
                # Production scope is the frozen canonical 45-station
                # registry.  A station-specific vertical slice must be
                # passed explicitly and can never become the resident
                # default through an empty environment variable.
                raw_station_allowlist = CANONICAL_TARGET_STATIONS
        else:
            raw_station_allowlist = station_allowlist
        self.station_allowlist = tuple(
            sorted(
                {
                    str(value or "").strip().upper()
                    for value in raw_station_allowlist
                    if str(value or "").strip()
                }
            )
        )
        if len(self.station_allowlist) > expected_station_count():
            raise RuntimeError("target_station_allowlist_cap_exceeded")
        raw_event_dates: Sequence[str]
        if event_date_allowlist is None:
            raw_event_dates = tuple(
                value
                for value in str(
                    os.environ.get("PM_TARGET_EVENT_DATE_ALLOWLIST", "")
                    or ""
                ).split(",")
                if value.strip()
            )
        else:
            raw_event_dates = event_date_allowlist
        event_date_scope_source = "explicit" if raw_event_dates else "unconfigured"
        # No manifest-derived fallback.  An unset allowlist means "whatever the
        # live registry says is open", which is what a resident worker should
        # follow; deriving it from the handoff instead pinned the lane to the
        # days that already had a probability and starved every new one.
        if not raw_event_dates and production_no_live_runtime:
            event_date_scope_source = "live_registry_discovery"
            self.manifest_open_event_dates = _resident_open_event_dates(
                self.market_manifest_path
            )
        else:
            self.manifest_open_event_dates = ()
        self.event_date_allowlist = tuple(
            sorted(
                {
                    str(value or "").strip()
                    for value in raw_event_dates
                    if str(value or "").strip()
                }
            )
        )
        if len(self.event_date_allowlist) > 7:
            raise RuntimeError("target_event_date_allowlist_cap_exceeded")
        self.event_date_scope_source = event_date_scope_source
        self.nwp_rotation_state_path = (
            self.nwp_runtime_root / "rotation_state.json"
        )
        # Set here as well as per cycle: a caller that drives one stage
        # directly (every test of this lane does) must not meet an
        # AttributeError inside a try that would file it as a scope blocker.
        self.taf_rotation_state_path = (
            self.nwp_runtime_root / "taf_rotation_state.json"
        )
        self._nwp_rotation_state: dict[str, Any] | None = None
        self._nwp_rotation_state_load_error: str | None = None
        try:
            self._nwp_rotation_state = load_rotation_state(
                self.nwp_rotation_state_path,
                station_ids=self.station_allowlist,
            )
            if self._nwp_rotation_state is not None:
                self._resident_nwp_scope_cursor_by_priority = {
                    int(key): int(value)
                    for key, value in (
                        self._nwp_rotation_state.get(
                            "cursor_by_priority"
                        ) or {}
                    ).items()
                }
        except Exception as exc:
            reason = f"{type(exc).__name__}:{exc}"
            if "nwp_rotation_station_scope_mismatch" in reason:
                # The fleet grew.  The state file pins the station scope it
                # was built for, and on 2026-08-31 a 45-station state met a
                # 48-station fleet and the whole NWP cycle sat down
                # (blocked_fail_closed, every poll) -- for a file whose own
                # writer declares it "scheduler telemetry and a restart hint,
                # not an authorization boundary", and whose write failures
                # deliberately do not block.  Reading it cannot be stricter
                # than writing it: a scope from a smaller fleet is a stale
                # hint, so it is discarded and the first cycle rebuilds it
                # for the fleet that exists, rotation cursor starting over.
                self._nwp_rotation_state = None
                self._nwp_rotation_state_stale_discarded = reason
            else:
                self._nwp_rotation_state_load_error = reason
        self._resident_open_scope_cursor = 0
        self._native_ensemble_scope_cursor = int(
            getattr(
                self,
                "_resident_nwp_scope_cursor_by_priority",
                {},
            ).get(0, 0)
        )
        self.skip_nwp_refresh = str(
            os.environ.get("PM_TARGET_SKIP_NWP_REFRESH", "") or ""
        ).strip().lower() in {"1", "true", "yes", "on"}
        self.cash_phase_forward_store_root = DEFAULT_STORE_ROOT
        self.cash_phase_forward_store_path = resolve_forward_store_path(
            cash_phase_forward_store_path
            or os.environ.get(
                "PM_TARGET_CASH_PHASE_FORWARD_STORE",
                str(DEFAULT_CASH_PHASE_FORWARD_OBSERVATIONS),
            ),
            allowed_root=DEFAULT_STORE_ROOT,
        )
        self.commit_conn = commit_conn
        self.commit_error = commit_error
        self._last_delta_v2_truth_scan_monotonic: float | None = None
        self._last_delta_v2_label_scan_monotonic: float | None = None
        self._delta_v2_label_backlog = False
        # Where the next forward-day sweep starts.  A pass that does not
        # survive to the end of the catalog must not hand the next pass the
        # same head of the alphabet, or the stations behind the truncation
        # point are the same ones every cycle.
        self._forward_p0_rotation_cursor: str = ""
        # The receipt for the book of the most recent refused forward
        # compile.  The refusal leaves by exception, so this is how the
        # sweep's blocked entry learns whether the observation survived it.
        self._forward_market_evidence_last: dict[str, Any] | None = None
        self._delta_v2_truth_fact_cursor = 0
        self._delta_v2_truth_cursor_initialized = False
        self._delta_v2_label_fact_cursor = 0
        self._delta_v2_label_cursor_initialized = False
        self.canonical_source_conn: sqlite3.Connection | None = None
        self.canonical_source_db_path: Path | None = None
        self.canonical_source_error: str | None = None
        if canonical_source_db_path is not None:
            source_path = Path(
                canonical_source_db_path
            ).expanduser().resolve()
            self.canonical_source_db_path = source_path
            try:
                self.canonical_source_conn = sqlite3.connect(
                    f"file:{source_path}?mode=ro",
                    uri=True,
                    timeout=30.0,
                    isolation_level=None,
                    check_same_thread=False,
                )
                self.canonical_source_conn.row_factory = sqlite3.Row
                self.canonical_source_conn.execute(
                    "PRAGMA busy_timeout=30000"
                )
                self.canonical_source_conn.execute(
                    "PRAGMA query_only=ON"
                )
            except Exception as exc:
                self.canonical_source_error = (
                    f"{type(exc).__name__}:{exc}"
                )

    def _target_open_blocker(self) -> str:
        """Name the connection that actually failed to open.

        Both handles are dropped together, so "self.conn is None" alone
        cannot tell a caller which open failed -- and for a year it always
        said read-only.
        """

        detail = self.open_error or "unknown"
        if self.open_failed_stage == "writer":
            return f"target_ssot_writer_open_failed:{detail}"
        return f"target_ssot_read_only_open_failed:{detail}"

    def reopen_target_connections(self) -> None:
        """Rebuild target SSOT handles after a recoverable SQLite I/O fault.

        SQLite marks a connection unusable after some ``SQLITE_IOERR``
        variants.  Keeping that handle resident turns a transient filesystem
        fault into a permanent fail-closed loop even when a fresh connection
        can read and write the same database.  Reopen both target handles as
        one worker-owned unit; canonical truth remains on its independent
        read-only connection.
        """

        for connection in (self.conn, self.commit_conn):
            if connection is None:
                continue
            try:
                connection.close()
            except sqlite3.Error:
                pass
        self.conn = None
        self.commit_conn = None
        self.open_error = None
        self.commit_error = None
        # Both handles or neither: that pairing is deliberate and stays.  What
        # was wrong is which connection the failure got attributed to.  Both
        # opens shared one try and one error slot, so a writer-open failure
        # landed in open_error, both handles were dropped, and the caller --
        # finding self.conn None -- reported
        # "target_ssot_read_only_open_failed:<the writer's error>".  That is
        # how a WAL checkpoint the writer could not take came back as
        # target_ssot_read_only_open_failed:...wal_checkpoint_busy, naming a
        # connection that had opened without complaint and sending the reader
        # to the wrong layer.  Record which open was in flight instead.
        self.open_failed_stage = None
        try:
            stage = "read_only"
            self.conn = open_target_read_only(self.db_path)
            stage = "writer"
            self.commit_conn = open_target_writer_if_enabled(
                self.db_path,
                activation_path=self.activation_path,
            )
            if self.commit_conn is None:
                raise RuntimeError("target_atomic_writer_not_enabled")
        except Exception as exc:
            self.open_failed_stage = stage
            self.open_error = f"{type(exc).__name__}:{exc}"
            self.commit_error = (
                "target_writer_reopen_failed:"
                f"{type(exc).__name__}:{exc}"
            )
            for connection in (self.conn, self.commit_conn):
                if connection is None:
                    continue
                try:
                    connection.close()
                except sqlite3.Error:
                    pass
            self.conn = None
            self.commit_conn = None
            raise

    def _latest_p0_weighted_systems(
        self,
        read_conn: sqlite3.Connection | None,
        *,
        event_date: str,
        as_of_utc: str,
    ) -> dict[str, tuple[str, ...]]:
        """The systems each station's newest P0 for the day weighted.

        What the capture probe needs to read a packet on the compiler's clock
        (``seated_evidence_received_at``) without compiling it.  The newest
        committed P0 is the prediction: when its seated evidence has aged the
        compile fails, no newer P0 is written, and this keeps answering with
        the seat set that needs re-reading until a packet renews it.

        Two narrow reads a day and a cycle: the latest envelope per station
        off the covering scope index, then one lineage field for each.  An
        unreadable store answers nothing, and the probe falls back to the
        packet clock it always had.
        """

        cache = getattr(self, "_p0_weighted_systems_cache", None)
        key = (str(event_date), str(as_of_utc))
        # One cycle's answers, every day it asks about; a new clock clears it.
        if not isinstance(cache, dict) or any(
            cached_as_of != key[1] for _day, cached_as_of in cache
        ):
            cache = {}
            self._p0_weighted_systems_cache = cache
        if key in cache:
            return cache[key]
        answer: dict[str, tuple[str, ...]] = {}
        if read_conn is not None:
            try:
                latest = read_conn.execute(
                    "SELECT station_id, MAX(decision_at_utc), envelope_id "
                    "FROM basket_probability_envelope "
                    "WHERE state='COMMITTED' AND event_date=? AND stage='P0' "
                    "AND decision_at_utc<=? GROUP BY station_id",
                    (str(event_date), str(as_of_utc)),
                ).fetchall()
                for station, _decision, envelope_id in latest:
                    row = read_conn.execute(
                        "SELECT json_extract(lineage_json,"
                        "'$.system_weights_json') "
                        "FROM basket_probability_envelope WHERE envelope_id=?",
                        (envelope_id,),
                    ).fetchone()
                    try:
                        weights = json.loads(str((row or [None])[0] or "{}"))
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(weights, Mapping):
                        continue
                    seated = tuple(sorted(
                        str(system_id)
                        for system_id, weight in weights.items()
                        if isinstance(weight, (int, float))
                        and float(weight) > 1e-9
                    ))
                    if seated:
                        answer[str(station).strip().upper()] = seated
            except sqlite3.Error:
                answer = {}
        cache[key] = answer
        return answer

    def _retry_icon_held_captures(
        self,
        *,
        as_of_utc: str,
        inbox_path: Path,
    ) -> dict[str, str]:
        """Ask again for dates whose last pass lost ICON, off the cursor.

        A capture starts only when the rotation cursor lands on one of the
        date's scopes, and the cursor laps the catalogue in about two hours
        (2.09h achieved on 2026-09-14).  For the families with an archive that
        is only latency.  For ICON it is loss: DWD keeps one run per cycle, the
        fetch fails transiently often enough to matter, and a miss waited a
        whole lap for its retry -- the 2026-09-14 packets went out ECMWF, GEFS
        and ECCC only from 08:43Z while the run sat on DWD all day.  A date
        whose last pass held ICON after ICON's run was out is asked for again
        on the ordinary per-date throttle; the capture itself decides what
        else that pass refreshes.
        """

        pending = getattr(self, "_official_native_icon_retry_dates", None)
        if not pending:
            return {}
        try:
            today = _utc_date(as_of_utc).isoformat()
        except (TypeError, ValueError):
            return {}
        inflight = getattr(self, "_official_native_capture_inflight", None) or {}
        throttle = getattr(self, "_official_native_capture_attempts", None) or {}
        now_mono = time.monotonic()
        outcomes: dict[str, str] = {}
        for event_date in sorted(pending):
            if event_date < today:
                pending.discard(event_date)
                continue
            if not _icon_run_published_for(event_date, as_of_utc=as_of_utc):
                continue
            last_attempt = throttle.get((event_date,))
            if (event_date,) in inflight or (
                last_attempt is not None
                and now_mono - last_attempt < OFFICIAL_NATIVE_CAPTURE_RETRY_SEC
            ):
                continue
            outcome = self._capture_official_native_packet(
                station_id="",
                event_date=event_date,
                as_of_utc=as_of_utc,
                inbox_path=inbox_path,
            )
            outcomes[event_date] = str(outcome.get("state") or "")
        return outcomes

    def _log_capture_attempt(self, row: Mapping[str, Any]) -> None:
        """Charter 195 (二): one JSON line per capture attempt; never raises."""

        try:
            path = self.nwp_runtime_root / CAPTURE_ATTEMPT_LOG_NAME
            line = json.dumps(dict(row), sort_keys=True, ensure_ascii=False, default=str)
            with _CAPTURE_ATTEMPT_LOG_LOCK:
                try:
                    if path.stat().st_size > CAPTURE_ATTEMPT_LOG_MAX_BYTES:
                        os.replace(path, path.with_name(path.name + ".1"))
                except FileNotFoundError:
                    pass
                with path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
        except Exception:  # noqa: BLE001 -- a log line is not worth a capture
            pass

    def _arrival_probe_state(self) -> Mapping[str, Any] | None:
        """The arrival probe's state file, re-read only when it changed."""

        if not ARRIVAL_TRIGGER_ENABLED:
            return None
        root = getattr(self, "nwp_runtime_root", None)
        if root is None:
            return None
        path = Path(root) / nwp_arrival_probe.STATE_FILE_NAME
        try:
            stamp = path.stat().st_mtime_ns
        except OSError:
            return None
        cached = getattr(self, "_arrival_probe_cache", None)
        if isinstance(cached, tuple) and cached[0] == stamp:
            return cached[1]
        state = nwp_arrival_probe.load_state(path)
        self._arrival_probe_cache = (stamp, state)
        return state

    def run_arrival_triggered_captures(self, *, as_of_utc: str) -> dict[str, Any]:
        """Charter 195 (二): start the capture a newly landed run is for.

        Called on the forecast thread (the rotation's own), every forecast
        refresh -- not only on the 10-minute NWP poll.  For each run the probe
        has seen complete for a listed day, once: ECMWF/GEFS start the day's
        pass past its retry floor on the probe-filtered ladder; an ICON/ECCC
        run the main pass reads as its lead's own cycle starts the pass on
        that lead's rung (so held ECMWF/GEFS rungs cannot retire it); any
        other ICON/ECCC cycle is queued on the follow lane (charter 192), and
        once that job is done the day's pass re-reads it for seating.  One
        submission per day per call; the rest wait for the next call.
        """

        boundary = {
            "calls_order_gateway": False,
            "places_orders": False,
            "live_submit_authorized": False,
            "orders_submitted": 0,
        }
        if not ARRIVAL_TRIGGER_ENABLED:
            return {"state": "DISABLED", **boundary}
        state = self._arrival_probe_state()
        try:
            now = datetime.fromisoformat(
                as_of_utc.replace("Z", "+00:00")
            ).astimezone(timezone.utc)
            updated = datetime.fromisoformat(
                str((state or {}).get("updated_at_utc") or "").replace("Z", "+00:00")
            ).astimezone(timezone.utc)
        except ValueError:
            return {"state": "NO_PROBE_STATE", **boundary}
        if abs((now - updated).total_seconds()) > ARRIVAL_PROBE_FRESH_SEC:
            return {"state": "PROBE_STALE", **boundary}
        triggered: set[str] = getattr(
            self, "_official_native_arrival_triggered", None
        ) or set()
        self._official_native_arrival_triggered = triggered
        follow_pending: dict[str, str] = getattr(
            self, "_official_native_arrival_follow_pending", None
        ) or {}
        self._official_native_arrival_follow_pending = follow_pending
        inbox_path = (
            self.nwp_runtime_root / "official_native_ensemble_forward_inbox.json"
        )
        oldest_day = (now.date() - timedelta(days=1)).isoformat()
        rows: list[tuple[str, Mapping[str, Any]]] = []
        for key, row in (state.get("ready") or {}).items():
            if not isinstance(row, Mapping) or not row.get("acts_on_capture"):
                continue
            if key in triggered or str(row.get("event_date") or "") < oldest_day:
                continue
            try:
                seen = datetime.fromisoformat(
                    str(row.get("first_seen_at_utc")).replace("Z", "+00:00")
                ).astimezone(timezone.utc)
            except ValueError:
                continue
            if (now - seen).total_seconds() > ARRIVAL_TRIGGER_WINDOW_SEC:
                continue
            rows.append((key, row))
        rows.sort(key=lambda item: str(item[1].get("first_seen_at_utc")))
        busy_days: set[str] = set()
        outcomes: list[dict[str, Any]] = []
        # Follow jobs that have finished: the day's pass re-reads them.
        follow_last = getattr(
            self, "_official_native_follow_inflight", None
        ) or {}
        for key, event_date in list(follow_pending.items()):
            future = follow_last.get(event_date)
            if future is not None and not future.done():
                continue
            if event_date in busy_days:
                continue
            ladder = _official_native_run_ladder(
                event_date=event_date,
                as_of_utc=as_of_utc,
                probe_state=state,
            )
            result = (
                self._capture_official_native_packet(
                    station_id="",
                    event_date=event_date,
                    as_of_utc=as_of_utc,
                    inbox_path=inbox_path,
                    arrival=state["ready"].get(key) or {"family": "follow"},
                    forced_rungs=ladder[:1],
                )
                if ladder else {"state": "SKIPPED"}
            )
            outcome_state = str(result.get("state") or "")
            if outcome_state != "IN_FLIGHT" and outcome_state != (
                "DEFERRED_CAPTURE_SLOTS_BUSY"
            ):
                follow_pending.pop(key, None)
            busy_days.add(event_date)
            outcomes.append({"key": key, "step": "reseat", "state": outcome_state})
        for key, row in rows:
            event_date = str(row.get("event_date"))
            if event_date in busy_days:
                continue
            family = str(row.get("family") or "")
            try:
                run_init = datetime.fromisoformat(
                    str(row.get("run_init_utc")).replace("Z", "+00:00")
                ).astimezone(timezone.utc)
            except ValueError:
                triggered.add(key)
                continue
            lead = (date.fromisoformat(event_date) - run_init.date()).days
            forced = None
            # A lead the ladder does not serve (the charter 193 amendment's
            # ECMWF D-3 18Z for a D+2 day) is a follow-lane run too.
            beyond_ladder = lead not in {
                int(rung_lead) for rung_lead, _cycle in OFFICIAL_NATIVE_LADDER_RUNGS
            }
            # Charter 204: every AIFS ENS run is a follow-lane run -- it has
            # no rung of its own -- so a landed one always queues the job.
            follow_only = family in (
                nwp_arrival_probe.AIFS_FAMILY, nwp_arrival_probe.AIGEFS_FAMILY
            )
            fetch_follow: list[tuple[str, int, int]] = []
            if beyond_ladder or follow_only or family in (
                nwp_arrival_probe.ICON_FAMILY, nwp_arrival_probe.ECCC_FAMILY
            ):
                own = (
                    None
                    if beyond_ladder or follow_only
                    else _ARRIVAL_OWN_CYCLE_BY_LEAD.get(lead)
                )
                # A follow-only run on a lead the ladder serves is read by the
                # day's pass itself and seated by it (user 2026-11-02 「AIFS/AIGEFS
                # 只抓一次：去掉「先跟随、再重读」的两遍抓取」): the follow job queued
                # behind ICON's half-gigabyte pulls, then a second pass re-read the
                # day -- 22 min median and up to 45 from landing to the archive.
                if follow_only and not beyond_ladder:
                    fetch_follow = [(family, int(lead), int(run_init.hour))]
                elif own is None or run_init.hour != own:
                    queued = self._enqueue_arrival_follow(
                        event_date=event_date, lead=lead, run_init=run_init
                    )
                    # A job already running for the day was given its rungs
                    # before this cycle landed: ask again once it is done.
                    if queued != "ALREADY_QUEUED":
                        triggered.add(key)
                    if queued == "QUEUED":
                        follow_pending[key] = event_date
                    busy_days.add(event_date)
                    outcomes.append({"key": key, "step": "follow", "state": queued})
                    continue
                # The newest rung of that lead by the clock: it reads the
                # lead's own ICON/ECCC cycle, and its ECMWF/GEFS run is never
                # older than the one the lead's files hold (those came from a
                # rung of the same lead that was due earlier), so a family that
                # cannot serve it holds what it has -- nothing moves backwards.
                # Charter 193 (三): the newest rung of that lead that ECMWF or
                # GEFS has actually landed (the probe's ladder), not the
                # clock's.  2026-09-23 08:00Z: ECCC 00Z's arrival forced the
                # clock-newest 06Z rung on 09-23/09-24, which neither required
                # family had published; both held 09-22 18Z for seven minutes
                # while ECMWF 00Z sat on the replica.  With no fresh probe
                # state, or no landed rung of the lead, the clock rung as before.
                clock_rungs = [
                    rung
                    for rung in _official_native_run_ladder(
                        event_date=event_date, as_of_utc=as_of_utc
                    )
                    if int(rung[0]) == lead
                ]
                landed_rungs = [
                    rung
                    for rung in _official_native_run_ladder(
                        event_date=event_date,
                        as_of_utc=as_of_utc,
                        probe_state=state,
                    )
                    if int(rung[0]) == lead
                ]
                forced = (landed_rungs or clock_rungs)[:1]
                if not forced:
                    triggered.add(key)
                    outcomes.append({"key": key, "step": "pass", "state": "NO_RUNG"})
                    continue
            result = self._capture_official_native_packet(
                station_id="",
                event_date=event_date,
                as_of_utc=as_of_utc,
                inbox_path=inbox_path,
                arrival=row,
                forced_rungs=forced,
                fetch_follow=fetch_follow,
            )
            outcome_state = str(result.get("state") or "")
            if outcome_state not in {"IN_FLIGHT", "DEFERRED_CAPTURE_SLOTS_BUSY"}:
                triggered.add(key)
            busy_days.add(event_date)
            outcomes.append({"key": key, "step": "pass", "state": outcome_state})
        return {
            "state": "RAN",
            "candidate_count": len(rows),
            "outcomes": outcomes[:24],
            **boundary,
        }

    def _official_native_network_backoff_map(self) -> dict[str, dict[str, Any]]:
        """Charter 195 (四): days that last failed on the network, by date."""

        backoff = getattr(self, "_official_native_network_backoff", None)
        if backoff is None:
            backoff = {}
            self._official_native_network_backoff = backoff
        return backoff

    def _egress_answered_since(self, since_utc: str) -> bool:
        """Whether the upstream path has answered after ``since_utc``.

        First the supply watch (charter 197) -- its egress probe says ``ok``
        in a file written after the failure -- then, at most once a minute, a
        HEAD of our own on the two required families' roots.  Never raises.
        """

        try:
            since = datetime.fromisoformat(
                str(since_utc).replace("Z", "+00:00")
            ).astimezone(timezone.utc)
        except ValueError:
            return True
        try:
            from .supply_watch import DEFAULT_OUTPUT  # noqa: PLC0415

            watch = json.loads(Path(DEFAULT_OUTPUT).read_text())
            generated = datetime.fromisoformat(
                str(watch.get("generated_at_utc") or "").replace("Z", "+00:00")
            ).astimezone(timezone.utc)
            if (
                str((watch.get("egress") or {}).get("state") or "") == "ok"
                and generated > since
            ):
                return True
        except Exception:  # noqa: BLE001 -- the direct check below answers
            pass
        seen_ok = getattr(self, "_egress_answered_at", None)
        if isinstance(seen_ok, datetime) and seen_ok > since:
            return True
        last_check = float(getattr(self, "_egress_checked_mono", 0.0) or 0.0)
        if time.monotonic() - last_check < EGRESS_RECHECK_SEC:
            return False
        self._egress_checked_mono = time.monotonic()
        try:
            from official_nwp_https_transport import official_nwp_proxy_url  # noqa: PLC0415

            from .supply_watch import http_head_probe  # noqa: PLC0415

            proxy = official_nwp_proxy_url() or ""
            answered = all(
                str(http_head_probe(url, proxy, 8.0).get("outcome") or "")
                in {"ok", "throttled"}
                for url in EGRESS_PROBE_URLS
            )
        except Exception:  # noqa: BLE001 -- unknown is "not yet"
            answered = False
        if answered:
            self._egress_answered_at = datetime.now(timezone.utc)
            return self._egress_answered_at > since
        return False

    def run_network_recovery_recaptures(self, *, as_of_utc: str) -> dict[str, Any]:
        """Charter 195 (四): once the egress answers, re-queue in order.

        Days that failed on the network go first as a required-only pass
        (ECMWF and GEFS; ICON and ECCC held on what they have, so the day is
        merged and compiled as soon as the two required families land), in
        the supply watch's ``recapture_priority`` order when it gives one and
        D+1, D+0, D+2 otherwise.  Only once no required-only pass is left does
        each day get its full pass (ICON, ECCC, the follow lane).  Runs on the
        forecast thread, off the NWP poll.  Never raises.
        """

        boundary = {
            "calls_order_gateway": False,
            "places_orders": False,
            "live_submit_authorized": False,
            "orders_submitted": 0,
        }
        backoff = self._official_native_network_backoff_map()
        stages: dict[str, str] = getattr(
            self, "_official_native_recovery_stage", None
        ) or {}
        self._official_native_recovery_stage = stages
        try:
            today = datetime.fromisoformat(
                as_of_utc.replace("Z", "+00:00")
            ).astimezone(timezone.utc).date()
        except ValueError:
            return {"state": "CLOCK_INVALID", **boundary}
        oldest = (today - timedelta(days=1)).isoformat()
        for day in [day for day in list(backoff) + list(stages) if day < oldest]:
            backoff.pop(day, None)
            stages.pop(day, None)
        for day in backoff:
            stages.setdefault(day, "required_due")
        if not stages:
            return {"state": "IDLE", **boundary}
        waiting = [day for day, stage in stages.items() if stage == "required_due"]
        if waiting and not any(
            self._egress_answered_since(str((backoff.get(day) or {}).get("since_utc") or ""))
            for day in waiting
        ):
            return {"state": "EGRESS_DOWN", "days": sorted(waiting), **boundary}
        priority: list[str] = []
        try:
            from .supply_watch import DEFAULT_OUTPUT  # noqa: PLC0415

            watch = json.loads(Path(DEFAULT_OUTPUT).read_text())
            priority = [
                str(row.get("event_date"))
                for row in watch.get("recapture_priority") or ()
                if isinstance(row, Mapping)
            ]
        except Exception:  # noqa: BLE001 -- the default order answers
            priority = []

        def order_key(day: str) -> tuple[int, int, str]:
            lead = (date.fromisoformat(day) - today).days
            ranked = priority.index(day) if day in priority else len(priority)
            return (ranked, {1: 0, 0: 1}.get(lead, 2 + abs(lead)), day)

        inflight = getattr(self, "_official_native_capture_inflight", None) or {}
        inbox_path = (
            self.nwp_runtime_root / "official_native_ensemble_forward_inbox.json"
        )
        outcomes: list[dict[str, Any]] = []
        # A finished required-only pass moves its day on -- back to waiting
        # when it met the network again, to its full pass otherwise.
        for day, stage in list(stages.items()):
            if stage != "required_running":
                continue
            future = inflight.get((day,))
            if future is not None and not future.done():
                continue
            try:
                outcome = future.result() if future is not None else {}
            except Exception:  # noqa: BLE001 -- the full pass answers it
                outcome = {}
            again = str(outcome.get("state") or "") == "NETWORK_UNAVAILABLE" or bool(
                outcome.get("network_held_families")
            )
            stages[day] = "required_due" if again else "full_due"
        required_left = [
            day for day, stage in stages.items()
            if stage in {"required_due", "required_running"}
        ]
        for day in sorted(stages, key=order_key):
            stage = stages[day]
            if stage == "required_due":
                result = self._capture_official_native_packet(
                    station_id="",
                    event_date=day,
                    as_of_utc=as_of_utc,
                    inbox_path=inbox_path,
                    arrival={"family": "recovery"},
                    hold_families=RECOVERY_HOLD_FAMILIES,
                )
                state = str(result.get("state") or "")
                if state == "SUBMITTED":
                    stages[day] = "required_running"
                elif state in {"RUN_ALREADY_CAPTURED", "SKIPPED"}:
                    stages[day] = "full_due"
                outcomes.append({"event_date": day, "step": "required", "state": state})
            elif stage == "full_due" and not required_left:
                ladder = _official_native_run_ladder(
                    event_date=day,
                    as_of_utc=as_of_utc,
                    probe_state=self._arrival_probe_state(),
                )
                result = (
                    self._capture_official_native_packet(
                        station_id="",
                        event_date=day,
                        as_of_utc=as_of_utc,
                        inbox_path=inbox_path,
                        arrival={"family": "recovery"},
                        forced_rungs=ladder[:1],
                    )
                    if ladder else {"state": "SKIPPED"}
                )
                state = str(result.get("state") or "")
                if state not in {"IN_FLIGHT", "DEFERRED_CAPTURE_SLOTS_BUSY"}:
                    stages.pop(day, None)
                outcomes.append({"event_date": day, "step": "full", "state": state})
        return {"state": "RAN", "outcomes": outcomes, **boundary}

    def run_listing_triggered_captures(self, *, as_of_utc: str) -> dict[str, Any]:
        """Charter 263: a newly listed station-day starts its capture now.

        Called on the forecast thread every refresh, beside the arrival step.
        Every (station, day) the forward registry lists whose local day has
        not closed and for which the official inbox holds no packet goes
        through the rotation's own entry with ``listing_station`` set, so
        the once-per-(day, station) record, the throttle bypass and the
        attempt log are charter 195 (三)'s, not a second copy.  One
        submission per event date per call, and one per listing batch: a
        pass is a model run, not a station, and covers every station of the
        date the registry held when it started, so every station it was
        asked for is recorded as attempted the moment it is submitted.  A
        station the pass still leaves without a packet -- ECMWF held on a
        banked run that does not seat it (charter 193 amendment C) -- waits
        for the next run arrival (195 (二)) or the rotation, exactly as
        before this trigger; re-running the same pass per station re-held
        the same run (six 70s passes for the 2026-10-11 US batch, 2026-10-09
        07:42Z-07:56Z, none of them seating anyone).
        """

        boundary = {
            "calls_order_gateway": False,
            "places_orders": False,
            "live_submit_authorized": False,
            "orders_submitted": 0,
        }
        if not LISTING_TRIGGER_ENABLED:
            return {"state": "DISABLED", **boundary}
        registry_path = self.nwp_runtime_root / "market_registry_forward.json"
        inbox_path = (
            self.nwp_runtime_root / "official_native_ensemble_forward_inbox.json"
        )
        # Charter 263 (四): a day whose event-run follow files were topped up
        # for stations listed after their first read gets its pass again
        # once that job is done -- the packets come from a pass, and the
        # listing pass ran before the stations were in the files.
        reseat_outcomes = self._reseat_after_listing_follow(
            as_of_utc=as_of_utc, inbox_path=inbox_path
        )
        # A listing whose follow job could not be queued because the day's
        # job was already running (it read the registry before the listing)
        # is asked again every refresh until a job of its own is queued.
        follow_pending: set[str] | None = getattr(
            self, "_official_native_listing_follow_pending", None
        )
        if follow_pending is None:
            follow_pending = set()
            self._official_native_listing_follow_pending = follow_pending
        follow_retries: dict[str, str] = {}
        for day in sorted(follow_pending):
            follow_retries[day] = self._enqueue_listing_follow(event_date=day)
            if follow_retries[day] != "ALREADY_QUEUED":
                follow_pending.discard(day)
        if not registry_path.is_file():
            return {
                "state": "NO_REGISTRY",
                "reseat": reseat_outcomes,
                "follow_retries": follow_retries,
                **boundary,
            }
        try:
            registry = load_market_registry_snapshot(registry_path)
        except Exception as exc:  # noqa: BLE001 -- the rotation is the fallback
            return {
                "state": "REGISTRY_UNREADABLE",
                "reason": f"{type(exc).__name__}:{exc}"[:200],
                **boundary,
            }
        filters = registry.get("filters")
        if not (
            isinstance(filters, Mapping)
            and bool(filters.get("include_not_started_for_p0"))
        ):
            # The capture pass itself refuses a registry without the forward
            # boundary (``p0_forward_registry_scope_not_authorized``).
            return {"state": "REGISTRY_NOT_FORWARD", **boundary}
        held: set[tuple[str, str]] = set()
        if inbox_path.is_file():
            try:
                for packet in _load_native_forward_inbox(
                    inbox_path,
                    error_code="official_native_forward_inbox_invalid",
                ):
                    if (
                        str(packet.get("schema") or "")
                        != OFFICIAL_NATIVE_FORWARD_PACKET_SCHEMA
                    ):
                        continue
                    held.add((
                        str(packet.get("station_id") or "").strip().upper(),
                        str(packet.get("event_date") or "").strip(),
                    ))
            except ContractError as exc:
                return {
                    "state": "INBOX_UNREADABLE",
                    "reason": f"{type(exc).__name__}:{exc}"[:200],
                    **boundary,
                }
        attempted: set[tuple[str, str]] | None = getattr(
            self, "_official_native_listing_attempts", None
        )
        if attempted is None:
            attempted = set()
            self._official_native_listing_attempts = attempted
        allow = {
            str(item).strip().upper()
            for item in (getattr(self, "station_allowlist", None) or ())
        }
        try:
            today = date.fromisoformat(str(as_of_utc)[:10])
        except ValueError:
            return {"state": "CLOCK_INVALID", **boundary}
        scopes: set[tuple[str, str, str]] = set()
        for row in registry.get("rows") or ():
            if not isinstance(row, Mapping):
                continue
            station = str(row.get("station_id") or "").strip().upper()
            day = str(row.get("event_date") or "").strip()
            timezone_name = str(row.get("settlement_timezone") or "").strip()
            if not station or not day or not timezone_name:
                continue
            if allow and station not in allow:
                continue
            if (station, day) in held or (day, station) in attempted:
                continue
            scopes.add((day, station, timezone_name))
        candidates: dict[str, list[str]] = {}
        for day, station, timezone_name in sorted(scopes):
            try:
                day_state = str(event_day_window(
                    day, as_of_utc=as_of_utc, target_timezone=timezone_name
                )["state"])
            except Exception:  # noqa: BLE001 -- a bad row is not a trigger
                continue
            if day_state == "closed":
                continue
            candidates.setdefault(day, []).append(station)
        outcomes: list[dict[str, Any]] = []
        retry_map = self._listing_retry_map()
        for day in sorted(candidates):
            stations = candidates[day]
            retry = retry_map.get(day)
            if retry and time.monotonic() < float(retry.get("after_mono") or 0.0):
                outcomes.append({
                    "event_date": day,
                    "station_id": stations[0],
                    "stations_without_packet": len(stations),
                    "state": "LISTING_RETRY_WAIT",
                    "retry": int(retry.get("count") or 0),
                })
                continue
            try:
                lead_days = max(0, min(2, (date.fromisoformat(day) - today).days))
            except ValueError:
                continue
            # The event-run files may lack these stations too (ECMWF's D-3
            # 18Z held for the day until its own D-2 00Z lands): their
            # follow job starts now, beside the pass, not after it.
            follow_state = self._enqueue_listing_follow(event_date=day)
            if follow_state == "ALREADY_QUEUED":
                follow_pending.add(day)
            result = self._capture_official_native_packet(
                station_id=stations[0],
                event_date=day,
                as_of_utc=as_of_utc,
                inbox_path=inbox_path,
                listing_station=stations[0],
                lead_days=lead_days,
            )
            state = str(result.get("state") or "")
            if state == "SUBMITTED":
                # The record the capture entry reads, whatever object it is now.
                attempted = getattr(
                    self, "_official_native_listing_attempts", None
                ) or attempted
                self._official_native_listing_attempts = attempted
                attempted.update((day, station) for station in stations)
            outcomes.append({
                "event_date": day,
                "station_id": stations[0],
                "stations_without_packet": len(stations),
                "stations_recorded_attempted": (
                    len(stations) if state == "SUBMITTED" else 0
                ),
                "follow": follow_state,
                "state": state,
            })
        return {
            "state": "RAN",
            "outcomes": outcomes,
            "reseat": reseat_outcomes,
            "follow_retries": follow_retries,
            **boundary,
        }

    def _listing_retry_map(self) -> dict[str, dict[str, Any]]:
        """Charter 267 (一): re-armed listing days, by event date."""

        retry_map = getattr(self, "_official_native_listing_retry", None)
        if retry_map is None:
            retry_map = {}
            self._official_native_listing_retry = retry_map
        return retry_map

    def _arm_listing_retry(self, event_date: str) -> None:
        """Let the day's listing pass run again after the floor, a bounded number of times."""

        retry_map = self._listing_retry_map()
        previous = retry_map.get(event_date) or {}
        count = int(previous.get("count") or 0) + 1
        if count > LISTING_RETRY_MAX:
            return
        retry_map[event_date] = {
            "count": count,
            "after_mono": time.monotonic() + LISTING_RETRY_AFTER_SEC,
            "since_utc": utc_now(),
        }
        attempted = getattr(self, "_official_native_listing_attempts", None)
        if attempted:
            for item in [item for item in attempted if item[0] == event_date]:
                attempted.discard(item)

    def _ecmwf_capture_env(self) -> dict[str, str]:
        """The environment a capture child reads ECMWF through: the GCS replica,
        or ECMWF's own S3 while the replica is held out after an outage."""

        until = float(getattr(self, "_ecmwf_gcs_outage_until_mono", 0.0) or 0.0)
        base = ECMWF_S3_BASE_URL if time.monotonic() < until else ECMWF_GCS_REPLICA_BASE_URL
        return {**os.environ, "ECMWF_ARCHIVE_TRANSPORT_BASE_URL": base}

    def _hold_out_gcs_replica(self) -> None:
        self._ecmwf_gcs_outage_until_mono = time.monotonic() + ECMWF_GCS_OUTAGE_HOLD_SEC

    def _enqueue_listing_follow(self, *, event_date: str) -> str:
        """Charter 263 (四): queue the day's follow job for a listing's gaps."""

        if not follow_run.follow_enabled():
            return "FOLLOW_DISABLED"
        registry_path = self.nwp_runtime_root / "market_registry_forward.json"
        if not registry_path.is_file():
            return "REGISTRY_MISSING"
        capture_root = self.nwp_runtime_root / "official_native_capture"
        capture_root.mkdir(parents=True, exist_ok=True)
        return self._enqueue_follow_run_capture(
            event_date=event_date,
            run_ladder=[],
            registry_path=registry_path,
            capture_root=capture_root,
            env=self._ecmwf_capture_env(),
        )

    def _reseat_after_listing_follow(
        self, *, as_of_utc: str, inbox_path: Path
    ) -> list[dict[str, Any]]:
        """Run the day's pass once its gap-driven follow job has finished.

        The same step the arrival lane takes after a follow job (charter 195
        (二)): the newest rung, forced past the held-run retirement and the
        retry floor, because the run it reads is one the day already holds --
        what changed is which stations the event-run files carry.
        """

        reseat: dict[str, Any] | None = getattr(
            self, "_official_native_follow_reseat", None
        )
        if not reseat:
            return []
        follow_jobs = getattr(self, "_official_native_follow_inflight", None) or {}
        outcomes: list[dict[str, Any]] = []
        for day in sorted(reseat):
            future = follow_jobs.get(day)
            if future is not None and not future.done():
                continue
            ladder = _official_native_run_ladder(
                event_date=day,
                as_of_utc=as_of_utc,
                probe_state=self._arrival_probe_state(),
            )
            result = (
                self._capture_official_native_packet(
                    station_id="",
                    event_date=day,
                    as_of_utc=as_of_utc,
                    inbox_path=inbox_path,
                    arrival={"family": "listing_follow_reseat"},
                    forced_rungs=ladder[:1],
                )
                if ladder else {"state": "SKIPPED"}
            )
            state = str(result.get("state") or "")
            outcomes.append({
                "event_date": day,
                "follow_files": list(reseat.get(day) or ()),
                "state": state,
            })
            if state not in {"IN_FLIGHT", "DEFERRED_CAPTURE_SLOTS_BUSY"}:
                reseat.pop(day, None)
        return outcomes

    def _enqueue_arrival_follow(
        self, *, event_date: str, lead: int, run_init: datetime
    ) -> str:
        """Queue the follow job for a landed ICON/ECCC cycle (charter 192)."""

        if not follow_run.follow_enabled():
            return "FOLLOW_DISABLED"
        registry_path = self.nwp_runtime_root / "market_registry_forward.json"
        if not registry_path.is_file():
            return "REGISTRY_MISSING"
        capture_root = self.nwp_runtime_root / "official_native_capture"
        capture_root.mkdir(parents=True, exist_ok=True)
        return self._enqueue_follow_run_capture(
            event_date=event_date,
            run_ladder=[(int(lead), int(run_init.hour), run_init)],
            registry_path=registry_path,
            capture_root=capture_root,
            env=self._ecmwf_capture_env(),
        )

    def _capture_official_native_packet(
        self,
        *,
        station_id: str,
        event_date: str,
        as_of_utc: str,
        inbox_path: Path,
        lead_days: int = 2,
        seated_system_ids: Sequence[str] | None = None,
        arrival: Mapping[str, Any] | None = None,
        forced_rungs: Sequence[tuple[int, int | None, datetime]] | None = None,
        listing_station: str | None = None,
        hold_families: Sequence[str] = (),
        fetch_follow: Sequence[tuple[str, int, int]] = (),
    ) -> dict[str, Any]:
        """Start a background capture for one scope; never block the caller.

        Official-native coverage is what actually gates P0: a republisher packet
        is filtered out of the P0 inbox by design, so a scope without an
        official packet yields no envelope at all.  Coverage therefore has to
        grow fast, but one capture takes minutes.

        Running it inline on the forecast worker was the wrong trade in both
        directions: uncapped it stalled the rotation at roughly one scope per
        six hours, and once throttled hard enough to protect the rotation, the
        coverage crawled.  Captures now run on their own small pool, so several
        scopes fetch concurrently while the rotation keeps sweeping at full
        speed.  The work is subprocess-bound, so these threads are almost
        entirely idle wait.

        This returns immediately with the scope's admission state.  The packet
        lands in the shared inbox when its capture finishes, and the rotation
        picks it up on a later pass.
        """


        throttle: dict[tuple[str, ...], float] = getattr(
            self, "_official_native_capture_attempts", None
        ) or {}
        self._official_native_capture_attempts = throttle
        inflight: dict[tuple[str, ...], Any] = getattr(
            self, "_official_native_capture_inflight", None
        )
        if inflight is None:
            inflight = {}
            self._official_native_capture_inflight = inflight
        # Which run each event date has already been captured from.  These
        # families publish on a fixed daily cycle, so a run that has been read
        # once has nothing further to give: re-reading it re-downloads the same
        # immutable objects.  The clock-based retry floor below only governs
        # *failed* attempts; a success is retired by run identity instead, and
        # the next download waits for the next cycle to publish.
        captured_runs: dict[str, str] = getattr(
            self, "_official_native_capture_runs", None
        )
        if captured_runs is None:
            captured_runs = {}
            self._official_native_capture_runs = captured_runs
        # The newest outcome per event date, not one slot for all of them.
        # A single slot was overwritten by whichever capture finished last:
        # on 2026-09-05 the 2026-09-07 pass exited after two minutes with no
        # staging inbox, and by the time any receipt could be read the slot
        # held 2026-06's and then 2026-05's outcome -- the one question worth
        # asking about that date had no answer anywhere.  Keyed by date, a
        # scope's THROTTLED receipt carries the attempt it is actually
        # holding down, and the status publisher can show every open date.
        results_by_date: dict[str, dict[str, Any]] = getattr(
            self, "_official_native_capture_last_result_by_date", None
        )
        if results_by_date is None:
            results_by_date = {}
            self._official_native_capture_last_result_by_date = (
                results_by_date
            )
        icon_retry_dates: set[str] = getattr(
            self, "_official_native_icon_retry_dates", None
        )
        if icon_retry_dates is None:
            icon_retry_dates = set()
            self._official_native_icon_retry_dates = icon_retry_dates
        if getattr(self, "_official_native_capture_pool", None) is None:
            # Small, bounded, and lazily created so a worker that never
            # captures (tests, --once paths) starts no threads at all.  The
            # work is subprocess-bound, so these threads sit in wait.
            self._official_native_capture_pool = ThreadPoolExecutor(
                max_workers=OFFICIAL_NATIVE_CAPTURE_MAX_CONCURRENCY,
                thread_name_prefix="official-native-capture",
            )
        # What gets downloaded is a model run, not a station.  Every family
        # here publishes whole global fields on a fixed cycle; a station is an
        # extraction from those fields, so forty-five stations of one event
        # date cost one download, not forty-five.  Keying this on the station
        # was what made them cost forty-five: retained archives are matched on
        # the exact station set, so one station's archive never served the
        # next, and each scope re-fetched the same objects.
        #
        # The key is therefore the event date alone.  The lead does not belong
        # in it either: the run ladder resolves all three lead-labelled scopes
        # of a day to the same "newest covering run", so keying them apart
        # would download that run three times.
        scope_key = (event_date,)
        now_mono = time.monotonic()

        # Reap finished captures so their scopes free a concurrency slot, and
        # keep the newest outcome visible for the status receipt.
        for key in [key for key, fut in inflight.items() if fut.done()]:
            finished = inflight.pop(key, None)
            try:
                outcome = finished.result()
            except Exception as exc:
                outcome = {
                    "state": "FAILED",
                    "reason": f"{type(exc).__name__}:{str(exc)[:200]}",
                }
            results_by_date[key[0]] = {
                "event_date": key[0],
                "completed_at_utc": as_of_utc,
                **outcome,
            }
            if _listing_pass_needs_retry(outcome):
                self._arm_listing_retry(key[0])
            elif str(outcome.get("state") or "") == "CAPTURED":
                self._listing_retry_map().pop(key[0], None)
            # Charter 195 (四): the network, not the run -- the day keeps
            # neither the floor nor the walk; it backs off and is re-queued
            # when the egress answers.
            network_backoff = self._official_native_network_backoff_map()
            if str(outcome.get("state") or "") == "NETWORK_UNAVAILABLE" or (
                outcome.get("network_held_families")
            ):
                throttle.pop(key, None)
                previous = network_backoff.get(key[0]) or {}
                attempts = int(previous.get("attempts") or 0) + 1
                delay = min(
                    NETWORK_BACKOFF_MAX_SEC,
                    NETWORK_BACKOFF_MIN_SEC * (2 ** (attempts - 1)),
                ) * random.uniform(
                    1.0 - NETWORK_BACKOFF_JITTER, 1.0 + NETWORK_BACKOFF_JITTER
                )
                network_backoff[key[0]] = {
                    "attempts": attempts,
                    "until_mono": time.monotonic() + delay,
                    "since_utc": utc_now(),
                }
            elif str(outcome.get("state") or "") == "CAPTURED":
                network_backoff.pop(key[0], None)
            if str(outcome.get("state") or "") == "CAPTURED":
                captured_runs[key[0]] = str(
                    outcome.get("captured_run_init_utc") or ""
                )
                held = outcome.get("families_held_on_earlier_run")
                if (
                    isinstance(held, Mapping)
                    and ICON_TRANSPORT_PROVIDER_ID in held
                ):
                    icon_retry_dates.add(key[0])
                else:
                    icon_retry_dates.discard(key[0])
        # Bounded by the open window: a date more than three days behind the
        # clock is closed everywhere and its outcome answers nothing.
        try:
            retention_floor = (
                _utc_date(as_of_utc) - timedelta(days=3)
            ).isoformat()
        except (TypeError, ValueError):
            retention_floor = None
        if retention_floor is not None:
            for stale_date in [
                day for day in results_by_date if day < retention_floor
            ]:
                results_by_date.pop(stale_date, None)

        if scope_key in inflight:
            return {
                "state": "IN_FLIGHT",
                "station_id": station_id,
                "event_date": event_date,
                "calls_order_gateway": False,
                "places_orders": False,
            }
        if len(inflight) >= OFFICIAL_NATIVE_CAPTURE_MAX_CONCURRENCY:
            return {
                "state": "DEFERRED_CAPTURE_SLOTS_BUSY",
                "station_id": station_id,
                "event_date": event_date,
                "in_flight": len(inflight),
                "calls_order_gateway": False,
                "places_orders": False,
            }
        # Charter 195 (四): a day that last failed on the network waits out its
        # backoff -- unless the egress has answered since, then it goes now.
        backoff_row = self._official_native_network_backoff_map().get(event_date)
        if backoff_row:
            if self._egress_answered_since(str(backoff_row.get("since_utc") or "")):
                backoff_row["until_mono"] = 0.0
            elif now_mono < float(backoff_row.get("until_mono") or 0.0):
                return {
                    "state": "NETWORK_BACKOFF",
                    "station_id": station_id,
                    "event_date": event_date,
                    "retry_after_sec": round(
                        float(backoff_row["until_mono"]) - now_mono, 1
                    ),
                    "attempts": int(backoff_row.get("attempts") or 0),
                    "calls_order_gateway": False,
                    "places_orders": False,
                }
        # Resolve the run before deciding to spend anything.  These families
        # publish on a fixed cycle, so "is there a newer run than the one this
        # date already holds" is the whole question -- if there is not, the
        # answer is to download nothing at all and wait for the next cycle.
        # Charter 195 (二): an arrival names the run it is for; an ICON/ECCC
        # arrival names the rung whose lead reads that run (``forced_rungs``),
        # because the ECMWF/GEFS rungs the date already holds would retire the
        # pass before ICON/ECCC were ever asked.
        run_ladder = (
            list(forced_rungs)
            if forced_rungs
            else _official_native_run_ladder(
                event_date=event_date,
                as_of_utc=as_of_utc,
                probe_state=self._arrival_probe_state(),
            )
        )
        if not run_ladder:
            return {
                "state": "SKIPPED",
                "reason": "no_published_run_covers_event_date",
                "station_id": station_id,
                "event_date": event_date,
                "calls_order_gateway": False,
                "places_orders": False,
            }
        newest_run_init = (
            run_ladder[0][2].isoformat().replace("+00:00", "Z")
        )
        # A held run is retired for good only while the packets built from
        # it are still usable.  The packet's freshness window runs from the
        # *capture*, not from the run, and the next contracted run lands
        # hours after the window closes -- 2026-09-02: 09-03's packets were
        # received 08:11Z, every one of the 62 in the inbox was refused as
        # native_ensemble_snapshot_stale from mid-afternoon on, the 00Z run
        # was not ready until 08Z, the republisher fallback had spent its
        # daily quota, and no P0 was minted fleet-wide for the whole night.
        # Re-reading the same run is cheap (the archives are retained) and
        # a new capture is a new arrival receipt, which is exactly what the
        # compiler's window was written to require.
        stale_for_day = _official_inbox_packets_all_stale(
            inbox_path,
            event_date=event_date,
            as_of_utc=as_of_utc,
            station_id=station_id,
            seated_system_ids=seated_system_ids,
        )
        # Charter 195 (三): a station listed after the day's pass has no packet
        # at all.  Once per (day, station) its pass runs now, past the held-run
        # retirement and the retry floor: the run it needs is the one the day
        # already holds, the object store has every step of it, and re-reading
        # costs extraction, not a download.
        # Created only when missing: an empty set is falsy, and ``or set()``
        # replaced the listing step's own (still empty) set with a new one, so
        # what that step recorded after this call went into a set nobody read
        # -- after the 2026-10-09 12:41Z restart the West Coast batch ran one
        # pass per station (KLAX 12:50, KSEA 12:55, KSFO 12:57) instead of one.
        listing_seen: set[tuple[str, str]] | None = getattr(
            self, "_official_native_listing_attempts", None
        )
        if listing_seen is None:
            listing_seen = set()
            self._official_native_listing_attempts = listing_seen
        listing_key = (
            (event_date, str(listing_station).strip().upper())
            if listing_station else None
        )
        listing_new = listing_key is not None and listing_key not in listing_seen
        # Charter 193 (三): what a date holds survives a restart.  The map
        # above lives in process memory; emptied at 2026-09-23 04:00:33Z it
        # let the next pass walk below the 18Z the date's files held and spend
        # 42 minutes capturing 12Z.  Read once per date from the per-lead
        # archives on disk (the slower of GEFS/ECMWF, as a pass records it).
        restored_dates: set[str] = getattr(
            self, "_official_native_capture_runs_restored", None
        ) or set()
        self._official_native_capture_runs_restored = restored_dates
        if event_date not in captured_runs and event_date not in restored_dates:
            restored_dates.add(event_date)
            restored = _held_run_from_capture_archives(
                self.nwp_runtime_root / "official_native_capture", event_date
            )
            if restored:
                captured_runs[event_date] = restored
        if (
            captured_runs.get(event_date) == newest_run_init
            and not stale_for_day
            and not forced_rungs
            and not listing_new
        ):
            return {
                "state": "RUN_ALREADY_CAPTURED",
                "station_id": station_id,
                "event_date": event_date,
                "captured_run_init_utc": newest_run_init,
                "calls_order_gateway": False,
                "places_orders": False,
            }
        # Only rungs newer than what this date already holds are worth trying.
        # The freshest run is the last to finish uploading, so an attempt on it
        # failing is ordinary -- but without this the ladder would then fall
        # back onto the run already captured and download it a second time,
        # which is the opposite of what the fallback is for.  Falling through
        # to nothing is the correct outcome: the date keeps what it has and
        # retries after its floor.
        held_run_init = captured_runs.get(event_date)
        if (
            held_run_init
            and not stale_for_day
            and not forced_rungs
            and not listing_new
        ):
            try:
                held = datetime.fromisoformat(
                    held_run_init.replace("Z", "+00:00")
                ).astimezone(timezone.utc)
            except ValueError:
                held = None
            if held is not None:
                run_ladder = [
                    rung for rung in run_ladder if rung[2] > held
                ]
                if not run_ladder:
                    return {
                        "state": "RUN_ALREADY_CAPTURED",
                        "station_id": station_id,
                        "event_date": event_date,
                        "captured_run_init_utc": held_run_init,
                        "calls_order_gateway": False,
                        "places_orders": False,
                    }
        last_attempt = throttle.get(scope_key)
        # Charter 195 (二): the floor rations blind tries; an arrival is not
        # one -- the probe has seen the run on the server -- so it goes now.
        if (
            arrival is None
            and not listing_new
            and last_attempt is not None
            and now_mono - last_attempt < OFFICIAL_NATIVE_CAPTURE_RETRY_SEC
        ):
            return {
                "state": "THROTTLED",
                "station_id": station_id,
                "event_date": event_date,
                "retry_after_sec": round(
                    OFFICIAL_NATIVE_CAPTURE_RETRY_SEC - (now_mono - last_attempt), 1
                ),
                # Carry what the attempt this throttle is holding down
                # actually returned.  Without it a scope sitting on a
                # twelve-hour-old run reports only that it is waiting, and
                # the reason it is waiting -- the run it did or did not come
                # back with -- is exactly the question being asked.  This
                # date's attempt, not whichever date finished last.
                "last_completed": dict(
                    results_by_date.get(event_date) or {}
                ),
                "calls_order_gateway": False,
                "places_orders": False,
            }
        throttle[scope_key] = now_mono
        if listing_new and listing_key is not None:
            listing_seen.add(listing_key)

        registry_path = self.nwp_runtime_root / "market_registry_forward.json"
        if not registry_path.is_file():
            return {
                "state": "SKIPPED",
                "reason": "forward_market_registry_missing",
                "station_id": station_id,
                "event_date": event_date,
                "calls_order_gateway": False,
                "places_orders": False,
            }
        capture_root = self.nwp_runtime_root / "official_native_capture"
        capture_root.mkdir(parents=True, exist_ok=True)
        staging_inbox = capture_root / f"run_{event_date}_inbox.json"
        # The capture runs as a child process, not in-process.  Its per-request
        # timeouts do not bound total wall time -- several archive reads plus an
        # inbox build ran well past two minutes in production -- and only a
        # child can be killed outright when it overruns; a thread cannot.
        base_command = [
            sys.executable,
            str(ROOT / "scripts" / "capture_official_native_ensemble_forward.py"),
            "--event-date", event_date,
            "--market-registry", str(registry_path),
            # The whole day, not the one station the rotation happens to be
            # pointing at.  Every family below ships global fields on a fixed
            # cycle, and a station is an extraction from them: measured on this
            # lane, forty-five stations cost 517MiB of ECMWF against 259MiB for
            # one, and 70MiB of GEFS against 41MiB.  Twice the bytes for
            # forty-five times the coverage.  Asking per station instead turned
            # that into forty-five separate full downloads, because retained
            # archives are matched on the exact station set and one station's
            # archive never satisfied the next.
            #
            # Stations whose market has not opened for the day are skipped
            # rather than fatal: an event date three days out legitimately
            # lists 29 of 45, and the run still has to be read for those 29.
            "--registry-scope-stations",
            #
            # ECCC is captured on the same rotation rather than left to operator
            # commands.  Its history is what admits a third independent family
            # to the cross-ensemble candidate set; a system whose archive stops
            # growing can never cover the holdout cohort and is silently
            # excluded, which is how per-station model selection ended up with a
            # candidate set of exactly two.
            "--inbox-output", str(staging_inbox),
            "--timeout-seconds", str(OFFICIAL_NATIVE_CAPTURE_TIMEOUT_SEC),
            # Every capture also lands in the historical member table.  The
            # rotation was downloading these systems daily and then discarding
            # the member values once the inbox packet was built, so the
            # training archive only ever advanced when someone ran a manual
            # backfill -- ECMWF, GEFS and ECCC all froze at 2026-08-07, the
            # last day a person did.  ICON never froze because its daily lane
            # commits, and this makes the other three behave like it.
            "--commit",
        ]
        # Charter 192: a station may take ICON's/ECCC's newer retained run
        # once that run's own fit is certified.  With nothing certified the
        # packets are the ones this pass always built.
        #
        # The required-first recovery pass (charter 195 (四)) keeps this step:
        # it reads only retained follow files and the certificate table, no
        # network, and since charters 204 and 212 it is the only way AIFS ENS
        # and AIGEFS enter a packet.  Switched off there, the 2026-09-24
        # 14:05Z recovery pass built four-system packets that the inbox merge
        # took over the six-system ones (its veto compares only the systems
        # both packets carry), and all 45 D+1 P0s served without the two AI
        # ensembles until 16:03Z.  What the recovery pass must not do is
        # queue follow *captures* -- that gate stays below.
        follow_new_runs = follow_run.follow_enabled()
        if follow_new_runs:
            base_command.append("--follow-new-runs")
        # Charter 195 (四): the required-first recovery pass.
        for family_name in hold_families:
            base_command += ["--hold-family", str(family_name)]
        # A landed AIFS/AIGEFS run read by this pass itself, then seated by it
        # (user 2026-11-02 「AIFS/AIGEFS 只抓一次」).
        for family_name, follow_lead, follow_cycle in fetch_follow:
            base_command += ["--fetch-follow", f"{family_name}:{int(follow_lead)}:{int(follow_cycle)}"]
        if fetch_follow:
            base_command += ["--capture-root", str(capture_root)]
        horizon = _utc_date(as_of_utc) - timedelta(days=1)
        republisher_inbox = (
            self.nwp_runtime_root / "native_ensemble_forward_inbox.json"
        )

        # ECMWF's S3 endpoint throttles sustained parallel range requests with
        # `503 Slow Down` and is therefore held to three workers; its GCS
        # replica serves the same official objects without that limit and is
        # allowed sixteen.  Since ECMWF dominates a capture (51 members), the
        # replica is what keeps four archives inside one deadline.
        # While the replica is held out after an outage, S3 (below).
        capture_env = self._ecmwf_capture_env()

        # Charter 195 (二): every attempt, rung by rung, lands in the capture
        # attempt log (``_log_capture_attempt``); before it there was no way
        # to tell a run that was not up yet from a pass that never started.
        rung_trace: list[dict[str, Any]] = []
        family_runs: dict[str, str] = {}
        # Charter 195 (四): read once for the pass; a rung whose held required
        # family the probe sees still landing is waited for, not walked past.
        pass_probe_state = self._arrival_probe_state()
        network_held: list[str] = []
        network_failure: list[str] = []

        def _run_capture() -> dict[str, Any]:
            captured_run_init: str | None = None
            ingress_blocked = ""
            families_held: dict[str, str] = {}
            try:
                completed = None
                last_success = None
                for rung_index, (rung_lead, rung_cycle, rung_run_init) in enumerate(
                    run_ladder
                ):
                    attempt = base_command + [
                        "--lead-days", str(rung_lead),
                        "--gefs-output", str(
                            capture_root / f"gefs_{event_date}_d{rung_lead}.json"
                        ),
                        "--ecmwf-output", str(
                            capture_root / f"ecmwf_{event_date}_d{rung_lead}.json"
                        ),
                        "--eccc-output", str(
                            capture_root / f"eccc_{event_date}_d{rung_lead}.json"
                        ),
                        # ICON belongs with the others now.  It was held out
                        # while this lane asked per station, because its objects
                        # are whole global fields and a per-station rotation
                        # pulled the same ~543MiB once for each of them.  That
                        # was a property of the dispatch, not of the family:
                        # the pass now reads one run for every station the day
                        # lists, which is exactly what the separate daily lane
                        # was doing, so there is no longer a second lane to be
                        # separate from.
                        "--icon-output", str(
                            capture_root / f"icon_{event_date}_d{rung_lead}.json"
                        ),
                    ]
                    if rung_cycle is not None:
                        attempt += ["--run-cycle-hour", str(rung_cycle)]
                    rung_started = time.monotonic()
                    completed = subprocess.run(
                        attempt,
                        cwd=str(ROOT),
                        capture_output=True,
                        text=True,
                        timeout=OFFICIAL_NATIVE_CAPTURE_DEADLINE_SEC,
                        env=capture_env,
                    )
                    rung_trace.append({
                        "lead_days": int(rung_lead),
                        "cycle_hour": rung_cycle,
                        "run_init_utc": rung_run_init.isoformat().replace(
                            "+00:00", "Z"
                        ),
                        "returncode": completed.returncode,
                        "seconds": round(time.monotonic() - rung_started, 1),
                        "stderr_tail": (
                            (completed.stderr or "").strip()[-160:]
                            if completed.returncode != 0 else ""
                        ),
                        # The capture fails closed on its stdout receipt
                        # (``BLOCKED_FAIL_CLOSED`` + reason) with stderr empty,
                        # so without this an rc 2 said nothing about why.
                        "stdout_reason": (
                            _capture_stdout_reason(completed.stdout)
                            if completed.returncode != 0 else ""
                        ),
                    })
                    if (
                        completed.returncode != 0
                        and capture_env.get("ECMWF_ARCHIVE_TRANSPORT_BASE_URL")
                        == ECMWF_GCS_REPLICA_BASE_URL
                        and _gcs_replica_outage(
                            f"{completed.stderr or ''} {rung_trace[-1].get('stdout_reason') or ''}"
                        )
                    ):
                        # The replica, not the run and not our egress: the
                        # same rung on ECMWF's own S3, now, and S3 for every
                        # capture until the hold expires.
                        self._hold_out_gcs_replica()
                        capture_env.update(self._ecmwf_capture_env())
                        rung_started = time.monotonic()
                        completed = subprocess.run(
                            attempt,
                            cwd=str(ROOT),
                            capture_output=True,
                            text=True,
                            timeout=OFFICIAL_NATIVE_CAPTURE_DEADLINE_SEC,
                            env=capture_env,
                        )
                        rung_trace.append({
                            "lead_days": int(rung_lead),
                            "cycle_hour": rung_cycle,
                            "run_init_utc": rung_run_init.isoformat().replace(
                                "+00:00", "Z"
                            ),
                            "transport": "ecmwf_s3_after_gcs_outage",
                            "returncode": completed.returncode,
                            "seconds": round(time.monotonic() - rung_started, 1),
                            "stderr_tail": (
                                (completed.stderr or "").strip()[-160:]
                                if completed.returncode != 0 else ""
                            ),
                            "stdout_reason": (
                                _capture_stdout_reason(completed.stdout)
                                if completed.returncode != 0 else ""
                            ),
                        })
                    if completed.returncode != 0 and _capture_text_is_network(
                        completed.stderr
                    ):
                        # The network, not this rung: an older rung would meet
                        # the same dead path.  Stop, and let the day back off.
                        network_failure.append(
                            (completed.stderr or "").strip()[-200:]
                        )
                        break
                    if completed.returncode == 0:
                        rung_run_init_utc = (
                            rung_run_init.isoformat().replace("+00:00", "Z")
                        )
                        # The capture writes the training history itself and
                        # says so on its receipt.  A refusal there leaves the
                        # downloaded runs perfectly servable, so it must not
                        # look like a clean pass either: carry the reason up.
                        try:
                            receipt = json.loads(completed.stdout or "{}")
                        except (TypeError, ValueError):
                            receipt = {}
                        if isinstance(receipt, Mapping):
                            ingress_blocked = str(
                                receipt.get(
                                    "historical_ingress_blocked_reason"
                                ) or ""
                            )
                            held_by_family = receipt.get(
                                "family_held_on_earlier_run"
                            )
                            if isinstance(held_by_family, Mapping):
                                families_held = {
                                    str(name): str(value)
                                    for name, value in held_by_family.items()
                                }
                            served = _served_run_init_utc(receipt)
                            by_family = receipt.get("run_init_utc_by_family")
                            if isinstance(by_family, Mapping):
                                family_runs.update({
                                    str(name): str(value)
                                    for name, value in by_family.items()
                                })
                            # Charter 195 (三): what the object stores saved.
                            if rung_trace and isinstance(
                                receipt.get("nwp_object_store"), Mapping
                            ):
                                rung_trace[-1]["object_store"] = dict(
                                    receipt["nwp_object_store"]
                                )
                        else:
                            served = None
                        # What the families served, not what was asked for.
                        candidate = served or rung_run_init_utc
                        if (
                            captured_run_init is None
                            or candidate > captured_run_init
                        ):
                            captured_run_init = candidate
                        last_success = completed
                        # A required family that had to hold left this rung
                        # short of what was asked.  Walk down while a rung
                        # newer than what was actually served remains -- the
                        # publishers may serve that one -- and stop once the
                        # next rung would only re-read what is already in
                        # hand.  Judged from the receipt alone: process
                        # memory of the held run is empty after a restart,
                        # and the first pass after one is exactly when the
                        # question matters most.
                        next_rung = (
                            run_ladder[rung_index + 1]
                            if rung_index + 1 < len(run_ladder) else None
                        )
                        # Charter 195 (四): a required family held on the
                        # network, or held while the probe sees this rung's run
                        # still landing, is waited for -- the walk would only
                        # fetch an older run the newest will replace minutes
                        # later (09-22 07:50Z: ECMWF 00Z half on the replica,
                        # the pass fell to 09-21 18Z).
                        required_held = [
                            name for name in REQUIRED_CAPTURE_FAMILIES
                            if name in families_held
                        ]
                        network_held[:] = [
                            name for name in required_held
                            if _capture_text_is_network(families_held[name])
                        ]
                        still_landing = [
                            name for name in required_held
                            if _probe_run_publishing(
                                pass_probe_state,
                                family=name,
                                run_init=rung_run_init,
                                event_date=event_date,
                                now=datetime.now(timezone.utc),
                            )
                        ]
                        if network_held or still_landing:
                            break
                        if (
                            candidate < rung_run_init_utc
                            and next_rung is not None
                            and next_rung[2].isoformat().replace("+00:00", "Z")
                            > candidate
                        ):
                            continue
                        break
                if last_success is not None:
                    completed = last_success
                if last_success is None and network_failure:
                    return {
                        "state": "NETWORK_UNAVAILABLE",
                        "reason": network_failure[-1],
                    }
                if completed is None or completed.returncode != 0:
                    # The tail, not the head.  A child that dies on an
                    # exception prints a traceback whose last line is the only
                    # part that names the cause, and taking the first 200
                    # characters kept the banner and the frame while cutting
                    # exactly that -- five hours of "run_ladder_exhausted"
                    # receipts that could not say the database was full.
                    stderr_text = (
                        (completed.stderr if completed is not None else "")
                        or ""
                    ).strip()
                    stdout_reason = (
                        _capture_stdout_reason(completed.stdout)
                        if completed is not None else ""
                    )
                    return {
                        "state": "FAILED",
                        "reason": (
                            "run_ladder_exhausted:"
                            f"capture_exit_{completed.returncode if completed is not None else 'none'}:"
                            f"{stderr_text[-200:] or stdout_reason[-200:]}"
                        ),
                    }
            except subprocess.TimeoutExpired:
                # Overrunning is an ordinary outcome, not an error: the scope is
                # skipped and retried after its own floor.
                return {
                    "state": "DEADLINE_EXCEEDED",
                    "reason": (
                        "capture_exceeded_"
                        f"{OFFICIAL_NATIVE_CAPTURE_DEADLINE_SEC:.0f}s"
                    ),
                }
            except Exception as exc:
                return {
                    "state": "FAILED",
                    "reason": f"{type(exc).__name__}:{str(exc)[:200]}",
                }
            # Captures finish concurrently and all merge into one shared file,
            # so serialise the read-modify-write.
            try:
                with self._official_native_capture_merge_lock:
                    merged = _merge_official_native_inbox(
                        inbox_path,
                        staging_path=staging_inbox,
                        as_of_utc=as_of_utc,
                        # The scope set is bounded by the live market registry,
                        # not by whatever the republisher inbox happens to hold.
                        # Gating on the republisher meant a scope it had not yet
                        # covered could never accept its official packet: ZUUU
                        # 2026-08-07 was captured successfully and then silently
                        # dropped at merge, leaving the station with no P0 at
                        # all.  Official capture exists precisely to cover what
                        # the republisher cannot.
                        allowed_scopes=_active_registry_scopes(
                            registry_path,
                            horizon=horizon,
                        ),
                        # Read here rather than inside the merge so the merge
                        # stays a pure function of what it is handed.
                        fitted_lead_buckets=_fitted_lead_buckets(
                            self.conn, as_of_utc=as_of_utc
                        ),
                    )
            except Exception as exc:
                return {
                    "state": "MERGE_FAILED",
                    "reason": f"{type(exc).__name__}:{str(exc)[:200]}",
                }
            if follow_new_runs and not hold_families:
                # Charter 192: bank the newer ICON/ECCC runs this ladder
                # reaches, after the pass's packets are merged and on a lane
                # of their own, so the download never delays the ECMWF/GEFS
                # run the pass was for.
                self._enqueue_follow_run_capture(
                    event_date=event_date,
                    run_ladder=run_ladder,
                    registry_path=registry_path,
                    capture_root=capture_root,
                    env=capture_env,
                )
            return {
                "state": "CAPTURED",
                "inbox_packet_count": merged["packet_count"],
                "pruned_packet_count": merged["pruned"],
                # Charter 193 (三): staged packets not merged because a system
                # in them was on an older run than the packet in service.
                "merge_refused_older_systems": dict(
                    merged.get("refused_older_systems") or {}
                ),
                # Which run this scope actually got, so a reader can tell a
                # fresh rung from a fallback without re-deriving the ladder.
                "captured_run_init_utc": captured_run_init,
                # Which families could not serve the rung and kept what they
                # had.  A pass where this is full and the run did not move is
                # a pass that refreshed the packet clock and nothing else.
                "families_held_on_earlier_run": families_held,
                # Served, but not archived: the runs above are merged and will
                # be compiled, while the training history stayed where it was.
                "historical_ingress_blocked_reason": ingress_blocked,
                # Charter 195 (四): required families that held on the network.
                "network_held_families": list(network_held),
                "hold_families": list(hold_families),
            }

        trigger = (
            f"recovery:{'required' if hold_families else 'full'}"
            if isinstance(arrival, Mapping) and arrival.get("family") == "recovery"
            else "listing_follow_reseat"
            if isinstance(arrival, Mapping)
            and arrival.get("family") == "listing_follow_reseat"
            else f"arrival:{arrival.get('family')}|{arrival.get('run_init_utc')}"
            if isinstance(arrival, Mapping)
            else f"listing:{listing_key[1]}" if listing_new and listing_key
            else "rotation"
        )
        attempt_started_utc = utc_now()

        def _logged_capture() -> dict[str, Any]:
            started = time.monotonic()
            try:
                outcome = _run_capture()
            except Exception as exc:  # noqa: BLE001 -- recorded, then raised
                outcome = {
                    "state": "FAILED",
                    "reason": f"{type(exc).__name__}:{str(exc)[:200]}",
                }
            outcome = {
                **outcome,
                "run_init_utc_by_family": dict(family_runs),
                "rung_trace": list(rung_trace),
                "trigger": trigger,
            }
            self._log_capture_attempt({
                "event_date": event_date,
                "trigger": trigger,
                "started_at_utc": attempt_started_utc,
                "finished_at_utc": utc_now(),
                "seconds": round(time.monotonic() - started, 1),
                "state": str(outcome.get("state") or ""),
                "reason": str(outcome.get("reason") or "")[:200],
                "captured_run_init_utc": outcome.get("captured_run_init_utc"),
                "run_init_utc_by_family": dict(family_runs),
                "families_held_on_earlier_run": dict(
                    outcome.get("families_held_on_earlier_run") or {}
                ),
                "network_held_families": list(
                    outcome.get("network_held_families") or ()
                ),
                "hold_families": list(hold_families),
                "merge_refused_older_systems": dict(
                    outcome.get("merge_refused_older_systems") or {}
                ),
                "rungs": list(rung_trace),
            })
            return outcome

        future = self._official_native_capture_pool.submit(_logged_capture)
        inflight[scope_key] = future
        return {
            "state": "SUBMITTED",
            "station_id": station_id,
            "event_date": event_date,
            "trigger": trigger,
            "in_flight": len(inflight),
            "last_completed": dict(results_by_date.get(event_date) or {}),
            "calls_order_gateway": False,
            "places_orders": False,
            "live_submit_authorized": False,
            "orders_submitted": 0,
        }

    def _enqueue_follow_run_capture(
        self,
        *,
        event_date: str,
        run_ladder: Sequence[tuple[int, int | None, datetime]],
        registry_path: Path,
        capture_root: Path,
        env: Mapping[str, str],
    ) -> str:
        """Charter 192: queue the follow-run capture for one event date.

        One worker, one date at a time: a follow capture pulls up to ~0.5GiB
        of ICON through DWD's open-data server, whose connection ceiling sits
        near 24 (16 per pass already), so follow captures never stack and
        each asks with half a pass's connections.  A date already queued is
        not queued twice; its job reads every rung it was given.
        """

        rungs = [
            (int(lead), cycle)
            for lead, cycle, _run_init in run_ladder
            if any(
                follow_run.follow_cycle_for_rung(family, int(lead), cycle)
                is not None
                for family in follow_run.FOLLOW_FAMILIES
            )
        ]
        # Charter 193 amendment: a run followed per event date (ECMWF D-3 18Z)
        # is asked for until its file is on disk, whatever the rungs.
        event_run_missing = any(
            not follow_run.follow_archive_path(
                capture_root, family, event_date, lead, hour
            ).is_file()
            for family in follow_run.EVENT_RUN_FAMILIES
            for lead, hour in follow_run.event_follow_runs(family)
        )
        # Charter 263 (四): ... or its file is on disk without a station
        # listed since, which the job's revisit adds.  Each gap is asked about
        # once: a supplement that fails leaves the same gap, and re-queueing
        # it every pass would re-download for nothing; the arrival and rung
        # triggers keep queueing the job as they always did.
        new_gaps = self._unfollowed_event_run_gaps(
            event_date=event_date,
            registry_path=registry_path,
            capture_root=capture_root,
        )
        if not rungs and not event_run_missing and not new_gaps:
            return "NO_FOLLOW_RUNG"
        with _FOLLOW_LANE_LOCK:
            pool = getattr(self, "_official_native_follow_pool", None)
            if pool is None:
                pool = ThreadPoolExecutor(
                    max_workers=1,
                    thread_name_prefix="official-native-follow",
                )
                self._official_native_follow_pool = pool
            queued: dict[str, Any] = getattr(
                self, "_official_native_follow_inflight", None
            ) or {}
            self._official_native_follow_inflight = queued
            for key in [key for key, fut in queued.items() if fut.done()]:
                queued.pop(key, None)
            if event_date in queued:
                return "ALREADY_QUEUED"
            command = [
                sys.executable,
                str(
                    ROOT / "scripts"
                    / "capture_official_native_ensemble_forward.py"
                ),
                "--follow-capture-only",
                "--event-date", event_date,
                "--market-registry", str(registry_path),
                "--capture-root", str(capture_root),
                "--timeout-seconds", str(OFFICIAL_NATIVE_CAPTURE_TIMEOUT_SEC),
                "--icon-download-workers", str(FOLLOW_ICON_DOWNLOAD_WORKERS),
                "--commit",
            ]
            for lead, cycle in rungs:
                command += [
                    "--follow-rung",
                    f"{lead}:{'default' if cycle is None else cycle}",
                ]
            follow_env = dict(env)

            def _run_follow() -> dict[str, Any]:
                try:
                    completed = subprocess.run(
                        command,
                        cwd=str(ROOT),
                        capture_output=True,
                        text=True,
                        timeout=FOLLOW_RUN_CAPTURE_DEADLINE_SEC,
                        env=follow_env,
                    )
                except subprocess.TimeoutExpired:
                    return {"state": "DEADLINE_EXCEEDED"}
                except Exception as exc:  # noqa: BLE001 - never the pass's
                    return {
                        "state": "FAILED",
                        "reason": f"{type(exc).__name__}:{str(exc)[:200]}",
                    }
                try:
                    receipt = json.loads(completed.stdout or "{}")
                except (TypeError, ValueError):
                    receipt = {}
                outcome = {
                    "state": (
                        str(receipt.get("state") or "")
                        if completed.returncode == 0
                        else "FAILED"
                    ),
                    "returncode": completed.returncode,
                    "receipt": receipt if isinstance(receipt, Mapping) else {},
                    "stderr_tail": (completed.stderr or "").strip()[-200:],
                }
                # The newest outcome per date, for whoever asks what the
                # follow lane last did (the futures are reaped on the next
                # queue).
                with _FOLLOW_LANE_LOCK:
                    last = getattr(
                        self, "_official_native_follow_last_result_by_date", None
                    )
                    if last is None:
                        last = {}
                        self._official_native_follow_last_result_by_date = last
                    last[event_date] = outcome
                return outcome

            queued[event_date] = pool.submit(_run_follow)
            if new_gaps:
                # Recorded only once the job that reads them is queued: one
                # already running started from an older registry and may not
                # hold the new stations, so its gap is asked about again.
                seen = getattr(
                    self, "_official_native_follow_gaps_seen", None
                )
                if seen is None:
                    seen = set()
                    self._official_native_follow_gaps_seen = seen
                seen.update(new_gaps)
                # The packets are built by a pass, not by the follow job: the
                # listing step re-runs the day's pass once this job is done.
                reseat = getattr(
                    self, "_official_native_follow_reseat", None
                )
                if reseat is None:
                    reseat = {}
                    self._official_native_follow_reseat = reseat
                reseat[event_date] = sorted({gap[1] for gap in new_gaps})
        return "QUEUED"

    def _unfollowed_event_run_gaps(
        self,
        *,
        event_date: str,
        registry_path: Path,
        capture_root: Path,
    ) -> set[tuple[str, str, tuple[str, ...]]]:
        """Charter 263 (四): event-run station gaps no follow job has been given.

        ``(event_date, file name, missing stations)`` for every held event-run
        file (``follow_run.event_run_station_gaps``) lacking a station the
        forward registry lists for the day and the run covers -- the same
        listing ``capture_follow_runs`` reads (active, source-eligible rows)
        -- less the gaps already handed to a queued job.  Never raises: a gap
        check that cannot read leaves the follow lane exactly as it was.
        """

        try:
            registry = load_market_registry_snapshot(registry_path)
            station_timezones: dict[str, str] = {}
            for row in registry.get("rows") or ():
                if not isinstance(row, Mapping):
                    continue
                if (
                    str(row.get("event_date") or "") != str(event_date)
                    or int(row.get("market_active") or 0) != 1
                    or int(row.get("source_eligible") or 0) != 1
                ):
                    continue
                station = str(row.get("station_id") or "").strip().upper()
                zone = str(row.get("settlement_timezone") or "").strip()
                if station and zone:
                    station_timezones.setdefault(station, zone)
            if not station_timezones:
                return set()
            gaps = follow_run.event_run_station_gaps(
                capture_root,
                event_date=str(event_date),
                station_timezones=station_timezones,
                as_of=datetime.now(timezone.utc),
            )
        except Exception:  # noqa: BLE001 - the follow lane's other triggers stand
            return set()
        seen = getattr(self, "_official_native_follow_gaps_seen", None) or set()
        return {
            (str(event_date), str(gap["path"]), tuple(gap["missing_station_ids"]))
            for gap in gaps
        } - seen

    def _metar_trajectory_training_due(
        self, *, station_id: str
    ) -> tuple[bool, str, str]:
        """Whether this station's newest settled day lacks artifact coverage.

        Returns ``(due, settlement_timezone, latest_truth_day)``.  Coverage is
        judged against ``trained_through_utc`` of the newest trajectory
        artifact: folds only exist for settled days, so an artifact trained
        through the latest settled day's close cannot gain evidence until the
        next day settles, and rerunning the gate before then is a no-op by
        construction.
        """

        # The read-only handle: this runs on the network-prefetch worker, which
        # deliberately holds no write connection to the target SSOT.  Requiring
        # ``commit_conn`` here silently reported NOT_CONFIGURED on every cycle
        # and the pass never fired.  All queries in this method are reads; the
        # only write in the chain is the fit subprocess's own gated commit.
        read_conn = getattr(self, "conn", None) or self.commit_conn
        if read_conn is None:
            return False, "", ""
        row = read_conn.execute(
            "SELECT settlement_timezone, MAX(local_date) "
            "FROM calibration_station_daily_high_truth "
            "WHERE station_id=? AND qc_status='ACCEPTED'",
            (station_id,),
        ).fetchone()
        if row is None or not row[0] or not row[1]:
            return False, "", ""
        timezone_name, latest_day = str(row[0]), str(row[1])
        day_end = settlement_day_window(latest_day, timezone_name)[
            "target_day_end_utc"
        ]
        covered = read_conn.execute(
            "SELECT MAX(trained_through_utc) "
            "FROM basket_probability_evidence_artifact "
            "WHERE station_id=? AND artifact_kind='METAR_TRAJECTORY_LIKELIHOOD'",
            (station_id,),
        ).fetchone()
        newest = str((covered or [None])[0] or "")
        if not newest:
            return True, timezone_name, latest_day
        # Parsed, not lexicographic: trained_through carries milliseconds and
        # the settlement window does not, and "…00.000Z" sorts before "…00Z"
        # as text -- a covered station would look forever due.
        try:
            covered_at = datetime.fromisoformat(newest.replace("Z", "+00:00"))
            closes_at = datetime.fromisoformat(
                str(day_end).replace("Z", "+00:00")
            )
        except ValueError:
            return True, timezone_name, latest_day
        # Content-window artifacts stamp trained_through one second inside
        # the newest fold day's close (see the training packet builder), so
        # coverage is judged against the same instant; comparing against the
        # exact close would find every fresh artifact forever due.  A stamp
        # strictly past the close can only be the retired wall-clock
        # semantics -- a content window ends inside its own day -- and such
        # an artifact trips the serve-side leakage gate for every event day
        # that began before the sweep ran, so it is due one refit now rather
        # than after the next day settles (12 stations spent 2026-08-20
        # locked out of P1 rebase waiting exactly that long).  A stamp
        # exactly at the close remains covered, as it always was.
        if covered_at < closes_at - timedelta(seconds=1) or (
            covered_at > closes_at
        ):
            return True, timezone_name, latest_day
        # Training coverage is not the only way an artifact stops being
        # servable.  The consumer builds its scope key from the P0 root's
        # own ``season_bin``, so an artifact emitted under a different
        # season label is unreachable however current its folds are -- and
        # the miss is silent, falling back to applied strength 0.  That is
        # what charter 62 did on 2026-08-25: the lineage moved to the
        # station-local vocabulary, every artifact still answered to the
        # calendar trigram, and P1's soft likelihood went from 72% coverage
        # to nil in two days without a single blocker being recorded.  A
        # season the serving side no longer asks for is staleness, and this
        # is where staleness is decided.
        served_season = station_season_bin(station_id, latest_day)
        emitted = read_conn.execute(
            "SELECT scope_key FROM basket_probability_evidence_artifact"
            " WHERE station_id=? AND artifact_kind='METAR_TRAJECTORY_LIKELIHOOD'"
            " ORDER BY trained_through_utc DESC LIMIT 1",
            (station_id,),
        ).fetchone()
        if emitted is not None and str(emitted[0] or ""):
            parts = str(emitted[0]).split("|")
            if len(parts) > 1 and parts[1] != served_season:
                return True, timezone_name, latest_day
        return False, timezone_name, latest_day

    def _run_metar_trajectory_training(
        self, *, as_of_utc: str
    ) -> dict[str, Any]:
        """Run the packet->fit->gated-persist chain for one due station.

        One station per cycle, rotated, on its own single-worker pool -- the
        same shape as the ICON daily pass.  The subprocesses read the target
        SSOT and canonical archive and only the fit's ``--commit`` step writes,
        through the evidence store's validated inserts.
        """

        boundary = {
            "calls_order_gateway": False,
            "places_orders": False,
            "live_submit_authorized": False,
            "orders_submitted": 0,
        }
        if not LEGACY_P1_ENABLED:
            return {"state": "SKIPPED_RETIRED_LEGACY_P1", **boundary}
        if (
            (getattr(self, "conn", None) is None and self.commit_conn is None)
            or self.canonical_source_db_path is None
            or not self.station_allowlist
        ):
            return {"state": "NOT_CONFIGURED", **boundary}
        inflight = getattr(self, "_metar_trajectory_inflight", None)
        if inflight is not None and not inflight.done():
            return {"state": "IN_FLIGHT", **boundary}
        cursor = int(getattr(self, "_metar_trajectory_station_cursor", 0))
        throttle: dict[str, float] = getattr(
            self, "_metar_trajectory_attempts", None
        ) or {}
        self._metar_trajectory_attempts = throttle
        now_mono = time.monotonic()
        chosen: tuple[str, str, str] | None = None
        for offset in range(len(self.station_allowlist)):
            station = self.station_allowlist[
                (cursor + offset) % len(self.station_allowlist)
            ]
            last = throttle.get(station)
            if (
                last is not None
                and now_mono - last < METAR_TRAJECTORY_TRAINING_RETRY_SEC
            ):
                continue
            try:
                due, timezone_name, latest_day = (
                    self._metar_trajectory_training_due(station_id=station)
                )
            except Exception:
                continue
            if due:
                chosen = (station, timezone_name, latest_day)
                self._metar_trajectory_station_cursor = (
                    cursor + offset + 1
                ) % len(self.station_allowlist)
                break
        if chosen is None:
            self._metar_trajectory_station_cursor = (
                cursor + 1
            ) % len(self.station_allowlist)
            return {"state": "NOT_DUE", **boundary}
        station, timezone_name, latest_day = chosen
        throttle[station] = now_mono
        generation = 1 + int(
            (getattr(self, "conn", None) or self.commit_conn).execute(
                "SELECT COUNT(*) FROM basket_probability_evidence_artifact "
                "WHERE station_id=? "
                "AND artifact_kind='METAR_TRAJECTORY_LIKELIHOOD'",
                (station,),
            ).fetchone()[0]
        )
        target_db = str(self.db_path)
        archive_db = str(self.canonical_source_db_path)
        work_root = self.nwp_runtime_root / "metar_trajectory_training"
        work_root.mkdir(parents=True, exist_ok=True)
        valid_until = (
            datetime.fromisoformat(as_of_utc.replace("Z", "+00:00"))
            + timedelta(days=METAR_TRAJECTORY_ARTIFACT_VALID_DAYS)
        ).astimezone(timezone.utc).isoformat(
            timespec="milliseconds"
        ).replace("+00:00", "Z")

        def _train() -> dict[str, Any]:
            outcomes: list[dict[str, Any]] = []
            for bucket in METAR_TRAJECTORY_TRAINING_BUCKETS:
                prefix = work_root / f"{station}_{bucket.lower()}"
                packet_path = Path(f"{prefix}_packet.json")
                build = subprocess.run(
                    [
                        sys.executable,
                        str(
                            ROOT
                            / "scripts"
                            / "build_bayes_basket_target_metar_trajectory_training_packet.py"
                        ),
                        "--target-db", target_db,
                        "--archive-db", archive_db,
                        "--station-id", station,
                        "--settlement-timezone", timezone_name,
                        "--local-time-bucket", bucket,
                        "--decided-at-utc", as_of_utc,
                        "--valid-from-utc", as_of_utc,
                        "--valid-until-utc", valid_until,
                        "--generation", str(generation),
                        # Fold cutoffs anchor to the first report after the
                        # bucket start, matching how runtime P1 is actually
                        # evaluated -- and without it every sparse-archive day
                        # (5 reports/day before 2026-08-01) fails the
                        # bucket-start prefix requirement outright.
                        "--anchor-to-first-report",
                        # Physical conditioning only (user ruling,
                        # 2026-08-21): the layer predicts the day's maximum
                        # from observed METAR state, it does not redistribute
                        # around the model's own curve.  Newly fitted
                        # artifacts carry the physical method; incumbent
                        # hourly-curve activations keep serving their scopes
                        # until a physical fit outranks them by generation,
                        # which is the codebase's standing cutover rule.
                        "--method", "physical",
                        "--output", str(packet_path),
                    ],
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    timeout=METAR_TRAJECTORY_TRAINING_DEADLINE_SEC,
                )
                if build.returncode != 0:
                    outcomes.append({
                        "local_time_bucket": bucket,
                        "state": "PACKET_FAILED",
                        "reason": (build.stderr or "").strip()[-200:],
                    })
                    continue
                fit = subprocess.run(
                    [
                        sys.executable,
                        str(
                            ROOT
                            / "scripts"
                            / "build_bayes_basket_target_metar_trajectory_oos.py"
                        ),
                        "--input", str(packet_path),
                        "--output", str(Path(f"{prefix}_artifact.json")),
                        "--packet-output", str(Path(f"{prefix}_oos.json")),
                        "--db", target_db,
                        "--commit",
                    ],
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    timeout=METAR_TRAJECTORY_TRAINING_DEADLINE_SEC,
                )
                if fit.returncode != 0:
                    # A nonzero exit covers two very different situations, and
                    # the packet output tells them apart: BLOCKED_EVIDENCE is
                    # the gate saying "not enough curve-complete folds yet",
                    # which is the expected state for every station whose
                    # recent days have not settled -- an error label there
                    # would make the receipt cry wolf on all 45 stations.
                    blocked_reason = ""
                    try:
                        blocked = json.loads(
                            Path(f"{prefix}_oos.json").read_text(
                                encoding="utf-8"
                            )
                        )
                        if blocked.get("state") == "BLOCKED_EVIDENCE":
                            blocked_reason = str(blocked.get("reason") or "")
                    except Exception:
                        pass
                    outcomes.append({
                        "local_time_bucket": bucket,
                        "state": (
                            "BLOCKED_EVIDENCE"
                            if blocked_reason
                            else "FIT_FAILED"
                        ),
                        "reason": (
                            blocked_reason
                            or (fit.stderr or "").strip()[-200:]
                        ),
                    })
                    continue
                summary: dict[str, Any] = {}
                try:
                    summary = json.loads(
                        (fit.stdout or "").strip().splitlines()[-1]
                    )
                except Exception:
                    pass
                outcomes.append({
                    "local_time_bucket": bucket,
                    "state": (
                        "PROMOTED"
                        if summary.get("oos_gate_passed")
                        else "GATE_REJECTED"
                    ),
                    "artifact_id": summary.get("artifact_id"),
                    "ingress": summary.get("ingress"),
                })
            result = {
                "station_id": station,
                "latest_truth_day": latest_day,
                "generation": generation,
                "outcomes": outcomes,
            }
            self._metar_trajectory_last_result = result
            return result

        pool = getattr(self, "_metar_trajectory_pool", None)
        if pool is None:
            self._metar_trajectory_pool = ThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix="metar-trajectory-training",
            )
            pool = self._metar_trajectory_pool
        self._metar_trajectory_inflight = pool.submit(_train)
        return {
            "state": "SUBMITTED",
            "station_id": station,
            "latest_truth_day": latest_day,
            "last_completed": dict(
                getattr(self, "_metar_trajectory_last_result", {}) or {}
            ),
            **boundary,
        }

    def _preclear_pending_corrections(
        self, *, as_of_utc: str
    ) -> dict[str, Any]:
        """Clear live correction halts before P1 compiles, in this cycle.

        Corrections land on seven to seventeen stations every day, and each
        one fail-closes its station-day's P1 until a review receipt exists.
        Every prior clearing agent was a timer -- a six-hour worker pass, a
        hosted sweep in a contended lane -- so the halt's duration was set
        by scheduler health, measured at forty-three minutes median and
        sixteen hours worst.  The condition is knowable before P1 runs for
        the price of one indexed count, and the policy run itself is around
        a second, so the cycle clears its own path: detect, run the standing
        policy synchronously, then compile P1 against a clean gate.  The
        timers stay as backstops; a genuine conflict still refuses and still
        halts, which is that gate's job.
        """

        boundary = {
            "calls_order_gateway": False,
            "places_orders": False,
            "live_submit_authorized": False,
            "orders_submitted": 0,
        }
        if self.canonical_source_conn is None:
            return {"state": "NOT_CONFIGURED", **boundary}
        try:
            pending = pending_correction_review_count(
                self.canonical_source_conn, as_of_utc=as_of_utc
            )
        except Exception as exc:  # noqa: BLE001
            return {
                "state": "PROBE_FAILED",
                "reason": f"{type(exc).__name__}:{str(exc)[:160]}",
                **boundary,
            }
        if pending <= 0:
            return {"state": "NOTHING_PENDING", "pending": 0, **boundary}
        inflight = getattr(self, "_correction_auto_clear_inflight", None)
        if inflight is not None and not inflight.done():
            # The six-hour pass is already running; wait for it rather than
            # racing a second policy subprocess against the same archive.
            try:
                inflight.result(timeout=CORRECTION_PRECLEAR_DEADLINE_SEC)
            except Exception as exc:  # noqa: BLE001
                return {
                    "state": "INFLIGHT_WAIT_FAILED",
                    "pending": pending,
                    "reason": f"{type(exc).__name__}:{str(exc)[:160]}",
                    **boundary,
                }
            return {"state": "INFLIGHT_COMPLETED", "pending": pending, **boundary}
        since = (
            datetime.fromisoformat(as_of_utc.replace("Z", "+00:00"))
            .astimezone(timezone.utc)
            .date()
            - timedelta(days=CORRECTION_PRECLEAR_WINDOW_DAYS)
        ).isoformat()
        command = [
            sys.executable,
            str(
                ROOT / "scripts" / "auto_clear_pending_correction_reviews.py"
            ),
            "--archive-db", str(self.canonical_source_db_path),
            "--target-db", str(self.db_path),
            "--since", since,
            "--as-of-utc", as_of_utc,
            "--commit",
        ]
        try:
            completed = subprocess.run(
                command,
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=CORRECTION_PRECLEAR_DEADLINE_SEC,
            )
        except Exception as exc:  # noqa: BLE001
            return {
                "state": "FAILED",
                "pending": pending,
                "reason": f"{type(exc).__name__}:{str(exc)[:160]}",
                **boundary,
            }
        # A completed pre-clear satisfies the six-hour pass's purpose for
        # this window, so stamp its throttle rather than letting both run.
        self._correction_auto_clear_last_mono = time.monotonic()
        summary: dict[str, Any] = {}
        try:
            summary = json.loads(
                (completed.stdout or "").strip().splitlines()[-1]
            )
        except Exception:  # noqa: BLE001
            pass
        return {
            "state": "CLEARED" if completed.returncode == 0 else "PARTIAL",
            "pending": pending,
            "since": since,
            "cleared_scope_count": summary.get("cleared_scope_count"),
            "cleared_observation_count": summary.get(
                "cleared_observation_count"
            ),
            "skipped_count": summary.get("skipped_count"),
            "stderr": (completed.stderr or "").strip()[-200:],
            **boundary,
        }

    def _materialize_truth_increment(
        self, *, as_of_utc: str
    ) -> dict[str, Any]:
        """Materialize settled truth for the live edge, inside the cycle.

        Truth's only retry engine was a timer-driven sweep in a contended
        maintenance lane, so its freshness was set by scheduler health --
        starved by launchd stacking once, by lane oversubscription once,
        and by five deploy restarts in one day resetting its queue place.
        Coverage never actually broke (449 of 450 recent station-days have
        truth), but the engine's staleness alarm fired every deploy day
        because nothing else would have retried.  The cycle is the one loop
        with a heartbeat and a watchdog, so it now materializes newly
        closed station-days itself: the same per-scope materializer, a
        short window, a hard cap per cycle.  The hosted sweep keeps the
        forty-five-day deep window and remains the backstop.
        """

        boundary = {
            "calls_order_gateway": False,
            "places_orders": False,
            "live_submit_authorized": False,
            "orders_submitted": 0,
        }
        if self.commit_conn is None or self.canonical_source_conn is None:
            return {"state": "NOT_CONFIGURED", **boundary}
        window_start = str(
            (
                datetime.fromisoformat(as_of_utc.replace("Z", "+00:00"))
                .astimezone(timezone.utc)
                - timedelta(days=TRUTH_INCREMENT_WINDOW_DAYS)
            ).date()
        )
        # Who is owed a truth row: a registry scope that some snapshot called
        # eligible, inside the window, with no accepted truth yet -- the same
        # question as always, asked without reading the registry table.
        #
        # It was one statement over the whole registry, and no index let it
        # avoid reading every row's table page: 23-25s on 2026-09-14, every
        # cycle this stage ran.  It also handed back the scopes it could never
        # write -- today's and the listed days, whose settlement days have not
        # closed -- and they sort first once the older days all hold truth, so
        # the stage spent 43-204 seconds a turn asking twelve of them and
        # recording ``skipped_open_settlement_day`` twelve times.  Both halves
        # now come from the per-snapshot registry answers, and a scope whose
        # day is still open in every timezone the registry has named for it is
        # set aside before the cap rather than after it: the materializer would
        # skip it on that same comparison, so nothing it could write is lost,
        # and a closed day behind it is no longer kept waiting.
        try:
            truth_scopes = {
                (str(row[0]), str(row[1]))
                for row in self.commit_conn.execute(
                    "SELECT DISTINCT station_id, local_date"
                    " FROM calibration_station_daily_high_truth"
                    " WHERE qc_status='ACCEPTED' AND local_date>=?",
                    (window_start,),
                )
            }
            eligible = registry_eligible_scopes(self.commit_conn)
            zones_by_scope: dict[tuple[str, str], set[str]] = {}
            for zone_station, zone_day, zone in (
                registry_scope_timezone_triples(self.commit_conn)
            ):
                zones_by_scope.setdefault(
                    (str(zone_station), str(zone_day)), set()
                ).add(str(zone or ""))
            as_of_clock = datetime.fromisoformat(
                as_of_utc.replace("Z", "+00:00")
            ).astimezone(timezone.utc)
            pending: list[tuple[str, str]] = []
            not_closed = 0
            for day, station in sorted(
                (str(day), str(station))
                for station, day in eligible
                if station is not None and day is not None
            ):
                if day < window_start or (station, day) in truth_scopes:
                    continue
                if _settlement_day_open_in_every_zone(
                    day, zones_by_scope.get((station, day), set()), as_of_clock
                ):
                    not_closed += 1
                    continue
                # The probe above finds any registry row that ever said
                # eligible.  The sweep asks the same question and has to get
                # the same answer, or the two engines disagree about who is
                # owed a truth row: a scope the registry has since stopped
                # admitting would leave the sweep and come straight back here.
                # See ``registry_scope_still_eligible``.
                if not registry_scope_still_eligible(
                    self.commit_conn, station_id=station, event_date=day
                ):
                    continue
                pending.append((station, day))
                if len(pending) >= TRUTH_INCREMENT_MAX_SCOPES:
                    break
        except sqlite3.OperationalError as exc:
            return {
                "state": "PROBE_FAILED",
                "reason": f"{type(exc).__name__}:{str(exc)[:160]}",
                **boundary,
            }
        outcomes: dict[str, int] = {}
        refusals: dict[str, int] = {}
        committed: list[str] = []
        for station, day in pending:
            try:
                result = materialize_settled_station_truth(
                    self.commit_conn,
                    self.canonical_source_conn,
                    station_id=str(station),
                    event_date=str(day),
                    as_of_utc=as_of_utc,
                )
            except sqlite3.OperationalError as exc:
                if "locked" in str(exc) or "busy" in str(exc):
                    outcomes["deferred_locked"] = (
                        outcomes.get("deferred_locked", 0) + 1
                    )
                    self.commit_conn.rollback()
                    continue
                raise
            except ContractError as exc:
                reason = str(exc).split(":", 1)[0].strip() or "unknown"
                refusals[reason] = refusals.get(reason, 0) + 1
                outcomes["refused"] = outcomes.get("refused", 0) + 1
                self.commit_conn.rollback()
                continue
            state = str(result.get("state") or "unknown")
            outcomes[state] = outcomes.get(state, 0) + 1
            if result.get("wrote"):
                self.commit_conn.commit()
                committed.append(f"{station}|{day}")
            else:
                self.commit_conn.rollback()
        return {
            "state": "COMMITTED" if not pending or committed or all(
                key in {
                    "skipped_open_settlement_day", "refused", "idempotent",
                    "deferred_locked",
                }
                for key in outcomes
            ) else "PARTIAL",
            "checked_at_utc": as_of_utc,
            "window_start": window_start,
            "backlog": len(pending),
            # Owed a row but not yet writable: the settlement day is still open.
            "not_closed_scope_count": not_closed,
            "outcomes": outcomes,
            "refusals": refusals,
            "committed_scopes": committed[:12],
            **boundary,
        }

    def _run_correction_auto_clear(self, *, as_of_utc: str) -> dict[str, Any]:
        """Resolve pending correction halts by standing policy, on a schedule.

        The decision each correction gets follows from the report itself and is
        checked against the stored evidence, so this schedules an existing
        policy rather than deciding anything here.  It runs as a subprocess
        because the receipts belong in the canonical archive, which this worker
        holds read-only by design.
        """

        boundary = {
            "calls_order_gateway": False,
            "places_orders": False,
            "live_submit_authorized": False,
            "orders_submitted": 0,
        }
        if self.canonical_source_db_path is None:
            return {"state": "NOT_CONFIGURED", **boundary}
        inflight = getattr(self, "_correction_auto_clear_inflight", None)
        if inflight is not None and not inflight.done():
            return {"state": "IN_FLIGHT", **boundary}
        now_mono = time.monotonic()
        last_attempt = getattr(self, "_correction_auto_clear_last_mono", None)
        if (
            last_attempt is not None
            and now_mono - last_attempt < CORRECTION_AUTO_CLEAR_RETRY_SEC
        ):
            return {
                "state": "THROTTLED",
                "retry_in_seconds": round(
                    CORRECTION_AUTO_CLEAR_RETRY_SEC - (now_mono - last_attempt),
                    1,
                ),
                **boundary,
            }
        self._correction_auto_clear_last_mono = now_mono
        since = (
            datetime.fromisoformat(as_of_utc.replace("Z", "+00:00"))
            .astimezone(timezone.utc)
            .date()
            - timedelta(days=CORRECTION_AUTO_CLEAR_WINDOW_DAYS)
        ).isoformat()
        command = [
            sys.executable,
            str(
                ROOT / "scripts" / "auto_clear_pending_correction_reviews.py"
            ),
            "--archive-db", str(self.canonical_source_db_path),
            "--target-db", str(self.db_path),
            "--since", since,
            "--as-of-utc", as_of_utc,
            "--commit",
        ]

        def _run() -> dict[str, Any]:
            try:
                completed = subprocess.run(
                    command,
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    timeout=CORRECTION_AUTO_CLEAR_DEADLINE_SEC,
                )
            except Exception as exc:
                result = {
                    "state": "FAILED",
                    "reason": f"{type(exc).__name__}:{str(exc)[:200]}",
                }
                self._correction_auto_clear_last_result = result
                return result
            summary: dict[str, Any] = {}
            try:
                summary = json.loads(
                    (completed.stdout or "").strip().splitlines()[-1]
                )
            except Exception:
                pass
            result = {
                "state": "CLEARED" if completed.returncode == 0 else "PARTIAL",
                "since": since,
                "candidate_scope_count": summary.get("candidate_scope_count"),
                "cleared_scope_count": summary.get("cleared_scope_count"),
                "cleared_observation_count": summary.get(
                    "cleared_observation_count"
                ),
                "skipped_count": summary.get("skipped_count"),
                "stderr": (completed.stderr or "").strip()[-200:],
            }
            self._correction_auto_clear_last_result = result
            return result

        pool = getattr(self, "_correction_auto_clear_pool", None)
        if pool is None:
            self._correction_auto_clear_pool = ThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix="correction-auto-clear",
            )
            pool = self._correction_auto_clear_pool
        self._correction_auto_clear_inflight = pool.submit(_run)
        return {
            "state": "SUBMITTED",
            "since": since,
            "last_completed": dict(
                getattr(self, "_correction_auto_clear_last_result", {}) or {}
            ),
            **boundary,
        }

    def _historical_taf_capture_stations(self) -> list[str]:
        """The allowlisted stations whose TAF has ever carried a TX group.

        ``TX``/``TN`` are optional in a TAF and a large part of the network --
        every US station among them -- simply never publishes them.  Those
        stations cannot produce a calibration sample no matter how often they
        are captured, and the AWC response budget is shared, so spending it on
        them takes it from the stations that can.

        Derived from what the archive has actually yielded rather than from a
        hardcoded list, so a station that starts publishing TX is picked up.
        Before anything has been captured the question cannot be answered yet,
        and the whole allowlist is tried once.
        """

        allowlist = list(getattr(self, "station_allowlist", ()) or ())
        read_conn = getattr(self, "conn", None) or self.commit_conn
        if read_conn is None or not allowlist:
            return allowlist
        try:
            rows = read_conn.execute(
                "SELECT DISTINCT station_id "
                "FROM calibration_historical_taf_capture "
                "WHERE tx_c IS NOT NULL"
            ).fetchall()
        except Exception:
            return allowlist
        yielded = {str(row[0]).strip().upper() for row in rows}
        if not yielded:
            return allowlist
        return [station for station in allowlist if station in yielded]






    def _capture_historical_taf_daily(
        self, *, as_of_utc: str
    ) -> dict[str, Any]:
        """Re-capture the closed days still inside AWC's 30-day window.

        The capture subprocess writes bounded archive files and a receipt;
        the pass then ingests them into the calibration table, batched under
        the ingest CLI's archive cap.  Ingest is a frozen-fact replay, so the
        rolling window's unchanged days verify rather than duplicate.  No
        order gateway is ever touched.
        """

        boundary = {
            "calls_order_gateway": False,
            "places_orders": False,
            "live_submit_authorized": False,
            "orders_submitted": 0,
        }
        stations = self._historical_taf_capture_stations()
        if not stations:
            return {"state": "NOT_CONFIGURED", **boundary}
        inflight = getattr(self, "_historical_taf_capture_inflight", None)
        if inflight is not None and not inflight.done():
            return {"state": "IN_FLIGHT", **boundary}
        capture_root = self.nwp_runtime_root / "historical_taf_multianchor"
        receipt_path = capture_root / "receipt.json"
        now_mono = time.monotonic()
        last_attempt = getattr(self, "_historical_taf_capture_last_mono", None)
        if last_attempt is None:
            # The throttle has to survive a restart, because the work does.
            # Held only in memory it is None on every fresh worker, so the
            # full seven-day, seventeen-station AWC capture and its
            # forty-archive ingest fired on the first cycle after every
            # restart -- six times on 2026-09-01, against a bound that says
            # once a day.  That is the AWC traffic six times over and, until
            # the ingest's lock was split, six chances to stall a cycle.
            #
            # The receipt the capture subprocess writes on completion is the
            # durable record of when it last ran, so read its age and seed
            # the in-memory clock from it.  A capture that failed leaves an
            # older receipt and is retried, which is the behaviour wanted.
            try:
                receipt_age_sec = max(
                    0.0, time.time() - receipt_path.stat().st_mtime
                )
            except OSError:
                receipt_age_sec = None
            if (
                receipt_age_sec is not None
                and receipt_age_sec < HISTORICAL_TAF_CAPTURE_RETRY_SEC
            ):
                last_attempt = now_mono - receipt_age_sec
                self._historical_taf_capture_last_mono = last_attempt
        if (
            last_attempt is not None
            and now_mono - last_attempt < HISTORICAL_TAF_CAPTURE_RETRY_SEC
        ):
            return {
                "state": "THROTTLED",
                "retry_in_seconds": round(
                    HISTORICAL_TAF_CAPTURE_RETRY_SEC
                    - (now_mono - last_attempt),
                    1,
                ),
                **boundary,
            }
        self._historical_taf_capture_last_mono = now_mono
        as_of_day = datetime.fromisoformat(
            as_of_utc.replace("Z", "+00:00")
        ).astimezone(timezone.utc).date()
        end_date = as_of_day - timedelta(days=HISTORICAL_TAF_CAPTURE_LAG_DAYS)
        start_date = end_date - timedelta(
            days=HISTORICAL_TAF_CAPTURE_WINDOW_DAYS - 1
        )
        # Bound above, where the throttle reads the receipt's age.
        capture_root.mkdir(parents=True, exist_ok=True)
        command = [
            sys.executable,
            str(
                ROOT
                / "scripts"
                / "backfill_awc_taf_calibration_multistation.py"
            ),
            "--db", str(self.db_path),
            "--start-date", start_date.isoformat(),
            "--end-date", end_date.isoformat(),
            "--output-dir", str(capture_root),
            # Days already complete are kept and only the transport failures
            # are retried, so the overlapping window costs little after the
            # first pass.
            "--resume",
            "--max-workers", "2",
            "--request-interval-sec", "0.5",
            "--timeout-sec", "30",
            "--receipt", str(receipt_path),
        ]
        for station in stations:
            command.extend(["--station-id", station])
        for anchor in HISTORICAL_TAF_DECISION_ANCHOR_HOURS:
            command.extend(["--decision-anchor-hour", str(anchor)])
        # AWC is reached directly.  The service is public, and the ambient
        # proxy this host exports is for a different lane entirely -- routed
        # through it the capture dies in CONNECT tunnel failures rather than
        # returning bulletins.
        environment = {
            key: value
            for key, value in os.environ.items()
            if key not in {
                "HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy",
                "AWC_HTTP_PROXY",
            }
        }

        def _run_capture() -> dict[str, Any]:
            capture_started_wall = time.time()
            try:
                completed = subprocess.run(
                    command,
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    timeout=HISTORICAL_TAF_CAPTURE_DEADLINE_SEC,
                    env=environment,
                )
            except subprocess.TimeoutExpired:
                return {
                    "state": "DEADLINE_EXCEEDED",
                    "reason": (
                        "historical_taf_capture_exceeded_"
                        f"{HISTORICAL_TAF_CAPTURE_DEADLINE_SEC:.0f}s"
                    ),
                }
            except Exception as exc:
                return {
                    "state": "FAILED",
                    "reason": f"{type(exc).__name__}:{str(exc)[:200]}",
                }
            summary: dict[str, Any] = {}
            try:
                summary = json.loads(
                    (completed.stdout or "").strip().splitlines()[-1]
                )
            except Exception:
                pass
            # Only ingest archives belonging to this capture window or written
            # during this pass.  Globbing the entire directory re-ingested all
            # 7,600+ historical files back to August (191 subprocesses × ~4 min
            # each = ~14h of continuous SSOT BEGIN IMMEDIATE write-lock
            # starvation blocking production cycles).
            window_token = (
                f"_{start_date.strftime('%Y%m%d')}_{end_date.strftime('%Y%m%d')}"
            )
            archives: list[Path] = []
            for candidate_path in sorted(capture_root.glob("AWC_TAF_*.json")):
                if window_token in candidate_path.name:
                    archives.append(candidate_path)
                    continue
                try:
                    if candidate_path.stat().st_mtime >= capture_started_wall - 2.0:
                        archives.append(candidate_path)
                except OSError:
                    continue
            ingested = 0
            ingest_failures: list[str] = []
            for start in range(0, len(archives), 40):
                batch = archives[start:start + 40]
                ingest_command = [
                    sys.executable,
                    str(ROOT / "scripts" / "ingest_awc_taf_calibration.py"),
                    "--db", str(self.db_path),
                    "--commit",
                ]
                for archive_path in batch:
                    ingest_command.extend(["--archive", str(archive_path)])
                try:
                    ingest_run = subprocess.run(
                        ingest_command,
                        cwd=str(ROOT),
                        capture_output=True,
                        text=True,
                        timeout=HISTORICAL_TAF_CAPTURE_DEADLINE_SEC,
                    )
                except Exception as exc:
                    ingest_failures.append(
                        f"{type(exc).__name__}:{str(exc)[:120]}"
                    )
                    continue
                if ingest_run.returncode == 0:
                    ingested += len(batch)
                else:
                    ingest_failures.append(
                        (ingest_run.stderr or "").strip()[-120:]
                    )
            # A nonzero exit here means some station-anchor run failed, which
            # on this lane is ordinary: AWC drops connections and the next
            # day's pass resumes the same window.
            result = {
                "state": "CAPTURED" if completed.returncode == 0 else "PARTIAL",
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat(),
                "station_count": len(stations),
                "decision_anchor_offset_hours": list(
                    HISTORICAL_TAF_DECISION_ANCHOR_HOURS
                ),
                "sample_count": summary.get("sample_count"),
                "completed_run_count": summary.get("completed_run_count"),
                "failed_run_count": summary.get("failed_run_count"),
                "ingested_archive_count": ingested,
                "ingest_failures": ingest_failures[:3],
                "stderr": (completed.stderr or "").strip()[-200:],
            }
            self._historical_taf_capture_last_result = result
            return result

        pool = getattr(self, "_historical_taf_capture_pool", None)
        if pool is None:
            self._historical_taf_capture_pool = ThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix="historical-taf-capture",
            )
            pool = self._historical_taf_capture_pool
        self._historical_taf_capture_inflight = pool.submit(_run_capture)
        return {
            "state": "SUBMITTED",
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
            "station_count": len(stations),
            "last_completed": dict(
                getattr(self, "_historical_taf_capture_last_result", {}) or {}
            ),
            **boundary,
        }

    def _registry_export_is_stale(
        self, path: Path, *, as_of_utc: str
    ) -> bool:
        """Whether the published registry snapshot is old enough to redo.

        Markets for a future event date are listed progressively, so a snapshot
        taken early carries a station count that is merely how far Polymarket
        had got at that moment.  Holding it indefinitely makes that partial
        count permanent for the date.
        """

        try:
            snapshot = load_market_registry_snapshot(path)
        except Exception:
            return True
        # The export stamps its clock under ``filters`` (and ``exported_at_utc``
        # beside it); there is no top-level ``as_of_utc``.  Reading that key
        # answered "stale" on every call, so every rotation call -- sixty-odd
        # a poll -- re-exported the whole registry from the live database:
        # 152s of a 239s poll on 2026-09-15, 2.45s a call, while production
        # waited behind the turn.
        filters = snapshot.get("filters")
        taken = str(
            (filters.get("as_of_utc") if isinstance(filters, Mapping) else "")
            or snapshot.get("exported_at_utc")
            or ""
        ).strip()
        if not taken:
            return True
        try:
            def _at(value: str) -> datetime:
                return datetime.fromisoformat(
                    str(value).replace("Z", "+00:00")
                ).astimezone(timezone.utc)

            now = _at(as_of_utc)
            age = (now - _at(taken)).total_seconds()
            # An export whose scope had not moved writes nothing, so the file
            # keeps its old clock; the attempt is what says the question was
            # asked.  Without this an unchanged catalog would turn "stale" for
            # good thirty minutes in and re-export on every call again.
            attempted = getattr(self, "_registry_export_attempted_at_utc", None)
            if attempted:
                age = min(age, (now - _at(str(attempted))).total_seconds())
        except Exception:
            return True
        return age >= REGISTRY_EXPORT_MAX_AGE_SEC or age < 0

    def _open_meteo_d2_already_captured(self, *, target_date: str) -> bool:
        """Whether all three republisher families already hold this target day.

        Keyed on the extraction version so a change in how members are read
        does not let a superseded capture satisfy the day.
        """

        if self.conn is None:
            return False
        try:
            row = self.conn.execute(
                "SELECT COUNT(DISTINCT ensemble_system_id) "
                "FROM calibration_republisher_ensemble_historical_member_run "
                "WHERE target_local_date=? AND archive_lead_bucket='d2' "
                "  AND extraction_version=? "
                f"  AND ensemble_system_id IN ({
                    ','.join('?' * len(OPEN_METEO_D2_SYSTEM_IDS))
                })",
                (
                    target_date,
                    OPEN_METEO_D2_EXTRACTION_VERSION,
                    *OPEN_METEO_D2_SYSTEM_IDS,
                ),
            ).fetchone()
        except Exception:
            return False
        return int((row or [0])[0]) >= len(OPEN_METEO_D2_SYSTEM_IDS)

    def _capture_open_meteo_d2_daily(self, *, as_of_utc: str) -> dict[str, Any]:
        """Take today's republisher d2 members for all stations, once."""

        if not OPEN_METEO_D2_CAPTURE_ENABLED:
            return {
                "state": "SKIPPED_RETIRED",
                "orders_submitted": 0,
                "calls_order_gateway": False,
            }
        target_date = (
            _utc_date(as_of_utc)
            + timedelta(days=OPEN_METEO_D2_CAPTURE_LEAD_DAYS)
        ).isoformat()
        if self._open_meteo_d2_already_captured(target_date=target_date):
            return {
                "state": "ALREADY_CAPTURED",
                "target_local_date": target_date,
                "orders_submitted": 0,
                "calls_order_gateway": False,
            }
        inflight = getattr(self, "_open_meteo_d2_capture_inflight", None)
        if inflight is not None and not inflight.done():
            return {
                "state": "IN_FLIGHT",
                "target_local_date": target_date,
                "orders_submitted": 0,
                "calls_order_gateway": False,
            }
        now_mono = time.monotonic()
        last_attempt = getattr(self, "_open_meteo_d2_capture_last_mono", None)
        if (
            last_attempt is not None
            and now_mono - last_attempt < OPEN_METEO_D2_CAPTURE_RETRY_SEC
        ):
            return {
                "state": "THROTTLED",
                "target_local_date": target_date,
                "orders_submitted": 0,
                "calls_order_gateway": False,
            }
        self._open_meteo_d2_capture_last_mono = now_mono

        capture_root = self.nwp_runtime_root / "open_meteo_d2_capture"
        capture_root.mkdir(parents=True, exist_ok=True)
        command = [
            sys.executable,
            str(ROOT / "scripts" / "capture_open_meteo_d2_ensemble_daily.py"),
            "--output", str(capture_root / f"om_d2_{target_date}.json"),
            "--commit",
        ]

        def _run() -> dict[str, Any]:
            try:
                completed = subprocess.run(
                    command,
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    timeout=OPEN_METEO_D2_CAPTURE_DEADLINE_SEC,
                )
            except subprocess.TimeoutExpired:
                return {"state": "DEADLINE_EXCEEDED"}
            except Exception as exc:
                return {
                    "state": "FAILED",
                    "reason": f"{type(exc).__name__}:{str(exc)[:200]}",
                }
            if completed.returncode != 0:
                return {
                    "state": "FAILED",
                    "reason": (
                        f"open_meteo_d2_exit_{completed.returncode}:"
                        f"{(completed.stderr or '').strip()[:200]}"
                    ),
                }
            return {"state": "CAPTURED", "target_local_date": target_date}

        pool = getattr(self, "_official_native_capture_pool", None)
        if pool is None:
            self._official_native_capture_pool = ThreadPoolExecutor(
                max_workers=OFFICIAL_NATIVE_CAPTURE_MAX_CONCURRENCY,
                thread_name_prefix="official-native-capture",
            )
            pool = self._official_native_capture_pool
        self._open_meteo_d2_capture_inflight = pool.submit(_run)
        return {
            "state": "SUBMITTED",
            "target_local_date": target_date,
            "orders_submitted": 0,
            "calls_order_gateway": False,
            "places_orders": False,
            "live_submit_authorized": False,
        }

    def _drain_fresh_official_native_arrivals(
        self,
        read_conn: sqlite3.Connection,
        *,
        as_of_utc: str,
    ) -> dict[str, Any]:
        """Compile every fresh, unconsumed official packet before the cursor.

        The packet TTL and the rotation period are independent quantities, and
        nothing kept them ordered: a packet that lands just after the cursor
        passes its scope waits a full sweep, and when the sweep is longer than
        the TTL the packet dies in the inbox without ever becoming a P0.  This
        drain restores the invariant the architecture already claims -- P0 is
        driven by each model update -- by consuming arrivals on the cycle after
        they land, regardless of where the cursor happens to be.

        Consumption is deduplicated on the packet's ``snapshot_content_sha256``:
        a compile is content-addressed and its persistence idempotent, so the
        in-memory ledger only avoids repeat work, never correctness.  Failures
        are recorded and the sha is *not* marked consumed, so a transient
        rejection is retried on the next cycle while the packet is still
        fresh.
        """

        consumed: dict[tuple[str, str], str] = getattr(
            self, "_official_native_arrival_consumed", None
        ) or {}
        self._official_native_arrival_consumed = consumed
        official_inbox_path = (
            self.nwp_runtime_root
            / "official_native_ensemble_forward_inbox.json"
        )
        receipt: dict[str, Any] = {
            "schema": "official_native_arrival_drain_v1",
            "compiled_count": 0,
            "rejected": [],
            "calls_order_gateway": False,
            "places_orders": False,
            "live_submit_authorized": False,
            "orders_submitted": 0,
        }
        if (
            bool(getattr(self, "_forecast_lane_skip_p0_compile", False))
            and self.commit_conn is None
        ):
            receipt["delegated_to_production_writer"] = True
            return receipt
        if not official_inbox_path.is_file():
            return receipt
        try:
            packets = _load_native_forward_inbox(
                official_inbox_path,
                error_code="official_native_forward_inbox_invalid",
            )
        except Exception as exc:
            receipt["rejected"].append(
                f"inbox:{type(exc).__name__}:{str(exc)[:120]}"
            )
            return receipt
        compiled_packets: list[dict[str, Any]] = []
        # PRIORITY_STATIONS compile first (user 2026-10-22).
        for candidate in sorted(
            packets,
            key=lambda packet: not (
                isinstance(packet, Mapping)
                and _priority_station(packet.get("station_id"))
            ),
        ):
            if (
                str(candidate.get("schema") or "")
                != OFFICIAL_NATIVE_FORWARD_PACKET_SCHEMA
            ):
                continue
            station = str(
                candidate.get("station_id") or ""
            ).strip().upper()
            event_date = str(candidate.get("event_date") or "")
            snapshot_sha = str(
                candidate.get("snapshot_content_sha256") or ""
            )
            if not station or not event_date or not snapshot_sha:
                continue
            if consumed.get((station, event_date)) == snapshot_sha:
                continue
            if _native_forward_packet_is_stale(
                candidate,
                as_of_utc=as_of_utc,
                seated_system_ids=self._latest_p0_weighted_systems(
                    read_conn, event_date=event_date, as_of_utc=as_of_utc
                ).get(station),
            ):
                continue
            try:
                compiled = _compile_native_ensemble_p0_runtime(
                    read_conn,
                    forward_packet=candidate,
                    decision_at_utc=as_of_utc,
                    native_oos_snapshot=self.native_oos_snapshot,
                )
            except Exception as exc:
                receipt["rejected"].append(
                    f"{station}|{event_date}:"
                    f"{type(exc).__name__}:{str(exc)[:120]}"
                )
                continue
            if not (
                isinstance(compiled, Mapping)
                and compiled.get("schema")
                == "calibrated_native_cross_ensemble_p0_packet_v1"
            ):
                receipt["rejected"].append(
                    f"{station}|{event_date}:compile_rejected"
                )
                continue
            compiled = dict(compiled)
            if self.commit_conn is not None:
                compiled[
                    "forward_prediction_persistence"
                ] = persist_native_ensemble_forward_prediction(
                    self.commit_conn,
                    compiled,
                )
            compiled_packets.append(
                (station, event_date, snapshot_sha, compiled)
            )
            receipt["compiled_count"] += 1
        if compiled_packets and self.commit_conn is not None:
            merge = _upsert_native_p0_inbox(
                self.p0_inbox_path,
                compiled_packets=[item[3] for item in compiled_packets],
                generated_at_utc=as_of_utc,
            )
            receipt["p0_inbox_merge"] = merge
            # Consumption follows delivery, not compilation.  A packet the
            # inbox declines -- a P0-M confirm the P0 inbox has no seat for,
            # say -- must stay unconsumed so the next cycle retries or routes
            # it, instead of evaporating behind a dedupe mark.
            if int(merge.get("accepted_count") or 0) == len(
                compiled_packets
            ):
                for station, event_date, snapshot_sha, _packet in (
                    compiled_packets
                ):
                    consumed[(station, event_date)] = snapshot_sha
        elif compiled_packets:
            for station, event_date, snapshot_sha, _packet in (
                compiled_packets
            ):
                consumed[(station, event_date)] = snapshot_sha
        return receipt

    def _persist_nwp_rotation(
        self,
        *,
        station_ids: Sequence[str],
        scopes: Sequence[Mapping[str, Any]],
        selected_scopes: Sequence[Mapping[str, Any]],
        outcomes: Sequence[Mapping[str, Any]],
        as_of_utc: str,
    ) -> dict[str, Any]:
        """Write the rotation cursor and scope catalogue, whatever the outcome.

        Every exit that advanced the cursor has to persist it.  Writing on only
        one of them froze the file the moment the lane stopped taking that
        branch: once packets existed the cycle returned ``official_native_reused``
        instead, so the last write stayed at 2026-08-08T03:04Z while capture
        went on for another fourteen hours.

        Two things go wrong quietly when that happens.  The cursor resumes from
        a stale catalogue after a restart, pointing into a scope list that no
        longer describes the open days; and the in-flight status receipt
        republishes the same stale catalogue, so ``catalog_scope_count`` -- the
        one number worth trusting when station coverage looks short -- reports
        a two-day-old sweep as if it were current.
        """

        rotation_state = build_rotation_state(
            station_ids=tuple(station_ids),
            scopes=list(scopes),
            selected_scopes=list(selected_scopes),
            cursor_by_priority={
                0: self._native_ensemble_scope_cursor,
            },
            outcomes=list(outcomes),
            previous=getattr(self, "_nwp_rotation_state", None),
            updated_at_utc=as_of_utc,
        )
        rotation_state_path = getattr(
            self,
            "nwp_rotation_state_path",
            self.nwp_runtime_root / "rotation_state.json",
        )
        try:
            wrote = persist_rotation_state(rotation_state_path, rotation_state)
        except Exception as exc:
            # Rotation state is scheduler telemetry and a restart hint, not an
            # authorization boundary.  A failed write must not turn a completed
            # capture into a fail-closed cycle.
            self._nwp_rotation_state = rotation_state
            return {
                "rotation_state_path": str(rotation_state_path),
                "rotation_state_wrote": False,
                "rotation_state_error": f"{type(exc).__name__}:{exc}",
                "rotation_generation": rotation_state["generation"],
                "next_scope_cursor": self._native_ensemble_scope_cursor,
            }
        self._nwp_rotation_state = rotation_state
        return {
            "rotation_state_path": str(rotation_state_path),
            "rotation_state_wrote": bool(wrote),
            "rotation_generation": rotation_state["generation"],
            "next_scope_cursor": self._native_ensemble_scope_cursor,
        }

    def _nwp_lap(self, segment: str | None) -> None:
        """Close the running segment of one rotation call as a span.

        The forecast turn holds the resident's single writer and most of it
        is this call, sixty-odd times a poll; on 2026-09-15 a call cost 2.7s
        inside the resident against 0.14s on a read-only replica, and the
        only instrument was the rotation file's write cadence.  Marks, not a
        ``with`` block, so measuring the call does not re-indent it.  ``None``
        starts a call without recording.
        """

        now = time.perf_counter()
        started = getattr(self, "_nwp_lap_at", None)
        self._nwp_lap_at = now
        if segment is not None and started is not None:
            self._add_span(segment, (now - started) * 1000.0)

    def refresh_resident_nwp(self, *, as_of_utc: str) -> dict[str, Any]:
        """Capture official models and refresh the bounded P0 inbox.

        The method belongs to this existing worker so there is still one
        resident owner and no fourth service.  Registry export is read-only
        against the canonical database; only the isolated target registry and
        P0 inbox may change.
        """

        # ICON no longer has a lane of its own.  It was given one because its
        # objects are whole global fields and the native capture asked per
        # station, which would have pulled the same run once for each of them;
        # that capture now reads one run for every station the day lists, so
        # the separate pass was downloading a second copy of what the shared
        # one already had.  Its irreplaceability -- DWD keeps one run, and a
        # skipped day is gone -- now rests on the same capture the other three
        # families depend on.
        self._nwp_lap(None)
        open_meteo_d2 = self._capture_open_meteo_d2_daily(as_of_utc=as_of_utc)
        # Same fire-and-forget shape: the trajectory chain runs for at most one
        # due station per cycle and persists through its own gated commit.
        metar_trajectory_training = self._run_metar_trajectory_training(
            as_of_utc=as_of_utc
        )
        del metar_trajectory_training
        # The TAF revision training lane that used to run here was taken
        # offline 2026-09-13 with the calibrated P0-M branch it fed (charter
        # 133, "仅作研究"); its fit/gate/bind scripts stay for research runs.
        # The historical TAF capture stays in production: AWC serves 30 days,
        # so a closed day not captured while it is still inside that window
        # can never be captured at all, and that research -- and the TAF
        # measurements charter 133 rests on -- read this table.
        historical_taf_capture = self._capture_historical_taf_daily(
            as_of_utc=as_of_utc
        )
        del historical_taf_capture
        # Corrected reports halt settled truth until reviewed, and the review
        # policy only ever ran by hand -- so the halts piled up again and six
        # stations quietly stopped settling.  Scheduling it is the difference
        # between a policy that exists and one that runs.
        correction_auto_clear = self._run_correction_auto_clear(
            as_of_utc=as_of_utc
        )
        del correction_auto_clear

        self._nwp_lap("nwp_daily_tasks")
        read_conn = getattr(self, "commit_conn", None) or getattr(
            self, "conn", None
        )
        rotation_state_load_error = getattr(
            self,
            "_nwp_rotation_state_load_error",
            None,
        )
        if rotation_state_load_error:
            return {
                "schema": "bayes_basket_target_resident_nwp_cycle_v1",
                "state": "blocked_fail_closed",
                "reason": (
                    "resident_nwp_rotation_state_invalid:"
                    + rotation_state_load_error
                ),
                "station_scope_mode": "canonical_allowlist",
                "configured_station_ids": list(
                    getattr(self, "station_allowlist", ())
                ),
                "writes_target_database": False,
                "calls_order_gateway": False,
                "places_orders": False,
                "live_submit_authorized": False,
                "orders_submitted": 0,
            }
        if read_conn is None:
            return {
                "state": "not_attempted",
                "reason": "target_read_only_connection_missing",
                "writes_target_database": False,
                "calls_order_gateway": False,
                "places_orders": False,
            }
        if self.canonical_source_db_path is None:
            return {
                "state": "not_configured",
                "reason": "canonical_registry_source_missing",
                "writes_target_database": False,
                "calls_order_gateway": False,
                "places_orders": False,
            }
        assert_process_memory_budget()
        registry_path = self.nwp_runtime_root / "market_registry_forward.json"
        station_allowlist = tuple(
            getattr(self, "station_allowlist", ())
        )
        event_date_allowlist = tuple(
            getattr(self, "event_date_allowlist", ())
        )
        # The resident registry worker owns ongoing publication immediately
        # after each bounded Gamma metadata refresh.  NWP may bootstrap a
        # missing handoff for one-shot/rehearsal use, but it must never
        # overwrite the multi-station catalog with its narrower acquisition
        # allowlist or couple target registry freshness to model cadence.
        try:
            existing_registry = (
                load_market_registry_snapshot(registry_path)
                if registry_path.is_file()
                else None
            )
        except Exception:
            existing_registry = None
        # The comment above assigns ongoing publication to a resident registry
        # worker, but no such writer exists -- this is the only code in the
        # repository that writes the file.  Reusing it whenever it was present
        # therefore froze the catalog at whatever the first bootstrap saw: the
        # snapshot went two days stale, so a new event date was registered with
        # the station count it happened to have at bootstrap time, and every
        # downstream capture scope inherited that stale bound.
        #
        # Refreshing is still refused while a narrowing allowlist is in force,
        # which is what the original guard was protecting: a single-station
        # acquisition run must never overwrite the multi-station catalog.
        stale = self._registry_export_is_stale(
            registry_path, as_of_utc=as_of_utc
        )
        # Narrowing means exactly what the export call below treats as
        # narrowing: a single station or a single event date, which is what
        # makes the export smaller than the catalog.  A full 45-station
        # allowlist is the normal resident configuration, so testing merely for
        # a non-empty allowlist suppressed every refresh.
        narrowed = (
            len(station_allowlist) == 1 or len(event_date_allowlist) == 1
        )
        if existing_registry is None or (stale and not narrowed):
            export = export_shared_live_registry(
                source_db=self.canonical_source_db_path,
                output_path=registry_path,
                station_id=(
                    station_allowlist[0]
                    if len(station_allowlist) == 1
                    else ""
                ),
                event_date=(
                    event_date_allowlist[0]
                    if len(event_date_allowlist) == 1
                    else ""
                ),
                as_of_utc=as_of_utc,
                include_not_started_for_p0=True,
                current_catalog_only=True,
            )
            self._registry_export_attempted_at_utc = as_of_utc
        else:
            export = {
                "schema": str(existing_registry.get("schema") or ""),
                "state": "REUSED_RESIDENT_REGISTRY_EXPORT",
                "snapshot_sha256": str(
                    existing_registry.get("snapshot_sha256") or ""
                ),
                "row_count": int(
                    existing_registry.get("row_count") or 0
                ),
                "output": str(registry_path),
                "source_database": str(
                    existing_registry.get("source_database_path") or ""
                ),
                "boundary": {
                    "reads_shared_live_database": False,
                    "writes_shared_live_database": False,
                    "writes_target_database": False,
                    "calls_order_gateway": False,
                    "places_orders": False,
                },
                "decoupled_from_nwp": True,
            }
        if getattr(self, "commit_conn", None) is None:
            # Network prefetch is deliberately read-only against the target
            # SSOT.  The sole production worker ingests this atomically
            # replaced registry snapshot at the start of its next cycle.
            registry_ingress = {
                "state": "deferred_to_production_writer",
                "wrote_rows": 0,
                "writes_target_database": False,
                "calls_order_gateway": False,
                "places_orders": False,
            }
        else:
            registry_ingress = ingest_target_market_registry(
                self.commit_conn,
                snapshot_path=registry_path,
                commit=True,
                as_of_utc=as_of_utc,
            )
        registry = load_market_registry_snapshot(registry_path)
        self._nwp_lap("nwp_registry")
        scopes = registry_capture_scopes(
            registry,
            as_of_utc=as_of_utc,
            max_scopes=MAX_DISCOVERED_SCOPES,
        )
        if station_allowlist:
            allowed = set(station_allowlist)
            scopes = [
                item
                for item in scopes
                if str(item["station_ids"][0]).strip().upper()
                in allowed
            ]
        if event_date_allowlist:
            allowed_dates = set(event_date_allowlist)
            scopes = [
                item
                for item in scopes
                if str(item["event_date"]).strip() in allowed_dates
            ]
        if not scopes:
            return {
                "schema": "bayes_basket_target_resident_nwp_cycle_v1",
                "state": (
                    "blocked_fail_closed"
                    if station_allowlist or event_date_allowlist
                    else "no_due_registry_scope"
                ),
                "reason": (
                    "resident_nwp_exact_station_scope_missing"
                    if station_allowlist or event_date_allowlist
                    else "no_due_registry_scope"
                ),
                "station_allowlist": list(station_allowlist),
                "event_date_allowlist": list(event_date_allowlist),
                "station_scope_mode": "canonical_allowlist",
                "configured_station_ids": list(self.station_allowlist),
                "discovered_station_ids": [],
                "scope_count": 0,
                "registry_export": export,
                "registry_ingress": registry_ingress,
                "writes_target_database": bool(
                    registry_ingress.get("wrote_rows")
                ),
                "calls_order_gateway": False,
                "places_orders": False,
                "live_submit_authorized": False,
                "orders_submitted": 0,
            }
        # P0 authority was replaced by calibrated native-member ensembles.
        # Reuse an already retained official-native packet first.  Only when
        # no usable native packet exists (missing, invalid, stale, or rejected
        # by its own activation/OOS contract) do we capture the same scope from
        # Open-Meteo as an explicit ``aggregator_republisher`` no-live
        # fallback.  This prevents duplicate ECMWF/native downloads while
        # preserving strict lineage and historical-OOS gates.
        #
        # Fresh arrivals are drained before the cursor moves.  A captured
        # packet used to wait in the inbox for the rotation to come back
        # around -- but a sweep is 270 scopes at 20 a poll, and the packet's
        # own compile window is six hours, so tail-of-catalog stations kept
        # losing the race: ZUUU 2026-08-13's 00Z packet landed at 00:54Z and
        # expired unconsumed at 06:54Z while every P1 of the day stayed
        # chained to a two-system root a day and a half old.  A model update
        # drives P0; it must not also have to win a queue position.
        self._nwp_lap("nwp_scope_catalog")
        arrival_drain = self._drain_fresh_official_native_arrivals(
            read_conn,
            as_of_utc=as_of_utc,
        )
        self._official_native_arrival_drain_last = arrival_drain
        native_scope_index = (
            int(getattr(self, "_native_ensemble_scope_cursor", 0))
            % len(scopes)
        )
        native_scope = scopes[native_scope_index]
        self._native_ensemble_scope_cursor = (
            native_scope_index + 1
        ) % len(scopes)
        native_station = str(
            native_scope["station_ids"][0]
        ).strip().upper()
        native_event_date = str(native_scope["event_date"])
        official_inbox_path = (
            self.nwp_runtime_root
            / "official_native_ensemble_forward_inbox.json"
        )
        official_packet: Mapping[str, Any] | None = None
        # What this station's newest P0 weighted, so the probe below and the
        # capture it may ask for read the packet on the compiler's clock.
        self._nwp_lap("nwp_arrival_drain")
        native_seated_system_ids = self._latest_p0_weighted_systems(
            read_conn, event_date=native_event_date, as_of_utc=as_of_utc
        ).get(native_station)
        # A usable packet whose run a newer cycle has superseded.  Kept so the
        # scope can keep compiling from it while the fresher capture is still
        # in flight; see where it is consumed below.
        superseded_packet: Mapping[str, Any] | None = None
        official_probe_reason = "official_native_packet_missing"
        if official_inbox_path.is_file():
            try:
                official_packets = _load_native_forward_inbox(
                    official_inbox_path,
                    error_code="official_native_forward_inbox_invalid",
                )
                for candidate in official_packets:
                    if not (
                        str(candidate.get("schema") or "")
                        == OFFICIAL_NATIVE_FORWARD_PACKET_SCHEMA
                        and str(candidate.get("station_id") or "")
                        .strip()
                        .upper()
                        == native_station
                        and str(candidate.get("event_date") or "")
                        == native_event_date
                    ):
                        continue
                    # Presence is not usability.  A packet the compiler will
                    # reject as stale still satisfied this probe, so the scope
                    # took the reuse path, failed to compile, and never asked
                    # for a fresh capture -- leaving the inbox to age out with
                    # nothing able to replace it.  Treating a too-old packet as
                    # absent is what lets the capture below run.
                    if _native_forward_packet_is_stale(
                        candidate,
                        as_of_utc=as_of_utc,
                        seated_system_ids=native_seated_system_ids,
                    ):
                        official_probe_reason = (
                            "official_native_packet_stale"
                        )
                        continue
                    # A newer cycle has published since this packet was built.
                    # Staleness alone did not catch that: these families issue
                    # on a fixed schedule, and a packet from the 00Z run stays
                    # inside its freshness window for hours after 06Z lands, so
                    # the scope would sit on superseded fields until the clock
                    # -- not the publisher -- decided otherwise.  Treating a
                    # superseded packet as absent is what makes the lane follow
                    # publication instead of expiry.  The capture keys on run
                    # identity, so the first scope of the day pays for the new
                    # run and its siblings ride the same pass.
                    packet_run_init = _native_packet_run_init(candidate)
                    newest_rung = _official_native_run_ladder(
                        event_date=native_event_date,
                        as_of_utc=as_of_utc,
                        probe_state=self._arrival_probe_state(),
                    )
                    if (
                        packet_run_init is not None
                        and newest_rung
                        and newest_rung[0][2] > packet_run_init
                    ):
                        # Held, not discarded.  The capture runs off-thread and
                        # takes minutes, so treating this packet as simply
                        # absent would leave every scope of the date with no
                        # official evidence between the new cycle publishing
                        # and its capture landing -- trading a stale-by-minutes
                        # packet for none at all.  It is superseded, which is a
                        # reason to fetch, not a reason to stop reading.
                        superseded_packet = candidate
                        official_probe_reason = (
                            "official_native_packet_superseded_by_newer_run"
                        )
                        continue
                    official_packet = candidate
                    official_probe_reason = "official_native_packet_found"
                    break
            except Exception as exc:
                official_probe_reason = (
                    "official_native_packet_unavailable:"
                    f"{type(exc).__name__}:{exc}"
                )
        self._nwp_lap("nwp_official_probe")
        official_capture: dict[str, Any] | None = None
        if official_packet is None:
            # The official-native inbox used to be filled only by an operator
            # command, so it went stale and every scope silently degraded to the
            # Open-Meteo republisher -- which can never be forward P0 authority.
            # Capture the one scope this rotation step owns, then re-probe.  The
            # bounded per-scope throttle below keeps a station that genuinely has
            # no published cycle from re-downloading on every cycle.
            official_capture = self._capture_official_native_packet(
                station_id=native_station,
                event_date=native_event_date,
                as_of_utc=as_of_utc,
                inbox_path=official_inbox_path,
                seated_system_ids=native_seated_system_ids,
                # Charter 195 (三): no packet at all for this station-day --
                # typically listed after the day's pass ran.
                listing_station=(
                    native_station
                    if official_probe_reason == "official_native_packet_missing"
                    else None
                ),
                # The lead is advisory now: the capture's run ladder picks the
                # newest published run that covers the local day, so scopes
                # that only differ in lead label share one capture.
                lead_days=(
                    2
                    if native_scope.get("lead_days") is None
                    else int(native_scope["lead_days"])
                ),
            )
            if official_capture.get("state") == "CAPTURED":
                try:
                    for candidate in _load_native_forward_inbox(
                        official_inbox_path,
                        error_code="official_native_forward_inbox_invalid",
                    ):
                        if (
                            str(candidate.get("schema") or "")
                            == OFFICIAL_NATIVE_FORWARD_PACKET_SCHEMA
                            and str(candidate.get("station_id") or "")
                            .strip()
                            .upper()
                            == native_station
                            and str(candidate.get("event_date") or "")
                            == native_event_date
                        ):
                            official_packet = candidate
                            official_probe_reason = (
                                "official_native_packet_captured"
                            )
                            break
                except Exception as exc:
                    official_probe_reason = (
                        "official_native_packet_unavailable:"
                        f"{type(exc).__name__}:{exc}"
                    )
        self._nwp_lap("nwp_capture_admission")
        self._retry_icon_held_captures(
            as_of_utc=as_of_utc,
            inbox_path=official_inbox_path,
        )
        self._nwp_lap("nwp_icon_retry")
        if official_packet is None and superseded_packet is not None:
            # The fresher run was asked for above and is still on its way.  Its
            # arrival is what this scope wants, but not at the cost of having
            # no official evidence until it lands: the packet in hand is the
            # previous cycle's, which is exactly what the scope would have been
            # using had the new cycle not published yet.  The compiler's own
            # staleness gate still governs how old is too old.
            official_packet = superseded_packet
            official_probe_reason = (
                "official_native_packet_superseded_run_capture_pending"
            )
        # A capture performed inside this cycle finishes *after* the cycle's
        # ``as_of_utc`` was taken, and the compiler rejects a packet captured
        # later than the decision instant (`native_ensemble_p0_future_capture_
        # forbidden`).  Re-read the clock so the decision instant genuinely
        # follows the capture; every other consumer keeps the cycle's as-of.
        native_decision_at_utc = (
            utc_now()
            if official_capture is not None
            and official_capture.get("state") == "CAPTURED"
            else as_of_utc
        )
        if official_packet is not None:
            if (
                bool(getattr(self, "_forecast_lane_skip_p0_compile", False))
                and self.commit_conn is None
            ):
                self._nwp_lap("nwp_official_compile")
                rotation_receipt = self._persist_nwp_rotation(
                    station_ids=station_allowlist,
                    scopes=scopes,
                    selected_scopes=[native_scope],
                    outcomes=[{
                        "scope_key": nwp_rotation_scope_key(native_scope),
                        "state": "OFFICIAL_NATIVE_REUSED",
                        "candidate_only": False,
                        "reason": "official_native_precedence",
                    }],
                    as_of_utc=as_of_utc,
                )
                return {
                    "schema": "bayes_basket_target_resident_nwp_cycle_v1",
                    "state": "official_native_reused",
                    "reason": "official_native_precedence",
                    "arrival_drain": arrival_drain,
                    **rotation_receipt,
                    "station_id": native_station,
                    "event_date": native_event_date,
                    "source_role": "official_native",
                    "official_packet_reused": True,
                    "republisher_fallback_used": False,
                    "official_probe_reason": official_probe_reason,
                    "official_native_capture": official_capture,
                    "native_p0_compile": None,
                    "p0_inbox_path": str(self.p0_inbox_path),
                    "p0_inbox_wrote": False,
                    "writes_target_database": False,
                    "calls_order_gateway": False,
                    "places_orders": False,
                    "live_submit_authorized": False,
                    "orders_submitted": 0,
                }
            try:
                compiled_official = _compile_native_ensemble_p0_runtime(
                    read_conn,
                    forward_packet=official_packet,
                    decision_at_utc=native_decision_at_utc,
                    native_oos_snapshot=self.native_oos_snapshot,
                )
                if (
                    isinstance(compiled_official, Mapping)
                    and compiled_official.get("schema")
                    == "calibrated_native_cross_ensemble_p0_packet_v1"
                ):
                    compiled_official = dict(compiled_official)
                    if self.commit_conn is not None:
                        compiled_official[
                            "forward_prediction_persistence"
                        ] = persist_native_ensemble_forward_prediction(
                            self.commit_conn,
                            compiled_official,
                        )
                        p0_inbox_merge = _upsert_native_p0_inbox(
                            self.p0_inbox_path,
                            compiled_packets=[compiled_official],
                            generated_at_utc=as_of_utc,
                        )
                    else:
                        p0_inbox_merge = {
                            "wrote": False,
                            "accepted_count": 0,
                            "packet_count": 0,
                        }
                    self._nwp_lap("nwp_official_compile")
                    rotation_receipt = self._persist_nwp_rotation(
                        station_ids=station_allowlist,
                        scopes=scopes,
                        selected_scopes=[native_scope],
                        outcomes=[{
                            "scope_key": nwp_rotation_scope_key(native_scope),
                            "state": "OFFICIAL_NATIVE_REUSED",
                            "candidate_only": False,
                            "reason": "official_native_precedence",
                        }],
                        as_of_utc=as_of_utc,
                    )
                    return {
                        "schema": "bayes_basket_target_resident_nwp_cycle_v1",
                        "state": "official_native_reused",
                        "reason": "official_native_precedence",
                        "arrival_drain": arrival_drain,
                        **rotation_receipt,
                        "station_id": native_station,
                        "event_date": native_event_date,
                        "source_role": "official_native",
                        "official_packet_reused": True,
                        "republisher_fallback_used": False,
                        "official_probe_reason": official_probe_reason,
                        "official_native_capture": official_capture,
                        "native_p0_compile": compiled_official,
                        "p0_inbox_path": str(self.p0_inbox_path),
                        "p0_inbox_wrote": bool(p0_inbox_merge.get("wrote")),
                        "writes_target_database": False,
                        "calls_order_gateway": False,
                        "places_orders": False,
                        "live_submit_authorized": False,
                        "orders_submitted": 0,
                    }
                official_probe_reason = "official_native_compile_rejected"
            except Exception as exc:
                official_probe_reason = (
                    "official_native_compile_rejected:"
                    f"{type(exc).__name__}:{exc}"
                )
        self._nwp_lap("nwp_official_compile")
        official_capture_state = str(
            (official_capture or {}).get("state") or ""
        )
        if (
            official_packet is None
            and official_capture_state
            in OFFICIAL_NATIVE_CAPTURE_PENDING_STATES
        ):
            # Official first: this scope's own packet is already being fetched,
            # so buying an aggregator one now pays full price for evidence that
            # will be superseded before it is used.
            rotation_receipt = self._persist_nwp_rotation(
                station_ids=station_allowlist,
                scopes=scopes,
                selected_scopes=[native_scope],
                outcomes=[{
                    "scope_key": nwp_rotation_scope_key(native_scope),
                    "state": "AWAITING_OFFICIAL_NATIVE",
                    "candidate_only": False,
                    "reason": (
                        "official_native_capture_"
                        f"{official_capture_state.lower()}"
                    ),
                }],
                as_of_utc=as_of_utc,
            )
            return {
                "schema": "bayes_basket_target_resident_nwp_cycle_v1",
                "state": "awaiting_official_native",
                "reason": (
                    "official_native_precedence_no_republisher_spend"
                ),
                "arrival_drain": arrival_drain,
                **rotation_receipt,
                "station_id": native_station,
                "event_date": native_event_date,
                "source_role": "official_native",
                "official_packet_reused": False,
                "republisher_fallback_used": False,
                "official_probe_reason": official_probe_reason,
                "official_native_capture": official_capture,
                "writes_target_database": False,
                "calls_order_gateway": False,
                "places_orders": False,
                "live_submit_authorized": False,
                "orders_submitted": 0,
            }
        self._nwp_lap("nwp_after_official_paths")
        native_rows = [
            row
            for row in registry.get("rows") or []
            if isinstance(row, Mapping)
            and str(row.get("station_id") or "").strip().upper()
            == native_station
            and str(row.get("event_date") or "")
            == native_event_date
        ]
        if (
            getattr(self, "_republisher_quota_exhausted_utc_date", None)
            == _utc_date(as_of_utc)
        ):
            # Skip the spend, keep the turn.  The scope still advances and its
            # official native capture was already kicked off above; only the
            # republisher fallback is withheld, and only until the quota day
            # rolls over.  This is not a blocked state: nothing failed here,
            # and reporting it as blocked would hide whether anything else is
            # wrong with the sweep.
            rotation_receipt = self._persist_nwp_rotation(
                station_ids=station_allowlist,
                scopes=scopes,
                selected_scopes=[native_scope],
                outcomes=[{
                    "scope_key": nwp_rotation_scope_key(native_scope),
                    "state": "REPUBLISHER_QUOTA_EXHAUSTED",
                    "candidate_only": False,
                    "reason": "republisher_daily_quota_exhausted",
                }],
                as_of_utc=as_of_utc,
            )
            return {
                "schema": (
                    "bayes_basket_target_resident_native_ensemble_cycle_v1"
                ),
                "state": "republisher_quota_exhausted",
                "reason": "republisher_daily_quota_exhausted",
                "station_id": native_station,
                "event_date": native_event_date,
                "source_role": "official_native",
                "official_packet_reused": False,
                "republisher_fallback_used": False,
                "official_probe_reason": official_probe_reason,
                "official_native_capture": official_capture,
                **rotation_receipt,
                "writes_target_database": False,
                "calls_order_gateway": False,
                "places_orders": False,
                "live_submit_authorized": False,
                "orders_submitted": 0,
            }
        try:
            coordinates = station_coordinates(native_station)
            native_packet = capture_open_meteo_ensemble_scope(
                station_id=native_station,
                event_date=native_event_date,
                latitude=float(coordinates["latitude"]),
                longitude=float(coordinates["longitude"]),
                settlement_timezone=str(
                    native_scope["settlement_timezone"]
                ),
                registry_rows=native_rows,
                captured_at_utc=as_of_utc,
            )
            native_inbox_path = (
                self.nwp_runtime_root
                / "native_ensemble_forward_inbox.json"
            )
            existing_packets: list[dict[str, Any]] = []
            if native_inbox_path.is_file():
                existing_inbox = load_bounded_json(
                    native_inbox_path
                )
                if (
                    existing_inbox.get("schema")
                    != "native_ensemble_forward_inbox_v1"
                    or not isinstance(
                        existing_inbox.get("packets"), list
                    )
                ):
                    raise ContractError(
                        "native_ensemble_forward_inbox_invalid"
                    )
                existing_packets = [
                    dict(item)
                    for item in existing_inbox["packets"]
                    if isinstance(item, Mapping)
                ]
            same_snapshot = next(
                (
                    item
                    for item in existing_packets
                    if str(item.get("station_id") or "")
                    == native_station
                    and str(item.get("event_date") or "")
                    == native_event_date
                    and str(
                        item.get("snapshot_content_sha256") or ""
                    )
                    == str(
                        native_packet[
                            "snapshot_content_sha256"
                        ]
                    )
                ),
                None,
            )
            if same_snapshot is None:
                merged_packets = [
                    item
                    for item in existing_packets
                    if not (
                        str(item.get("station_id") or "")
                        == native_station
                        and str(item.get("event_date") or "")
                        == native_event_date
                    )
                ]
                merged_packets.append(native_packet)
                # Drop packets for days that are over in every timezone on
                # earth.  A forward packet describes a forecast for a day that
                # has not settled; once it has, the packet is neither evidence
                # nor a candidate, and keeping it only consumes the budget the
                # open days need.  The official inbox has always pruned this
                # way; this one never did, so it accumulated seven days of
                # closed scopes.
                horizon = _utc_date(as_of_utc) - timedelta(days=1)
                merged_packets = [
                    item
                    for item in merged_packets
                    if (
                        _event_date_or_none(
                            str(item.get("event_date") or "")
                        )
                        is None
                        or _event_date_or_none(
                            str(item.get("event_date") or "")
                        )
                        >= horizon
                    )
                ]
                merged_packets.sort(
                    key=lambda item: (
                        str(item.get("event_date") or ""),
                        str(item.get("station_id") or ""),
                    )
                )
                if len(merged_packets) > MAX_REPUBLISHER_INBOX_PACKETS:
                    merged_packets = merged_packets[
                        -MAX_REPUBLISHER_INBOX_PACKETS:
                    ]
                inbox_identity = {
                    "schema": "native_ensemble_forward_inbox_v1",
                    "packets": merged_packets,
                }
                native_inbox = {
                    **inbox_identity,
                    "content_sha256": content_sha256(
                        inbox_identity
                    ),
                }
                inbox_wrote = write_bounded_json_if_changed(
                    native_inbox_path,
                    native_inbox,
                )
            else:
                native_packet = same_snapshot
                inbox_wrote = False
            native_p0_compile: dict[str, Any]
            try:
                if native_packet.get("schema") != OFFICIAL_NATIVE_FORWARD_PACKET_SCHEMA:
                    raise ContractError(
                        "republisher_no_live_selection_not_forward_p0_authority"
                    )
                native_p0_compile = _compile_native_ensemble_p0_runtime(
                    read_conn,
                    forward_packet=native_packet,
                    decision_at_utc=as_of_utc,
                    native_oos_snapshot=self.native_oos_snapshot,
                )
            except Exception as exc:
                native_p0_compile = {
                    "state": "FAIL_CLOSED_NO_P0",
                    "reason": f"{type(exc).__name__}:{exc}",
                    "station_id": native_station,
                    "event_date": native_event_date,
                    "calls_order_gateway": False,
                    "orders_submitted": 0,
                    "live_submit_authorized": False,
                }
            p0_inbox_merge = _upsert_native_p0_inbox(
                self.p0_inbox_path,
                compiled_packets=(
                    [native_p0_compile]
                    if native_p0_compile.get("schema")
                    == "calibrated_native_cross_ensemble_p0_packet_v1"
                    else []
                ),
                generated_at_utc=as_of_utc,
            )
            p0_inbox_wrote = bool(p0_inbox_merge["wrote"])
            rotation_receipt = self._persist_nwp_rotation(
                station_ids=station_allowlist,
                scopes=scopes,
                selected_scopes=[native_scope],
                outcomes=[{
                    "scope_key": nwp_rotation_scope_key(native_scope),
                    "state": "CAPTURED_CANDIDATE",
                    "candidate_only": True,
                    "reason": (
                        "native_ensemble_calibration_and_cross_family_oos_required"
                    ),
                }],
                as_of_utc=as_of_utc,
            )
            return {
                "schema": "bayes_basket_target_resident_native_ensemble_cycle_v1",
                "state": "candidate_captured_no_p0",
                "reason": (
                    "native_ensemble_calibration_and_cross_family_oos_required"
                ),
                "station_id": native_station,
                "event_date": native_event_date,
                "available_product_count": len(
                    native_packet.get("systems") or []
                ),
                "source_role": "aggregator_republisher",
                "official_packet_reused": False,
                "republisher_fallback_used": True,
                "official_probe_reason": official_probe_reason,
                "official_native_capture": official_capture,
                "unavailable_product_count": len(
                    native_packet.get("unavailable_products") or []
                ),
                "cross_model_gate": native_packet.get(
                    "cross_model_gate"
                ),
                "native_p0_compile": native_p0_compile,
                "p0_inbox_path": str(self.p0_inbox_path),
                "p0_inbox_wrote": p0_inbox_wrote,
                "p0_inbox_packet_count": p0_inbox_merge[
                    "packet_count"
                ],
                "snapshot_content_sha256": native_packet.get(
                    "snapshot_content_sha256"
                ),
                "inbox_path": str(native_inbox_path),
                "inbox_wrote": inbox_wrote,
                **rotation_receipt,
                "writes_target_database": False,
                "calls_order_gateway": False,
                "places_orders": False,
                "live_submit_authorized": False,
                "orders_submitted": 0,
            }
        except Exception as exc:
            # A daily quota is a property of the day, not of this scope.  Once
            # the republisher says the day is spent, remember it so the rest of
            # the sweep stops paying a network round trip per scope to be told
            # again -- the scopes still advance, which is what lets their
            # official native captures start.
            if _is_republisher_daily_quota_exhausted(exc):
                self._republisher_quota_exhausted_utc_date = _utc_date(
                    as_of_utc
                )
            # The cursor advanced before this scope failed.  Persisting here is
            # what stops the next sweep from replaying the same failing scope
            # forever after a restart.
            rotation_receipt = self._persist_nwp_rotation(
                station_ids=station_allowlist,
                scopes=scopes,
                selected_scopes=[native_scope],
                outcomes=[{
                    "scope_key": nwp_rotation_scope_key(native_scope),
                    "state": "BLOCKED_FAIL_CLOSED",
                    "candidate_only": False,
                    "reason": f"{type(exc).__name__}:{exc}"[:200],
                }],
                as_of_utc=as_of_utc,
            )
            return {
                "schema": "bayes_basket_target_resident_native_ensemble_cycle_v1",
                "state": "blocked_fail_closed",
                "reason": f"{type(exc).__name__}:{exc}",
                "station_id": native_station,
                "event_date": native_event_date,
                **rotation_receipt,
                "writes_target_database": False,
                "calls_order_gateway": False,
                "places_orders": False,
                "live_submit_authorized": False,
                "orders_submitted": 0,
            }

    def _assert_db_activation(self, activation: Mapping[str, Any]) -> None:
        if self.commit_conn is None:
            return
        assert_target_database_owner(self.commit_conn)
        row = self.commit_conn.execute(
            "SELECT state,activation_sha256,activation_json "
            "FROM basket_strategy_activation_state WHERE singleton=1"
        ).fetchone()
        expected = str(activation.get("activation_contract_sha256") or "")
        if row is None or str(row[0]) != "enabled" or str(row[1] or "") != expected:
            raise RuntimeError("target_activation_state_drift")
        try:
            details = json.loads(str(row[2] or "{}"))
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise RuntimeError("target_activation_state_json_invalid") from exc
        if not isinstance(details, Mapping) or details.get("execution_mode") != PRODUCTION_EXECUTION_MODE:
            raise RuntimeError("target_activation_state_mode_drift")
        # Each mode asserts its own boundaries, the same way
        # open_target_writer_if_enabled does.  These four were hard-coded
        # False from the day this file was written and stayed that way
        # through the go-live flip, so the row the DB would have to carry to
        # satisfy the sha check above -- the live contract -- is exactly the
        # row this loop then rejected.  Any DB row and any file that disagree
        # still fail; what no longer fails is a live deployment agreeing with
        # itself.
        expected = (
            PRODUCTION_EXECUTION_MODE == "production_live"
        )
        for key in ("live_decision_write_authorized", "live_submit_authorized", "places_orders", "calls_order_gateway"):
            if details.get(key) is not expected:
                raise RuntimeError(f"target_activation_state_{key}_drift")

    def _capture_account_equity(self, *, as_of_utc: str) -> dict[str, Any]:
        """Charter 141: append one real-account read, at most once a minute."""

        if self.commit_conn is None:
            return {"state": "not_attempted", "reason": "no_writer"}
        # Charter 184: the positions read runs on a background thread in the
        # live resident only -- the one process whose environment says so --
        # and the capture takes its number when it is no older than a
        # capture interval.  Until the first background read lands, and
        # whenever one fails, the capture reads in line as before.
        if (
            str(os.environ.get("PM_TARGET_EXECUTION_MODE", "") or "").strip()
            == "production_live"
            and str(os.environ.get("PM_ACCOUNT_POSITIONS_PREFETCH", "1")).strip()
            not in {"0", "false", "off"}
        ):
            try:
                ensure_positions_prefetch()
            except Exception:  # noqa: BLE001 -- the in-line read is the fallback
                pass
        if not getattr(self, "_account_equity_table_ensured", False):
            # Created before the first read succeeds, so a store whose first
            # read fails reads as stale (production refuses) rather than as
            # a store that never had an account (which sizes off the budget).
            with _writer_transaction(
                self.commit_conn, savepoint="basket_target_account_equity_ddl"
            ):
                ensure_account_equity_table(self.commit_conn)
            self._account_equity_table_ensured = True
        last = getattr(self, "_account_equity_last_capture_monotonic", None)
        now = time.monotonic()
        if last is not None and now - float(last) < ACCOUNT_EQUITY_CAPTURE_INTERVAL_SECONDS:
            return {"state": "throttled"}
        self._account_equity_last_capture_monotonic = now
        conn = self.commit_conn
        receipt = capture_account_equity(
            conn,
            as_of_utc=as_of_utc,
            write=lambda: _writer_transaction(
                conn, savepoint="basket_target_account_equity"
            ),
            budget_usdc=_resolve_target_remaining_budget(),
        )
        self._account_equity_last = receipt
        return receipt





    @staticmethod
    def _event_day_open(
        event_date: str,
        *,
        settlement_timezone: str,
        as_of_utc: str,
    ) -> bool:
        """Allow decisions only during the registry settlement day.

        A closed day remains available to offline truth reconstruction,
        calibration and audit, but it is no longer an executable target
        scope.  Keeping this distinction at the resident worker boundary
        prevents every poll after the ET close from appending another
        historical no-live decision.
        """

        try:
            state = event_day_window(
                event_date,
                as_of_utc=as_of_utc,
                target_timezone=settlement_timezone,
            )["state"]
        except Exception:
            return False
        return state == "open"


    # ------------------------------------------------------------------
    # The maintenance lane: same writer, same cycle, its own budget.
    # ------------------------------------------------------------------

    def _maintenance_turn_path(self) -> Path:
        return self.nwp_runtime_root / "maintenance_lane_turn.json"

    def _load_maintenance_turn(self) -> dict[str, Any]:
        """When each maintenance stage was last served.

        Persisted beside the listing turn and the NWP cursor, for the same
        reason: held in memory, every restart would reseed the rotation to
        its head, and restarts here are not rare -- nineteen on 2026-09-02.
        A stage at the tail would then be served almost never, which is the
        starvation this budget must not introduce while removing the
        overrun.
        """

        recorded = getattr(self, "_maintenance_turn_cache", None)
        if recorded is not None:
            return recorded
        self._maintenance_cost_cache = {}
        loaded: dict[str, Any] = {}
        try:
            raw = load_bounded_json(self._maintenance_turn_path())
            if isinstance(raw, Mapping):
                served = raw.get("served_at_utc")
                if isinstance(served, Mapping):
                    loaded = {
                        str(key): str(value)
                        for key, value in served.items()
                        if str(value or "").strip()
                    }
                costs = raw.get("last_elapsed_sec")
                if isinstance(costs, Mapping):
                    self._maintenance_cost_cache = {
                        str(key): float(value)
                        for key, value in costs.items()
                        if isinstance(value, (int, float))
                    }
        except Exception:  # noqa: BLE001 -- a turn, not a fact
            loaded = {}
        self._maintenance_turn_cache = loaded
        return loaded

    def _maintenance_unserved_seconds(
        self, stage: str, *, now_utc: str
    ) -> float | None:
        """How long since this stage last ran, or None if it never has."""

        served = self._load_maintenance_turn().get(stage)
        if not served:
            return None
        try:
            return (
                datetime.fromisoformat(now_utc.replace("Z", "+00:00"))
                - datetime.fromisoformat(str(served).replace("Z", "+00:00"))
            ).total_seconds()
        except ValueError:
            return None

    def _maintenance_admits(self, stage: str) -> bool:
        """Whether this cycle can afford to run ``stage``.

        Two ways in.  The budget, while the cycle has not yet spent what a
        decision can afford to wait for; and starvation, which overrides the
        budget outright -- a stage unserved for MAINTENANCE_STARVATION_SEC
        runs even in a cycle that has already spent its allowance, because a
        lane that is never served is a worse failure than one cycle that
        runs long.  A stage that has never run is starved by definition, so
        a fresh worker serves every one of them on its first cycle.
        """

        if stage not in MAINTENANCE_STAGES:
            return True
        admissions = self._maintenance_admissions_map()
        unserved = self._maintenance_unserved_seconds(
            stage, now_utc=utc_now()
        )
        if unserved is None or unserved >= MAINTENANCE_STARVATION_SEC:
            admissions[stage] = "starved"
            return True
        if unserved < MAINTENANCE_MIN_INTERVAL_SEC:
            admissions[stage] = "cooldown"
            return False
        # What it is about to spend, not what has already been spent.
        # Checking only the running total admits a stage that costs three
        # times the whole allowance, because at the moment it is asked the
        # total is still zero -- which is how a budget becomes decorative.
        # The cost is the stage's own last measured one; a stage with no
        # record has never run and is admitted by the starvation arm above.
        expected = self._maintenance_last_cost(stage)
        if self._maintenance_spent() + expected <= self._maintenance_budget():
            admissions[stage] = "budget"
            return True
        admissions[stage] = "deferred"
        return False

    def _maintenance_last_cost(self, stage: str) -> float:
        costs = getattr(self, "_maintenance_cost_cache", None)
        if costs is None:
            # The two caches are filled by the same read, so an unfilled
            # cost cache means the read has not happened -- or was skipped
            # because the turn cache was already warm, which would leave the
            # costs empty and every stage looking free.
            self._maintenance_turn_cache = None
            self._load_maintenance_turn()
            costs = getattr(self, "_maintenance_cost_cache", None) or {}
            self._maintenance_cost_cache = costs
        return float(costs.get(stage, 0.0) or 0.0)

    def _maintenance_admissions_map(self) -> dict[str, str]:
        admissions = getattr(self, "_maintenance_admissions", None)
        if admissions is None:
            admissions = {}
            self._maintenance_admissions = admissions
        return admissions

    def _maintenance_spent(self) -> float:
        return float(getattr(self, "_maintenance_spent_sec", 0.0) or 0.0)

    def _maintenance_budget(self) -> float:
        """The R0 deadline, which is what a lower tier may spend.

        Read from the activation the cycle is running under, not typed
        here: the quote lease is the deadline R0 is racing, so it is also
        the most a deferrable tier may take from it.  Two copies of one
        number would drift, and the copy in the policy is the one
        production enforces.
        """

        budget = getattr(self, "_quote_lease_seconds", None)
        if isinstance(budget, (int, float)) and budget > 0:
            return float(budget)
        return MAINTENANCE_BUDGET_SEC

    def _record_quote_lease_seconds(self, activation: Mapping[str, Any]) -> None:
        """Remember this cycle's R0 deadline for the tiers below it."""

        try:
            policy = activation.get("quote_freshness_policy")
            age = float((policy or {}).get("max_quote_age_seconds"))
            self._quote_lease_seconds = age if age > 0 else None
        except (AttributeError, TypeError, ValueError):
            self._quote_lease_seconds = None

    def _record_maintenance_served(
        self, stage: str, elapsed_sec: float
    ) -> None:
        """Charge a served stage to the budget and persist its turn."""

        self._maintenance_spent_sec = self._maintenance_spent() + max(
            0.0, float(elapsed_sec)
        )
        self._add_span(
            "maintenance_lane", max(0.0, float(elapsed_sec)) * 1000.0,
            label=stage,
        )
        served = dict(self._load_maintenance_turn())
        served[stage] = utc_now()
        self._maintenance_turn_cache = served
        costs = dict(getattr(self, "_maintenance_cost_cache", None) or {})
        costs[stage] = round(max(0.0, float(elapsed_sec)), 1)
        self._maintenance_cost_cache = costs
        try:
            write_bounded_json_if_changed(
                self._maintenance_turn_path(),
                {
                    "schema": "bayes_basket_target_maintenance_lane_turn_v1",
                    "served_at_utc": served,
                    "last_elapsed_sec": costs,
                    "budget_seconds": self._maintenance_budget(),
                    "starvation_seconds": MAINTENANCE_STARVATION_SEC,
                },
            )
        except Exception:  # noqa: BLE001 -- telemetry and a restart hint
            pass


    def _maintenance_lane_report(self) -> dict[str, Any]:
        """What this cycle spent on maintenance, and what it put off."""

        now = utc_now()
        stages: dict[str, Any] = {}
        for stage in MAINTENANCE_STAGES:
            unserved = self._maintenance_unserved_seconds(stage, now_utc=now)
            stages[stage] = {
                "admitted": self._maintenance_admissions_map().get(
                    stage, ""
                ),
                "unserved_seconds": (
                    round(unserved, 1) if unserved is not None else None
                ),
                "last_elapsed_sec": self._maintenance_last_cost(stage),
            }
        return {
            "schema": "bayes_basket_target_maintenance_lane_v1",
            "budget_seconds": self._maintenance_budget(),
            "budget_source": (
                "quote_lease"
                if getattr(self, "_quote_lease_seconds", None)
                else "fallback_constant"
            ),
            "spent_seconds": round(self._maintenance_spent(), 1),
            "starvation_seconds": MAINTENANCE_STARVATION_SEC,
            "stages": stages,
            "tiers": self._tier_spend_report(),
        }

    def _tier_spend_report(self) -> dict[str, Any]:
        """What each deadline tier cost this cycle.

        The rule is that a tier may not make a tighter tier late, and until
        this existed the rule could only be argued from the code.  Now the
        receipt answers it: R0's own total is the number the quote lease is
        racing, and every tier below it is a claim on that total.

        Read from the marks, so a stage that is never classified shows up
        as R0 -- the safe default, and a visible one.
        """

        timings = getattr(self, "_stage_timings_ms", None) or {}
        spend: dict[int, float] = {}
        unclassified: list[str] = []
        for stage, value in timings.items():
            if stage in {"cycle_total", "unattributed"}:
                continue
            if not isinstance(value, (int, float)):
                continue
            tier = STAGE_TIER.get(stage)
            if tier is None:
                tier = STAGE_TIER_R0_DECISION
                unclassified.append(stage)
            spend[tier] = spend.get(tier, 0.0) + float(value)
        return {
            "seconds_by_tier": {
                f"R{tier}": round(value / 1000.0, 1)
                for tier, value in sorted(spend.items())
            },
            # A stage nobody classified is charged to the decision path,
            # because that is what an unclassified stage does to it.
            "unclassified_stages": sorted(unclassified),
        }


    def request_stop(self) -> None:
        """Ask the cycle in flight to stop at its next scope boundary.

        The daemon's SIGTERM handler calls this.  A cycle runs several
        minutes over dozens of scopes; without a boundary to stop at, a
        restart waits on the whole cycle, launchd's exit timeout expires
        first and the process is killed mid-write.  Every scope commits in
        its own transaction, so stopping between two of them loses nothing
        the next cycle will not redo.
        """

        self._stop_requested = True

    @property
    def stop_requested(self) -> bool:
        return bool(getattr(self, "_stop_requested", False))

    def _retire_stranded_prepared_intents(
        self,
        *,
        as_of_utc: str,
        limit: int = 40,
    ) -> dict[str, Any]:
        """Retire prepared intents no cycle will ever submit.

        submit_prepared_intents only ever looks at the intents its own cycle
        just created -- it selects on cycle_id -- so an intent that misses
        that one window is never offered to the exchange again. And a
        prepared intent blocks its own bucket and token: can_submit_next_order
        counts it as pending, so the bucket cannot trade while it sits there.
        Measured 2026-09-01: two intents stranded that way, one on a day still
        open and one on a listing day, both buckets shut.

        Nothing here is deleted. The intent is marked cancelled -- the state
        supersession and settled-day close already use for an intent that
        never became an order -- so the audit trail keeps it and the bucket
        is free.

        Only an intent that cannot still be submitted this cycle: its quote
        has expired, so its limit price describes a market hours gone.  An
        intent whose cycle is current is left alone, and anything that
        reached the exchange -- any state past prepared, or a reconciliation
        row -- is never touched from here.
        """

        receipt: dict[str, Any] = {
            "schema": "bayes_basket_target_intent_retire_v1",
            "state": "no_stranded_intents",
            "examined": 0,
            "retired": 0,
            "retired_scopes": [],
            "places_orders": False,
            "calls_order_gateway": False,
            "orders_submitted": 0,
        }
        if self.commit_conn is None:
            receipt["state"] = "not_attempted"
            return receipt
        try:
            rows = self.commit_conn.execute(
                "SELECT i.order_intent_id, i.bucket, cy.station_id,"
                "       cy.event_date, v.quote_expires_at, v.order_intent_id,"
                "       cy.settlement_timezone"
                " FROM basket_target_order_intents i"
                " JOIN basket_target_execution_cycles cy"
                "   ON cy.cycle_id = i.cycle_id"
                " LEFT JOIN basket_target_execution_version_vectors v"
                "   ON v.order_intent_id = i.order_intent_id"
                " LEFT JOIN basket_target_order_reconciliations r"
                "   ON r.order_intent_id = i.order_intent_id"
                " WHERE i.state='prepared' AND r.order_intent_id IS NULL"
                " ORDER BY i.created_at LIMIT ?",
                (int(limit),),
            ).fetchall()
        except sqlite3.Error as exc:
            receipt["state"] = "blocked_fail_closed"
            receipt["reason"] = f"{type(exc).__name__}:{exc}"
            return receipt
        if not rows:
            return receipt
        receipt["examined"] = len(rows)
        stranded: list[tuple[str, str, str, str]] = []
        for intent_id, bucket, station, day, expires_at, vec_intent_id, tz_name in rows:
            if vec_intent_id is not None:
                expiry = str(expires_at or "")
                # No recorded expiry is not a licence to retire: an intent whose
                # freshness cannot be read is left for a reader that can.
                if not expiry or expiry > as_of_utc:
                    continue
                stranded.append((str(intent_id), str(bucket), str(station), str(day)))
                continue
            # Direct-lane intents (seb_edge_stop / obs_vs_fc_shift / recycle998)
            # write no version_vector row.  While their event day is still open
            # (or within 24h after close), _reconcile_unresolved_intents settles
            # them against /reconcile-order + venue book facts; once settled >=24h
            # ago (gateway idem TTL expired and shares potentially redeemed),
            # retire the inert prepared orphan cleanly without inferring fake fills.
            tz_s = str(tz_name or "").strip()
            day_s = str(day or "").strip()
            if not tz_s or not day_s:
                continue
            try:
                from .settlement_time import hours_to_settlement  # noqa: PLC0415

                if hours_to_settlement(day_s, as_of_utc=as_of_utc, settlement_timezone=tz_s) <= -24.0:
                    stranded.append((str(intent_id), str(bucket), str(station), day_s))
            except Exception:  # noqa: BLE001
                continue
        if not stranded:
            receipt["state"] = "all_within_quote_lease"
            return receipt
        try:
            with _writer_transaction(
                self.commit_conn,
                savepoint="basket_target_retire_stranded_intents",
            ):
                for intent_id, bucket, station, day in stranded:
                    self.commit_conn.execute(
                        "UPDATE basket_target_order_intents"
                        " SET state='cancelled'"
                        " WHERE order_intent_id=? AND state='prepared'",
                        (intent_id,),
                    )
                    receipt["retired_scopes"].append(
                        f"{station}|{day}|{bucket}"
                    )
            receipt["retired"] = len(stranded)
            receipt["state"] = "committed"
        except Exception as exc:  # noqa: BLE001 -- observational lane
            receipt["state"] = "blocked_fail_closed"
            receipt["reason"] = f"{type(exc).__name__}:{exc}"[:160]
        return receipt

    def _settle_live_cycles(
        self,
        *,
        as_of_utc: str,
        limit: int = 40,
    ) -> dict[str, Any]:
        """Settle live cycles whose orders have all ended and reconciled.

        The counterpart of the no-live runtime's terminal transition for a
        real order: a cycle is a batch of orders, and once every order in
        it has ended (filled, refused, cancelled) with every fill resolved
        by the reconciliation ledger, the batch is over -- its reservation
        is consumed by what was spent and the cycle is ``settled``.  Left
        ``prepared``, such a cycle counts as the station-day's active
        candidate and the atomic commit refuses every later trade decision
        on the day as ``target_active_candidate_supersession_required``,
        which is how the first live half-baskets could not be completed
        (2026-09-05).  Only cycles that filled something: an inert cycle is
        the supersession path's.

        "Filled something" is read off the reconciliation ledger, not the
        intent's end state: a rung that filled in part and was then
        cancelled (charter 94's ordinary ending) is ``cancelled`` over a
        ``resolved_partial`` that holds the shares.  Read as not-filled
        until 2026-09-18, it left KLGA and ZUCK 2026-09-18 standing
        ``prepared`` all day, every decision refused
        ``prepared_supersession_execution_fact_present``.
        """

        receipt: dict[str, Any] = {
            "schema": "bayes_basket_target_live_cycle_settle_v1",
            "state": "no_settleable_cycles",
            "examined": 0,
            "settled": 0,
            "settled_scopes": [],
            "failures": [],
            "places_orders": False,
            "calls_order_gateway": False,
            "orders_submitted": 0,
        }
        if self.commit_conn is None:
            receipt["state"] = "not_attempted"
            return receipt
        try:
            _lc_sig = (
                int(self.commit_conn.execute("SELECT COALESCE(MAX(rowid),0) FROM basket_target_order_intents").fetchone()[0] or 0),
                int(self.commit_conn.execute("SELECT COALESCE(MAX(rowid),0) FROM basket_target_order_reconciliations").fetchone()[0] or 0),
            )
            if getattr(self, "_settle_live_cycles_empty_sig", None) == _lc_sig:
                return receipt
            cutoff_utc = (
                datetime.fromisoformat(as_of_utc.replace("Z", "+00:00")).astimezone(timezone.utc)
                - timedelta(days=14)
            ).isoformat().replace("+00:00", "Z")
            rows = self.commit_conn.execute(
                "SELECT c.cycle_id, c.station_id, c.event_date"
                " FROM basket_target_execution_cycles c"
                " WHERE c.state='prepared' AND c.created_at>=?"
                "   AND EXISTS ("
                "     SELECT 1 FROM basket_target_order_intents i"
                "     WHERE i.cycle_id=c.cycle_id)"
                "   AND ("
                "     EXISTS ("
                "       SELECT 1 FROM basket_target_order_intents i"
                "       JOIN basket_target_order_reconciliations r"
                "         ON r.order_intent_id=i.order_intent_id"
                "       WHERE i.cycle_id=c.cycle_id"
                "         AND ((i.state='filled'"
                "           AND r.state IN ('resolved_filled','resolved_partial'))"
                "          OR (r.state='resolved_partial' AND r.filled_size>0)))"
                "     OR (NOT EXISTS ("
                "       SELECT 1 FROM basket_target_order_intents i"
                "       LEFT JOIN basket_target_order_reconciliations r"
                "         ON r.order_intent_id=i.order_intent_id"
                "       WHERE i.cycle_id=c.cycle_id"
                "         AND COALESCE(r.state,'') NOT IN"
                "           ('resolved_not_placed','resolved_cancelled')"
                "         AND NOT (i.state='cancelled'"
                "           AND r.order_intent_id IS NULL"
                "           AND NOT EXISTS ("
                "             SELECT 1 FROM basket_target_order_events e"
                "             WHERE e.order_intent_id=i.order_intent_id)))"
                "       AND EXISTS ("
                "         SELECT 1 FROM basket_target_order_intents i"
                "         JOIN basket_target_order_reconciliations r"
                "           ON r.order_intent_id=i.order_intent_id"
                "         WHERE i.cycle_id=c.cycle_id"
                "           AND r.state IN"
                "             ('resolved_not_placed','resolved_cancelled')))"
                "   )"
                "   AND NOT EXISTS ("
                "     SELECT 1 FROM basket_target_order_intents i"
                "     WHERE i.cycle_id=c.cycle_id"
                "       AND i.state NOT IN ('filled','failed','cancelled'))"
                "   AND NOT EXISTS ("
                "     SELECT 1 FROM basket_target_order_intents i"
                "     JOIN basket_target_order_reconciliations r"
                "       ON r.order_intent_id=i.order_intent_id"
                "     WHERE i.cycle_id=c.cycle_id"
                "       AND r.state IN ('pending','unknown'))"
                " ORDER BY c.created_at LIMIT ?",
                (cutoff_utc, int(limit)),
            ).fetchall()
        except sqlite3.Error as exc:
            receipt["state"] = "blocked_fail_closed"
            receipt["reason"] = f"{type(exc).__name__}:{exc}"
            return receipt
        if not rows:
            self._settle_live_cycles_empty_sig = _lc_sig
            return receipt
        receipt["examined"] = len(rows)
        for cycle_id, station, day in rows:
            try:
                with _writer_transaction(
                    self.commit_conn,
                    savepoint="basket_target_live_cycle_settle",
                ):
                    settled = settle_live_cycle_after_terminal_intents(
                        self.commit_conn,
                        cycle_id=str(cycle_id),
                        settled_at_utc=as_of_utc,
                    )
            except Exception as exc:  # noqa: BLE001 -- observational lane
                receipt["failures"].append({
                    "cycle_id": str(cycle_id),
                    "scope": f"{station}|{day}",
                    "reason": f"{type(exc).__name__}:{exc}"[:160],
                })
                continue
            receipt["settled"] += 1
            receipt["settled_scopes"].append({
                "scope": f"{station}|{day}",
                "cycle_id": str(cycle_id),
                "consumed_usdc": settled.get("consumed_usdc"),
            })
        receipt["state"] = (
            "committed" if receipt["settled"] else "blocked_fail_closed"
        )
        return receipt

    def _replay_oos_activation_p0(
        self,
        *,
        oos_station: str,
        valid_native_packets: Sequence[Mapping[str, Any]],
        now: str,
        oos_report: Mapping[str, Any] | None = None,
        passed: bool | None = None,
    ) -> dict[str, Any]:
        """Replay P0 for a station whose cross activation just passed OOS.

        Charter 189: lifted out of the cycle's OOS stage unchanged so the
        same replay serves both the stage's own OOS pass and an activation
        the maintenance worker persisted and handed off.  The replay writes
        forward predictions and the P0 inbox the cycle reads, so it stays in
        the production process either way.
        """

        if passed is None:
            passed = any(
                row.get("state") == "PRODUCTION_NO_LIVE_OOS_PASS"
                for row in (oos_report or {}).get("cross_candidates") or ()
            )
        activation_replay_compiled = []
        activation_replay_failures = []
        if passed:
            replay_packets = sorted(
                (
                    packet
                    for packet in valid_native_packets
                    if str(
                        packet.get("station_id") or ""
                    ).strip().upper()
                    == oos_station
                ),
                key=lambda packet: str(
                    packet.get("event_date") or ""
                ),
                reverse=True,
            )[:MAX_RESIDENT_NWP_SCOPES_PER_CYCLE]
            for replay_packet in replay_packets:
                try:
                    if replay_packet.get("schema") != OFFICIAL_NATIVE_FORWARD_PACKET_SCHEMA:
                        raise ContractError(
                            "republisher_no_live_selection_not_forward_p0_authority"
                        )
                    compiled = (
                        _compile_native_ensemble_p0_runtime(
                            self.commit_conn,
                            forward_packet=replay_packet,
                            decision_at_utc=now,
                            native_oos_snapshot=self.native_oos_snapshot,
                        )
                    )
                except Exception as exc:
                    activation_replay_failures.append({
                        "station_id": oos_station,
                        "event_date": str(
                            replay_packet.get(
                                "event_date"
                            )
                            or ""
                        ),
                        "reason": (
                            f"{type(exc).__name__}:{exc}"
                        ),
                    })
                else:
                    compiled[
                        "forward_prediction_persistence"
                    ] = (
                        persist_native_ensemble_forward_prediction(
                            self.commit_conn,
                            compiled,
                        )
                    )
                    activation_replay_compiled.append(
                        compiled
                    )
        activation_replay = (
            _upsert_native_p0_inbox(
                self.p0_inbox_path,
                compiled_packets=(
                    activation_replay_compiled
                ),
                generated_at_utc=now,
            )
            if activation_replay_compiled
            else {
                "state": "NO_COMPILED_P0",
                "accepted_count": 0,
                "packet_count": 0,
                "wrote": False,
                "calls_order_gateway": False,
                "orders_submitted": 0,
                "live_submit_authorized": False,
            }
        )
        activation_replay["failures"] = (
            activation_replay_failures
        )
        return activation_replay

    def run_maintenance_oos_step(self, *, now_utc: str | None = None) -> dict[str, Any]:
        """Charter 189: one native-ensemble OOS pass, for the maintenance worker.

        The cycle's own pass, lifted whole: the same station choice (a
        station whose truth moved, stalest artifact first, else the
        rotation), the same build and the same persist.  What the cycle
        also chose by -- stations whose native rows arrived in its own
        ingest -- the worker has no ingest to read; it sweeps the fleet
        every few minutes instead of every hour or two, which covers them.
        A station with a passing candidate is handed to the cycle for its
        P0 replay.  Never raises: a failure is the receipt.
        """

        boundary = {
            "isolated_from_probability_and_execution": True,
            "calls_order_gateway": False,
            "orders_submitted": 0,
            "live_submit_authorized": False,
        }
        conn = self.commit_conn
        if conn is None:
            return {"state": "not_attempted", "reason": "no_writer", **boundary}
        now = now_utc or utc_now()
        station = ""
        try:
            stations = _candidate_ensemble_station_ids(
                conn, limit=MAX_FORWARD_P0_STATIONS,
            )
            if not stations:
                return {"state": "no_candidate_stations", **boundary}
            signatures = _native_ensemble_truth_signatures(conn)
            # Exclude retired stations that have rolled out of the hot
            # basket_target_market_registry window (e.g. KBKF after Denver cut
            # over to KDEN) so routine maintenance does not waste a 30-minute
            # slot or append stale artifacts on restart.
            try:
                registry_stations = {
                    str(row[0]).strip().upper()
                    for row in conn.execute(
                        "SELECT DISTINCT station_id "
                        "FROM basket_target_market_registry "
                        "WHERE station_id<>'' AND settlement_timezone<>''"
                    )
                }
            except sqlite3.OperationalError:
                registry_stations = set()
            if registry_stations:
                stations = [s for s in stations if s in registry_stations]
                signatures = {
                    s: sig for s, sig in signatures.items()
                    if s in registry_stations
                }
                if not stations:
                    return {"state": "no_candidate_stations", **boundary}
            previous = dict(getattr(
                self, "_native_ensemble_oos_truth_signature_by_station", {},
            ))
            changed = [
                station for station, signature in sorted(signatures.items())
                if previous.get(station) != signature
            ]
            if changed:
                vintage = _native_ensemble_artifact_vintage_by_station(conn)
                station = min(changed, key=lambda item: (vintage.get(item, ""), item))
                choice = "truth_moved_stalest_first"
            elif previous:
                return {
                    "state": "SKIPPED_TRUTH_UNCHANGED",
                    "changed_truth_station_count": 0,
                    **boundary,
                }
            else:
                cursor = int(getattr(
                    self, "_native_ensemble_oos_station_cursor", 0,
                )) % len(stations)
                station = stations[cursor]
                self._native_ensemble_oos_station_cursor = (cursor + 1) % len(stations)
                choice = "rotation"
            if station in signatures:
                previous[station] = signatures[station]
            self._native_ensemble_oos_truth_signature_by_station = previous
            report = build_native_ensemble_oos(
                conn,
                station_id=station,
                as_of_utc=now,
                min_train_days=FORWARD_ACCUMULATION_MIN_TRAIN_DAYS,
                min_holdout_days=FORWARD_ACCUMULATION_MIN_HOLDOUT_DAYS,
            )
            # P2.2-A: Commit each evaluation batch, ready-system batch, and
            # passing cross candidate in its own short atomic transaction with a
            # 50 ms yield between commits so maintenance never holds the SSOT
            # write lock for 50-120 s against live production.
            persist = persist_native_ensemble_oos(
                conn,
                report,
                activated_at_utc=now,
                unit_transaction=lambda label: _writer_transaction(
                    conn, savepoint=label,
                ),
                yield_after_unit=lambda: time.sleep(0.05),
            )
        except Exception as exc:  # noqa: BLE001 -- measurement, never fatal
            receipt = {
                "state": "blocked_fail_closed",
                "reason": f"{type(exc).__name__}:{exc}"[:300],
                **boundary,
            }
            if station:
                receipt["station_id"] = station
            return receipt
        passed = any(
            row.get("state") == "PRODUCTION_NO_LIVE_OOS_PASS"
            for row in report["cross_candidates"]
        )
        handoff = None
        last_shas: dict[str, str] = getattr(self, "_last_oos_handoff_sha_by_station", None) or {}
        self._last_oos_handoff_sha_by_station = last_shas
        if passed and last_shas.get(station) != report["content_sha256"]:
            last_shas[station] = str(report["content_sha256"])
            handoff = append_oos_handoff({
                "station_id": station,
                "activated_at_utc": now,
                "report_content_sha256": report["content_sha256"],
            })
        return {
            "schema": report["schema"],
            "state": (
                "OOS_READY" if report["cross_candidates"]
                else "ACCUMULATING_STRICT_OOS"
            ),
            "station_id": station,
            "station_choice": choice,
            "changed_truth_station_count": len(changed),
            "registered_system_count": report["registered_system_count"],
            "formal_p0_eligible": report["formal_p0_eligible"],
            "cross_candidate_states": [
                {
                    "season_bin": row["season_bin"],
                    "lead_bucket": row["lead_bucket"],
                    "run_cycle": row["run_cycle"],
                    "state": row["state"],
                }
                for row in report["cross_candidates"]
            ],
            "persist": persist,
            "handed_off": handoff,
            "report_content_sha256": report["content_sha256"],
            **boundary,
        }

    def _delegated_oos_handoff(
        self,
        *,
        valid_native_packets: Sequence[Mapping[str, Any]],
        now: str,
        delegate: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Charter 189: the cycle's half of a delegated OOS pass.

        Replay P0 for every station the maintenance worker has handed over
        since the last cycle -- the replay the cycle's own pass made right
        after a passing persist.  A fresh cycle process looks back
        MAINTENANCE_HANDOFF_RESTART_WINDOW_SEC so a hand-over made while it
        restarted is not lost; replaying one twice writes what it wrote.
        """

        try:
            _ho_st = MAINTENANCE_OOS_HANDOFF_PATH.stat()
            _ho_sig: tuple[int, int] | None = (int(_ho_st.st_mtime_ns), int(_ho_st.st_size))
        except OSError:
            _ho_sig = (0, 0)
        if (
            _ho_sig is not None
            and getattr(self, "_oos_handoff_seen_seq", None) is not None
            and getattr(self, "_oos_handoff_file_sig", None) == _ho_sig
        ):
            return {
                "state": "delegated_to_maintenance_worker",
                "maintenance_worker": dict(delegate),
                "handoff_count": 0,
                "handoff_replays": [],
                "isolated_from_probability_and_execution": True,
                "calls_order_gateway": False,
                "orders_submitted": 0,
                "live_submit_authorized": False,
            }
        entries = _read_oos_handoff()
        self._oos_handoff_file_sig = _ho_sig
        seen = getattr(self, "_oos_handoff_seen_seq", None)
        if seen is None:
            horizon = (
                datetime.now(timezone.utc)
                - timedelta(seconds=MAINTENANCE_HANDOFF_RESTART_WINDOW_SEC)
            ).isoformat().replace("+00:00", "Z")
            seen = max(
                (
                    int(entry.get("seq") or 0) for entry in entries
                    if str(entry.get("activated_at_utc") or "") < horizon
                ),
                default=0,
            )
        fresh = [entry for entry in entries if int(entry.get("seq") or 0) > seen]
        replays: list[dict[str, Any]] = []
        for station in sorted({str(entry.get("station_id") or "") for entry in fresh} - {""}):
            try:
                replay = self._replay_oos_activation_p0(
                    oos_station=station,
                    valid_native_packets=valid_native_packets,
                    now=now,
                    passed=True,
                )
            except Exception as exc:  # noqa: BLE001 -- one station's problem
                replay = {
                    "state": "blocked_fail_closed",
                    "reason": f"{type(exc).__name__}:{exc}"[:200],
                }
            replays.append({"station_id": station, "activation_p0_replay": replay})
        self._oos_handoff_seen_seq = max(
            [seen] + [int(entry.get("seq") or 0) for entry in entries]
        )
        return {
            "state": "delegated_to_maintenance_worker",
            "maintenance_worker": dict(delegate),
            "handoff_count": len(fresh),
            "handoff_replays": replays,
            "isolated_from_probability_and_execution": True,
            "calls_order_gateway": False,
            "orders_submitted": 0,
            "live_submit_authorized": False,
        }


    def _book_verdict_for_intent(
        self,
        *,
        client: Any,
        intent_id: str,
        token_id: str,
        requested_size: float,
        limit_price: float,
        order_action: str,
        idempotency_key: str,
        as_of_utc: str,
    ) -> dict[str, Any]:
        """What the exchange's own books say about one unresolved intent.

        Charter 110's two facts, asked only after the point lookup has
        declined to answer.  Neither depends on the gateway remembering the
        submission, and neither expires:

        * the OPEN-ORDER ENUMERATION for the token, which is an answer only
          when the gateway completed it (``complete``).  An order missing
          from a completed enumeration is positively not live; an
          enumeration that ran out of pages is silence and is treated as
          such.
        * the POSITION on that token, which is what a departed order
          actually did.

        Attribution is the delicate part, because a position is per token
        and cumulative over every order this book ever sent to it.  What can
        be attributed here is only the REMAINDER -- the shares held beyond
        what the ledger already records against that token -- and only when
        this intent is the single unresolved claimant on it.  Two unresolved
        intents on one token cannot be told apart by a balance, so both are
        left alone and reported; that is a smaller failure than crediting
        the wrong one.

        A live order on the token used to end this lane outright, on the
        grounds that a live order is the resting lane's business.  It is --
        but only once that lane can see it, and it sees an intent by the
        exchange order id the POST_ACK wrote.  A submission that timed out
        never wrote one, so ``load_resting_maker_intents`` skips it twice
        over (``r.state='pending'`` and a non-empty id) and this lane handed
        it to nobody.  Measured 2026-09-10: ZSQD 27C, event date 09-11,
        BUY 7 @ 0.16 accepted by the exchange at 2026-09-09T13:38:19Z and
        still resting seventeen hours later, unseen by every automatic path
        and holding its bucket shut the whole time -- while this function
        bailed out holding the enumeration that named it.

        So the handle is recovered here when the books can only mean one
        order; see ``_recovered_post_ack_for_intent`` for what "only" means.

        Never records more than the intent asked for.  Reads two GETs and
        writes nothing: the caller owns the transaction.
        """

        if not token_id:
            return {"event": None}
        # ``getattr`` rather than an attribute read: a worker built through
        # __new__ (which several tests and one rotation helper do) has no
        # ``commit_conn`` at all, and an AttributeError here would be an
        # exception escaping an observational lane.
        commit_conn = getattr(self, "commit_conn", None)
        if commit_conn is None:
            return {"event": None}
        try:
            enumeration = client.lookup_open_orders({"token_id": token_id})
        except Exception as exc:  # noqa: BLE001 -- one scope's problem
            return {"failure": f"{type(exc).__name__}:{exc}"}
        if enumeration.get("complete") is not True:
            # An enumeration the gateway could not finish is silence.
            return {"event": None}
        open_orders = enumeration.get("open_orders")
        if not isinstance(open_orders, list):
            return {"event": None}
        # The single-claimant test, which both branches below need: neither
        # a balance nor a live order's price and size can tell two
        # unresolved intents on one token apart.
        try:
            rival = int(commit_conn.execute(
                "SELECT COUNT(*) FROM basket_target_order_intents"
                " WHERE token_id=? AND state IN ('reconcile_required','prepared')"
                "   AND order_intent_id<>?",
                (token_id, intent_id),
            ).fetchone()[0] or 0)
        except sqlite3.Error as exc:
            return {"failure": f"{type(exc).__name__}:{exc}"}
        if open_orders:
            return _recovered_post_ack_for_intent(
                commit_conn,
                open_orders=open_orders,
                rival=rival,
                intent_id=intent_id,
                token_id=token_id,
                requested_size=requested_size,
                limit_price=limit_price,
                order_action=order_action,
                idempotency_key=idempotency_key,
                as_of_utc=as_of_utc,
            )
        try:
            position = client.lookup_position({"token_id": token_id})
        except Exception as exc:  # noqa: BLE001
            return {"failure": f"{type(exc).__name__}:{exc}"}
        if position.get("ok") is not True:
            return {"event": None}
        try:
            held = float(position.get("shares") or 0.0)
        except (TypeError, ValueError):
            return {"event": None}
        try:
            recorded = float(commit_conn.execute(
                "SELECT COALESCE(SUM(CASE WHEN UPPER(COALESCE(i.order_action, 'BUY'))='SELL'"
                " THEN -COALESCE(r.filled_size, 0) ELSE COALESCE(r.filled_size, 0) END), 0)"
                " FROM basket_target_order_reconciliations r"
                " JOIN basket_target_order_intents i"
                "   ON i.order_intent_id=r.order_intent_id"
                " WHERE i.token_id=?",
                (token_id,),
            ).fetchone()[0] or 0.0)
        except sqlite3.Error as exc:
            return {"failure": f"{type(exc).__name__}:{exc}"}
        action_u = str(order_action or "BUY").strip().upper()
        if action_u == "SELL":
            # P0-1: For a timed-out SELL intent, a drop in venue position below signed net
            # recorded holdings proves the SELL filled (in whole or part) on the exchange.
            unrecorded_sell = recorded - held
            if unrecorded_sell > VENUE_SHARE_QUANTUM:
                if rival:
                    return {"event": None}
                matched = min(unrecorded_sell, float(requested_size or 0.0))
                if matched <= VENUE_SHARE_QUANTUM:
                    return {"event": None}
                return {"event": {
                    "event_type": "FILL",
                    "exchange_order_id": "",
                    "observed_at": as_of_utc,
                    "matched_size": matched,
                    "matched_notional_usdc": matched * float(limit_price or 0.0),
                    "event_payload": {
                        "idempotency_key": idempotency_key,
                        "exchange_status": "position_confirmed",
                        "recovered_by": "intent_reconcile_book_facts_sell",
                        "token_position_shares": held,
                        "ledger_recorded_shares": recorded,
                        "open_order_enumeration_complete": True,
                    },
                }}
            if unrecorded_sell < -VENUE_SHARE_QUANTUM:
                return {"event": None}
        else:
            unrecorded = held - recorded
            if unrecorded > VENUE_SHARE_QUANTUM:
                if rival:
                    # Ambiguous by construction; say so rather than guess.
                    return {"event": None}
                matched = min(unrecorded, float(requested_size or 0.0))
                if matched <= VENUE_SHARE_QUANTUM:
                    return {"event": None}
                return {"event": {
                    "event_type": "FILL",
                    "exchange_order_id": "",
                    "observed_at": as_of_utc,
                    "matched_size": matched,
                    "matched_notional_usdc": matched * float(limit_price or 0.0),
                    "event_payload": {
                        "idempotency_key": idempotency_key,
                        "exchange_status": "position_confirmed",
                        "recovered_by": "intent_reconcile_book_facts",
                        "token_position_shares": held,
                        "ledger_recorded_shares": recorded,
                        "open_order_enumeration_complete": True,
                    },
                }}
            if unrecorded < -VENUE_SHARE_QUANTUM:
                # The ledger claims more than the account holds.  Not this
                # lane's to correct, and certainly not by writing another fill.
                return {"event": None}
        # Nothing live, and the position holds nothing this intent has not
        # already been credited with.  If the ledger never credited it at
        # all, the order never reached the exchange.
        try:
            prior_row = commit_conn.execute(
                "SELECT COALESCE(filled_size,0)"
                " FROM basket_target_order_reconciliations"
                " WHERE order_intent_id=?",
                (intent_id,),
            ).fetchone()
            prior = float((prior_row[0] if prior_row else 0.0) or 0.0)
        except sqlite3.Error as exc:
            return {"failure": f"{type(exc).__name__}:{exc}"}
        if prior > VENUE_SHARE_QUANTUM:
            # An order that departed with a fill the ledger already holds.
            # It will never reach its requested size -- the order is gone --
            # so the state that stands is the fill it got.  Nothing retired
            # these: ZSQD 23C matched 24.969975 of 25 and sat unresolved
            # because the shortfall exceeds one venue quantum, which
            # ``fill_is_complete`` reads as "not done yet" for an order that
            # cannot trade again.
            return {"event": None, "resolve_partial": prior}
        return {"event": {
            "event_type": "NEVER_REACHED_EXCHANGE",
            "exchange_order_id": None,
            "observed_at": as_of_utc,
            "matched_size": 0.0,
            "matched_notional_usdc": 0.0,
            "event_payload": {
                "idempotency_key": idempotency_key,
                "exchange_status": "absent_from_completed_enumeration",
                "recovered_by": "intent_reconcile_book_facts",
                "token_position_shares": held,
                "ledger_recorded_shares": recorded,
            },
        }}

    def _reconcile_unresolved_intents(
        self,
        *,
        as_of_utc: str,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Close intents the exchange has already answered about.

        A submission that times out leaves the intent in reconcile_required
        with an UNKNOWN_POST event, and the gateway can settle it: it asks
        the exchange for the deterministic order id the signer computed
        before the POST -- the one thing that makes a lost submission
        findable -- and gets back whether the order exists.  Nothing
        consumed that answer, so the ledger stayed unknown after the gateway
        knew, and the board reported an open reconciliation over a question
        that had been settled.

        Reads the exchange, writes only this ledger. It never places or
        cancels: the gateway path used here is a GET on one order id.

        Nothing here closes an order the exchange still holds.  A resting
        order is the fill lane's fact, not something to settle from here --
        but the fill lane reaches an intent through its exchange order id,
        and a submission that timed out has none.  So the one thing this
        lane does with a live order is give the intent back its handle,
        under the conditions in ``_recovered_post_ack_for_intent``, which
        moves it to the lane that owns it.  It still never places or
        cancels anything.
        """

        receipt: dict[str, Any] = {
            "schema": "bayes_basket_target_intent_reconcile_v1",
            "state": "no_unresolved_intents",
            "examined": 0,
            "closed": 0,
            "still_unresolved": 0,
            "failures": [],
            "places_orders": False,
            "calls_order_gateway": True,
            "orders_submitted": 0,
        }
        if self.commit_conn is None:
            receipt["state"] = "not_attempted"
            return receipt
        try:
            prepared_cutoff_utc = (
                datetime.fromisoformat(as_of_utc.replace("Z", "+00:00")).astimezone(timezone.utc)
                - timedelta(seconds=120)
            ).isoformat().replace("+00:00", "Z")
            raw_rows = self.commit_conn.execute(
                "SELECT i.order_intent_id, i.idempotency_key,"
                " i.order_action, i.limit_price, i.token_id, i.requested_size,"
                " i.state, cy.event_date, cy.settlement_timezone"
                " FROM basket_target_order_intents i"
                " LEFT JOIN basket_target_execution_cycles cy ON cy.cycle_id = i.cycle_id"
                " LEFT JOIN basket_target_execution_version_vectors v ON v.order_intent_id = i.order_intent_id"
                " WHERE i.state='reconcile_required'"
                "    OR (i.state='prepared' AND v.order_intent_id IS NULL AND i.created_at<=?)"
                " ORDER BY i.created_at LIMIT ?",
                (prepared_cutoff_utc, int(limit)),
            ).fetchall()
            rows = []
            for r in raw_rows:
                if str(r[6] or "") == "prepared":
                    ev_d = str(r[7] or "").strip()
                    tz_n = str(r[8] or "").strip()
                    if ev_d and tz_n:
                        try:
                            from .settlement_time import hours_to_settlement  # noqa: PLC0415

                            if hours_to_settlement(ev_d, as_of_utc=as_of_utc, settlement_timezone=tz_n) <= -24.0:
                                # Settled >=24h ago: retired by _retire_stranded_prepared_intents
                                # without post-redemption share-delta confusion.
                                continue
                        except Exception:  # noqa: BLE001
                            pass
                rows.append(r[:6])
        except sqlite3.Error as exc:
            receipt["state"] = "blocked_fail_closed"
            receipt["reason"] = f"{type(exc).__name__}:{exc}"
            return receipt
        if not rows:
            return receipt
        # Charter 186: a partly filled order still resting on the exchange is
        # ``reconcile_required`` by the ledger's rule (a partial fill), and
        # the resting lane loads exactly those and reads each by its own
        # exchange order id every pass -- the authoritative answer the point
        # lookup here can only approximate.  Asking again here (the point
        # lookup, the open-order enumeration, the position) was 9-15s a
        # cycle for one KHOU GTD rung resting until its expiry (2026-09-21
        # 11:42Z-16:39Z).  So an intent the resting lane read as resting in
        # its last pass, within the handoff bound, is its alone; one it did
        # not reach, could not read, or saw end comes back here next cycle.
        live = getattr(self, "_resting_lane_live", None) or {}
        now_mono = time.monotonic()
        owned = {
            str(intent_id)
            for intent_id, seen in live.items()
            if now_mono - float(seen) <= RESTING_LANE_HANDOFF_MAX_AGE_SEC
        }
        receipt["resting_lane_owned"] = sorted(
            str(row[0]) for row in rows if str(row[0]) in owned
        )
        rows = [row for row in rows if str(row[0]) not in owned]
        if not rows:
            receipt["state"] = "resting_lane_owned"
            return receipt
        try:
            from clob_order_service_client import (  # noqa: PLC0415
                ClobOrderServiceClient,
            )

            client = ClobOrderServiceClient(timeout_seconds=20.0)
        except Exception as exc:  # noqa: BLE001 -- observational lane
            receipt["state"] = "blocked_fail_closed"
            receipt["reason"] = f"{type(exc).__name__}:{exc}"[:160]
            return receipt
        receipt["examined"] = len(rows)
        receipt["filled"] = 0
        receipt["already_recorded"] = 0
        receipt["closed_by_book"] = 0
        # Not closed: handed over.  An intent that just got its exchange
        # order id back is now something the resting lane can act on, and
        # counting it as closed would report a live order as settled.
        receipt["handle_recovered"] = 0
        for (
            intent_id, idempotency_key, order_action, limit_price,
            token_id, requested_size,
        ) in rows:
            try:
                answer = client._post(
                    "/reconcile-order",
                    {"idempotency_key": str(idempotency_key or "")},
                )
            except Exception as exc:  # noqa: BLE001 -- one scope's problem
                receipt["failures"].append({
                    "order_intent_id": str(intent_id),
                    "reason": f"{type(exc).__name__}:{exc}"[:120],
                })
                continue
            # What the ledger already holds for this intent.  The gateway's
            # stored reply is the exchange's *cumulative* account of the one
            # order the key names, so a fill it reports is the whole fill,
            # not an increment on top of one the submit pass already wrote.
            # KAUS 98-99°F, 2026-09-05 19:49Z: the submit pass recorded the
            # matched 4.99 shares, the ledger read 4.99 against a 4.999...
            # request as partial, and this lane added the same 4.99 again --
            # 9.98 shares on the book for one order of five.
            prior = self.commit_conn.execute(
                "SELECT exchange_order_id, filled_size, filled_notional_usdc"
                " FROM basket_target_order_reconciliations"
                " WHERE order_intent_id=?",
                (str(intent_id),),
            ).fetchone()
            prior_order_id = str(prior[0] or "") if prior else ""
            prior_filled = float(prior[1] or 0.0) if prior else 0.0
            prior_notional = float(prior[2] or 0.0) if prior else 0.0
            # Two verdicts are acted on.  "Never reached" reads the same
            # whether this is the first time the gateway asked or a replay of
            # an answer it already has.  "Accepted and matched" is the
            # gateway's stored success reply for the key -- the fill the
            # submit pass did not get to see, because the first five live
            # fills (2026-09-05) came back without the ``accepted`` flag the
            # classifier wanted and were written as UNKNOWN_POST; nothing
            # then ever moved them, and five ``reconcile_required`` rows read
            # as a non-quiescent book that froze every quote refresh.
            # Anything else -- a resting order, a lookup that could not reach
            # the exchange -- leaves the intent alone.
            error = str(answer.get("error") or "")
            event: dict[str, Any] | None = None
            if error == "order_never_reached_exchange":
                event = {
                    "event_type": "NEVER_REACHED_EXCHANGE",
                    "exchange_order_id": None,
                    "observed_at": as_of_utc,
                    "matched_size": 0.0,
                    "matched_notional_usdc": 0.0,
                    "event_payload": {
                        "expected_order_id": str(
                            answer.get("expected_order_id") or ""
                        ),
                        "exchange_status": str(answer.get("status") or ""),
                    },
                }
            elif answer.get("ok") is True and not error:
                fill = fill_from_gateway_response(answer)
                matched_size, matched_notional = fill_quantities(
                    fill,
                    event_type="FILL",
                    order_action=str(order_action or ""),
                    limit_price=float(limit_price or 0.0),
                )
                if (
                    fill["exchange_order_id"]
                    and fill["status"] == "matched"
                    and matched_size > 0.0
                ):
                    if prior_order_id and prior_order_id == fill["exchange_order_id"]:
                        # Same order the ledger already carries: only what
                        # the exchange reports beyond the recorded fill is
                        # new.  Nothing beyond it means the recorded fill
                        # is the order, and the question left is whether
                        # it covers the request.
                        matched_size = max(0.0, matched_size - prior_filled)
                        matched_notional = max(
                            0.0, matched_notional - prior_notional
                        )
                        if matched_size <= 1e-9:
                            requested = float(self.commit_conn.execute(
                                "SELECT requested_size FROM"
                                " basket_target_order_intents"
                                " WHERE order_intent_id=?",
                                (str(intent_id),),
                            ).fetchone()[0])
                            if fill_is_complete(prior_filled, requested):
                                try:
                                    with _writer_transaction(
                                        self.commit_conn,
                                        savepoint="basket_target_intent_reconcile",
                                    ):
                                        resolve_reconciliation(
                                            self.commit_conn,
                                            order_intent_id=str(intent_id),
                                            authoritative_state="filled",
                                            filled_size=prior_filled,
                                            filled_notional_usdc=prior_notional,
                                            resolved_at_utc=as_of_utc,
                                        )
                                    receipt["closed"] += 1
                                    receipt["already_recorded"] += 1
                                except Exception as exc:  # noqa: BLE001
                                    receipt["failures"].append({
                                        "order_intent_id": str(intent_id),
                                        "reason": f"{type(exc).__name__}:{exc}"[:120],
                                    })
                            else:
                                receipt["still_unresolved"] += 1
                            continue
                    event = {
                        "event_type": "FILL",
                        "exchange_order_id": fill["exchange_order_id"],
                        "observed_at": as_of_utc,
                        "matched_size": matched_size,
                        "matched_notional_usdc": matched_notional,
                        "event_payload": {
                            "idempotency_key": str(idempotency_key or ""),
                            "exchange_status": fill["status"],
                            "recovered_by": "intent_reconcile",
                            **(
                                {"cumulative_size_matched": float(
                                    fill.get("shares_matched") or 0.0
                                )}
                                if prior_filled > 0.0 else {}
                            ),
                        },
                    }
            if event is None:
                # Charter 110's two facts, because the point lookup above
                # has just told us nothing and that is not an answer.
                #
                # The gateway can only run its authoritative lookup while it
                # still remembers the key: ``unresolved`` is in-memory, so a
                # gateway restart turns every outstanding intent into
                # ``{ok: false, found: false}`` -- "I do not know this key",
                # which this lane rightly refuses to read as "the exchange
                # does not have it".  The result was a class of intent that
                # could never be resolved by anybody: ZSQD 23C sat in
                # reconcile_required from 2026-09-07T18:59Z across every
                # restart since, and ZGSZ 32C and 33C joined it on 09-08
                # when the gateway restarted five minutes after their POST
                # timed out.
                #
                # These two questions do not depend on gateway memory and do
                # not expire.  The enumeration says whether the order is
                # still live; the position says what a departed one did.
                # Measured on those three intents: 33C was reported "live"
                # by the point lookup (a cached reply from POST time) while
                # the enumeration held zero open orders and the position
                # held 7 shares -- the order had filled and the ledger
                # carried nothing.
                verdict = self._book_verdict_for_intent(
                    client=client,
                    intent_id=str(intent_id),
                    token_id=str(token_id or ""),
                    requested_size=float(requested_size or 0.0),
                    limit_price=float(limit_price or 0.0),
                    order_action=str(order_action or ""),
                    idempotency_key=str(idempotency_key or ""),
                    as_of_utc=as_of_utc,
                )
                if verdict.get("failure"):
                    receipt["failures"].append({
                        "order_intent_id": str(intent_id),
                        "reason": str(verdict["failure"])[:120],
                    })
                    continue
                event = verdict.get("event")
                if event is None:
                    partial = verdict.get("resolve_partial")
                    if partial is None:
                        receipt["still_unresolved"] += 1
                        continue
                    # A departed order whose fill the ledger already holds.
                    # It cannot trade again, so the fill it got is the state
                    # that stands; leaving it "not yet complete" is what kept
                    # ZSQD 23C unresolved for sixteen hours over 0.03 of a
                    # share the venue was never going to send.
                    #
                    # Closed through the ledger's own partial-close, not
                    # through ``resolve_reconciliation(partial)``.  The
                    # latter settles the RECONCILIATION and leaves the
                    # INTENT at reconcile_required, which is one of the four
                    # states ``can_submit_next_order`` blocks on -- so the
                    # first version of this retirement got the books right
                    # and left the bucket shut, with the row reading
                    # ``authoritative_partial_requires_manual_close``.
                    # There is no terminal intent state called "partial";
                    # the order ended without completing, which is what
                    # ``cancelled`` means here, and the fill lives on the
                    # reconciliation row where the inventory readers
                    # already count it.
                    try:
                        with _writer_transaction(
                            self.commit_conn,
                            savepoint="basket_target_intent_reconcile",
                        ):
                            resolve_cancelled_after_partial_fill(
                                self.commit_conn,
                                order_intent_id=str(intent_id),
                                filled_size=float(partial),
                                filled_notional_usdc=float(partial)
                                * float(limit_price or 0.0),
                                resolved_at_utc=as_of_utc,
                            )
                        receipt["closed"] += 1
                        receipt["closed_by_book"] += 1
                    except Exception as exc:  # noqa: BLE001
                        receipt["failures"].append({
                            "order_intent_id": str(intent_id),
                            "reason": f"{type(exc).__name__}:{exc}"[:120],
                        })
                    continue
                if event["event_type"] != "POST_ACK":
                    receipt["closed_by_book"] += 1
            try:
                with _writer_transaction(
                    self.commit_conn,
                    savepoint="basket_target_intent_reconcile",
                ):
                    record_order_event(
                        self.commit_conn,
                        order_intent_id=str(intent_id),
                        event=event,
                    )
                if event["event_type"] == "POST_ACK":
                    receipt["handle_recovered"] += 1
                else:
                    receipt["closed"] += 1
                    if event["event_type"] == "FILL":
                        receipt["filled"] += 1
            except Exception as exc:  # noqa: BLE001 -- one scope's problem
                receipt["failures"].append({
                    "order_intent_id": str(intent_id),
                    "reason": f"{type(exc).__name__}:{exc}"[:120],
                })
        receipt["state"] = (
            "committed"
            if (receipt["closed"] or receipt["handle_recovered"])
            else "no_change"
        )
        return receipt



    def _decision_scopes(
        self,
        *,
        as_of_utc: str | None = None,
        include_not_started: bool = True,
        event_date: str | None = None,
        station_ids: Collection[str] | None = None,
    ) -> list[tuple[str, str]]:
        """Discover open scopes plus pre-event P0/P0-M no-live scopes.

        A not-started market is actionable only for the preliminary
        zero-execution lane and only while its committed probability authority
        is P0/P0-M.  Future P1 remains invalid and WS cache rows alone can
        never manufacture a future decision identity.

        ``event_date`` confines each of the three reads to that day and
        ``station_ids`` the answer to those stations.  A scope is admitted on
        its own registry, probability and WS-cache rows alone, so the answer is
        the unconfined one restricted to them.  2026-10-04 05:15Z: a mid-loop
        refresh of a not-started day asked for the fleet's listing scopes to
        admit the three to thirty stations it restates -- 54 times, 149 s of a
        1,464 s cycle, 5,289 timezone reads.
        """

        if self.conn is None:
            return []
        decision_clock = as_of_utc or utc_now()
        only_day = str(event_date or "").strip()
        only_day_sql = " AND event_date=?" if only_day else ""
        only_day_args: tuple[str, ...] = (only_day,) if only_day else ()
        scopes: set[tuple[str, str]] = set()
        try:
            for item in load_started_registry_rows(
                self.conn, as_of_utc=decision_clock, event_date=only_day,
            ):
                station = str(item.get("station_id") or "").strip()
                day = str(item.get("event_date") or "").strip()
                settlement_timezone = str(
                    item.get("settlement_timezone") or ""
                ).strip()
                if (
                    station
                    and day
                    and settlement_timezone
                    and self._event_day_open(
                        day,
                        settlement_timezone=settlement_timezone,
                        as_of_utc=decision_clock,
                    )
                ):
                    scopes.add((station, day))
        except Exception:
            # The registry is evidence, not a reason to invent an identity. A
            # missing registry leaves the worker globally blocked; when a
            # target-owned cache or probability row does identify a scope we
            # still record that concrete blocker below.
            pass
        try:
            probability_columns = {
                str(row[1])
                for row in self.conn.execute(
                    "PRAGMA table_info(basket_probability_envelope)"
                ).fetchall()
            }
            stage_projection = (
                "stage" if "stage" in probability_columns else "'' AS stage"
            )
            # DISTINCT, like the WS-cache read forty lines below that asks
            # the same question of its own table.  The loop under this fold
            # the rows into ``probability_scopes`` -- a dict keyed on the
            # scope with a set of stages -- so duplicates were only ever
            # built to be discarded, and by 2026-09-09 that was 416,855
            # rows for 3,935 distinct answers, per call, several calls a
            # cycle.  The cost is not the query: a 15-second sample of the
            # resident mid-cycle put ~77% of the worker thread's time in
            # ``tupledealloc``, freeing fetched rows.  Measured warm
            # against the live SSOT: 5.15s to 3.9s for the read, and 413k
            # tuples a call that are never allocated.
            # And only the days that can still be open or not started.  A
            # local day ends by 12:00Z on the UTC day after it (UTC-12 is the
            # westernmost settlement zone), so no event date before the
            # decision clock's UTC date minus one can be either -- everything
            # older is fetched, folded and then discarded by the day-state
            # test below.  Measured 2026-09-14 against the live SSOT: 4,619
            # distinct rows in 4.5-5.0s for 466 that could matter, 0.01s with
            # the bound, which the publisher scope index serves as a range; and
            # identical open/not-started sets at every half hour across 48
            # hours of clocks.  Two days of margin, not one.
            probability_rows = self.conn.execute(
                DECISION_SCOPE_PROBABILITY_SQL.format(
                    stage_projection=stage_projection
                ) + only_day_sql,
                (_decision_scope_event_date_floor(decision_clock), *only_day_args),
            ).fetchall()
        except sqlite3.Error:
            probability_rows = []
        probability_scopes: dict[
            tuple[str, str, str], set[str]
        ] = {}
        for station, day, settlement_timezone, stage in probability_rows:
            identity = (
                str(station or "").strip(),
                str(day or "").strip(),
                str(settlement_timezone or "").strip(),
            )
            if not all(identity):
                continue
            probability_scopes.setdefault(identity, set()).add(
                str(stage or "").strip()
            )
        for (
            station_text,
            day_text,
            settlement_timezone,
        ), stages in probability_scopes.items():
            try:
                day_state = str(event_day_window(
                    day_text,
                    as_of_utc=decision_clock,
                    target_timezone=settlement_timezone,
                )["state"])
            except Exception:
                continue
            if day_state == "open":
                scopes.add((station_text, day_text))
            elif (
                include_not_started
                and
                day_state == "not_started"
                and "P1" not in stages
                and bool(stages.intersection({"P0", "P0-M"}))
            ):
                scopes.add((station_text, day_text))
        try:
            ws_rows = self.conn.execute(
                "SELECT DISTINCT station_id,event_date,settlement_timezone "
                "FROM basket_official_ws_evidence_cache "
                "WHERE station_id<>'' AND event_date<>''" + only_day_sql,
                only_day_args,
            ).fetchall()
        except sqlite3.Error:
            ws_rows = []
        for station, day, settlement_timezone in ws_rows:
            station_text = str(station or "").strip()
            day_text = str(day or "").strip()
            timezone_text = str(settlement_timezone or "").strip()
            if (
                station_text
                and day_text
                and timezone_text
                and self._event_day_open(
                    day_text,
                    settlement_timezone=timezone_text,
                    as_of_utc=decision_clock,
                )
            ):
                scopes.add((station_text, day_text))
        station_allowlist = set(
            getattr(self, "station_allowlist", ())
        )
        event_date_allowlist = set(
            getattr(self, "event_date_allowlist", ())
        )
        if station_allowlist:
            scopes = {
                (station, day)
                for station, day in scopes
                if station.upper() in station_allowlist
            }
        if event_date_allowlist:
            scopes = {
                (station, day)
                for station, day in scopes
                if day in event_date_allowlist
            }
        if station_ids is not None:
            wanted = {str(item).upper() for item in station_ids}
            scopes = {
                (station, day)
                for station, day in scopes
                if station.upper() in wanted
            }
        return sorted(scopes)























    #: Charter 126.  How stale an evidence-only scope's last capture may be
    #: before this cycle takes another.  Not the decision cadence: a scope
    #: nobody may act on still has to leave a legible price series, and a
    #: 17KB book every cycle for every blocked scope is the SSOT growth this
    #: floor exists to avoid.  Ten minutes catches a repricing -- ZUUU
    #: 2026-09-09 moved 27C from 0.30 to 0.998 inside a 21.6-hour silence --
    #: at roughly a sixth of the rows an actionable scope writes.
    EVIDENCE_ONLY_CAPTURE_MIN_INTERVAL_SECONDS = float(
        os.environ.get(
            "PM_EVIDENCE_ONLY_CAPTURE_MIN_INTERVAL_SECONDS", ""
        ).strip() or 600.0
    )

    #: And how many of them one cycle takes.  The sweep's own cap is 180
    #: against a catalog of 127, so it cannot bind today -- this bound is
    #: what keeps that true if either number moves, and it spreads the extra
    #: writes over cycles instead of taking them in one burst.  Sixteen a
    #: cycle clears forty-odd stale scopes well inside the interval above.
    MAX_EVIDENCE_ONLY_SCOPES_PER_CYCLE = int(
        os.environ.get("PM_MAX_EVIDENCE_ONLY_SCOPES_PER_CYCLE", "").strip()
        or 16
    )



    #: How many recent verdict changes one scope row keeps.  A ring, not a
    #: log: the table must answer "since when, and what stopped it" without
    #: growing with the cycle rate.
    WS_SCOPE_SERVING_TRANSITIONS_KEPT = 8


















    def materialize_resident_p0(
        self,
        *,
        as_of_utc: str,
    ) -> dict[str, Any]:
        """Append fresh forward NWP bundles from the bounded P0 inbox."""

        if self.commit_conn is None:
            return {
                "state": "not_attempted",
                "reason": "target_atomic_writer_not_injected",
                "writes_target_ssot": False,
            }
        if not self.p0_inbox_path.is_file():
            return {
                "state": "not_configured",
                "reason": "resident_p0_inbox_missing",
                "writes_target_ssot": False,
            }
        _p0_sig = None
        try:
            _p0_st = self.p0_inbox_path.stat()
            _p0_db = ""
            for _r in self.commit_conn.execute("PRAGMA database_list"):
                if str(_r[1]) == "main":
                    _p0_db = str(_r[2] or "")
                    break
            if _p0_db:
                _p0_sig = (_p0_db, int(_p0_st.st_mtime_ns), int(_p0_st.st_size))
        except (OSError, sqlite3.Error):
            _p0_sig = None
        if (
            _p0_sig is not None
            and isinstance(getattr(self, "_last_materialized_p0_inbox_cache", None), tuple)
            and self._last_materialized_p0_inbox_cache[0] == _p0_sig
        ):
            cached_p0 = dict(self._last_materialized_p0_inbox_cache[1])
            cached_p0["skipped_unchanged"] = True
            cached_p0["writes_target_ssot"] = False
            return cached_p0
        inbox = load_bounded_json(self.p0_inbox_path)
        if (
            not isinstance(inbox, Mapping)
            or inbox.get("schema")
            != "bayes_basket_target_p0_inbox_v1"
        ):
            raise ContractError("resident_p0_inbox_schema_invalid")
        rows = inbox.get("packets")
        if not isinstance(rows, list) or len(rows) > 256:
            raise ContractError("resident_p0_inbox_packet_count_invalid")
        if not rows:
            return {
                "schema": "bayes_basket_target_resident_p0_ingress_v1",
                "state": "BLOCKED_FAIL_CLOSED",
                "reason": "FAIL_CLOSED_NO_P0:"
                "native_cross_ensemble_activation_missing",
                "receipts": [],
                "blockers": [{
                    "reason": "FAIL_CLOSED_NO_P0:"
                    "native_cross_ensemble_activation_missing",
                }],
                "writes_target_ssot": False,
                "places_orders": False,
                "calls_order_gateway": False,
                "live_submit_authorized": False,
                "orders_submitted": 0,
            }
        receipts: list[dict[str, Any]] = []
        blockers: list[dict[str, str]] = []
        pending_envelopes: list[ProbabilityEnvelope] = []
        pending_proofs: dict[str, dict[str, Any]] = {}
        pending_by_scope_clock: dict[
            tuple[str, str, str], ProbabilityEnvelope
        ] = {}
        committed_pkt_shas: set[str] = getattr(self, "_committed_p0_packet_shas", None)
        if committed_pkt_shas is None:
            committed_pkt_shas = set()
            self._committed_p0_packet_shas = committed_pkt_shas
        for raw in rows:
            try:
                if not isinstance(raw, Mapping):
                    raise ContractError("resident_p0_inbox_row_invalid")
                pkt_sha = str(raw.get("packet_content_sha256") or "")
                if pkt_sha and pkt_sha in committed_pkt_shas:
                    pkt_inner = raw.get("packet")
                    if isinstance(pkt_inner, Mapping):
                        receipts.append({
                            "station_id": str(pkt_inner.get("station_id") or ""),
                            "event_date": str(pkt_inner.get("event_date") or ""),
                            "state": "ALREADY_COMMITTED",
                            "wrote": False,
                        })
                        continue
                packet = raw.get("packet")
                if (
                    raw.get("source_class")
                    != "calibrated_native_cross_ensemble"
                    or not isinstance(packet, Mapping)
                ):
                    raise ContractError(
                        "resident_p0_calibrated_native_cross_ensemble_required"
                    )
                if str(packet.get("stage") or "") != "P0":
                    # A confirm-stage (P0-M) compile shares the inbox but
                    # belongs to the P0-M lane, which supplies its own
                    # predecessor and TAF revision chain.  This lane refusing
                    # to skip it turned one confirm packet into a network-wide
                    # P0 materialization outage: the whole ingress fail-closed
                    # on ``materialization_predecessor_missing`` and healthy
                    # P0 packets behind it never materialized.
                    receipts.append({
                        "station_id": str(packet.get("station_id") or ""),
                        "event_date": str(packet.get("event_date") or ""),
                        "state": "SKIPPED_NON_P0_STAGE",
                        "stage": str(packet.get("stage") or ""),
                    })
                    continue
                if (
                    packet.get("probability_pathway")
                    != P0_PROBABILITY_PATHWAY
                ):
                    raise ContractError(
                        "resident_p0_probability_pathway_invalid"
                    )
                if str(raw.get("packet_content_sha256") or "") != content_sha256(packet):
                    raise ContractError(
                        "resident_p0_packet_content_sha_mismatch"
                    )
                envelope = build_probability_envelope(packet)
                lineage = envelope.lineage
                provider = str(
                    lineage.get("native_transport_provider") or ""
                )
                if provider in {
                    "OFFICIAL_NATIVE_SAME_CYCLE_SNAPSHOT",
                    "OFFICIAL_NATIVE_MIXED_CYCLE_SNAPSHOT",
                }:
                    pass
                elif (
                    provider == "OPEN_METEO"
                    and str(lineage.get(
                        "aggregator_fallback_p0_eligible"
                    ) or "").lower() == "true"
                    and str(lineage.get(
                        "republisher_fallback_p0_eligible"
                    ) or "").lower() == "true"
                    and str(lineage.get("transport_lineage_class") or "")
                    == "aggregator_republisher"
                    and str(lineage.get(
                        "native_arrival_index_eligible"
                    ) or "").lower() == "false"
                    and str(lineage.get(
                        "native_formal_p0_eligible"
                    ) or "").lower() == "false"
                ):
                    pass
                else:
                    raise ContractError(
                        "resident_p0_native_transport_required"
                    )
                settlement_end = (
                    datetime.fromisoformat(envelope.event_date)
                    .replace(
                        tzinfo=ZoneInfo(
                            envelope.settlement_timezone
                        )
                    )
                    + timedelta(days=1)
                ).astimezone(timezone.utc)
                if settlement_end <= datetime.fromisoformat(
                    as_of_utc.replace("Z", "+00:00")
                ).astimezone(timezone.utc):
                    receipts.append({
                        "station_id": envelope.station_id,
                        "event_date": envelope.event_date,
                        "state": "IGNORED_CLOSED_SETTLEMENT_SCOPE",
                        "wrote": False,
                    })
                    continue
                proof_raw = packet.get("p0_historical_tilt_proof")
                if (
                    not isinstance(proof_raw, Mapping)
                    and envelope.posterior_version
                    == "p0_nwp_historical_meta_anchor_v4"
                ):
                    raise ContractError(
                        "resident_p0_historical_tilt_proof_required"
                    )
                if envelope.stage != "P0":
                    raise ContractError("resident_p0_stage_invalid")
                if envelope.decision_at_utc > as_of_utc:
                    # Compiled after this cycle's clock, not malformed: the
                    # inbox is rewritten while a cycle runs, and the next
                    # cycle's clock admits it.  Raising here failed the whole
                    # bounded inbox -- every station's P0 that cycle -- each
                    # time the writer landed mid-cycle (2026-10-24: eight
                    # packets stamped 13:35:45Z held back all 141).  As-of
                    # holds either way: nothing is written ahead of the clock.
                    receipts.append({
                        "station_id": envelope.station_id,
                        "event_date": envelope.event_date,
                        "state": "DEFERRED_DECIDED_AFTER_CYCLE_CLOCK",
                        "wrote": False,
                        "decision_at_utc": envelope.decision_at_utc,
                    })
                    continue
                if not envelope.is_fresh(as_of_utc):
                    # Expired in the handoff inbox, not malformed: it cannot
                    # become a servable P0 and must not stop the ones that
                    # can.  Raising here failed the whole bounded inbox --
                    # every station's P0 -- on one packet whose window closed
                    # between its compile and this write, and the seated
                    # evidence clock (``seated_evidence_received_at``) makes
                    # windows that close earlier than the packet clock did.
                    # The upsert prunes such rows when it next runs; this is
                    # for the cycles where nothing else compiled.
                    receipts.append({
                        "station_id": envelope.station_id,
                        "event_date": envelope.event_date,
                        "state": "IGNORED_EXPIRED_IN_INBOX",
                        "wrote": False,
                        "fresh_until_utc": envelope.fresh_until_utc,
                    })
                    continue
                scope_clock = (
                    envelope.station_id,
                    envelope.event_date,
                    envelope.decision_at_utc,
                )
                previous_pending = pending_by_scope_clock.get(scope_clock)
                if previous_pending is not None:
                    if (
                        previous_pending.content_sha256
                        != envelope.content_sha256
                    ):
                        raise ContractError(
                            "resident_p0_scope_content_conflict"
                        )
                    continue
                # Charter 179: ``+stage`` -- see probability_bridge's
                # restatement read; the recency index has no event_date.
                existing = self.commit_conn.execute(
                    "SELECT checkpoint_id,content_sha256 FROM basket_probability_envelope "
                    "WHERE station_id=? AND event_date=? AND +stage='P0' "
                    "AND state='COMMITTED' ORDER BY decision_at_utc DESC "
                    "LIMIT 1",
                    (envelope.station_id, envelope.event_date),
                ).fetchone()
                if existing is not None:
                    existing_checkpoint = str(existing[0] or "")
                    existing_content = str(existing[1] or "")
                    existing_row = self.commit_conn.execute(
                        "SELECT decision_at_utc FROM basket_probability_envelope "
                        "WHERE checkpoint_id=?",
                        (existing_checkpoint,),
                    ).fetchone()
                    existing_decision = str(
                        existing_row[0] or ""
                    ) if existing_row is not None else ""
                    if existing_decision == envelope.decision_at_utc:
                        if existing_content != envelope.content_sha256:
                            existing_envelope = (
                                _stored_probability_envelope(
                                    self.commit_conn,
                                    checkpoint_id=existing_checkpoint,
                                )
                            )
                            if not _p0_bridge_only_semantic_equivalent(
                                existing_envelope,
                                envelope,
                            ):
                                raise ContractError(
                                    "resident_p0_scope_content_conflict"
                                )
                            receipts.append({
                                "station_id": envelope.station_id,
                                "event_date": envelope.event_date,
                                "state": (
                                    "ALREADY_COMMITTED_EQUIVALENT_"
                                    "BRIDGE_UPGRADE"
                                ),
                                "wrote": False,
                                "existing_checkpoint_id": (
                                    existing_checkpoint
                                ),
                            })
                            continue
                        receipts.append({
                            "station_id": envelope.station_id,
                            "event_date": envelope.event_date,
                            "state": "ALREADY_COMMITTED",
                            "wrote": False,
                        })
                        if pkt_sha:
                            committed_pkt_shas.add(pkt_sha)
                        continue
                    if existing_decision > envelope.decision_at_utc:
                        receipts.append({
                            "station_id": envelope.station_id,
                            "event_date": envelope.event_date,
                            "state": "STALE_MODEL_BUNDLE",
                            "wrote": False,
                        })
                        continue
                pending_by_scope_clock[scope_clock] = envelope
                pending_envelopes.append(envelope)
                if isinstance(proof_raw, Mapping):
                    pending_proofs[envelope.checkpoint_id] = dict(
                        proof_raw
                    )
            except Exception as exc:
                blockers.append({
                    "reason": f"{type(exc).__name__}:{exc}",
                })
            assert_process_memory_budget()
        # Validate the complete bounded inbox before its first write.  One
        # malformed packet must not leave unrelated P0 roots committed.
        if not blockers:
            try:
                committed_receipts: list[dict[str, Any]] = []
                with _writer_transaction(
                    self.commit_conn,
                    savepoint="resident_p0_inbox",
                ):
                    for envelope in pending_envelopes:
                        proof = pending_proofs.get(
                            envelope.checkpoint_id
                        )
                        if proof is not None:
                            p0_proof_started = time.perf_counter()
                            insert_probability_update_proof(
                                self.commit_conn,
                                {
                                "proof_id": proof["proof_id"],
                                "proof_kind": "P0_HISTORICAL_TILT",
                                "station_id": envelope.station_id,
                                "event_date": envelope.event_date,
                                "settlement_timezone": (
                                    envelope.settlement_timezone
                                ),
                                "prediction_root_checkpoint_id": (
                                    envelope.checkpoint_id
                                ),
                                "artifact_id_or_none": proof[
                                    "meta_artifact_id"
                                ],
                                "activation_id_or_none": proof[
                                    "meta_activation_id"
                                ],
                                "canonical_sequence_sha256_or_none": (
                                    "NONE"
                                ),
                                "decision_at_utc": (
                                    envelope.decision_at_utc
                                ),
                                "proof": proof,
                                "content_sha256": proof[
                                    "content_sha256"
                                ],
                                },
                            )
                            self._add_span(
                                "p0_insert_proof",
                                (
                                    time.perf_counter() - p0_proof_started
                                ) * 1000.0,
                                label=envelope.station_id,
                            )
                        with self._span(
                            "p0_insert_envelope",
                            label=(
                                f"{envelope.station_id}"
                                f"|{envelope.event_date}"
                            ),
                        ):
                            write = insert_probability_envelope(
                                self.commit_conn,
                                envelope,
                                created_at_utc=envelope.decision_at_utc,
                            )
                        committed_receipts.append({
                            "station_id": envelope.station_id,
                            "event_date": envelope.event_date,
                            "state": "COMMITTED",
                            "wrote": bool(write.get("wrote")),
                            "checkpoint_id": envelope.checkpoint_id,
                        })
                receipts.extend(committed_receipts)
                if not blockers:
                    for raw in rows:
                        if isinstance(raw, Mapping):
                            _ps = str(raw.get("packet_content_sha256") or "")
                            if _ps:
                                committed_pkt_shas.add(_ps)
                committed_p0_stations = {
                    str(item.get("station_id") or "").strip().upper()
                    for item in committed_receipts
                    if item.get("wrote") is True
                }
                committed_p0_stations.discard("")
                if committed_p0_stations:
                    try:
                        from . import mos_bayes_runtime  # noqa: PLC0415

                        mos_bayes_runtime.notify_p0_root_updated(
                            committed_p0_stations
                        )
                    except Exception:  # noqa: BLE001 -- advisory wakeup only
                        pass
            except Exception as exc:
                blockers.append({
                    "reason": f"{type(exc).__name__}:{exc}",
                })
        p0_out = {
            "schema": "bayes_basket_target_resident_p0_ingress_v1",
            "state": "BLOCKED_FAIL_CLOSED" if blockers else "COMMITTED",
            "receipts": receipts,
            "blockers": blockers,
            "writes_target_ssot": any(
                item.get("wrote") is True for item in receipts
            ),
            "places_orders": False,
            "calls_order_gateway": False,
            "live_submit_authorized": False,
            "orders_submitted": 0,
        }
        if _p0_sig is not None:
            self._last_materialized_p0_inbox_cache = (_p0_sig, {**p0_out, "receipts": []})
        return p0_out









    def _begin_cycle_scratch(self) -> None:
        """Forget what one cycle may reuse but the next must not.

        Called once at the head of ``run``.  Everything here is a per-cycle
        memo or counter: the checkpoint budget spent, whether its skip was
        already noted, and the portfolio book read for this cycle's forward
        scopes.
        """

        self._fast_lane_cycle_spent_sec = 0.0
        self._fast_lane_budget_skip_noted = False
        self._portfolio_book_cycle_memo = None
        self._realisation_checkpoint_receipt = None



    def _drain_mos_bayes_handoff(self) -> list[dict[str, Any]]:
        """Charter 285: boot ResidentMOS and commit ready P0+MOS envelopes in the resident writer."""

        if getattr(self, "commit_conn", None) is None:
            return []
        try:
            from . import mos_bayes_runtime  # noqa: PLC0415

            if not mos_bayes_runtime.needs_handoff():
                return []
            # Commit each ready station in its own short transaction inside
            # ``writer_handoff`` rather than wrapping up to 24 stations in one
            # ``BEGIN IMMEDIATE`` (which held the SSOT write lock for 127 s on
            # 2026-11-26 and starved concurrent capture/market writers).
            with self._span("mos_bayes_handoff"):
                drained = mos_bayes_runtime.writer_handoff(
                    self.commit_conn,
                    created_at_utc=utc_now(),
                    materializer=lambda c, e, **kw: materialize_probability_bridge(
                        c, e, _mos_handoff=False, **kw
                    ),
                )
                self._last_mos_handoff_drain_mono = time.monotonic()
                if drained:
                    cb = getattr(self, "fast_react_callback", None)
                    if callable(cb):
                        committed_scopes = {
                            (str(r["station_id"]), str(r["event_date"]))
                            for r in drained
                            if isinstance(r, Mapping) and r.get("station_id") and r.get("event_date")
                        }
                        if committed_scopes:
                            try:
                                with self._span("mos_bayes_fast_react"):
                                    self._last_fast_react_receipt = cb(
                                        self.commit_conn,
                                        getattr(self, "canonical_source_conn", None),
                                        committed_scopes,
                                    )
                            except Exception as exc:  # noqa: BLE001 -- never interrupt probability chain
                                self._last_fast_react_receipt = {
                                    "ok": False,
                                    "error": f"{type(exc).__name__}:{exc}"[:180],
                                    "scopes": sorted(f"{s}|{d}" for s, d in committed_scopes),
                                }
            return drained
        except Exception:  # noqa: BLE001 -- MOS handoff waits without blocking the cycle
            return []

    def _drain_mos_bayes_handoff_if_due(
        self, *, min_interval_sec: float = 0.25
    ) -> list[dict[str, Any]]:
        """Commit ready P0+MOS envelopes during long per-scope loops when no tx is open."""

        if self.commit_conn is None or self.commit_conn.in_transaction:
            return []
        now_mono = time.monotonic()
        last = float(getattr(self, "_last_mos_handoff_drain_mono", 0.0) or 0.0)
        if now_mono - last < max(float(min_interval_sec), 0.0):
            return []
        try:
            from . import mos_bayes_runtime  # noqa: PLC0415

            if not mos_bayes_runtime.needs_handoff():
                return []
        except Exception:  # noqa: BLE001
            return []
        self._last_mos_handoff_drain_mono = now_mono
        return self._drain_mos_bayes_handoff()









    def _station_edge_evidence(
        self,
        *,
        stations: Sequence[str],
        minimum_clip_usdc: float,
    ) -> list[dict[str, Any]]:
        """What a dollar bought each station, from its own last plan."""

        rows: list[dict[str, Any]] = []
        for station_id in stations:
            # Pick the row by id first, then read it.  Written as
            # ``WHERE station_id=? ORDER BY rowid DESC LIMIT 1`` the planner
            # takes the scope index for the filter and then builds a temp
            # B-tree to sort -- which means materialising every one of that
            # station's ~1,000 plans, each dragging its plan_json through
            # overflow pages, to keep one.  Measured 2026-09-01 over 44,670
            # rows: 864ms per station, 38.9 seconds for the fleet, and the
            # forward sweep asks this once per scope.  MAX(rowid) is answered
            # from the covering index without touching a single plan_json,
            # and the outer lookup is one primary-key seek: 22.5ms for the
            # same 45 answers, byte-identical on every one.
            record = self.conn.execute(
                "SELECT plan_json FROM basket_p0_preselection_plan "
                "WHERE rowid=("
                "  SELECT MAX(rowid) FROM basket_p0_preselection_plan"
                "  WHERE station_id=?"
                ")",
                (station_id,),
            ).fetchone()
            if record is None:
                continue
            edge = station_edge_from_plan(
                json.loads(str(record[0])).get("compiled_plan") or {},
                station_id=station_id,
                minimum_clip_usdc=minimum_clip_usdc,
            )
            if edge is not None:
                rows.append(edge)
        return rows










    def _mark(self, stage: str) -> None:
        """Close the current stage of ``run`` and open the next one.

        A mark records the span since the previous mark, so the timings read
        as a timeline in the order the stages ran.  This is deliberately a
        single call per stage rather than a wrapper per stage: ``run`` is one
        long body with many early returns, and re-indenting it to profile it
        is how a profiling change becomes a behaviour change.
        """

        now = time.perf_counter()
        previous = getattr(self, "_stage_mark_at", now)
        self._stage_mark_at = now
        timings = getattr(self, "_stage_timings_ms", None)
        if timings is None:
            timings = {}
            self._stage_timings_ms = timings
        timings[stage] = round((now - previous) * 1000.0, 1)
        # Charter 180: when each stage ended, so the cycle's stack samples
        # can be told which stage they fell in.
        mark_log = getattr(self, "_stage_mark_log", None)
        if isinstance(mark_log, list):
            mark_log.append((stage, now))


    def _add_span(
        self, name: str, elapsed_ms: float, *, label: str = ""
    ) -> None:
        """Record one span directly, for call sites ``_span`` cannot wrap.

        A ``with`` around a forty-line keyword call would re-indent the call
        to measure it, and re-indenting working code to profile it is how a
        profiling change becomes a behaviour change.  Such a site records
        only on success; the loop's own handler already reports the failure.
        """

        spans = getattr(self, "_stage_spans", None)
        if spans is None:
            spans = {}
            self._stage_spans = spans
        row = spans.setdefault(
            name,
            {"count": 0, "total_ms": 0.0, "max_ms": 0.0, "slowest": ""},
        )
        row["count"] += 1
        row["total_ms"] += elapsed_ms
        if elapsed_ms > row["max_ms"]:
            row["max_ms"] = elapsed_ms
            row["slowest"] = label

    @contextmanager
    def _span(self, name: str, *, label: str = "") -> Iterator[None]:
        """Fold one repetition of a per-item stage into a cycle summary.

        ``_mark`` describes a timeline and cannot describe a loop: the two
        stages that now dominate a cycle are both loops, and a mark around
        either reports one number for forty-odd iterations.  This keeps the
        count, the total, and which single item was worst -- enough to tell
        "uniformly slow" from "one scope is pathological", which are
        different bugs and were indistinguishable from the timeline alone.

        A span never swallows an exception; a failed iteration is still
        counted, because a fast failure that repeats is itself a finding.
        """

        started = time.perf_counter()
        try:
            yield
        finally:
            self._add_span(
                name,
                (time.perf_counter() - started) * 1000.0,
                label=label,
            )

    def _stage_span_summary(self) -> dict[str, Any]:
        """Merge the worker's spans with the ledger's into one report.

        They measure the same cycle through two modules; reporting them
        apart just makes the reader add them up.
        """

        spans = getattr(self, "_stage_spans", None) or {}
        merged: dict[str, Any] = dict(ledger_span_profile())
        merged.update({
            name: {
                "count": int(row["count"]),
                "total_ms": round(float(row["total_ms"]), 1),
                "max_ms": round(float(row["max_ms"]), 1),
                "mean_ms": round(
                    float(row["total_ms"]) / max(1, int(row["count"])), 1
                ),
                "slowest": str(row["slowest"]),
            }
            for name, row in spans.items()
        })
        return dict(
            sorted(
                merged.items(),
                key=lambda item: -float(item[1]["total_ms"]),
            )
        )

    def run(self) -> dict[str, Any]:
        """Run one production cycle and report where its time went.

        The cycle is submitted every 15s but has been taking 6-16 minutes,
        and until now a slow cycle and a wedged one were indistinguishable
        from outside: the result said what the cycle concluded, never what it
        spent.  Publish the stage timeline and the write-lock profile beside
        the result so the next stall is read from the status file.
        """

        self._stage_timings_ms = {}
        self._stage_spans = {}
        self._stage_mark_at = time.perf_counter()
        # The maintenance allowance is per cycle; the turns it charges
        # against outlive the process.
        self._maintenance_spent_sec = 0.0
        self._maintenance_admissions = {}
        self._quote_lease_seconds = None
        self._begin_cycle_scratch()
        begin_statement_ledger()
        # Charter 180: the Python-side counterpart of the statement ledger.
        self._stage_mark_log = []
        sampler = (
            CycleStackSampler(threading.get_ident()).start()
            if sampler_enabled()
            else None
        )
        samples = None
        started = time.perf_counter()
        reset_writer_lock_profile()
        reset_ledger_spans()
        try:
            result = self._run_stages()
        finally:
            if sampler is not None:
                samples = sampler.stop()
            total_ms = round((time.perf_counter() - started) * 1000.0, 1)
            # Marks tile a timeline, so what they do not name is arithmetic,
            # not a mystery -- but only if someone does the arithmetic.  For
            # three weeks nobody did, and every overrun was read off a
            # profile that silently covered a minority of the cycle.  Publish
            # the residual: a stage added after the last mark, or an early
            # return that skips one, now shows up as ``unattributed`` growing
            # rather than as a timeline that quietly stops accounting.
            named_ms = sum(
                float(value)
                for key, value in self._stage_timings_ms.items()
                if key != "cycle_total" and isinstance(value, (int, float))
            )
            self._stage_timings_ms["unattributed"] = round(
                max(0.0, total_ms - named_ms), 1
            )
            self._stage_timings_ms["cycle_total"] = total_ms
        if isinstance(result, dict):
            result.setdefault("stage_timings_ms", dict(self._stage_timings_ms))
            result.setdefault("stage_span_ms", self._stage_span_summary())
            result.setdefault(
                "maintenance_lane", self._maintenance_lane_report()
            )
            result.setdefault("writer_lock_profile", writer_lock_profile())
            result.setdefault("statement_ledger_top", statement_ledger_top(15))
            if sampler is not None and samples is not None:
                result.setdefault("python_sample_top", summarize_samples(
                    samples,
                    marks=list(self._stage_mark_log),
                    interval_sec=sampler.interval_sec,
                ))
            if self.stop_requested:
                result["cycle_interrupted"] = True
        return result

    def _reconcile_resting_orders(self, *, as_of_utc: str, limit: int = 30) -> dict[str, Any]:
        """Sync exchange fill/cancel state for resting GTC/GTD orders (notably 0.999 recycle sells).

        Read-only against the exchange (never places or cancels orders); writes
        only authoritative fill/cancel transitions back to the local ledger.
        """
        receipt: dict[str, Any] = {
            "schema": "bayes_basket_target_resting_sync_v1",
            "state": "no_resting_orders",
            "examined": 0,
            "filled": 0,
            "cancelled": 0,
            "unchanged": 0,
            "errors": [],
        }
        if self.commit_conn is None:
            receipt["state"] = "not_attempted"
            return receipt
        from .resting_ladder_lifecycle import (  # noqa: PLC0415
            _exchange_view,
            load_resting_maker_intents,
            reconcile_departed_intent,
            sync_resting_intent,
        )

        intents = load_resting_maker_intents(self.commit_conn, limit=int(limit))
        if not intents:
            return receipt
        try:
            from clob_order_service_client import (  # noqa: PLC0415
                ClobOrderServiceClient,
            )

            client = ClobOrderServiceClient(timeout_seconds=15.0)
        except Exception as exc:  # noqa: BLE001
            receipt["state"] = "gateway_unavailable"
            receipt["errors"].append(f"{type(exc).__name__}:{exc}"[:160])
            return receipt

        receipt["state"] = "ok"
        attributed: dict[str, float] = {}
        for intent in intents:
            receipt["examined"] += 1
            ex_id = str(intent.get("exchange_order_id") or "").strip()
            if not ex_id:
                continue
            try:
                lookup = client.lookup_exchange_order({"exchange_order_id": ex_id})
                view = _exchange_view(lookup)
                res = sync_resting_intent(
                    self.commit_conn,
                    intent=intent,
                    view=view,
                    as_of_utc=as_of_utc,
                    write=lambda: _writer_transaction(
                        self.commit_conn,
                        savepoint="resting_order_sync",
                    ),
                )
                st = str(res.get("state") or "")
                if st == "unknown" and not view.get("ok"):
                    dep = reconcile_departed_intent(
                        self.commit_conn,
                        intent=intent,
                        client=client,
                        as_of_utc=as_of_utc,
                        write=lambda: _writer_transaction(
                            self.commit_conn,
                            savepoint="resting_order_departed_sync",
                        ),
                        attributed=attributed,
                    )
                    st = str(dep.get("state") or st)
                if st in {"filled", "partial"}:
                    receipt["filled"] += 1
                elif st in {"cancelled", "expired"}:
                    receipt["cancelled"] += 1
                else:
                    receipt["unchanged"] += 1
            except Exception as exc:  # noqa: BLE001
                receipt["errors"].append(f"{intent.get('order_intent_id')}:{type(exc).__name__}:{exc}"[:160])
        return receipt

    def _order_housekeeping(self) -> dict[str, Any]:
        """Minimal order housekeeping for active lanes plus resting recycle-sell reconciliation."""

        _hk_sig = None
        _pending_resting = 0
        if self.commit_conn is not None:
            try:
                _i_max = self.commit_conn.execute(
                    "SELECT COALESCE(MAX(rowid), 0) FROM basket_target_order_intents"
                ).fetchone()[0]
                _r_max = self.commit_conn.execute(
                    "SELECT COALESCE(MAX(rowid), 0) FROM basket_target_order_reconciliations"
                ).fetchone()[0]
                _pending_resting = int(
                    self.commit_conn.execute(
                        "SELECT COUNT(*) FROM basket_target_order_intents i"
                        " JOIN basket_target_order_reconciliations r"
                        "   ON r.order_intent_id=i.order_intent_id"
                        " WHERE i.state IN ('submitted','reconcile_required')"
                        "   AND r.state IN ('pending','unknown')"
                        "   AND r.exchange_order_id IS NOT NULL AND r.exchange_order_id<>''"
                    ).fetchone()[0]
                    or 0
                )
                _hk_sig = (int(_i_max or 0), int(_r_max or 0), _pending_resting)
            except sqlite3.Error:
                _hk_sig = None
        _hk_cache = getattr(self, "_order_housekeeping_cache", None)
        _hk_now = time.monotonic()
        _hk_ttl = 60.0 if _pending_resting > 0 else ORDER_HOUSEKEEPING_IDLE_INTERVAL_SEC
        if (
            _hk_sig is not None
            and isinstance(_hk_cache, tuple)
            and len(_hk_cache) == 3
            and _hk_cache[0] == _hk_sig
            and (_hk_now - _hk_cache[1]) < _hk_ttl
        ):
            self._mark("intent_reconcile")
            return dict(_hk_cache[2])

        try:
            with self._span("account_equity_capture"):
                account_equity_receipt = self._capture_account_equity(
                    as_of_utc=utc_now(),
                )
        except Exception as exc:  # noqa: BLE001
            account_equity_receipt = {
                "state": "blocked_fail_closed",
                "reason": f"{type(exc).__name__}:{exc}"[:160],
            }

        if (
            _hk_sig is not None
            and isinstance(_hk_cache, tuple)
            and len(_hk_cache) == 3
            and _hk_cache[0] == _hk_sig
            and (_hk_now - _hk_cache[1]) < ORDER_HOUSEKEEPING_IDLE_INTERVAL_SEC
        ):
            hk_out = {**dict(_hk_cache[2]), "account_equity": account_equity_receipt}
            self._order_housekeeping_cache = (_hk_sig, _hk_now, hk_out)
            self._mark("intent_reconcile")
            return hk_out

        try:
            with self._span("reconcile_resting_orders"):
                resting_sync = self._reconcile_resting_orders(
                    as_of_utc=utc_now(),
                )
        except Exception as exc:  # noqa: BLE001
            resting_sync = {
                "schema": "bayes_basket_target_resting_sync_v1",
                "state": "blocked_fail_closed",
                "reason": f"{type(exc).__name__}:{exc}"[:160],
                "filled": 0,
            }
        try:
            with self._span("reconcile_unresolved_intents"):
                intent_reconcile = self._reconcile_unresolved_intents(
                    as_of_utc=utc_now(),
                )
        except Exception as exc:  # noqa: BLE001
            intent_reconcile = {
                "schema": "bayes_basket_target_intent_reconcile_v1",
                "state": "blocked_fail_closed",
                "reason": f"{type(exc).__name__}:{exc}"[:160],
                "closed": 0,
            }
        try:
            with self._span("retire_stranded_intents"):
                intent_retire = self._retire_stranded_prepared_intents(
                    as_of_utc=utc_now(),
                )
        except Exception as exc:  # noqa: BLE001
            intent_retire = {
                "schema": "bayes_basket_target_intent_retire_v1",
                "state": "blocked_fail_closed",
                "reason": f"{type(exc).__name__}:{exc}"[:160],
                "retired": 0,
            }
        try:
            with self._span("settle_live_cycles"):
                live_cycle_settle = self._settle_live_cycles(
                    as_of_utc=utc_now()
                )
        except Exception as exc:  # noqa: BLE001
            live_cycle_settle = {
                "schema": "bayes_basket_target_live_cycle_settle_v1",
                "state": "blocked_fail_closed",
                "reason": f"{type(exc).__name__}:{exc}"[:160],
                "settled": 0,
            }
        self._mark("intent_reconcile")
        hk_out = {
            "account_equity": account_equity_receipt,
            "resting_sync": resting_sync,
            "intent_reconcile": intent_reconcile,
            "intent_retire": intent_retire,
            "live_cycle_settle": live_cycle_settle,
        }
        if _hk_sig is not None:
            try:
                _i_after = self.commit_conn.execute(
                    "SELECT COALESCE(MAX(rowid), 0) FROM basket_target_order_intents"
                ).fetchone()[0]
                _r_after = self.commit_conn.execute(
                    "SELECT COALESCE(MAX(rowid), 0) FROM basket_target_order_reconciliations"
                ).fetchone()[0]
                _hk_sig_after = (int(_i_after or 0), int(_r_after or 0))
            except sqlite3.Error:
                _hk_sig_after = _hk_sig
            self._order_housekeeping_cache = (_hk_sig_after, time.monotonic(), hk_out)
        return hk_out

    def _load_cached_forward_inbox(self, path: Path, *, error_code: str) -> tuple[tuple[int, int] | None, list[Mapping[str, Any]]]:
        """Cache parsed NWP forward inbox JSON by (mtime_ns, size) in memory."""
        if not path.is_file():
            return None, []
        try:
            st = path.stat()
            sig = (int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            sig = None
        cache: dict[str, tuple[tuple[int, int], list[Mapping[str, Any]]]] = getattr(
            self, "_parsed_forward_inbox_cache", None
        )
        if cache is None:
            cache = {}
            self._parsed_forward_inbox_cache = cache
        key = str(path)
        if sig is not None and key in cache and cache[key][0] == sig:
            return sig, cache[key][1]
        packets = list(_load_native_forward_inbox(path, error_code=error_code))
        if sig is not None:
            cache[key] = (sig, packets)
        return sig, packets

    def _run_stages(self) -> dict[str, Any]:
        """Pruned, memory-hot incremental probability & reconciliation engine (basket/delta_v2 removed)."""
        if self.conn is None:
            return _blocked(self._target_open_blocker())
        if self.commit_error is not None:
            return _blocked(self.commit_error)
        if self.commit_conn is None:
            return _blocked("target_atomic_writer_not_injected")

        # 1. Fast-cached activation & live switch check (<0.03 ms when unchanged)
        try:
            _act_st = self.activation_path.stat()
            _act_sig = (int(_act_st.st_mtime_ns), int(_act_st.st_size))
        except OSError:
            _act_sig = None
        _act_cached = getattr(self, "_activation_fast_cache", None)
        if _act_sig is not None and isinstance(_act_cached, tuple) and _act_cached[0] == _act_sig:
            activation = _act_cached[1]
        else:
            try:
                activation = load_activation(self.activation_path)
                self._assert_db_activation(activation)
                self._record_quote_lease_seconds(activation)
                if _act_sig is not None:
                    self._activation_fast_cache = (_act_sig, activation)
            except Exception as exc:
                return _blocked(f"target_activation_invalid:{type(exc).__name__}:{exc}")

        try:
            _pause_exists = LIVE_PAUSE_FLAG_PATH.exists()
            _li_st = LIVE_INTENT_PATH.stat() if LIVE_INTENT_PATH.exists() else None
            _li_sig = (_pause_exists, int(_li_st.st_mtime_ns) if _li_st else 0, os.environ.get("PM_STRATEGY_STAGES", ""))
        except OSError:
            _li_sig = None
        _li_cached = getattr(self, "_live_switch_fast_cache", None)
        if _li_sig is not None and isinstance(_li_cached, tuple) and _li_cached[0] == _li_sig:
            self._strategy_on = bool(_li_cached[1])
        else:
            self._strategy_on = _live_strategy_on()
            if _li_sig is not None:
                self._live_switch_fast_cache = (_li_sig, self._strategy_on)
        self._mark("activation")

        # 2. Drain any ready ResidentMOS (p0_mos_bayes_v10 + p0_seb_bayes_v5) envelopes immediately
        self._early_p1_this_cycle = {"state": "SKIPPED_RETIRED_LEGACY_P1", "ran": False}
        self._probability_chain_ran = False
        self._drain_mos_bayes_handoff()
        self._mark("early_p1")

        housekeeping = _skipped_housekeeping(
            "deferred_behind_probability" if self._strategy_on else "skipped_live_off"
        )
        now = utc_now()
        resident_registry_ingress: dict[str, Any] | None = None
        native_ensemble_ingress: dict[str, Any] | None = None
        native_ensemble_oos_ingress: dict[str, Any] | None = None
        resident_p0_ingress: dict[str, Any] | None = None
        resident_p1_ingress: dict[str, Any] | None = None
        resident_probability_chain: dict[str, Any] | None = None
        truth_materialization: dict[str, Any] | None = None

        try:
            # 3. Fast-cached Market Registry Ingress (<0.02 ms when file unchanged)
            registry_path = self.nwp_runtime_root / "market_registry_forward.json"
            if registry_path.is_file():
                try:
                    _reg_st = registry_path.stat()
                    _reg_sig: tuple[int, int] | None = (int(_reg_st.st_mtime_ns), int(_reg_st.st_size))
                except OSError:
                    _reg_sig = None
                _reg_cache = getattr(self, "_registry_ingress_fast_cache", None)
                if _reg_sig is not None and isinstance(_reg_cache, tuple) and _reg_cache[0] == _reg_sig:
                    resident_registry_ingress = {**dict(_reg_cache[1]), "skipped_unchanged": True, "wrote_rows": 0}
                else:
                    resident_registry_ingress = ingest_target_market_registry(
                        self.commit_conn,
                        snapshot_path=registry_path,
                        commit=True,
                        as_of_utc=now,
                    )
                    if _reg_sig is not None and isinstance(resident_registry_ingress, Mapping):
                        self._registry_ingress_fast_cache = (_reg_sig, dict(resident_registry_ingress))
            else:
                resident_registry_ingress = {
                    "state": "not_available",
                    "reason": "resident_registry_snapshot_missing",
                    "wrote_rows": 0,
                    "writes_target_database": False,
                    "calls_order_gateway": False,
                    "places_orders": False,
                }
            self._mark("registry_ingress")

            # 4. Dirty-Scope Native NWP Ingest & P0 Replay Compile (<0.05 ms when inboxes & hour unchanged)
            native_inbox_path = self.nwp_runtime_root / "native_ensemble_forward_inbox.json"
            official_inbox_path = self.nwp_runtime_root / "official_native_ensemble_forward_inbox.json"
            if native_inbox_path.is_file() or official_inbox_path.is_file():
                try:
                    _nat_st = native_inbox_path.stat() if native_inbox_path.is_file() else None
                    _off_st = official_inbox_path.stat() if official_inbox_path.is_file() else None
                    _inboxes_sig = (
                        (int(_nat_st.st_mtime_ns), int(_nat_st.st_size)) if _nat_st else (0, 0),
                        (int(_off_st.st_mtime_ns), int(_off_st.st_size)) if _off_st else (0, 0),
                    )
                except OSError:
                    _inboxes_sig = None

                ngr_sig = _p0_ngr_artifact_signature(self.nwp_runtime_root)
                reg_sig = _regional_point_db_signature()
                hour_bucket = str(now)[:13]
                now_mono_p0 = time.monotonic()

                _act_row_cache = getattr(self, "_act_max_rowid_fast_cache", None)
                if isinstance(_act_row_cache, tuple) and (now_mono_p0 - _act_row_cache[0]) < 60.0:
                    _act_max_rowid = int(_act_row_cache[1])
                else:
                    _act_max_rowid = int(
                        self.commit_conn.execute(
                            "SELECT COALESCE(MAX(rowid),0) FROM calibration_native_ensemble_activation"
                        ).fetchone()[0]
                    )
                    self._act_max_rowid_fast_cache = (now_mono_p0, _act_max_rowid)

                _phys_cache = getattr(self, "_forecast_phys_sig_fast_cache", None)
                if isinstance(_phys_cache, tuple) and (now_mono_p0 - _phys_cache[0]) < 60.0:
                    _phys_sig = str(_phys_cache[1])
                else:
                    _phys_sig = _forecast_physics_table_signature(self.commit_conn)
                    self._forecast_phys_sig_fast_cache = (now_mono_p0, _phys_sig)

                _obs_awc_global_wm = ""
                if self.canonical_source_conn is not None:
                    try:
                        _obs_awc_row = self.canonical_source_conn.execute(
                            "SELECT COALESCE(MAX(rowid), 0) FROM reported_trajectory_observations WHERE source_lane='awc'"
                        ).fetchone()
                        _obs_awc_global_wm = str(int((_obs_awc_row or [0])[0] or 0))
                    except sqlite3.Error:
                        _obs_awc_global_wm = ""

                _p0_stage_key = (_inboxes_sig, ngr_sig, reg_sig, hour_bucket, _act_max_rowid, _phys_sig, _obs_awc_global_wm)
                _p0_stage_cached = getattr(self, "_native_p0_stage_fast_cache", None)
                if (
                    _inboxes_sig is not None
                    and isinstance(_p0_stage_cached, tuple)
                    and len(_p0_stage_cached) == 3
                    and _p0_stage_cached[0] == _p0_stage_key
                ):
                    native_ensemble_ingress = dict(_p0_stage_cached[1])
                    valid_native_packets = _p0_stage_cached[2]
                    self._mark("native_inbox_ingest")
                    self._mark("native_p0_replay_compile")
                else:
                    allowed_stations = tuple(getattr(self, "station_allowlist", ()))
                    allowed_event_dates = tuple(getattr(self, "event_date_allowlist", ()))
                    official_mark = _official_inbox_watermark(official_inbox_path)
                    _, _nat_pkts = self._load_cached_forward_inbox(
                        native_inbox_path, error_code="native_ensemble_forward_inbox_invalid"
                    )
                    _, _off_pkts = self._load_cached_forward_inbox(
                        official_inbox_path, error_code="official_native_forward_inbox_invalid"
                    )
                    raw_native_packets = _nat_pkts + _off_pkts
                    if len(raw_native_packets) > MAX_COMBINED_FORWARD_INBOX_PACKETS:
                        raise ContractError("combined_native_forward_inbox_limit_exceeded")
                    if any(
                        packet.get("schema") not in {OPEN_METEO_FORWARD_PACKET_SCHEMA, OFFICIAL_NATIVE_FORWARD_PACKET_SCHEMA}
                        for packet in raw_native_packets
                    ):
                        raise ContractError("native_forward_packet_schema_invalid")
                    valid_native_packets = [
                        packet
                        for packet in raw_native_packets
                        if _forward_packet_in_cycle_scope(
                            packet,
                            station_allowlist=allowed_stations,
                            event_date_allowlist=allowed_event_dates,
                        )
                    ]
                    pending_native_packets: list[Mapping[str, Any]] = []
                    _om_bucket_cache: set[tuple[str, str, str, str, str]] = getattr(
                        self, "_open_meteo_bucket_exists_cache", None
                    )
                    if _om_bucket_cache is None:
                        _om_bucket_cache = set()
                        self._open_meteo_bucket_exists_cache = _om_bucket_cache
                    for packet in valid_native_packets:
                        if packet.get("schema") != OPEN_METEO_FORWARD_PACKET_SCHEMA:
                            continue
                        station_id = str(packet.get("station_id") or "").strip().upper()
                        event_date = str(packet.get("event_date") or "")
                        bucket_contract_sha = str(packet.get("bucket_contract_sha256") or "")
                        for system in packet.get("systems") or []:
                            if not isinstance(system, Mapping):
                                continue
                            _ens_id = str(system.get("ensemble_system_id") or "")
                            _msha = str(system.get("member_set_sha256") or "")
                            _bkey = (_ens_id, station_id, event_date, _msha, bucket_contract_sha)
                            if _bkey in _om_bucket_cache:
                                continue
                            if _open_meteo_packet_bucket_exists(
                                self.commit_conn,
                                ensemble_system_id=_ens_id,
                                station_id=station_id,
                                event_date=event_date,
                                member_set_sha256=_msha,
                                bucket_contract_sha256=bucket_contract_sha,
                            ):
                                _om_bucket_cache.add(_bkey)
                            else:
                                pending_native_packets.append(packet)
                                break
                    selected_native_packets = pending_native_packets[:MAX_RESIDENT_NWP_SCOPES_PER_CYCLE]
                    native_receipts = []
                    for packet in selected_native_packets:
                        with _writer_transaction(
                            self.commit_conn,
                            savepoint="native_ensemble_forward_ingress_packet",
                        ):
                            native_receipts.append(
                                ingest_forward_packet(self.commit_conn, packet)
                            )
                    native_ensemble_ingress = {
                        "schema": "native_ensemble_forward_ingress_batch_v1",
                        "state": "COMMITTED",
                        "packet_count": len(native_receipts),
                        "inbox_packet_count": len(valid_native_packets),
                        "raw_inbox_packet_count": len(raw_native_packets),
                        "filtered_out_of_scope_packet_count": len(raw_native_packets) - len(valid_native_packets),
                        "station_allowlist": sorted(allowed_stations),
                        "event_date_allowlist": sorted(allowed_event_dates),
                        "event_date_scope_source": str(getattr(self, "event_date_scope_source", "unconfigured")),
                        "pending_packet_count_before": len(pending_native_packets),
                        "remaining_packet_count_after": max(0, len(pending_native_packets) - len(selected_native_packets)),
                        "max_packets_per_cycle": MAX_RESIDENT_NWP_SCOPES_PER_CYCLE,
                        "receipts": native_receipts,
                        "writes_target_database": any(sum(receipt["counts"].values()) > 0 for receipt in native_receipts),
                        "calls_order_gateway": False,
                        "orders_submitted": 0,
                        "live_submit_authorized": False,
                    }
                    _act_cache = getattr(self, "_active_native_stations_cache", None)
                    if (
                        isinstance(_act_cache, tuple)
                        and len(_act_cache) == 3
                        and _act_cache[0] == _act_max_rowid
                        and timestamp_lt(now, _act_cache[1])
                    ):
                        active_native_stations = set(_act_cache[2])
                    else:
                        active_native_stations = {
                            str(row[0]).strip().upper()
                            for row in self.commit_conn.execute(
                                "WITH RECURSIVE s(station_id) AS ("
                                " SELECT (SELECT MIN(station_id)"
                                " FROM calibration_native_ensemble_activation)"
                                " UNION ALL SELECT (SELECT MIN(station_id)"
                                " FROM calibration_native_ensemble_activation"
                                " WHERE station_id>s.station_id)"
                                " FROM s WHERE s.station_id IS NOT NULL)"
                                " SELECT s.station_id FROM s"
                                " WHERE s.station_id IS NOT NULL AND EXISTS ("
                                "SELECT 1 FROM calibration_native_ensemble_activation a"
                                " WHERE a.station_id=s.station_id"
                                " AND a.artifact_kind='CROSS_NATIVE_ENSEMBLE'"
                                " AND a.valid_until_utc>?"
                                " AND a.authority_scope='PRODUCTION_NO_LIVE_ONLY'"
                                " AND a.valid_from_utc<=?)"
                                " ORDER BY s.station_id LIMIT ?",
                                (now, now, MAX_FORWARD_P0_STATIONS),
                            )
                        }
                        self._active_native_stations_cache = (
                            _act_max_rowid,
                            shift_timestamp_utc(now, 600.0),
                            frozenset(active_native_stations),
                        )
                    self._mark("native_inbox_ingest")

                    preferred_p0_packets, official_by_scope, republisher_by_scope = (
                        _preferred_forward_packets_for_p0(valid_native_packets)
                    )
                    active_replay_packets = []
                    now_dt_utc = datetime.fromisoformat(now.replace("Z", "+00:00")).astimezone(timezone.utc)
                    # Compile strictly in chronological `D0 -> D+1 -> D+2` order per station so `D+1` and `D+2`
                    # always see freshly compiled same-cycle previous-day (`D0` / `D+1`) `mu0_c` and `fc_tmax_c`!
                    for _scope, packet in sorted(
                        preferred_p0_packets.items(),
                        key=lambda item: (item[0][1], item[0][0]),
                    ):
                        station = str(packet.get("station_id") or "").strip().upper()
                        if station not in active_native_stations:
                            continue
                        try:
                            window = settlement_day_window(
                                str(packet.get("event_date") or ""),
                                str(packet.get("settlement_timezone") or ""),
                            )
                            closes_at = datetime.fromisoformat(
                                str(window["target_day_end_utc"]).replace("Z", "+00:00")
                            ).astimezone(timezone.utc)
                        except Exception:
                            continue
                        if closes_at <= now_dt_utc:
                            continue
                        active_replay_packets.append(packet)
                    if len(active_replay_packets) > MAX_FORWARD_P0_STATION_DAYS:
                        raise ContractError("official_native_forward_scope_bound_exceeded")
                    active_replay_packets.sort(key=lambda packet: not _priority_station(packet.get("station_id")))
                    active_replay_compiled = []
                    active_replay_failures = []
                    active_replay_fallback_attempts = []
                    active_republisher_fallback_used = 0
                    d2_unchanged_skipped = 0
                    all_unchanged_skipped = 0
                    d2_fingerprints: dict[tuple[str, str], str] = getattr(self, "_d2_p0_compiled_fingerprints", None)
                    all_p0_fingerprints: dict[tuple[str, str], tuple[str, float]] = getattr(self, "_all_p0_compiled_fingerprints", None)
                    if d2_fingerprints is None or all_p0_fingerprints is None:
                        d2_fingerprints = d2_fingerprints or {}
                        all_p0_fingerprints = all_p0_fingerprints or {}
                        try:
                            if P0_FINGERPRINTS_CACHE_PATH.is_file():
                                _saved_fp = json.loads(P0_FINGERPRINTS_CACHE_PATH.read_text(encoding="utf-8"))
                                _now_wall = time.time()
                                _now_m = time.monotonic()
                                for _k, _v in (_saved_fp.get("d2") or {}).items():
                                    if "|" in _k and isinstance(_v, str) and _v:
                                        _s, _d = _k.split("|", 1)
                                        d2_fingerprints[(_s, _d)] = _v
                                for _k, _v in (_saved_fp.get("all") or {}).items():
                                    if "|" in _k and isinstance(_v, list) and len(_v) == 2:
                                        _s, _d = _k.split("|", 1)
                                        _age = max(0.0, _now_wall - float(_v[1]))
                                        if _age < P0_INPUT_FINGERPRINT_MAX_AGE_SEC:
                                            all_p0_fingerprints[(_s, _d)] = (str(_v[0]), _now_m - _age)
                        except Exception:  # noqa: BLE001
                            pass
                    self._d2_p0_compiled_fingerprints = d2_fingerprints
                    self._all_p0_compiled_fingerprints = all_p0_fingerprints
                    _active_replay_scopes = frozenset(
                        (
                            str(p.get("station_id") or "").strip().upper(),
                            str(p.get("event_date") or ""),
                        )
                        for p in active_replay_packets
                    )
                    _scope_reg_cache = getattr(self, "_regional_point_scope_sigs_cache", None)
                    if (
                        isinstance(_scope_reg_cache, tuple)
                        and len(_scope_reg_cache) == 3
                        and _scope_reg_cache[0] == reg_sig
                        and _scope_reg_cache[1] == _active_replay_scopes
                    ):
                        _scope_reg_sigs: dict[tuple[str, str], str] | None = _scope_reg_cache[2]
                    else:
                        _scope_reg_sigs = _regional_point_scope_signatures(_active_replay_scopes, as_of_utc=now)
                        if _scope_reg_sigs is not None:
                            self._regional_point_scope_sigs_cache = (
                                reg_sig,
                                _active_replay_scopes,
                                _scope_reg_sigs,
                            )
                    _active_replay_stations = frozenset(s for s, _d in _active_replay_scopes if s)
                    _awc_wm_cache = getattr(self, "_awc_station_wm_cache", None)
                    if (
                        isinstance(_awc_wm_cache, tuple)
                        and len(_awc_wm_cache) == 3
                        and _awc_wm_cache[0] == _obs_awc_global_wm
                        and _awc_wm_cache[1] == _active_replay_stations
                    ):
                        _awc_st_wms: dict[str, str] = _awc_wm_cache[2]
                    else:
                        _awc_st_wms = _awc_metar_station_watermarks(
                            self.canonical_source_conn, _active_replay_stations, as_of_utc=now
                        )
                        self._awc_station_wm_cache = (_obs_awc_global_wm, _active_replay_stations, _awc_st_wms)
                    _is_live_prod_replay = False
                    if not os.environ.get("PYTEST_CURRENT_TEST"):
                        try:
                            _is_live_prod_replay = (
                                Path(self.db_path).resolve() == Path(DEFAULT_TARGET_DB).resolve()
                            )
                        except OSError:
                            _is_live_prod_replay = False
                    _replay_loop_started = time.monotonic()
                    _p0_replay_budget_sec = 180.0
                    _budget_deferred_count = 0
                    _flushed_compiled_idx = 0
                    _last_merge_receipt: dict[str, Any] | None = None

                    def _persist_p0_fingerprints_snapshot() -> None:
                        try:
                            _now_wall = time.time()
                            _now_m = time.monotonic()
                            _fp_payload = {
                                "d2": {f"{s}|{d}": v for (s, d), v in d2_fingerprints.items()},
                                "all": {
                                    f"{s}|{d}": [fp, _now_wall - max(0.0, _now_m - ts_m)]
                                    for (s, d), (fp, ts_m) in all_p0_fingerprints.items()
                                },
                            }
                            P0_FINGERPRINTS_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
                            _fp_tmp = P0_FINGERPRINTS_CACHE_PATH.with_name(f".{P0_FINGERPRINTS_CACHE_PATH.name}.{os.getpid()}.tmp")
                            _fp_tmp.write_text(json.dumps(_fp_payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
                            os.replace(_fp_tmp, P0_FINGERPRINTS_CACHE_PATH)
                        except OSError:
                            pass

                    from . import p0_analog_shift as _pas_cycle  # noqa: PLC0415

                    _pas_cycle.clear_transient_cycle_p0_summaries()
                    _cycle_compiled_prev_sha: dict[tuple[str, str], str] = {}
                    try:
                      for replay_packet in active_replay_packets:
                        self._drain_mos_bayes_handoff_if_due()
                        replay_scope = (
                            str(replay_packet.get("station_id") or "").strip().upper(),
                            str(replay_packet.get("event_date") or ""),
                        )
                        try:
                            _prev_ev_d = (date.fromisoformat(replay_scope[1]) - timedelta(days=1)).isoformat()
                        except ValueError:
                            _prev_ev_d = ""
                        _prev_sig = _cycle_compiled_prev_sha.get((replay_scope[0], _prev_ev_d), "")
                        is_d2_scope = _is_d2_or_later_scope(
                            replay_scope[1],
                            str(replay_packet.get("settlement_timezone") or ""),
                            now,
                        )
                        _scope_reg_sig = (
                            _scope_reg_sigs.get(replay_scope, reg_sig)
                            if _scope_reg_sigs is not None
                            else reg_sig
                        )
                        base_fp = _d2_p0_input_fingerprint(
                            replay_packet,
                            ngr_sig=ngr_sig,
                            reg_sig=_scope_reg_sig,
                            phys_sig=_phys_sig,
                            prev_day_sig=_prev_sig,
                        )
                        if is_d2_scope and base_fp and d2_fingerprints.get(replay_scope) == base_fp:
                            d2_unchanged_skipped += 1
                            all_unchanged_skipped += 1
                            continue
                        _st_awc_wm = _awc_st_wms.get(replay_scope[0], "")
                        scope_fp = (
                            f"{base_fp}|h={hour_bucket}|m={_st_awc_wm}"
                            if base_fp
                            else ""
                        )
                        prev_fp_entry = all_p0_fingerprints.get(replay_scope)
                        if (
                            not is_d2_scope
                            and scope_fp
                            and prev_fp_entry is not None
                            and prev_fp_entry[0] == scope_fp
                            and (now_mono_p0 - prev_fp_entry[1]) < P0_INPUT_FINGERPRINT_MAX_AGE_SEC
                        ):
                            all_unchanged_skipped += 1
                            continue
                        if (
                            _is_live_prod_replay
                            and len(active_replay_compiled) >= 4
                            and (time.monotonic() - _replay_loop_started) >= _p0_replay_budget_sec
                        ):
                            _budget_deferred_count += 1
                            continue
                        compiled, failures, source_class = _compile_native_p0_with_republisher_fallback(
                            self.commit_conn,
                            scope=replay_scope,
                            preferred_packet=replay_packet,
                            official_packet=official_by_scope.get(replay_scope),
                            republisher_packet=republisher_by_scope.get(replay_scope),
                            decision_at_utc=now,
                            native_oos_snapshot=self.native_oos_snapshot,
                        )
                        if compiled is None:
                            active_replay_failures.extend(failures)
                            continue
                        try:
                            _c_env = compiled.get("native_probability_envelope") or {}
                            _c_lin = _c_env.get("lineage") or {}
                            _c_ngrj = _c_lin.get("p0_ngr_json")
                            if isinstance(_c_ngrj, str) and _c_ngrj:
                                _pas_cycle.register_transient_cycle_p0_summary(
                                    replay_scope[0],
                                    replay_scope[1],
                                    str(_c_env.get("decision_at_utc") or now),
                                    json.loads(_c_ngrj),
                                )
                            _c_psha = str(_c_env.get("posterior_sha256") or "")
                            if _c_psha:
                                _cycle_compiled_prev_sha[replay_scope] = _c_psha[:16]
                        except Exception:  # noqa: BLE001
                            pass
                        try:
                            compiled["forward_prediction_persistence"] = persist_native_ensemble_forward_prediction(
                                self.commit_conn, compiled
                            )
                        except Exception as exc:
                            active_replay_failures.append({
                                "station_id": replay_scope[0],
                                "event_date": replay_scope[1],
                                "source_class": source_class,
                                "reason": f"{type(exc).__name__}:{exc}",
                            })
                            continue
                        if is_d2_scope and base_fp:
                            d2_fingerprints[replay_scope] = base_fp
                        else:
                            d2_fingerprints.pop(replay_scope, None)
                        if scope_fp:
                            all_p0_fingerprints[replay_scope] = (scope_fp, time.monotonic())
                        if source_class == "aggregator_republisher":
                            active_replay_fallback_attempts.extend(failures)
                            active_republisher_fallback_used += 1
                        active_replay_compiled.append(compiled)
                        if _is_live_prod_replay and (len(active_replay_compiled) - _flushed_compiled_idx) >= 4:
                            _last_merge_receipt = _upsert_native_p0_inbox(
                                self.p0_inbox_path,
                                compiled_packets=active_replay_compiled[_flushed_compiled_idx:],
                                generated_at_utc=now,
                            )
                            _flushed_compiled_idx = len(active_replay_compiled)
                            _persist_p0_fingerprints_snapshot()
                    finally:
                        _pas_cycle.clear_transient_cycle_p0_summaries()

                    for stale_scope in list(d2_fingerprints):
                        if stale_scope not in preferred_p0_packets:
                            d2_fingerprints.pop(stale_scope, None)
                    for stale_scope in list(all_p0_fingerprints):
                        if stale_scope not in preferred_p0_packets:
                            all_p0_fingerprints.pop(stale_scope, None)
                    if active_replay_compiled:
                        _persist_p0_fingerprints_snapshot()
                    if active_replay_compiled:
                        if _flushed_compiled_idx < len(active_replay_compiled) or _last_merge_receipt is None:
                            active_activation_p0_replay = _upsert_native_p0_inbox(
                                self.p0_inbox_path,
                                compiled_packets=active_replay_compiled[_flushed_compiled_idx:],
                                generated_at_utc=now,
                            )
                        else:
                            active_activation_p0_replay = dict(_last_merge_receipt)
                        active_activation_p0_replay["compiled_this_cycle_count"] = len(active_replay_compiled)
                    else:
                        active_activation_p0_replay = {
                            "state": "NO_COMPILED_P0",
                            "accepted_count": 0,
                            "packet_count": 0,
                            "wrote": False,
                            "calls_order_gateway": False,
                            "orders_submitted": 0,
                            "live_submit_authorized": False,
                        }
                    active_activation_p0_replay["active_station_count"] = len(active_native_stations)
                    active_activation_p0_replay["official_packet_count"] = len(official_by_scope)
                    active_activation_p0_replay["republisher_fallback_packet_count"] = len(republisher_by_scope)
                    active_activation_p0_replay["republisher_fallback_used_count"] = active_republisher_fallback_used
                    active_activation_p0_replay["republisher_fallback_attempts"] = active_replay_fallback_attempts
                    active_activation_p0_replay["failures"] = active_replay_failures
                    active_activation_p0_replay["d2_unchanged_skipped_count"] = d2_unchanged_skipped
                    active_activation_p0_replay["unchanged_skipped_count"] = all_unchanged_skipped
                    active_activation_p0_replay["budget_deferred_count"] = _budget_deferred_count
                    native_ensemble_ingress["active_activation_p0_replay"] = active_activation_p0_replay
                    self._p0_replay_compiled_shas = {
                        (str(p.get("station_id") or "").strip().upper(), str(p.get("event_date") or "")): str(p.get("snapshot_content_sha256") or "")
                        for p in active_replay_packets
                        if str(p.get("schema") or "") == OFFICIAL_NATIVE_FORWARD_PACKET_SCHEMA
                    }
                    self._p0_replay_active_stations = set(active_native_stations)
                    self._p0_covered_official_watermark = official_mark
                    if (
                        _inboxes_sig is not None
                        and not pending_native_packets
                        and not active_replay_failures
                        and _budget_deferred_count == 0
                    ):
                        self._native_p0_stage_fast_cache = (_p0_stage_key, dict(native_ensemble_ingress), valid_native_packets)
                    self._mark("native_p0_replay_compile")

                # 5. Fast-cached Delegated OOS Handoff (<0.02 ms when handoff file unchanged)
                oos_delegate = (
                    maintenance_worker_alive()
                    if str(os.environ.get("PM_MAINTENANCE_WORKER", "1")).strip() not in {"0", "false", "off"}
                    else {"alive": False, "reason": "disabled"}
                )
                if bool(oos_delegate.get("alive")):
                    native_ensemble_oos_ingress = self._delegated_oos_handoff(
                        valid_native_packets=valid_native_packets,
                        now=now,
                        delegate=oos_delegate,
                    )
                else:
                    native_ensemble_oos_ingress = {
                        "state": "throttled",
                        "reason": "maintenance_worker_owned",
                        "calls_order_gateway": False,
                        "orders_submitted": 0,
                        "live_submit_authorized": False,
                    }
            else:
                native_ensemble_ingress = {
                    "state": "not_available",
                    "reason": "native_ensemble_forward_inbox_missing",
                    "writes_target_database": False,
                    "calls_order_gateway": False,
                    "orders_submitted": 0,
                    "live_submit_authorized": False,
                }
                native_ensemble_oos_ingress = {
                    "state": "not_available",
                    "reason": "native_ensemble_forward_inbox_missing",
                    "calls_order_gateway": False,
                    "orders_submitted": 0,
                    "live_submit_authorized": False,
                }
            self._mark("native_ensemble_oos")

            # 6. Probability Chain: P0 commit + observation correction pre-clear
            p0_res = self.materialize_resident_p0(as_of_utc=now)
            self._mark("probability_p0")
            correction_preclear = None
            if self.canonical_source_conn is not None:
                _obs_wm = _live_observation_watermark(self.canonical_source_conn)
                if _obs_wm != getattr(self, "_last_correction_preclear_wm", None):
                    with self._span("p1_correction_preclear"):
                        correction_preclear = self._preclear_pending_corrections(as_of_utc=now)
                    self._last_correction_preclear_wm = _obs_wm
            p1_res = {
                "state": "SKIPPED_RETIRED_LEGACY_P1",
                "reason": "charter_285_legacy_p1_retired_use_p0_mos_bayes",
                "writes_target_ssot": False,
                "p1_update_count": 0,
                "correction_preclear": correction_preclear,
            }
            blocked_stages = [
                st for st, rec in (("P0", p0_res), ("P1", p1_res))
                if str(rec.get("state") or "").upper() == "BLOCKED_FAIL_CLOSED"
            ]
            resident_probability_chain = {
                "schema": "bayes_basket_target_resident_probability_chain_v1",
                "stage_order": ["P0", "P1"],
                "state": "BLOCKED_FAIL_CLOSED" if blocked_stages else "COMMITTED",
                "blocked_stages": blocked_stages,
                "as_of_utc": now,
                "p0": p0_res,
                "p1": p1_res,
                "calls_order_gateway": False,
                "places_orders": False,
                "live_submit_authorized": False,
                "orders_submitted": 0,
            }
            resident_p0_ingress = p0_res
            resident_p1_ingress = p1_res
            self._probability_chain_ran = True
            self._drain_mos_bayes_handoff()
            self._mark("probability_p1")

            # 7. Throttled Closed-Day Truth Increment (once every 300s; <0.01 ms otherwise)
            _now_mono_tr = time.monotonic()
            _last_tr = float(getattr(self, "_last_truth_increment_mono", -1e9))
            if (_now_mono_tr - _last_tr) >= 300.0 and self._maintenance_admits("truth_increment"):
                _truth_started = time.perf_counter()
                truth_materialization = self._materialize_truth_increment(as_of_utc=now)
                self._last_truth_increment_mono = _now_mono_tr
                self._record_maintenance_served("truth_increment", time.perf_counter() - _truth_started)
            else:
                truth_materialization = {"state": "throttled_fast_cycle", "writes_target_ssot": False}
            self._mark("truth_increment")

            # 8. Fast Order Housekeeping (watermarked; <0.03 ms when no new intents/reconciliations)
            if self._strategy_on:
                housekeeping = self._order_housekeeping()

            return {
                "schema": SCHEMA,
                "ok": not blocked_stages,
                "state": "blocked_fail_closed" if blocked_stages else "cycle_committed",
                "execution_mode": PRODUCTION_EXECUTION_MODE,
                "candidate_count": 0,
                "candidates": [],
                "account_equity": housekeeping.get("account_equity"),
                "intent_reconcile": housekeeping.get("intent_reconcile"),
                "intent_retire": housekeeping.get("intent_retire"),
                "live_cycle_settle": housekeeping.get("live_cycle_settle"),
                "places_orders": False,
                "calls_order_gateway": False,
                "live_submit_authorized": False,
                "orders_submitted": 0,
                "resident_registry_ingress": resident_registry_ingress,
                "native_ensemble_ingress": native_ensemble_ingress,
                "native_ensemble_oos_ingress": native_ensemble_oos_ingress,
                "resident_p0_ingress": resident_p0_ingress,
                "resident_p1_ingress": resident_p1_ingress,
                "resident_probability_chain": resident_probability_chain,
                "truth_materialization": truth_materialization,
                "maintenance_lane": self._maintenance_lane_report(),
                "worker_checked_at": now,
            }
        except Exception as exc:
            reason = f"{type(exc).__name__}:{exc}"
            lock_kind = sqlite_busy.busy_kind(exc)
            receipt_reason = (
                f"{reason}:{lock_kind[0]}:{lock_kind[1]}"
                if lock_kind is not None else reason
            )
            return {
                **_blocked(receipt_reason),
                "failed_statement": last_failed_statement(),
                "worker_checked_at": now,
                "resident_registry_ingress": resident_registry_ingress,
                "native_ensemble_ingress": native_ensemble_ingress,
                "native_ensemble_oos_ingress": native_ensemble_oos_ingress,
                "resident_p0_ingress": resident_p0_ingress,
                "resident_p1_ingress": resident_p1_ingress,
                "resident_probability_chain": resident_probability_chain,
            }


    def close(self) -> None:
        pool = getattr(self, "_official_native_capture_pool", None)
        if pool is not None:
            # Let in-flight captures finish: each is already hard-bounded by
            # its own subprocess deadline, and a half-written staging file
            # would otherwise be merged on the next start.
            pool.shutdown(wait=True, cancel_futures=True)
            self._official_native_capture_pool = None
        follow_pool = getattr(self, "_official_native_follow_pool", None)
        if follow_pool is not None:
            # Charter 192: queued follow captures are dropped, not waited on.
            # The next pass queues them again, and a running one writes its
            # archive atomically and ingests in one transaction.
            follow_pool.shutdown(wait=False, cancel_futures=True)
            self._official_native_follow_pool = None
        if self.conn is not None:
            self.conn.close()
            self.conn = None
        if self.canonical_source_conn is not None:
            self.canonical_source_conn.close()
            self.canonical_source_conn = None
        if self.commit_conn is not None:
            self.commit_conn.close()
            self.commit_conn = None


__all__ = [
    "DEFAULT_TARGET_ACTIVATION",
    "DEFAULT_TARGET_DB",
    "DEFAULT_TARGET_MARKET_MANIFEST",
    "MAX_PREPARED_CYCLES_PER_SCOPE",
    "PRODUCTION_EXECUTION_MODE",
    "SCHEMA",
    "TargetProductionWorker",
    "open_target_read_only",
    "open_target_writer_if_enabled",
    "utc_now",
]
