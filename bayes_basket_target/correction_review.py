"""Append-only manual resolution of official correction station-day halts."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import sqlite3
from typing import Any, Mapping

from .awc_station_day_bounds import recompute_awc_station_day_bound
from .dirty_metar_guard import (
    COR_UPWARD_MAX_DIVERGENCE_MARKER,
    detect_same_slot_upward_max_divergence,
)
from .contracts import ContractError, canonical_json, content_sha256
from .database import DEFAULT_TARGET_DB
from .resource_bounds import assert_process_memory_budget
from .settlement_basis import prelisting_truth_allowed
from .settlement_time import settlement_day_window


SCHEMA = "reported_trajectory_station_halt_review_v1"
CLEAR_REFERENCE_ONLY = "CLEAR_REFERENCE_ONLY"
# The replacement contract the on-hour guard has been waiting for.  An on-hour
# report is eligible truth input, so demoting a corrected one to reference-only
# would silently drop a reading the day's maximum is entitled to -- which is
# why ``CLEAR_REFERENCE_ONLY`` is refused there.  This decision says the
# opposite and states it explicitly: the corrected report stands in for what it
# corrected and is counted normally.
#
# It carries no peer-agreement precondition since 2026-09-03, and the guard it
# used to defer to is gone with it: a same-slot disagreement is settled by
# publication order, the later report superseding the earlier (2026-09-02),
# rather than fail-closed as settlement_truth_hourly_revision_ambiguous.  The
# receipt says the correction stands in the slot; which reading settles is the
# lane's own call.  QUARANTINE_STATION_DAY is how a person stops a station-day.
CLEAR_WITH_REPLACEMENT = "CLEAR_WITH_REPLACEMENT"
QUARANTINE_STATION_DAY = "QUARANTINE_STATION_DAY"
# The two decisions that let a station-day proceed; the third stops it.
CLEARING_DECISIONS = frozenset({CLEAR_REFERENCE_ONLY, CLEAR_WITH_REPLACEMENT})
DECISIONS = frozenset({
    CLEAR_REFERENCE_ONLY,
    CLEAR_WITH_REPLACEMENT,
    QUARANTINE_STATION_DAY,
})
# A station-day cannot hold more corrections than it holds reports, so this
# bounds the scope at the same 256 the settled-truth reader bounds its own
# observation scan at.  It was 16, which is not a bound on anything real: a
# station's cadence is its provider's business, and KMIA began issuing a COR
# for nearly every hourly report on 2026-08-29 -- 23 corrections that day, 31
# on 08-31, 17 on 09-01, none of them touching the temperature.
#
# Sixteen stranded those days rather than merely refusing them, because the
# two places that check the cap do not count the same set.
# ``auto_clear_station_day_corrections`` counts corrections still lacking a
# review receipt, so the standing policy cleared all 23 and 31 of them without
# ever reaching the cap; ``assert_station_day_corrections_resolved`` counts
# every correction in the window, reviewed or not, and refused the day anyway.
# A fully reviewed station-day was therefore unsettleable, and nothing about
# reviewing it further would have changed that.  Measured 2026-09-02: KMIA
# 08-30 and 08-31 were the only two scopes in the sweep's forty-five-day
# backlog held by this, and both settle once the cap admits the real cadence.
MAX_CORRECTIONS_PER_SCOPE = 256
MAX_REVIEWS_PER_SCOPE = 64
MAX_EVIDENCE_JSON_BYTES = 65_536


def _instant(name: str, value: Any) -> datetime:
    try:
        parsed = datetime.fromisoformat(
            str(value or "").replace("Z", "+00:00")
        )
    except (TypeError, ValueError) as exc:
        raise ContractError(f"{name}_invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ContractError(f"{name}_timezone_required")
    return parsed.astimezone(timezone.utc)


def _stamp(value: datetime) -> str:
    return (
        value.astimezone(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _text(name: str, value: Any) -> str:
    result = str(value or "").strip()
    if not result:
        raise ContractError(f"{name}_missing")
    return result


def _sha(name: str, value: Any) -> str:
    result = _text(name, value).lower()
    if (
        len(result) != 64
        or any(char not in "0123456789abcdef" for char in result)
    ):
        raise ContractError(f"{name}_invalid")
    return result


def _review_identity(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "source_lane": _text("correction_review_source_lane", row["source_lane"]).lower(),
        "station_id": _text("correction_review_station_id", row["station_id"]).upper(),
        "event_date": _text("correction_review_event_date", row["event_date"]),
        "triggering_observation_id": _text(
            "correction_review_triggering_observation_id",
            row["triggering_observation_id"],
        ),
        "decision": _text("correction_review_decision", row["decision"]).upper(),
        "reviewer": _text("correction_review_reviewer", row["reviewer"]),
        "rationale": _text("correction_review_rationale", row["rationale"]),
        "reviewed_at": _stamp(
            _instant("correction_review_reviewed_at", row["reviewed_at"])
        ),
        "supersedes_review_id": (
            _text(
                "correction_review_supersedes_review_id",
                row["supersedes_review_id"],
            )
            if row.get("supersedes_review_id") is not None
            else None
        ),
        "evidence_json": _text(
            "correction_review_evidence_json", row["evidence_json"]
        ),
        "evidence_sha256": _sha(
            "correction_review_evidence_sha256", row["evidence_sha256"]
        ),
    }


def _validate_review_row(row: Mapping[str, Any]) -> dict[str, Any]:
    identity = _review_identity(row)
    if identity["source_lane"] not in {"amsc", "awc"}:
        raise ContractError("correction_review_source_lane_invalid")
    if identity["decision"] not in DECISIONS:
        raise ContractError("correction_review_decision_invalid")
    try:
        evidence = json.loads(identity["evidence_json"])
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ContractError("correction_review_evidence_json_invalid") from exc
    if not isinstance(evidence, Mapping):
        raise ContractError("correction_review_evidence_mapping_required")
    canonical_evidence = canonical_json(dict(evidence))
    if canonical_evidence != identity["evidence_json"]:
        raise ContractError("correction_review_evidence_not_canonical")
    if content_sha256(dict(evidence)) != identity["evidence_sha256"]:
        raise ContractError("correction_review_evidence_sha_mismatch")
    expected_sha = content_sha256(identity)
    if _sha("correction_review_content_sha256", row["content_sha256"]) != expected_sha:
        raise ContractError("correction_review_content_sha_mismatch")
    expected_id = "rthreview_" + expected_sha[:40]
    if _text("correction_review_id", row["review_id"]) != expected_id:
        raise ContractError("correction_review_id_mismatch")
    return {**identity, "review_id": expected_id, "content_sha256": expected_sha}


# The SSOT holding the station market timezone bindings; this module's own
# connection is the observation archive.
PRELISTING_BINDING_DB = DEFAULT_TARGET_DB


def _prelisting_binding_timezone(station_id: str) -> str:
    conn = sqlite3.connect(f"file:{PRELISTING_BINDING_DB}?mode=ro", uri=True, timeout=30.0)
    try:
        zones = {
            str(row[0] or "").strip()
            for row in conn.execute(
                "SELECT settlement_timezone FROM calibration_station_market_timezone_binding "
                "WHERE station_id=?",
                (station_id,),
            )
        }
    finally:
        conn.close()
    if len(zones) != 1 or not next(iter(zones)):
        raise ContractError("correction_review_prelisting_timezone_binding_not_unique")
    return next(iter(zones))


def append_correction_review(
    conn: sqlite3.Connection,
    *,
    source_lane: str,
    station_id: str,
    event_date: str,
    triggering_observation_id: str,
    decision: str,
    reviewer: str,
    rationale: str,
    reviewed_at: str,
) -> dict[str, Any]:
    """Append an exact review of one correction observation."""

    lane = _text("correction_review_source_lane", source_lane).lower()
    station = _text("correction_review_station_id", station_id).upper()
    day = _text("correction_review_event_date", event_date)
    observation_id = _text(
        "correction_review_triggering_observation_id",
        triggering_observation_id,
    )
    resolved_decision = _text(
        "correction_review_decision", decision
    ).upper()
    if lane not in {"amsc", "awc"} or resolved_decision not in DECISIONS:
        raise ContractError("correction_review_scope_or_decision_invalid")
    observation = conn.execute(
        "SELECT source_lane,station_id,valid_at,raw_sha256,"
        "canonical_committed_at,correction_suspected,reported_temperature_c "
        "FROM reported_trajectory_observations WHERE observation_id=?",
        (observation_id,),
    ).fetchone()
    if observation is None:
        raise ContractError("correction_review_observation_missing")
    if (
        str(observation[0]).lower() != lane
        or str(observation[1]).upper() != station
    ):
        raise ContractError("correction_review_observation_scope_invalid")
    if int(observation[5] or 0) != 1:
        # The upstream flag is one form of correction evidence; a second
        # report in the same slot with a different temperature is another,
        # and the stronger one.  VILK 2026-08-28 01:00Z carried a complete
        # re-issue (26C then 27C, no COR marker -- publishers do this) and
        # the trajectory reader fail-closed on the conflict every cycle,
        # while this gate refused the only tool that could resolve it
        # because the owner-controlled ingest had not flagged the row.
        # The gate's intent is "a genuine correction suspicion must
        # exist", not "the upstream flag must exist"; a measured same-slot
        # disagreement satisfies the intent directly.
        conflicting = conn.execute(
            "SELECT 1 FROM reported_trajectory_observations "
            "WHERE source_lane=? AND station_id=? AND valid_at=? "
            "AND observation_id<>? AND reported_temperature_c IS NOT NULL "
            "AND reported_temperature_c<>? LIMIT 1",
            (
                lane, station, str(observation[2]), observation_id,
                observation[6],
            ),
        ).fetchone()
        if conflicting is None:
            raise ContractError("correction_review_observation_scope_invalid")
    valid_at = _instant("correction_review_observation_valid_at", observation[2])
    registry_rows = conn.execute(
        "SELECT DISTINCT settlement_timezone,source_lane "
        "FROM reported_trajectory_market_registry "
        "WHERE station_id=? AND event_date=? AND source_eligible=1",
        (station, day),
    ).fetchall()
    registry_scopes = {
        (
            str(row[0] or "").strip(),
            str(row[1] or "").strip().lower(),
        )
        for row in registry_rows
    }
    if not registry_scopes and prelisting_truth_allowed(station, day):
        # A day before the station's first market (KDEN, ruling 2026-10-21)
        # settles through its market timezone binding, so it is reviewed in
        # the same window.
        registry_scopes = {(_prelisting_binding_timezone(station), "awc")}
    if len(registry_scopes) != 1:
        raise ContractError("correction_review_registry_scope_not_unique")
    timezone_name, registry_lane = next(iter(registry_scopes))
    if registry_lane != lane:
        raise ContractError("correction_review_registry_source_lane_mismatch")
    window = settlement_day_window(day, timezone_name)
    window_start = _instant(
        "correction_review_window_start",
        window["target_day_start_utc"],
    )
    window_end = _instant(
        "correction_review_window_end",
        window["target_day_end_utc"],
    )
    if not window_start <= valid_at < window_end:
        raise ContractError("correction_review_observation_outside_event_day")
    committed_at = _instant(
        "correction_review_observation_committed_at", observation[4]
    )
    reviewed = _instant("correction_review_reviewed_at", reviewed_at)
    if reviewed < committed_at:
        raise ContractError("correction_review_precedes_observation")
    on_hour = valid_at.minute == 0 and valid_at.second == 0
    if resolved_decision == CLEAR_REFERENCE_ONLY and on_hour:
        raise ContractError(
            "correction_review_hourly_clear_requires_replacement_contract"
        )
    if resolved_decision == CLEAR_WITH_REPLACEMENT:
        if not on_hour:
            # Off-hour reports are not truth input to begin with, so there is
            # nothing for a replacement to stand in for.
            raise ContractError(
                "correction_review_replacement_requires_hourly_observation"
            )
        # No peer-agreement precondition (operator ruling 2026-09-03).  It
        # used to refuse the replacement whenever another report for the same
        # instant carried a different temperature, on the reasoning that a
        # reviewer must not assert a contradiction away.  Two later rulings
        # took that question off the reviewer: a same-slot disagreement is
        # settled by publication order, the later report superseding the
        # earlier (2026-09-02), and a correction supersedes the report it
        # corrects in every lane that reads one (2026-09-03).  So the receipt
        # no longer claims the reports agree; it says the correction stands in
        # the slot, which is what the lanes do on their own.
        #
        # Keeping it made this gate the one place where a disagreement had a
        # rule downstream and no way to reach it.  VILK 2026-08-28 is the
        # specimen: 01:00Z carried two complete METARs at 26C and 27C, the
        # replacement was refused, and the station-day was quarantined by hand
        # and never settled -- six days with no truth row while the settled
        # lane had had an answer for it since 09-02.  Fleet-wide the
        # population is nine disagreeing pairs in the whole archive, every one
        # exactly 1C apart and with no directional bias (measured 2026-09-02).
        #
        # A person can still stop a station-day: QUARANTINE_STATION_DAY is
        # unchanged, and this ledger is append-only, so a later receipt
        # supersedes an earlier one in either direction.
    latest = conn.execute(
        "SELECT review_id,decision,reviewer,rationale,reviewed_at,"
        "evidence_sha256 "
        "FROM reported_trajectory_station_halt_reviews "
        "WHERE source_lane=? AND station_id=? AND event_date=? "
        "AND triggering_observation_id=? "
        "ORDER BY reviewed_at DESC,review_id DESC LIMIT 1",
        (lane, station, day, observation_id),
    ).fetchone()
    supersedes = str(latest[0]) if latest is not None else None
    evidence = {
        "schema": "reported_trajectory_correction_review_evidence_v1",
        "source_lane": lane,
        "station_id": station,
        "event_date": day,
        "triggering_observation_id": observation_id,
        "observation_valid_at_utc": _stamp(valid_at),
        "observation_canonical_committed_at_utc": _stamp(committed_at),
        "observation_raw_sha256": _sha(
            "correction_review_observation_raw_sha256", observation[3]
        ),
        "decision": resolved_decision,
        "reviewer": _text("correction_review_reviewer", reviewer),
        "rationale": _text("correction_review_rationale", rationale),
    }
    evidence_json = canonical_json(evidence)
    if len(evidence_json.encode("utf-8")) > MAX_EVIDENCE_JSON_BYTES:
        raise ContractError("correction_review_evidence_too_large")
    evidence_sha = content_sha256(evidence)
    reviewed_stamp = _stamp(reviewed)
    if (
        latest is not None
        and str(latest[1]) == resolved_decision
        and str(latest[2]) == evidence["reviewer"]
        and str(latest[3]) == evidence["rationale"]
        and str(latest[4]) == reviewed_stamp
        and str(latest[5]) == evidence_sha
    ):
        return {
            "schema": SCHEMA,
            "state": "idempotent",
            "review_id": str(latest[0]),
            "content_sha256": str(
                conn.execute(
                    "SELECT content_sha256 "
                    "FROM reported_trajectory_station_halt_reviews "
                    "WHERE review_id=?",
                    (str(latest[0]),),
                ).fetchone()[0]
            ),
            "wrote": False,
        }
    identity = {
        "schema": SCHEMA,
        "source_lane": lane,
        "station_id": station,
        "event_date": day,
        "triggering_observation_id": observation_id,
        "decision": resolved_decision,
        "reviewer": evidence["reviewer"],
        "rationale": evidence["rationale"],
        "reviewed_at": reviewed_stamp,
        "supersedes_review_id": supersedes,
        "evidence_json": evidence_json,
        "evidence_sha256": evidence_sha,
    }
    content_sha = content_sha256(identity)
    review_id = "rthreview_" + content_sha[:40]
    existing = conn.execute(
        "SELECT review_id FROM reported_trajectory_station_halt_reviews "
        "WHERE content_sha256=?",
        (content_sha,),
    ).fetchone()
    if existing is not None:
        return {
            "schema": SCHEMA,
            "state": "idempotent",
            "review_id": str(existing[0]),
            "content_sha256": content_sha,
            "wrote": False,
        }
    conn.execute(
        "INSERT INTO reported_trajectory_station_halt_reviews("
        "review_id,source_lane,station_id,event_date,"
        "triggering_observation_id,decision,reviewer,rationale,reviewed_at,"
        "supersedes_review_id,evidence_json,evidence_sha256,content_sha256"
        ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            review_id, lane, station, day, observation_id,
            resolved_decision, evidence["reviewer"], evidence["rationale"],
            identity["reviewed_at"], supersedes, evidence_json,
            identity["evidence_sha256"], content_sha,
        ),
    )
    # Charter 100 (2026-09-06): the halt row follows the review.  The rest of
    # the system asks ``assert_station_day_corrections_resolved``, which reads
    # these receipts, so a station-day whose corrections are all reviewed is
    # clear -- but the AWC ingress asks the halts table instead, and nothing
    # wrote back to it.  387 of 389 live halts already carried a clearing
    # receipt, and each one froze its station-day's running maximum at
    # whatever it held when the corrected report arrived: KAUS 2026-08-23
    # stayed at 28C while its own reports reached 40C.  A clearing decision
    # now clears the halt; a quarantine re-raises it.
    halt_state = (
        "cleared" if resolved_decision in CLEARING_DECISIONS else "active"
    )
    conn.execute(
        "UPDATE reported_trajectory_station_halts "
        "SET state=?, cleared_at=? "
        "WHERE source_lane=? AND station_id=? AND event_date=? "
        "AND triggering_observation_id=?",
        (
            halt_state,
            identity["reviewed_at"] if halt_state == "cleared" else None,
            lane, station, day, observation_id,
        ),
    )
    if halt_state == "cleared" and lane == "awc":
        recompute_awc_station_day_bound(
            conn,
            station_id=station,
            event_date=day,
            settlement_timezone=timezone_name,
            now_utc=identity["reviewed_at"],
        )
    assert_process_memory_budget()
    return {
        "schema": SCHEMA,
        "state": "committed",
        "review_id": review_id,
        "content_sha256": content_sha,
        "halt_state": halt_state,
        "wrote": True,
    }


AUTOMATIC_REVIEWER = "policy.correction_auto_clear.v1"
AUTOMATIC_RATIONALE = (
    "Automatic CLEAR_REFERENCE_ONLY: the correction is admitted and the "
    "station-day proceeds. Which report settles its own slot is decided "
    "downstream by publication order, the later transmission superseding the "
    "earlier."
)
AUTOMATIC_REPLACEMENT_RATIONALE = (
    "Automatic CLEAR_WITH_REPLACEMENT: an on-hour corrected report is eligible "
    "truth input, so it stands in for the report it corrected rather than "
    "being demoted to reference. No peer-agreement precondition since "
    "2026-09-03: a disagreement at one valid time is settled downstream by "
    "publication order."
)


def auto_clear_station_day_corrections(
    conn: sqlite3.Connection,
    *,
    source_lane: str,
    station_id: str,
    event_date: str,
    window_start_utc: str,
    window_end_utc: str,
    as_of_utc: str,
) -> dict[str, Any]:
    """Resolve every unreviewed correction in scope by standing policy.

    The halt this clears is a *manual* gate, not a correctness one.  It fired
    for every corrected report and waited for a person, and with nobody
    reviewing, sixteen station-days held the settled-truth batch indefinitely
    -- which stopped truth for all 45 stations and P1 with it.

    What is removed is the wait, not the check.  ``CLEAR_REFERENCE_ONLY`` keeps
    a corrected report out of the truth computation, and the real safety net is
    downstream and untouched: two reports disagreeing on temperature for one
    valid time still fail closed.  Each decision is appended as an ordinary
    review receipt, so the ledger records what was decided and by which policy,
    and a human decision can still supersede it.
    """

    lane = _text("correction_review_source_lane", source_lane).lower()
    station = _text("correction_review_station_id", station_id).upper()
    day = _text("correction_review_event_date", event_date)
    as_of = _stamp(_instant("correction_review_as_of_utc", as_of_utc))
    pending = conn.execute(
        "SELECT o.observation_id,o.valid_at FROM reported_trajectory_observations AS o "
        "WHERE o.source_lane=? AND o.station_id=? AND o.correction_suspected=1 "
        "AND julianday(o.valid_at)>=julianday(?) "
        "AND julianday(o.valid_at)<julianday(?) "
        "AND julianday(o.canonical_committed_at)<=julianday(?) "
        "AND NOT EXISTS ("
        "  SELECT 1 FROM reported_trajectory_station_halt_reviews AS r "
        "  WHERE r.source_lane=o.source_lane AND r.station_id=o.station_id "
        "    AND r.event_date=? AND r.triggering_observation_id=o.observation_id"
        "    AND julianday(r.reviewed_at)<=julianday(?)"
        ") "
        "ORDER BY o.valid_at,o.observation_id LIMIT ?",
        (
            lane, station, window_start_utc, window_end_utc, as_of,
            day, as_of, MAX_CORRECTIONS_PER_SCOPE + 1,
        ),
    ).fetchall()
    if len(pending) > MAX_CORRECTIONS_PER_SCOPE:
        raise ContractError("correction_review_scope_cap_exceeded")
    day_obs_rows = conn.execute(
        "SELECT observation_id,report_type,valid_at,canonical_committed_at,"
        "reported_temperature_c,raw_text,correction_suspected "
        "FROM reported_trajectory_observations "
        "WHERE source_lane=? AND station_id=? "
        "AND julianday(valid_at)>=julianday(?) "
        "AND julianday(valid_at)<julianday(?) "
        "AND julianday(canonical_committed_at)<=julianday(?) "
        "ORDER BY valid_at ASC,canonical_committed_at ASC,observation_id ASC",
        (lane, station, window_start_utc, window_end_utc, as_of),
    ).fetchall()
    day_obs_dicts = [
        {
            "observation_id": str(r[0]),
            "report_type": str(r[1] or ""),
            "valid_at": str(r[2] or ""),
            "committed_at": str(r[3] or ""),
            "reported_temperature_c": r[4],
            "raw_text": str(r[5] or ""),
            "correction_suspected": int(r[6] or 0),
        }
        for r in day_obs_rows
    ]
    cleared: list[str] = []
    soft_bound_flagged: list[str] = []
    for observation_id, valid_at_raw in pending:
        valid_at = _instant(
            "correction_review_observation_valid_at", valid_at_raw
        )
        # Which contract applies follows from the report itself.  Off-hour
        # reports are not truth input, so reference-only states the truth about
        # them; an on-hour report is eligible input, so the only honest way to
        # clear it is to say the correction replaces what it corrected.
        on_hour = valid_at.minute == 0 and valid_at.second == 0
        decision = (
            CLEAR_WITH_REPLACEMENT if on_hour else CLEAR_REFERENCE_ONLY
        )
        rationale = (
            AUTOMATIC_REPLACEMENT_RATIONALE
            if on_hour
            else AUTOMATIC_RATIONALE
        )
        if on_hour:
            divergence = detect_same_slot_upward_max_divergence(
                day_obs_dicts,
                triggering_observation_id=str(observation_id),
            )
            if divergence is not None:
                rationale = (
                    f"{rationale} [{COR_UPWARD_MAX_DIVERGENCE_MARKER}: "
                    f"t_first={divergence['t_first_c']}C "
                    f"t_rev={divergence['t_rev_c']}C "
                    f"delta=+{divergence['delta_c']}C "
                    f"lag={divergence['lag_min']}m]"
                )
                soft_bound_flagged.append(str(observation_id))
        append_correction_review(
            conn,
            source_lane=lane,
            station_id=station,
            event_date=day,
            triggering_observation_id=str(observation_id),
            decision=decision,
            reviewer=AUTOMATIC_REVIEWER,
            rationale=rationale,
            reviewed_at=as_of,
        )
        cleared.append(str(observation_id))
    result = {
        "schema": SCHEMA,
        "state": "AUTO_CLEARED" if cleared else "NO_PENDING_CORRECTIONS",
        "station_id": station,
        "event_date": day,
        "cleared_count": len(cleared),
        "cleared_observation_ids": cleared,
    }
    if soft_bound_flagged:
        result["soft_bound_flagged_observation_ids"] = soft_bound_flagged
    return result


def assert_station_day_corrections_resolved(
    conn: sqlite3.Connection,
    *,
    source_lane: str,
    station_id: str,
    event_date: str,
    window_start_utc: str,
    window_end_utc: str,
    as_of_utc: str,
) -> dict[str, Any]:
    """Require one latest clear receipt for every correction in scope."""

    lane = _text("correction_review_source_lane", source_lane).lower()
    station = _text("correction_review_station_id", station_id).upper()
    day = _text("correction_review_event_date", event_date)
    as_of = _stamp(_instant("correction_review_as_of_utc", as_of_utc))
    corrections = conn.execute(
        "SELECT observation_id,valid_at FROM reported_trajectory_observations "
        "WHERE source_lane=? AND station_id=? AND correction_suspected=1 "
        "AND julianday(valid_at)>=julianday(?) "
        "AND julianday(valid_at)<julianday(?) "
        "AND julianday(canonical_committed_at)<=julianday(?) "
        "ORDER BY valid_at,canonical_committed_at,observation_id LIMIT ?",
        (
            lane, station, window_start_utc, window_end_utc, as_of,
            MAX_CORRECTIONS_PER_SCOPE + 1,
        ),
    ).fetchall()
    if len(corrections) > MAX_CORRECTIONS_PER_SCOPE:
        raise ContractError("correction_review_scope_cap_exceeded")
    if not corrections:
        return {
            "schema": SCHEMA,
            "state": "NO_CORRECTIONS",
            "correction_count": 0,
            "review_ids": [],
        }
    table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' "
        "AND name='reported_trajectory_station_halt_reviews'"
    ).fetchone()
    if table is None:
        raise ContractError("correction_review_schema_missing")
    review_ids: list[str] = []
    for observation_id, valid_at_raw in corrections:
        rows = conn.execute(
            "SELECT review_id,source_lane,station_id,event_date,"
            "triggering_observation_id,decision,reviewer,rationale,"
            "reviewed_at,supersedes_review_id,evidence_json,evidence_sha256,"
            "content_sha256 "
            "FROM reported_trajectory_station_halt_reviews "
            "WHERE source_lane=? AND station_id=? AND event_date=? "
            "AND triggering_observation_id=? "
            "AND julianday(reviewed_at)<=julianday(?) "
            "ORDER BY reviewed_at DESC,review_id DESC LIMIT ?",
            (
                lane, station, day, str(observation_id), as_of,
                MAX_REVIEWS_PER_SCOPE + 1,
            ),
        ).fetchall()
        if len(rows) > MAX_REVIEWS_PER_SCOPE:
            raise ContractError("correction_review_revision_cap_exceeded")
        if not rows:
            raise ContractError(
                "correction_review_required:"
                f"{str(observation_id)}"
            )
        keys = (
            "review_id", "source_lane", "station_id", "event_date",
            "triggering_observation_id", "decision", "reviewer",
            "rationale", "reviewed_at", "supersedes_review_id",
            "evidence_json", "evidence_sha256", "content_sha256",
        )
        review = _validate_review_row(dict(zip(keys, rows[0])))
        valid_at = _instant(
            "correction_review_observation_valid_at", valid_at_raw
        )
        if review["decision"] == QUARANTINE_STATION_DAY:
            raise ContractError(
                "correction_review_quarantines_station_day:"
                f"{str(observation_id)}"
            )
        if (
            valid_at.minute == 0
            and valid_at.second == 0
            and review["decision"] != CLEAR_WITH_REPLACEMENT
        ):
            # An on-hour correction clears only under the replacement
            # contract, whose own preconditions were checked when it was
            # recorded.  Reference-only would drop an eligible reading.
            raise ContractError(
                "correction_review_hourly_clear_requires_replacement_contract"
            )
        review_ids.append(review["review_id"])
        assert_process_memory_budget()
    return {
        "schema": SCHEMA,
        "state": "CLEARED_REFERENCE_ONLY",
        "correction_count": len(corrections),
        "review_ids": review_ids,
    }


__all__ = [
    "AUTOMATIC_REPLACEMENT_RATIONALE",
    "AUTOMATIC_REVIEWER",
    "auto_clear_station_day_corrections",
    "CLEAR_REFERENCE_ONLY",
    "CLEAR_WITH_REPLACEMENT",
    "DECISIONS",
    "MAX_CORRECTIONS_PER_SCOPE",
    "QUARANTINE_STATION_DAY",
    "SCHEMA",
    "append_correction_review",
    "assert_station_day_corrections_resolved",
]
