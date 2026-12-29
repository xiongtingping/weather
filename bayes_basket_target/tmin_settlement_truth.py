"""Pure-domain Charter-276 Daily Minimum Temperature (`T_min`) settlement truth & causal cold-spike guard.

Implements the exact Polymarket `Lowest temperature in [City]` resolution contract across all
admissible fleet ICAO stations (`1°C` whole-degree Celsius and `2°F` whole-degree Fahrenheit):
  1. Routine METAR filter: reports whose normalized text starts with `SPECI` do NOT count.
  2. Qualifying reading: `RMK Tsnnnsnnn` tenths of a degree Celsius when present and consistent,
     else body `TT/DD` whole-degree Celsius (`M` prefix negative); reports carrying neither are ignored.
  3. Unit conversion & positive half-up rounding (`floor(x + 0.5)`):
     - Celsius markets: `round_half_up_int(t_c)` (e.g. `16.5°C -> 17°C`, `-1.7°C -> -2°C`, `-8.5°C -> -8°C`).
     - Fahrenheit markets: `round_half_up_int(t_c * 9/5 + 32)` (e.g. `18.3°C -> 64.94°F -> 65°F`,
       `-22.5°C -> -8.5°F -> -8°F`).
  4. Mirror 0-DOF causal cold-needle-spike quarantine (`evaluate_tmin_cold_spike_guard`):
     An isolated single-report drop `<= -5.0°C` (whole-degree) or `<= -8.0°C` (sub-degree ASOS)
     within 65 minutes of the prior routine report that lowers the running minimum is placed in
     `PENDING_COLD_SPIKE_CONFIRMATION` until the next routine METAR (`>60s` later) either confirms
     it via WMO/ASOS 6-hour minimum remark `RMK 2snnn` (`<= T_spike + 0.5°C`) / persistence, or
     quarantines it on bounce `>= max(2.0°C, 0.60 * drop_mag)`.

Zero database writes, zero network I/O, zero touches on live `T_max` production modules.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
import re
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from .metar_precision import (
    REMARK_RESOLUTION_C,
    WHOLE_DEGREE_RESOLUTION_C,
    normalize_report_text,
    remark_temperature_c,
)

TMIN_TRUTH_SCHEMA = "charter276_daily_tmin_settlement_truth_v1"

ROUTINE_COLD_SPIKE_DROP_C: float = 5.0
SUBDEGREE_COLD_SPIKE_DROP_C: float = 8.0
COLD_SPIKE_MAX_PREV_GAP_MINUTES: float = 65.0
COLD_SPIKE_MIN_SEP_SECONDS: float = 60.0
COLD_SPIKE_BOUNCE_MIN_C: float = 2.0
COLD_SPIKE_BOUNCE_FRAC: float = 0.60

_BODY_TEMP_RE = re.compile(r"^(?P<temp>M?\d{2}|//)/(?P<dew>M?\d{2}|//)$")
_BODY_STOP_TOKENS = frozenset({"RMK", "TREND", "BECMG", "TEMPO", "NOSIG", "PROB30", "PROB40"})
_RMK_6HR_MIN_RE = re.compile(r"\b2(?P<sign>[01])(?P<tenths>\d{3})\b")
_HALF_UP_EPS = 1e-11


def round_half_up_int(value: float) -> int:
    """Contract-exact rounding to nearest integer with `.5` rounded toward `+infinity`.

    Verified against official Polymarket contract worked examples:
      13.9 -> 14, 17.4 -> 17, 16.5 -> 17, -1.7 -> -2, -8.5 -> -8.
    """
    return int(math.floor(float(value) + 0.5 + _HALF_UP_EPS))


def celsius_to_settled_integer(temp_c: float, unit: str) -> int:
    """Convert a single qualifying observation's Celsius value to its settled integer degree (`C` or `F`)."""
    u = str(unit or "C").strip().upper()
    if u == "F":
        return round_half_up_int(float(temp_c) * 9.0 / 5.0 + 32.0)
    if u == "C":
        return round_half_up_int(float(temp_c))
    raise ValueError(f"unsupported_settlement_unit:{unit}")


def is_routine_metar_report(raw_text: str, report_type: str | None = None) -> bool:
    """Charter 276 routine report predicate: lines starting with `SPECI` (or typed `SPECI`) are excluded."""
    if report_type and str(report_type).strip().upper() == "SPECI":
        return False
    norm = normalize_report_text(raw_text)
    if not norm:
        return bool(report_type and str(report_type).strip().upper() == "METAR")
    first_tok = norm.split(" ", 1)[0].upper()
    return first_tok != "SPECI"


def extract_body_whole_temp_c(raw_text: str) -> float | None:
    """Parse whole-degree Celsius body group `TT/DD` (`M` = minus), ignoring remarks/trends."""
    norm = normalize_report_text(raw_text)
    if not norm:
        return None
    tokens = norm.split()
    stop_idx = next((i for i, tok in enumerate(tokens) if tok in _BODY_STOP_TOKENS), len(tokens))
    for tok in tokens[:stop_idx]:
        m = _BODY_TEMP_RE.match(tok)
        if m is not None:
            t_str = m.group("temp")
            if t_str == "//":
                return None
            if t_str.startswith("M") and t_str[1:].isdigit():
                return -float(int(t_str[1:]))
            if t_str.isdigit():
                return float(int(t_str))
            return None
    return None


def extract_rmk_6hr_min_c(raw_text: str) -> float | None:
    """Extract WMO/ASOS 6-hour minimum temperature remark `2snnn` in tenths of `°C`."""
    norm = normalize_report_text(raw_text)
    if " RMK " not in norm:
        return None
    rmk = norm.split(" RMK ", 1)[1]
    m = _RMK_6HR_MIN_RE.search(rmk)
    if m is None:
        return None
    val = int(m.group("tenths")) / 10.0
    return -val if m.group("sign") == "1" else val


def qualifying_observation_temperature_c(
    raw_text: str,
    *,
    fallback_temp_c: float | None = None,
) -> tuple[float, float] | None:
    """Return `(qualifying_temp_c, resolution_c)` per Polymarket METAR contract, or None if missing."""
    body_c = extract_body_whole_temp_c(raw_text)
    rmk_c = remark_temperature_c(raw_text)
    if rmk_c is not None:
        if body_c is None or abs(rmk_c - body_c) <= 0.6 + 1e-9:
            return float(rmk_c), REMARK_RESOLUTION_C
    if body_c is not None:
        return float(body_c), WHOLE_DEGREE_RESOLUTION_C
    if fallback_temp_c is not None and math.isfinite(float(fallback_temp_c)):
        return float(fallback_temp_c), WHOLE_DEGREE_RESOLUTION_C
    return None


@dataclass(frozen=True)
class QualifyingTminReport:
    valid_utc: datetime
    local_hour: float
    temp_c: float
    resolution_c: float
    settled_int: int
    raw_text: str


def evaluate_tmin_cold_spike_guard(
    reports: Sequence[QualifyingTminReport],
) -> dict[str, Any]:
    """Two-stage causal quarantine for unphysical single-frame negative cold spikes (0 fitted DOF)."""
    if not reports:
        return {
            "surviving_reports": [],
            "quarantined_indices": [],
            "pending_spike_index": None,
        }
    quarantined: set[int] = set()
    pending_idx: int | None = None
    pending_drop: float = 0.0
    running_min_c = math.inf

    for idx, rep in enumerate(reports):
        # First resolve any pending cold spike if a subsequent routine report > 60s later arrived
        if pending_idx is not None:
            p_rep = reports[pending_idx]
            dt_sec = (rep.valid_utc - p_rep.valid_utc).total_seconds()
            if dt_sec >= COLD_SPIKE_MIN_SEP_SECONDS:
                rmk_min6 = extract_rmk_6hr_min_c(rep.raw_text)
                confirmed_by_rmk = rmk_min6 is not None and rmk_min6 <= p_rep.temp_c + 0.5
                req_bounce = max(COLD_SPIKE_BOUNCE_MIN_C, COLD_SPIKE_BOUNCE_FRAC * pending_drop)
                if not confirmed_by_rmk and (rep.temp_c - p_rep.temp_c) >= req_bounce:
                    quarantined.add(pending_idx)
                else:
                    running_min_c = min(running_min_c, p_rep.temp_c)
                pending_idx = None
                pending_drop = 0.0

        # Check if current report itself is an isolated sudden cold needle spike
        prev_valid = next((reports[j] for j in range(idx - 1, -1, -1) if j not in quarantined and j != pending_idx), None)
        if prev_valid is not None and rep.temp_c < running_min_c - 0.05:
            gap_min = (rep.valid_utc - prev_valid.valid_utc).total_seconds() / 60.0
            drop_c = prev_valid.temp_c - rep.temp_c
            thresh = (
                SUBDEGREE_COLD_SPIKE_DROP_C
                if rep.resolution_c <= REMARK_RESOLUTION_C + 1e-6
                else ROUTINE_COLD_SPIKE_DROP_C
            )
            if 0.0 < gap_min <= COLD_SPIKE_MAX_PREV_GAP_MINUTES and drop_c >= thresh:
                pending_idx = idx
                pending_drop = drop_c
                continue

        running_min_c = min(running_min_c, rep.temp_c)

    surviving = [
        rep for i, rep in enumerate(reports)
        if i not in quarantined and i != pending_idx
    ]
    return {
        "surviving_reports": surviving,
        "quarantined_indices": sorted(quarantined),
        "pending_spike_index": pending_idx,
    }


def parse_polymarket_temp_bucket_bounds_c(label: str) -> tuple[float, float, str] | None:
    """Parse a live Polymarket `Lowest/Highest temperature` bucket label into exact Celsius `(lo_c, hi_c, unit)`.

    Under positive half-up rounding `floor(x + 0.5)`:
      - Celsius integer `k°C` settles on `[k - 0.5, k + 0.5)` °C;
        `k°C or below` settles on `(-inf, k + 0.5)` °C;
        `k°C or higher` settles on `[k - 0.5, +inf)` °C.
      - Fahrenheit range `a°F to b°F` settles on `[a - 0.5, b + 0.5)` °F converted via `(F - 32) * 5/9`;
        `b°F or below` settles on `(-inf, b + 0.5)` °F;
        `a°F or higher` settles on `[a - 0.5, +inf)` °F.
    """
    s = " ".join(str(label or "").strip().split())
    if not s:
        return None

    def _f2c(deg_f: float) -> float:
        return (deg_f - 32.0) * 5.0 / 9.0

    m_le = re.match(r"^(?P<hi>-?\d+)\s*°(?P<u>[CF])\s+or\s+(?:below|lower)$", s, re.IGNORECASE)
    if m_le:
        hi_i = int(m_le.group("hi"))
        u = m_le.group("u").upper()
        hi_c = (hi_i + 0.5) if u == "C" else _f2c(hi_i + 0.5)
        return (-math.inf, hi_c, u)

    m_ge = re.match(r"^(?P<lo>-?\d+)\s*°(?P<u>[CF])\s+or\s+(?:higher|above)$", s, re.IGNORECASE)
    if m_ge:
        lo_i = int(m_ge.group("lo"))
        u = m_ge.group("u").upper()
        lo_c = (lo_i - 0.5) if u == "C" else _f2c(lo_i - 0.5)
        return (lo_c, math.inf, u)

    m_rng = re.match(
        r"^(?P<lo>-?\d+)\s*°?[CF]?\s*(?:to|–|-)\s*(?P<hi>-?\d+)\s*°(?P<u>[CF])$",
        s,
        re.IGNORECASE,
    )
    if m_rng:
        lo_i, hi_i = int(m_rng.group("lo")), int(m_rng.group("hi"))
        u = m_rng.group("u").upper()
        if lo_i > hi_i:
            lo_i, hi_i = hi_i, lo_i
        lo_c = (lo_i - 0.5) if u == "C" else _f2c(lo_i - 0.5)
        hi_c = (hi_i + 0.5) if u == "C" else _f2c(hi_i + 0.5)
        return (lo_c, hi_c, u)

    m_eq = re.match(r"^(?P<v>-?\d+)\s*°(?P<u>[CF])$", s, re.IGNORECASE)
    if m_eq:
        v_i = int(m_eq.group("v"))
        u = m_eq.group("u").upper()
        lo_c = (v_i - 0.5) if u == "C" else _f2c(v_i - 0.5)
        hi_c = (v_i + 0.5) if u == "C" else _f2c(v_i + 0.5)
        return (lo_c, hi_c, u)

    return None


def match_polymarket_bucket_label(settled_int: int, bucket_labels: Sequence[str]) -> str | None:
    """Map settled integer temperature (`C` or `F`) to the winning Polymarket `groupItemTitle`."""
    for label in bucket_labels:
        s = str(label).strip()
        # e.g. "2°C or below", "33°F or below", "-5°C or below"
        m_le = re.match(r"^(?P<hi>-?\d+)\s*°[CF]\s+or\s+(?:below|lower)$", s, re.IGNORECASE)
        if m_le and settled_int <= int(m_le.group("hi")):
            return s
        # e.g. "12°C or higher", "52°F or higher", "12°C or above"
        m_ge = re.match(r"^(?P<lo>-?\d+)\s*°[CF]\s+or\s+(?:higher|above)$", s, re.IGNORECASE)
        if m_ge and settled_int >= int(m_ge.group("lo")):
            return s
        # e.g. "34°F to 35°F", "34-35°F"
        m_rng = re.match(r"^(?P<lo>-?\d+)\s*°?[CF]?\s*(?:to|–|-)\s*(?P<hi>-?\d+)\s*°[CF]$", s, re.IGNORECASE)
        if m_rng and int(m_rng.group("lo")) <= settled_int <= int(m_rng.group("hi")):
            return s
        # e.g. "3°C", "-2°C"
        m_eq = re.match(r"^(?P<v>-?\d+)\s*°[CF]$", s, re.IGNORECASE)
        if m_eq and settled_int == int(m_eq.group("v")):
            return s
    return None


def compute_station_day_tmin_summary(
    raw_observations: Sequence[Mapping[str, Any]],
    *,
    settlement_timezone: str,
    settlement_unit: str,
    apply_cold_spike_guard: bool = False,
) -> dict[str, Any] | None:
    """Compute Charter-276 daily `T_min` summary and bimodal AM/PM breakdown for one station-day."""
    tz = ZoneInfo(settlement_timezone)
    qualifying: list[QualifyingTminReport] = []
    for row in raw_observations:
        raw_text = str(row.get("raw_text") or "")
        rep_type = row.get("report_type")
        if not is_routine_metar_report(raw_text, rep_type):
            continue
        ts_raw = row.get("valid_utc") or row.get("valid_at")
        if not ts_raw:
            continue
        dt = datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00")).astimezone(timezone.utc)
        q = qualifying_observation_temperature_c(raw_text, fallback_temp_c=row.get("tmp_c"))
        if q is None:
            continue
        temp_c, res_c = q
        loc_dt = dt.astimezone(tz)
        loc_h = loc_dt.hour + loc_dt.minute / 60.0
        qualifying.append(
            QualifyingTminReport(
                valid_utc=dt,
                local_hour=loc_h,
                temp_c=temp_c,
                resolution_c=res_c,
                settled_int=celsius_to_settled_integer(temp_c, settlement_unit),
                raw_text=raw_text,
            )
        )

    if not qualifying:
        return None
    qualifying.sort(key=lambda r: r.valid_utc)

    quarantined_count = 0
    active_reports = qualifying
    if apply_cold_spike_guard:
        guard_out = evaluate_tmin_cold_spike_guard(qualifying)
        quarantined_count = len(guard_out["quarantined_indices"])
        if guard_out["surviving_reports"]:
            active_reports = guard_out["surviving_reports"]

    winner = min(active_reports, key=lambda r: (r.temp_c, r.valid_utc))
    settled_min_int = min(r.settled_int for r in active_reports)

    am_reps = [r for r in active_reports if r.local_hour < 12.0]
    pm_reps = [r for r in active_reports if r.local_hour >= 12.0]
    morning_10h_reps = [r for r in active_reports if r.local_hour < 10.0]

    am_min_c = min((r.temp_c for r in am_reps), default=None)
    pm_min_c = min((r.temp_c for r in pm_reps), default=None)
    am_min_int = min((r.settled_int for r in am_reps), default=None)
    pm_min_int = min((r.settled_int for r in pm_reps), default=None)
    m10_min_int = min((r.settled_int for r in morning_10h_reps), default=None)

    if am_min_int is not None and pm_min_int is not None:
        if pm_min_int < am_min_int:
            win_window = "PM_EVENING"
        elif am_min_int < pm_min_int:
            win_window = "AM_MORNING"
        else:
            win_window = "TIE_AM_PM"
    elif am_min_int is not None:
        win_window = "AM_MORNING"
    else:
        win_window = "PM_EVENING"

    overturned_after_10h = bool(m10_min_int is not None and settled_min_int < m10_min_int)
    overturn_drop_int = int(m10_min_int - settled_min_int) if overturned_after_10h and m10_min_int is not None else 0

    return {
        "official_tmin_c": round(winner.temp_c, 2),
        "settled_tmin_int": int(settled_min_int),
        "winner_local_hour": round(winner.local_hour, 2),
        "winner_resolution_c": winner.resolution_c,
        "report_count": len(active_reports),
        "quarantined_cold_spikes": quarantined_count,
        "am_min_c": am_min_c,
        "pm_min_c": pm_min_c,
        "am_min_int": am_min_int,
        "pm_min_int": pm_min_int,
        "win_window": win_window,
        "overturned_after_10h": overturned_after_10h,
        "overturn_drop_int": overturn_drop_int,
    }
