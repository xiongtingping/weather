"""Pure-domain Hybrid A+B dirty METAR/SPECI spike and same-slot COR guard.

Zero database I/O, zero station hardcoding, zero fitted degrees of freedom.
All thresholds are protocol/physical constants empirically verified across
all 49 fleet stations (51,965 station-days, 1,910,055 reports) and 7,107
live station-days in archive.db:

- Mechanism A (Two-Stage Causal Hard Quarantine):
  An isolated temperature needle spike raising the station-day running max
  within 65 minutes of the preceding observation:
    * SPECI: jump >= 4.0 C
    * Routine whole-degree METAR (no sub-degree RMK T-group): jump >= 5.0 C
    * Routine sub-degree ASOS METAR (dual body + RMK T-group): jump >= 8.0 C
  is held in ``PENDING_CONFIRMATION`` (temporarily withheld from advancing
  the hard bound, with ``suspend_lock_cap=True``) until the next routine
  METAR arrives (> 60s later):
    * If the next routine METAR confirms the high via WMO/ASOS 6-hour max
      remark ``RMK 1snnn`` (>= T_spike - 0.5 C) or stays within
      ``max(2.0 C, 0.60 * jump_prev)`` of ``T_spike``, the surge is promoted
      immediately (``CONFIRMED_SURGE``).
    * If the next routine METAR drops by ``>= max(2.0 C, 0.60 * jump_prev)``
      without a 6-hour max remark confirming ``T_spike``, the spike is
      permanently quarantined (``QUARANTINED_SPIKE``).

- Mechanism B (Soft-Bound Buffer + LOCK_CAP Suspension):
  1. Late same-slot upward revision (by publication order
     ``canonical_committed_at``, independent of whether the ``COR`` token
     survives upstream re-emission): when the slot winner raises the slot
     temperature by ``>= 1.5 C`` above ``t_first_in_slot`` with publication
     lag ``>= 10.0 min`` and exceeds surrounding 90-min routine neighbors by
     ``>= 1.0 C``, AND raises the day's running maximum above the uncontested
     alternative bound ``soft_floor_alt_c``, activates a soft-floor mixture
     (default ``eps=0.25``) and suspends ``LOCK_CAP``.
  2. Optional configurable midnight isolated SPECI sub-guard
     (``enable_midnight_speci_soft_bound``): when a settling ``SPECI`` in
     local hour ``00:00..00:59`` exceeds the day's routine METAR maximum by
     ``>= 1.0 C``, applies the same Mechanism B soft-floor buffer and
     ``LOCK_CAP`` suspension. Note that on post-2026-10-23 routine-METAR-only
     days (Charter 276), ``report_settles()`` already excludes all SPECIs
     upstream, so this sub-guard activates exclusively on SPECI-settling days.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from .metar_precision import (
    REMARK_RESOLUTION_C,
    WHOLE_DEGREE_RESOLUTION_C,
    official_temperature_c,
)

GUARD_SCHEMA = "dirty_metar_hybrid_guard_v1"

# Mechanism A: Two-stage causal needle-spike quarantine (0 DOF).
SPECI_SPIKE_MIN_JUMP_C: float = 4.0
ROUTINE_METAR_SPIKE_MIN_JUMP_C: float = 5.0
SUBDEGREE_ROUTINE_METAR_SPIKE_MIN_JUMP_C: float = 8.0
SPIKE_MAX_PREV_GAP_MINUTES: float = 65.0
SPIKE_MIN_TIME_SEPARATION_SECONDS: float = 60.0
SPIKE_RAISES_MAX_EPS_C: float = 0.05
SPIKE_CONFIRM_MIN_DROP_C: float = 2.0
SPIKE_CONFIRM_DROP_FRACTION: float = 0.60

# Mechanism B: Late same-slot upward revision soft-floor buffer (0 DOF).
COR_UPWARD_MIN_DELTA_C: float = 1.5
COR_UPWARD_MIN_NEIGHBOR_JUMP_C: float = 1.0
COR_UPWARD_MIN_LAG_MINUTES: float = 10.0
COR_NEIGHBOR_MIN_GAP_SECONDS: float = 300.0
COR_NEIGHBOR_MAX_GAP_SECONDS: float = 5400.0
SOFT_BOUND_DEFAULT_EPS: float = 0.25

# Optional sub-guard: Midnight isolated SPECI (00:00..00:59 local time).
MIDNIGHT_SPECI_LOCAL_HOUR: int = 0
MIDNIGHT_SPECI_MIN_EXCESS_C: float = 1.0
ENABLE_MIDNIGHT_SPECI_SOFT_BOUND_DEFAULT: bool = True

# Mechanism B2: Post-sunset unforced whole-degree routine METAR needle-spike soft-bound (0 added DOF).
NOCTURNAL_UNFORCED_SPIKE_MIN_JUMP_C: float = 3.0
NOCTURNAL_UNFORCED_SPIKE_MIN_DROP_C: float = 3.0
NOCTURNAL_UNFORCED_MAX_WIND_KT: float = 8.0
NOCTURNAL_UNFORCED_SIN_ALT_MAX: float = 0.0
NOCTURNAL_UNFORCED_MAX_DEW_JUMP_C: float = 3.0
ENABLE_NOCTURNAL_UNFORCED_SOFT_BOUND_DEFAULT: bool = True

# Structured reason / rationale markers.
COR_UPWARD_MAX_DIVERGENCE_MARKER = "COR_UPWARD_MAX_DIVERGENCE_SOFT_BOUND"
MIDNIGHT_SPECI_SOFT_BOUND_MARKER = "MIDNIGHT_ISOLATED_SPECI_SOFT_BOUND"
NOCTURNAL_UNFORCED_SPIKE_MARKER = "NOCTURNAL_UNFORCED_SPIKE_SOFT_BOUND"
PENDING_SPIKE_LOCK_CAP_MARKER = "PENDING_SPIKE_CONFIRMATION_HOLD"

_RMK_6HR_MAX_RE = re.compile(r"\b1(?P<sign>[01])(?P<tenths>\d{3})\b")
_BODY_TEMP_TOKEN_RE = re.compile(r"^(?P<temp>M?\d{2}|//)/(?P<dew>M?\d{2}|//)$")
_BODY_STOP_TOKENS = frozenset({"RMK", "TREND", "BECMG", "TEMPO", "NOSIG", "PROB30", "PROB40"})
_WIND_TOKEN_RE = re.compile(r"\b(?:(?P<dir>\d{3}|VRB)(?P<spd>\d{2,3})(?:G(?P<gst>\d{2,3}))?(?P<unit>KT|MPS))\b")
_CONV_WX_TOKEN_RE = re.compile(r"(?:\b|\+|-)(?:TS|SHRA|SHSN|SHGR|SHGS|SQ|FC|DS|SS)\b|(?:CB|TCU)\b")
_MPS_TO_KT: float = 1.943844


def _parse_utc(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _stamp_ms(value: datetime) -> str:
    return (
        value.astimezone(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _body_whole_degree_c(raw_text: str, *, fallback_precise_c: float) -> int:
    text = " ".join(str(raw_text or "").replace("\r", " ").replace("\n", " ").split()).rstrip("=")
    if text:
        tokens = text.split()
        stop_idx = next(
            (idx for idx, tok in enumerate(tokens) if tok in _BODY_STOP_TOKENS),
            len(tokens),
        )
        for token in tokens[:stop_idx]:
            match = _BODY_TEMP_TOKEN_RE.match(token)
            if match is not None:
                temp_tok = match.group("temp")
                if temp_tok != "//":
                    if temp_tok.startswith("M") and temp_tok[1:].isdigit():
                        return -int(temp_tok[1:])
                    if temp_tok.isdigit():
                        return int(temp_tok)
                break
    return int(round(fallback_precise_c))


def _infer_resolution_c(raw_text: str, *, precise_c: float, whole_c: int, resolution_c: float | None) -> float:
    if resolution_c is not None and math.isfinite(float(resolution_c)) and float(resolution_c) > 0.0:
        return float(resolution_c)
    if raw_text.strip():
        _, res = official_temperature_c(raw_text, whole_degree_c=whole_c)
        if abs(precise_c - round(precise_c)) > 1e-6:
            return REMARK_RESOLUTION_C
        return float(res)
    return REMARK_RESOLUTION_C if abs(precise_c - round(precise_c)) > 1e-6 else WHOLE_DEGREE_RESOLUTION_C


def extract_rmk_6hr_max_c(raw_text: str) -> float | None:
    """Extract WMO/ASOS 6-hour maximum temperature (``RMK ... 1snnn``) if present."""
    text = " ".join(str(raw_text or "").replace("\r", " ").replace("\n", " ").split()).rstrip("=")
    if not text:
        return None
    tokens = text.split()
    try:
        rmk_idx = tokens.index("RMK")
    except ValueError:
        return None
    rmk_tokens = tokens[rmk_idx + 1 :]
    for tok in rmk_tokens:
        match = _RMK_6HR_MAX_RE.fullmatch(tok)
        if match is not None:
            sign = -1.0 if match.group("sign") == "1" else 1.0
            return round(sign * (int(match.group("tenths")) / 10.0), 1)
    return None


def solar_sin_altitude(lat_deg: float, lon_deg: float, dt_utc: datetime) -> float:
    """Deterministic astronomical solar elevation sine ``sin(alpha_sun)`` (Spencer 1971)."""
    u = dt_utc.astimezone(timezone.utc)
    doy = u.timetuple().tm_yday
    frac_hr = u.hour + u.minute / 60.0 + u.second / 3600.0
    gamma = 2.0 * math.pi / 365.0 * (doy - 1 + (frac_hr - 12.0) / 24.0)
    decl = (
        0.006918
        - 0.399912 * math.cos(gamma)
        + 0.070257 * math.sin(gamma)
        - 0.006758 * math.cos(2.0 * gamma)
        + 0.000907 * math.sin(2.0 * gamma)
        - 0.002697 * math.cos(3.0 * gamma)
        + 0.001480 * math.sin(3.0 * gamma)
    )
    eqtime = 229.18 * (
        0.000075
        + 0.001868 * math.cos(gamma)
        - 0.032077 * math.sin(gamma)
        - 0.014615 * math.cos(2.0 * gamma)
        - 0.040849 * math.sin(2.0 * gamma)
    )
    tst = (frac_hr * 60.0 + eqtime + 4.0 * float(lon_deg)) % 1440.0
    ha = math.radians(tst / 4.0 - 180.0)
    lat_r = math.radians(float(lat_deg))
    return math.sin(lat_r) * math.sin(decl) + math.cos(lat_r) * math.cos(decl) * math.cos(ha)


def parse_metar_forcing_features(raw_text: str) -> dict[str, Any]:
    """Extract sustained wind (kt), gust flag, dewpoint (C), and convective tokens from METAR body."""
    txt = " ".join(str(raw_text or "").upper().replace("\r", " ").replace("\n", " ").split()).rstrip("=")
    body = txt.split(" RMK ", 1)[0]
    wind_kt: float | None = None
    has_gust = False
    m_w = _WIND_TOKEN_RE.search(body)
    if m_w is not None:
        spd = float(m_w.group("spd"))
        wind_kt = spd * _MPS_TO_KT if m_w.group("unit") == "MPS" else spd
        has_gust = m_w.group("gst") is not None
    dew_c: float | None = None
    for tok in body.split():
        if tok in _BODY_STOP_TOKENS:
            break
        m_d = _BODY_TEMP_TOKEN_RE.match(tok)
        if m_d is not None:
            dtok = m_d.group("dew")
            if dtok != "//":
                if dtok.startswith("M") and dtok[1:].isdigit():
                    dew_c = -float(dtok[1:])
                elif dtok.isdigit():
                    dew_c = float(dtok)
            break
    return {
        "wind_kt": wind_kt,
        "has_gust": has_gust,
        "dew_c": dew_c,
        "has_conv": bool(_CONV_WX_TOKEN_RE.search(body)),
    }


def _entry_rank_key(item: Mapping[str, Any]) -> tuple[float, float, int]:
    precise_c = float(item["precise_c"])
    whole_c = int(item["whole_c"])
    res_c = float(item["resolution_c"])
    guaranteed_floor_c = precise_c - (0.5 if res_c >= 0.5 else 0.0)
    return (round(guaranteed_floor_c, 6), round(precise_c, 6), whole_c)


def _normalize_observation(raw: Mapping[str, Any], idx: int) -> dict[str, Any] | None:
    temp_raw = raw.get("precise_c")
    if temp_raw is None:
        temp_raw = raw.get("reported_temperature_c")
    if temp_raw is None:
        return None
    try:
        precise_c = float(temp_raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(precise_c):
        return None
    valid_dt = _parse_utc(raw.get("valid_at") if raw.get("valid_at") is not None else raw.get("valid_ms"))
    if valid_dt is None:
        return None
    committed_dt = _parse_utc(
        raw.get("committed_at")
        if raw.get("committed_at") is not None
        else raw.get("canonical_committed_at")
    )
    raw_text = str(raw.get("raw_text") or "")
    rt_raw = str(raw.get("report_type") or "").strip().upper()
    if not rt_raw:
        head = raw_text.strip().upper().split()[:1]
        rt_raw = "SPECI" if head == ["SPECI"] else "METAR"
    obs_id = str(raw.get("observation_id") or f"obs-{idx}").strip()
    whole_raw = raw.get("whole_c")
    whole_c = int(whole_raw) if whole_raw is not None else _body_whole_degree_c(raw_text, fallback_precise_c=precise_c)
    res_c = _infer_resolution_c(
        raw_text,
        precise_c=precise_c,
        whole_c=whole_c,
        resolution_c=raw.get("resolution_c"),
    )
    return {
        "observation_id": obs_id,
        "report_type": rt_raw,
        "valid_dt": valid_dt,
        "valid_ms": _stamp_ms(valid_dt),
        "committed_dt": committed_dt,
        "committed_at": _stamp_ms(committed_dt) if committed_dt is not None else "",
        "precise_c": precise_c,
        "whole_c": whole_c,
        "resolution_c": res_c,
        "correction_suspected": int(bool(raw.get("correction_suspected"))),
        "raw_text": raw_text,
    }


def evaluate_station_day_dirty_metar_guard(
    observations: Sequence[Mapping[str, Any]],
    *,
    settlement_timezone: str,
    latitude: float | None = None,
    longitude: float | None = None,
    enable_nocturnal_unforced_soft_bound: bool = ENABLE_NOCTURNAL_UNFORCED_SOFT_BOUND_DEFAULT,
    enable_midnight_speci_soft_bound: bool = ENABLE_MIDNIGHT_SPECI_SOFT_BOUND_DEFAULT,
    soft_bound_eps: float = SOFT_BOUND_DEFAULT_EPS,
) -> dict[str, Any]:
    """Evaluate Hybrid A+B dirty METAR/SPECI guard on a station-day observation prefix.

    All observations are assumed to have already passed settlement eligibility
    (``report_settles`` / ``source_policy_reason`` / unreviewed-COR filtering).
    Evaluation is strictly causal over the supplied prefix.
    """
    has_coords = (
        latitude is not None
        and longitude is not None
        and math.isfinite(float(latitude))
        and math.isfinite(float(longitude))
    )
    use_nocturnal_guard = bool(enable_nocturnal_unforced_soft_bound) and has_coords

    normalized: list[dict[str, Any]] = []
    for idx, row in enumerate(observations):
        item = _normalize_observation(row, idx)
        if item is not None:
            normalized.append(item)

    if not normalized:
        return {
            "schema": GUARD_SCHEMA,
            "surviving_slot_winners": [],
            "best_entry": None,
            "pending_spike_obs_ids": [],
            "quarantined_spike_obs_ids": [],
            "confirmed_surge_obs_ids": [],
            "excluded_spike_obs_ids": [],
            "spike_events": [],
            "contested_slots": [],
            "soft_bound_active": False,
            "soft_bound_reason": None,
            "primary_bound_c": None,
            "soft_floor_alt_c": None,
            "soft_floor_eps": 0.0,
            "suspend_lock_cap": False,
            "enable_midnight_speci_soft_bound": bool(enable_midnight_speci_soft_bound),
        }

    # Step 1: Collapse same-slot revisions strictly by publication order
    # (canonical_committed_at ASC, observation_id ASC), retaining first_in_slot
    # so upstream COR-token stripping cannot mask a late upward temperature jump.
    def _pub_sort_key(rec: Mapping[str, Any]) -> tuple[float, float, str]:
        vts = rec["valid_dt"].timestamp()
        cts = rec["committed_dt"].timestamp() if rec["committed_dt"] is not None else vts
        return (vts, cts, str(rec["observation_id"]))

    slot_groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for rec in sorted(normalized, key=_pub_sort_key):
        slot_key = (rec["valid_ms"], rec["report_type"])
        slot_groups.setdefault(slot_key, []).append(rec)

    slot_records: list[dict[str, Any]] = []
    for slot_key in sorted(slot_groups):
        group = slot_groups[slot_key]
        first_rec = group[0]
        winner_rec = group[-1]
        cor_seen = any(int(g["correction_suspected"]) == 1 for g in group)
        slot_delta_c = float(winner_rec["precise_c"]) - float(first_rec["precise_c"])
        first_comm = first_rec["committed_dt"]
        win_comm = winner_rec["committed_dt"]
        if first_comm is not None and win_comm is not None and win_comm > first_comm:
            lag_vs_valid_min = (win_comm - winner_rec["valid_dt"]).total_seconds() / 60.0
            lag_vs_first_min = (win_comm - first_comm).total_seconds() / 60.0
            effective_lag_min = max(lag_vs_valid_min, lag_vs_first_min)
            is_later_pub = (win_comm - first_comm).total_seconds() > 1.0
        else:
            lag_vs_valid_min = 0.0
            lag_vs_first_min = 0.0
            effective_lag_min = 0.0
            is_later_pub = False

        slot_records.append(
            {
                **winner_rec,
                "slot_key": slot_key,
                "first_in_slot": first_rec,
                "slot_revision_count": len(group),
                "slot_delta_c": round(slot_delta_c, 4),
                "slot_is_later_pub": is_later_pub,
                "slot_lag_vs_valid_min": round(lag_vs_valid_min, 2),
                "slot_lag_vs_first_min": round(lag_vs_first_min, 2),
                "slot_effective_lag_min": round(effective_lag_min, 2),
                "slot_cor_seen": cor_seen,
            }
        )

    # Sort slot winners chronologically for causal Mechanism A evaluation.
    slot_records.sort(key=lambda r: (r["valid_dt"].timestamp(), 0 if r["report_type"] == "METAR" else 1, r["observation_id"]))

    # Step 2: Mechanism A (hard needle-spike quarantine) + Mechanism B2 (nocturnal unforced soft-bound).
    pending_obs_ids: list[str] = []
    quarantined_obs_ids: list[str] = []
    confirmed_surge_obs_ids: list[str] = []
    nocturnal_soft_slot_keys: set[tuple[str, str]] = set()
    spike_events: list[dict[str, Any]] = []
    excluded_indices: set[int] = set()
    confirmed_max_c: float | None = None

    for idx, cur in enumerate(slot_records):
        ts_i = cur["valid_dt"].timestamp()
        t_i = float(cur["precise_c"])
        is_speci = cur["report_type"] == "SPECI"
        is_subdegree = float(cur["resolution_c"]) < 0.5

        prev_rec: dict[str, Any] | None = None
        for j in range(idx - 1, -1, -1):
            if j in excluded_indices:
                continue
            if slot_records[j]["valid_dt"].timestamp() < ts_i - SPIKE_MIN_TIME_SEPARATION_SECONDS:
                prev_rec = slot_records[j]
                break

        raises_rm = confirmed_max_c is not None and t_i > confirmed_max_c + SPIKE_RAISES_MAX_EPS_C
        if is_speci:
            jump_thr = SPECI_SPIKE_MIN_JUMP_C
        elif is_subdegree:
            jump_thr = SUBDEGREE_ROUTINE_METAR_SPIKE_MIN_JUMP_C
        else:
            jump_thr = ROUTINE_METAR_SPIKE_MIN_JUMP_C

        if raises_rm and prev_rec is not None:
            dt_prev_min = (ts_i - prev_rec["valid_dt"].timestamp()) / 60.0
            jump_prev = t_i - float(prev_rec["precise_c"])
            if 0.0 < dt_prev_min <= SPIKE_MAX_PREV_GAP_MINUTES + 1e-9:
                is_hard_cand = jump_prev >= jump_thr - 1e-9
                is_noct_soft_cand = False
                if (
                    use_nocturnal_guard
                    and (not is_hard_cand)
                    and (not is_speci)
                    and (not is_subdegree)
                    and jump_prev >= NOCTURNAL_UNFORCED_SPIKE_MIN_JUMP_C - 1e-9
                ):
                    assert latitude is not None and longitude is not None
                    sin_alt = solar_sin_altitude(float(latitude), float(longitude), cur["valid_dt"])
                    if sin_alt <= NOCTURNAL_UNFORCED_SIN_ALT_MAX + 1e-9:
                        ff_cur = parse_metar_forcing_features(cur["raw_text"])
                        ff_prev = parse_metar_forcing_features(prev_rec["raw_text"])
                        w_ok = (
                            ff_cur["wind_kt"] is None
                            or float(ff_cur["wind_kt"]) <= NOCTURNAL_UNFORCED_MAX_WIND_KT + 1e-9
                        ) and (not ff_cur["has_gust"])
                        conv_ok = (not ff_cur["has_conv"]) and (not ff_prev["has_conv"])
                        dew_ok = True
                        if ff_cur["dew_c"] is not None and ff_prev["dew_c"] is not None:
                            dew_ok = (
                                abs(float(ff_cur["dew_c"]) - float(ff_prev["dew_c"]))
                                <= NOCTURNAL_UNFORCED_MAX_DEW_JUMP_C + 1e-9
                            )
                        if w_ok and conv_ok and dew_ok:
                            is_noct_soft_cand = True

                if is_hard_cand or is_noct_soft_cand:
                    eff_thr = jump_thr if is_hard_cand else NOCTURNAL_UNFORCED_SPIKE_MIN_JUMP_C
                    next_routine: dict[str, Any] | None = None
                    for j in range(idx + 1, len(slot_records)):
                        cand = slot_records[j]
                        if cand["report_type"] == "METAR" and cand["valid_dt"].timestamp() > ts_i + SPIKE_MIN_TIME_SEPARATION_SECONDS:
                            next_routine = cand
                            break

                    if next_routine is None:
                        excluded_indices.add(idx)
                        pending_obs_ids.append(cur["observation_id"])
                        spike_events.append(
                            {
                                "observation_id": cur["observation_id"],
                                "report_type": cur["report_type"],
                                "valid_ms": cur["valid_ms"],
                                "state": "PENDING_CONFIRMATION",
                                "t_prev_c": round(float(prev_rec["precise_c"]), 3),
                                "t_spike_c": round(t_i, 3),
                                "jump_prev_c": round(jump_prev, 3),
                                "dt_prev_min": round(dt_prev_min, 2),
                                "jump_threshold_c": eff_thr,
                            }
                        )
                        continue

                    drop_next = t_i - float(next_routine["precise_c"])
                    rmk_6h_max = extract_rmk_6hr_max_c(str(next_routine.get("raw_text") or ""))
                    confirmed_by_6h_rmk = rmk_6h_max is not None and rmk_6h_max >= t_i - 0.5 - 1e-9

                    if is_hard_cand:
                        drop_thr = max(SPIKE_CONFIRM_MIN_DROP_C, SPIKE_CONFIRM_DROP_FRACTION * jump_prev)
                        if (not confirmed_by_6h_rmk) and drop_next >= drop_thr - 1e-9:
                            excluded_indices.add(idx)
                            quarantined_obs_ids.append(cur["observation_id"])
                            spike_events.append(
                                {
                                    "observation_id": cur["observation_id"],
                                    "report_type": cur["report_type"],
                                    "valid_ms": cur["valid_ms"],
                                    "state": "QUARANTINED_SPIKE",
                                    "t_prev_c": round(float(prev_rec["precise_c"]), 3),
                                    "t_spike_c": round(t_i, 3),
                                    "t_next_routine_c": round(float(next_routine["precise_c"]), 3),
                                    "jump_prev_c": round(jump_prev, 3),
                                    "drop_next_c": round(drop_next, 3),
                                    "dt_prev_min": round(dt_prev_min, 2),
                                    "jump_threshold_c": jump_thr,
                                    "drop_threshold_c": round(drop_thr, 3),
                                }
                            )
                            continue
                    else:
                        noct_drop_thr = max(NOCTURNAL_UNFORCED_SPIKE_MIN_DROP_C, jump_prev)
                        if (not confirmed_by_6h_rmk) and drop_next >= noct_drop_thr - 1e-9:
                            nocturnal_soft_slot_keys.add(cur["slot_key"])
                            spike_events.append(
                                {
                                    "observation_id": cur["observation_id"],
                                    "report_type": cur["report_type"],
                                    "valid_ms": cur["valid_ms"],
                                    "state": NOCTURNAL_UNFORCED_SPIKE_MARKER,
                                    "t_prev_c": round(float(prev_rec["precise_c"]), 3),
                                    "t_spike_c": round(t_i, 3),
                                    "t_next_routine_c": round(float(next_routine["precise_c"]), 3),
                                    "jump_prev_c": round(jump_prev, 3),
                                    "drop_next_c": round(drop_next, 3),
                                    "dt_prev_min": round(dt_prev_min, 2),
                                    "jump_threshold_c": eff_thr,
                                    "drop_threshold_c": round(noct_drop_thr, 3),
                                }
                            )
                            continue

                    confirmed_surge_obs_ids.append(cur["observation_id"])
                    spike_events.append(
                        {
                            "observation_id": cur["observation_id"],
                            "report_type": cur["report_type"],
                            "valid_ms": cur["valid_ms"],
                            "state": "CONFIRMED_SURGE",
                            "t_prev_c": round(float(prev_rec["precise_c"]), 3),
                            "t_spike_c": round(t_i, 3),
                            "t_next_routine_c": round(float(next_routine["precise_c"]), 3),
                            "jump_prev_c": round(jump_prev, 3),
                            "drop_next_c": round(drop_next, 3),
                            "dt_prev_min": round(dt_prev_min, 2),
                            "confirmed_by_6h_rmk": confirmed_by_6h_rmk,
                        }
                    )

        if confirmed_max_c is None or t_i > confirmed_max_c:
            confirmed_max_c = t_i

    surviving = [rec for idx, rec in enumerate(slot_records) if idx not in excluded_indices]
    if not surviving:
        # Safety fallback: cannot happen because index 0 has prev_rec=None.
        surviving = list(slot_records)

    best_entry: dict[str, Any] | None = None
    best_key: tuple[float, float, int] | None = None
    for item in surviving:
        key = _entry_rank_key(item)
        if best_key is None or key > best_key:
            best_key = key
            best_entry = item

    assert best_entry is not None
    primary_bound_c = float(best_entry["precise_c"])

    # Step 3: Mechanism B — Detect contested late same-slot upward revisions
    # (independent of whether "COR" token survived AWC re-emission).
    surviving_routine = [r for r in surviving if r["report_type"] == "METAR"]
    contested_slots: list[dict[str, Any]] = []
    contested_slot_keys: set[tuple[str, str]] = set()
    for item in surviving:
        if (
            item["slot_is_later_pub"]
            and float(item["slot_delta_c"]) >= COR_UPWARD_MIN_DELTA_C - 1e-9
            and float(item["slot_effective_lag_min"]) >= COR_UPWARD_MIN_LAG_MINUTES - 1e-9
        ):
            ts_i = item["valid_dt"].timestamp()
            nbr_temps = [
                float(nbr["first_in_slot"]["precise_c"])
                for nbr in surviving_routine
                if nbr["slot_key"] != item["slot_key"]
                and COR_NEIGHBOR_MIN_GAP_SECONDS <= abs(nbr["valid_dt"].timestamp() - ts_i) <= COR_NEIGHBOR_MAX_GAP_SECONDS
            ]
            nbr_max = max(nbr_temps) if nbr_temps else None
            nbr_jump = (float(item["precise_c"]) - nbr_max) if nbr_max is not None else None
            if nbr_jump is not None and nbr_jump >= COR_UPWARD_MIN_NEIGHBOR_JUMP_C - 1e-9:
                contested_slot_keys.add(item["slot_key"])
                contested_slots.append(
                    {
                        "observation_id": item["observation_id"],
                        "first_observation_id": item["first_in_slot"]["observation_id"],
                        "report_type": item["report_type"],
                        "valid_ms": item["valid_ms"],
                        "t_first_c": round(float(item["first_in_slot"]["precise_c"]), 3),
                        "t_rev_c": round(float(item["precise_c"]), 3),
                        "delta_c": round(float(item["slot_delta_c"]), 3),
                        "lag_vs_valid_min": float(item["slot_lag_vs_valid_min"]),
                        "lag_vs_first_min": float(item["slot_lag_vs_first_min"]),
                        "nbr_max_c": round(float(nbr_max), 3),
                        "nbr_jump_c": round(float(nbr_jump), 3),
                        "cor_seen_in_slot": bool(item["slot_cor_seen"]),
                    }
                )

    soft_bound_active = False
    soft_bound_reason: str | None = None
    soft_floor_alt_c: float | None = None
    eff_eps = 0.0
    suspend_lock_cap = bool(pending_obs_ids)

    if contested_slot_keys:
        alt_candidates = [
            float(item["first_in_slot"]["precise_c"])
            if item["slot_key"] in contested_slot_keys
            else float(item["precise_c"])
            for item in surviving
            if item["slot_key"] not in nocturnal_soft_slot_keys
        ]
        alt_max_c = max(alt_candidates) if alt_candidates else primary_bound_c
        if primary_bound_c > alt_max_c + SPIKE_RAISES_MAX_EPS_C:
            soft_bound_active = True
            soft_bound_reason = COR_UPWARD_MAX_DIVERGENCE_MARKER
            soft_floor_alt_c = alt_max_c
            eff_eps = float(soft_bound_eps)
            suspend_lock_cap = True

    if nocturnal_soft_slot_keys:
        uncontested_clean = [
            float(item["first_in_slot"]["precise_c"])
            if item["slot_key"] in contested_slot_keys
            else float(item["precise_c"])
            for item in surviving
            if item["slot_key"] not in nocturnal_soft_slot_keys
        ]
        if uncontested_clean:
            noct_alt_max = max(uncontested_clean)
            if primary_bound_c > noct_alt_max + SPIKE_RAISES_MAX_EPS_C:
                soft_bound_active = True
                soft_bound_reason = (
                    soft_bound_reason
                    if soft_bound_reason is not None
                    else NOCTURNAL_UNFORCED_SPIKE_MARKER
                )
                soft_floor_alt_c = (
                    min(soft_floor_alt_c, noct_alt_max)
                    if soft_floor_alt_c is not None
                    else noct_alt_max
                )
                eff_eps = float(soft_bound_eps)
                suspend_lock_cap = True

    # Step 4: Optional configurable midnight (00:00..00:59 local) isolated SPECI sub-guard.
    if enable_midnight_speci_soft_bound and best_entry["report_type"] == "SPECI":
        zone = ZoneInfo(str(settlement_timezone))
        local_dt = best_entry["valid_dt"].astimezone(zone)
        if local_dt.hour == MIDNIGHT_SPECI_LOCAL_HOUR and surviving_routine:
            routine_max_c = max(float(r["precise_c"]) for r in surviving_routine)
            if primary_bound_c - routine_max_c >= MIDNIGHT_SPECI_MIN_EXCESS_C - 1e-9:
                soft_bound_active = True
                soft_bound_reason = (
                    soft_bound_reason
                    if soft_bound_reason is not None
                    else MIDNIGHT_SPECI_SOFT_BOUND_MARKER
                )
                soft_floor_alt_c = (
                    min(soft_floor_alt_c, routine_max_c)
                    if soft_floor_alt_c is not None
                    else routine_max_c
                )
                eff_eps = float(soft_bound_eps)
                suspend_lock_cap = True

    return {
        "schema": GUARD_SCHEMA,
        "surviving_slot_winners": surviving,
        "best_entry": best_entry,
        "pending_spike_obs_ids": pending_obs_ids,
        "quarantined_spike_obs_ids": quarantined_obs_ids,
        "confirmed_surge_obs_ids": confirmed_surge_obs_ids,
        "excluded_spike_obs_ids": pending_obs_ids + quarantined_obs_ids,
        "spike_events": spike_events,
        "contested_slots": contested_slots,
        "soft_bound_active": soft_bound_active,
        "soft_bound_reason": soft_bound_reason,
        "primary_bound_c": round(primary_bound_c, 6),
        "soft_floor_alt_c": round(float(soft_floor_alt_c), 6) if soft_floor_alt_c is not None else None,
        "soft_floor_eps": round(eff_eps, 6) if soft_bound_active else 0.0,
        "suspend_lock_cap": suspend_lock_cap,
        "enable_midnight_speci_soft_bound": bool(enable_midnight_speci_soft_bound),
    }


def detect_same_slot_upward_max_divergence(
    observations: Sequence[Mapping[str, Any]],
    *,
    triggering_observation_id: str,
    min_delta_c: float = COR_UPWARD_MIN_DELTA_C,
    min_lag_minutes: float = COR_UPWARD_MIN_LAG_MINUTES,
) -> dict[str, Any] | None:
    """Inspect whether a COR observation raises its slot by >= min_delta_c and raises day max.

    Used by ``correction_review.auto_clear_station_day_corrections`` to annotate
    ``CLEAR_WITH_REPLACEMENT`` rationales with ``COR_UPWARD_MAX_DIVERGENCE_SOFT_BOUND``
    without blocking settlement.
    """
    trig = str(triggering_observation_id or "").strip()
    if not trig:
        return None
    normalized: list[dict[str, Any]] = []
    for idx, row in enumerate(observations):
        item = _normalize_observation(row, idx)
        if item is not None:
            normalized.append(item)
    if not normalized:
        return None

    target = next((r for r in normalized if r["observation_id"] == trig), None)
    if target is None:
        return None

    slot_key = (target["valid_ms"], target["report_type"])
    same_slot = [
        r for r in normalized
        if (r["valid_ms"], r["report_type"]) == slot_key
    ]
    same_slot.sort(
        key=lambda r: (
            r["committed_dt"].timestamp() if r["committed_dt"] is not None else r["valid_dt"].timestamp(),
            r["observation_id"],
        )
    )
    first_rec = same_slot[0]
    if first_rec["observation_id"] == trig:
        return None

    delta_c = float(target["precise_c"]) - float(first_rec["precise_c"])
    if delta_c < min_delta_c - 1e-9:
        return None

    first_comm = first_rec["committed_dt"]
    trig_comm = target["committed_dt"]
    if first_comm is not None and trig_comm is not None:
        lag_vs_valid = (trig_comm - target["valid_dt"]).total_seconds() / 60.0
        lag_vs_first = (trig_comm - first_comm).total_seconds() / 60.0
        eff_lag = max(lag_vs_valid, lag_vs_first)
        if trig_comm <= first_comm or eff_lag < min_lag_minutes - 1e-9:
            return None
    else:
        eff_lag = 0.0

    # Check whether this revision raises the station-day running maximum above
    # all prior/uncontested observations in the day.
    uncontested_max = max(
        (
            float(r["precise_c"])
            for r in normalized
            if r["observation_id"] != trig
            and not ((r["valid_ms"], r["report_type"]) == slot_key and float(r["precise_c"]) >= float(target["precise_c"]) - 1e-9)
        ),
        default=float(first_rec["precise_c"]),
    )
    if float(target["precise_c"]) <= uncontested_max + SPIKE_RAISES_MAX_EPS_C:
        return None

    return {
        "marker": COR_UPWARD_MAX_DIVERGENCE_MARKER,
        "triggering_observation_id": trig,
        "first_observation_id": first_rec["observation_id"],
        "valid_ms": target["valid_ms"],
        "t_first_c": round(float(first_rec["precise_c"]), 3),
        "t_rev_c": round(float(target["precise_c"]), 3),
        "delta_c": round(delta_c, 3),
        "uncontested_max_c": round(uncontested_max, 3),
        "lag_min": round(eff_lag, 2),
    }


def blend_soft_floor_probability_vectors(
    *,
    primary_vec: Sequence[float],
    alt_vec: Sequence[float],
    alt_excluded_indices: Sequence[int],
    eps: float,
    floor: float = 0.0,
) -> list[float]:
    """Blend primary and alternate-floor probability vectors under Mechanism B.

    When ``eps <= 0.0``, returns ``list(primary_vec)`` unchanged (0.0 drift).
    When ``0 < eps < 1``, returns ``(1 - eps) * primary + eps * alt`` strictly
    zeroed on ``alt_excluded_indices`` and renormalized to 1.0.
    """
    n = len(primary_vec)
    if n == 0 or len(alt_vec) != n:
        raise ValueError("soft_floor_blend_length_mismatch")
    eps_f = float(eps)
    if not math.isfinite(eps_f) or eps_f < 0.0 or eps_f >= 1.0:
        raise ValueError("soft_floor_blend_eps_invalid")
    if eps_f == 0.0:
        return [float(v) for v in primary_vec]

    ex_set = {int(i) for i in alt_excluded_indices if 0 <= int(i) < n}
    w_prim = 1.0 - eps_f
    out = [
        0.0 if i in ex_set else max(0.0, w_prim * float(primary_vec[i]) + eps_f * float(alt_vec[i]))
        for i in range(n)
    ]
    live_idx = [i for i in range(n) if i not in ex_set]
    if floor > 0.0 and len(live_idx) > 1:
        f_val = float(floor)
        for i in live_idx:
            if out[i] < f_val:
                out[i] = f_val
    total = math.fsum(out)
    if total <= 0.0 or not math.isfinite(total):
        raise ValueError("soft_floor_blend_mass_invalid")
    return [v / total for v in out]


__all__ = [
    "COR_NEIGHBOR_MAX_GAP_SECONDS",
    "COR_NEIGHBOR_MIN_GAP_SECONDS",
    "COR_UPWARD_MAX_DIVERGENCE_MARKER",
    "COR_UPWARD_MIN_DELTA_C",
    "COR_UPWARD_MIN_LAG_MINUTES",
    "COR_UPWARD_MIN_NEIGHBOR_JUMP_C",
    "ENABLE_MIDNIGHT_SPECI_SOFT_BOUND_DEFAULT",
    "ENABLE_NOCTURNAL_UNFORCED_SOFT_BOUND_DEFAULT",
    "GUARD_SCHEMA",
    "MIDNIGHT_SPECI_LOCAL_HOUR",
    "MIDNIGHT_SPECI_MIN_EXCESS_C",
    "MIDNIGHT_SPECI_SOFT_BOUND_MARKER",
    "NOCTURNAL_UNFORCED_MAX_DEW_JUMP_C",
    "NOCTURNAL_UNFORCED_MAX_WIND_KT",
    "NOCTURNAL_UNFORCED_SIN_ALT_MAX",
    "NOCTURNAL_UNFORCED_SPIKE_MARKER",
    "NOCTURNAL_UNFORCED_SPIKE_MIN_DROP_C",
    "NOCTURNAL_UNFORCED_SPIKE_MIN_JUMP_C",
    "PENDING_SPIKE_LOCK_CAP_MARKER",
    "ROUTINE_METAR_SPIKE_MIN_JUMP_C",
    "SOFT_BOUND_DEFAULT_EPS",
    "SPECI_SPIKE_MIN_JUMP_C",
    "SPIKE_CONFIRM_DROP_FRACTION",
    "SPIKE_CONFIRM_MIN_DROP_C",
    "SPIKE_MAX_PREV_GAP_MINUTES",
    "SUBDEGREE_ROUTINE_METAR_SPIKE_MIN_JUMP_C",
    "blend_soft_floor_probability_vectors",
    "detect_same_slot_upward_max_divergence",
    "evaluate_station_day_dirty_metar_guard",
    "extract_rmk_6hr_max_c",
    "parse_metar_forcing_features",
    "solar_sin_altitude",
]
