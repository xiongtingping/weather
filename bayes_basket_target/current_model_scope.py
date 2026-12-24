"""Exact current probability versions for offline, read-only scorecards.

Historical rows without a verifiable envelope/root are not current-version
evidence.  This module does not change production authority or trading.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from .canonical_contract import FORMAL_TRUTH_LANES_SQL
from .contracts import P0_MOS_POSTERIOR_VERSION
from . import p0_ngr as _p0_ngr


def _active_p0_rule() -> str:
    """Resolve the active P0 NGR rule via the pointer-backed fit artifact."""
    try:
        fit = _p0_ngr.load_fit_artifact()
        if isinstance(fit, Mapping):
            rule = str(fit.get("rule") or "").strip()
            if rule:
                return rule
            if fit.get("schema") == _p0_ngr.FIT_SCHEMA_V17:
                return _p0_ngr.RULE_VERSION_V17
            if fit.get("schema") == _p0_ngr.FIT_SCHEMA_V16:
                return _p0_ngr.RULE_VERSION_V16
    except Exception:  # noqa: BLE001 -- fail back to module default rule
        pass
    return _p0_ngr.RULE_VERSION


_SEGMENT_BOUNDS: dict[tuple[str, str], tuple[str, str]] = {
    ("p0_ngr_v15", "p0_seb_bayes_v36"): ("2026-12-23", "2026-12-23T00:00:00.000000Z"),
    ("p0_ngr_v16", "p0_seb_bayes_v36"): ("2026-12-24", "2026-12-24T09:30:15.000000Z"),
    ("p0_ngr_v17", "p0_seb_bayes_v36"): ("2026-12-24", "2026-12-24T15:00:00.000000Z"),
}


def version_scope() -> dict[str, str]:
    return {"p0_ngr_rule": _active_p0_rule(), "p1_posterior_version": P0_MOS_POSTERIOR_VERSION}


def event_floor() -> str:
    """A conservative event-day bound for this explicitly verified segment."""
    scope = version_scope()
    bound = _SEGMENT_BOUNDS.get((scope["p0_ngr_rule"], scope["p1_posterior_version"]))
    if bound is None:
        raise ValueError("current_model_segment_floor_unbound")
    return bound[0]


def segment_start_utc() -> str:
    scope = version_scope()
    bound = _SEGMENT_BOUNDS.get((scope["p0_ngr_rule"], scope["p1_posterior_version"]))
    if bound is None:
        raise ValueError("current_model_segment_floor_unbound")
    return bound[1]


def scope_matches(value: Any) -> bool:
    return isinstance(value, Mapping) and value.get("model_version_scope") == version_scope()


def _document(value: Any) -> dict[str, Any] | None:
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
    except (TypeError, ValueError):
        return None
    return dict(parsed) if isinstance(parsed, Mapping) else None


def _time(value: Any) -> datetime:
    out = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if out.tzinfo is None:
        raise ValueError("timestamp_missing_timezone")
    return out.astimezone(timezone.utc)


def _p0_is_current(lineage: Mapping[str, Any]) -> bool:
    doc = _document(lineage.get("p0_ngr_json"))
    return bool(doc and doc.get("rule") == _active_p0_rule() and doc.get("state") == "SERVED")


def label_is_formal_closed(conn: sqlite3.Connection, station: str, event_day: str,
                           label: Mapping[str, Any], *, as_of_utc: str) -> bool:
    """Validate a standing label against its latest formal closed-day truth."""
    try:
        stored = conn.execute(
            "SELECT settled_bucket,known_at_utc,truth_content_sha256,truth_revision_no,created_at_utc"
            " FROM basket_station_day_settlement_label WHERE station_id=? AND event_date=?"
            " ORDER BY truth_revision_no DESC LIMIT 1", (station, event_day),
        ).fetchone()
        truth = conn.execute(
            "SELECT content_sha256,canonical_committed_at_utc,settlement_timezone,revision_no"
            " FROM calibration_station_daily_high_truth WHERE station_id=? AND local_date=?"
            f" AND qc_status='ACCEPTED' AND source_lane IN {FORMAL_TRUTH_LANES_SQL}"
            " ORDER BY revision_no DESC LIMIT 1", (station, event_day),
        ).fetchone()
        if stored is None or truth is None or stored[2] != truth[0] or stored[3] != truth[3]:
            return False
        if stored[0] != label.get("bucket") or stored[3] != label.get("revision"):
            return False
        now = _time(as_of_utc)
        end = datetime.combine(date.fromisoformat(event_day) + timedelta(days=1), time(),
                               tzinfo=ZoneInfo(truth[2])).astimezone(timezone.utc)
        return _time(stored[1]) == _time(truth[1]) and _time(stored[1]) <= now and _time(stored[4]) <= now and end <= now
    except sqlite3.Error:
        raise
    except (ValueError, TypeError, KeyError):
        return False


def history_is_current(conn: sqlite3.Connection, history_id: str, *, at_utc: str) -> bool:
    """Whether a bridge row is bound to the exact current P0/P1 chain at time.

    P1 must bind its exact current-version P0 root and pass the production MOS
    freshness/root checks.  Missing rows, lineage, timestamps or schemas fail
    closed; old P1 and orphan bridges cannot become current evidence.
    """
    try:
        row = conn.execute(
            "SELECT h.stage,h.decision_at_utc,h.created_at_utc,h.envelope_content_sha256,"
            "e.stage,e.station_id,e.event_date,e.decision_at_utc,e.created_at,e.fresh_until_utc,"
            "e.posterior_version,e.lineage_json,e.content_sha256"
            " FROM basket_probability_bridge_history h JOIN basket_probability_envelope e"
            " ON e.envelope_id=h.checkpoint_id"
            " WHERE h.history_id=? AND h.state='COMMITTED' AND e.state='COMMITTED'",
            (str(history_id),),
        ).fetchone()
        if row is None:
            return False
        stage, h_at, h_created, h_hash, e_stage, station, day, e_at, e_created, fresh, version, raw, e_hash = row
        if stage not in ("P0", "P1") or stage != e_stage or not h_hash or h_hash != e_hash:
            return False
        at = _time(at_utc)
        if any(_time(t) > at for t in (h_at, h_created, e_at, e_created)) or _time(fresh) <= at:
            return False
        lineage = _document(raw)
        if not lineage:
            return False
        if stage == "P0":
            return _p0_is_current(lineage)
        if version != P0_MOS_POSTERIOR_VERSION:
            return False
        root_id, root_hash = lineage.get("p0_root_checkpoint_id"), lineage.get("p0_root_content_sha256")
        if not root_id or not root_hash:
            return False
        root = conn.execute(
            "SELECT lineage_json FROM basket_probability_envelope WHERE checkpoint_id=?"
            " AND content_sha256=? AND station_id=? AND event_date=? AND stage='P0' AND state='COMMITTED'",
            (root_id, root_hash, station, day),
        ).fetchone()
        root_lineage = _document(root[0]) if root else None
        if not root_lineage or not _p0_is_current(root_lineage):
            return False
        from .stage_authority import assert_mos_current_root  # noqa: PLC0415

        assert_mos_current_root(conn, {"stage": stage, "station_id": station, "event_date": day,
                                      "decision_at_utc": e_at, "fresh_until_utc": fresh,
                                      "posterior_version": version, "lineage": lineage},
                                at_utc=at_utc, committed_before_utc=at_utc)
        return True
    except sqlite3.Error:
        raise
    except (ValueError, TypeError, KeyError):
        return False
    except Exception:  # noqa: BLE001 -- invalid MOS lineage must fail closed
        return False
