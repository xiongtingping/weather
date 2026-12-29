"""Charter 201: the deterministic-forecast feature family.

User ruling 2026-09-23: 「区分 metar 和区域模型，metar 是观测，区域模型是预测，把
区域模型改为特征，不一定只进 p1 阶段，根据区域模型的 run 和发布时间，全部采集，谁新
就用谁……但是和全球成员模型区分开」.  So there are two kinds of evidence and they
never share a slot:

* **Observation** -- METAR/ASOS and the settlement truth: P1's hard floor and
  its observation likelihood, as before.
* **Deterministic forecast** -- regional, high-resolution and AI single-member
  runs.  Never ensemble members: not registered in
  ``calibration_native_ensemble_system``, no fusion weight, no seat.  Each is
  a *feature*: P1 reads two covariates off it (charter 150, pairs frozen in
  ``regional_features.P1_FEATURE_PAIRS``); P0 reads a station-level centre
  correction off it (step 2 records it as a shadow, step 3 serves the pairs
  that clear the gate or a ruling).

This module is the family's register and its one as-of read.  Capture lives
in ``regional_point_lane`` (one table, ``calibration_regional_point_run``,
one row = one run of one source for one station-day, the curve kept on valid
instants); every source's run is captured when current for every listed
target day it reaches (D-1 .. D+2), and ``feature_at`` hands a decision the
newest run knowable at its clock that covers the day's afternoon -- 「谁新就用
谁」, and never an older one than it could already read.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from .regional_point_lane import SYSTEM_IDS, runs_for

# The family: product key -> what it is.  ``relay`` sources reach us through
# the Open-Meteo aggregator (knowable = our fetch time; quota-charged);
# ``domain`` sources are captured only at the stations inside the model's
# own domain (their archive modules' rosters), ``global`` ones at every
# roster station with coordinates.
FAMILY: Mapping[str, Mapping[str, Any]] = {
    "HRRR": {"publisher": "NOAA/NCEP", "relay": False, "coverage": "domain", "step_hours": 1},
    "NBM": {"publisher": "NOAA/NCEP", "relay": False, "coverage": "domain", "step_hours": 1},
    "ICON_EU": {"publisher": "DWD", "relay": False, "coverage": "domain", "step_hours": 1},
    "MSM": {"publisher": "JMA (RISH mirror)", "relay": False, "coverage": "domain", "step_hours": 1},
    "CMA": {"publisher": "CMA", "relay": True, "coverage": "global", "step_hours": 1},
    "AIFS": {"publisher": "ECMWF", "relay": False, "coverage": "global", "step_hours": 6},
    "IFS9KM": {"publisher": "ECMWF", "relay": True, "coverage": "global", "step_hours": 1},
    "UKMO10": {"publisher": "Met Office", "relay": True, "coverage": "global", "step_hours": 1},
    # Charter 267 (二): native deterministic global runs captured for the
    # listing-time forecast F (``listing_forecast_f``).  ``p0_feature`` False:
    # captured by this family's lane, never read by the P0 feature, its gate or
    # its shadow (charter 201's readers take ``FAMILY_SYSTEM_IDS``).
    "IFS_HRES": {"publisher": "ECMWF", "relay": False, "coverage": "global", "step_hours": 3, "p0_feature": False},
    "GFS": {"publisher": "NOAA/NCEP", "relay": False, "coverage": "global", "step_hours": 3, "p0_feature": False},
    "AIGFS": {"publisher": "NOAA/NCEP", "relay": False, "coverage": "global", "step_hours": 6, "p0_feature": False},
    "GDPS": {"publisher": "ECCC", "relay": False, "coverage": "global", "step_hours": 3, "p0_feature": False},
    # Charter 267 补记二 (user 「接」, 10-11): closer to the cluster's ten models.
    "ICON_GLOBAL": {"publisher": "DWD", "relay": False, "coverage": "global", "step_hours": 3, "p0_feature": False},
    "ARPEGE": {"publisher": "Meteo-France", "relay": False, "coverage": "global", "step_hours": 3, "p0_feature": False},
    # 补记三: GFS at every hour -- the daily-maximum research arm, not read by F yet.
    "GFS_HOURLY": {"publisher": "NOAA/NCEP", "relay": False, "coverage": "global", "step_hours": 1, "p0_feature": False},
    # 补记三: UKMO natively (backward period maxima: PT01H <=54h, PT03H >54h).
    "UKMO_GLOBAL": {
        "publisher": "Met Office", "relay": False, "coverage": "global",
        "step_hours": 3, "ukmo_hourly_last_step": 54, "p0_feature": False,
    },
    # 补记六 (user 「加」 10-12): GFS on its ~13 km flux grid, period maxima every
    # 3 h resetting at 6 h UTC boundaries (00/06/12/18Z) -- the GFS member of
    # the station-value F_v3 (``listing_forecast_f``).
    "GFS_SFLUX": {
        "publisher": "NOAA/NCEP", "relay": False, "coverage": "global",
        "step_hours": 3, "period_max_reset_hours": 6, "p0_feature": False,
    },
    # 2026-12-22: NOAA-OAR / Microsoft Aurora 0.25 deg IFS-initialized AI forecast.
    "AURO_IFS": {"publisher": "NOAA-OAR/Microsoft", "relay": False, "coverage": "global", "step_hours": 6, "p0_feature": False},
    # 2026-12-22: Google WeatherNext 3 res_0p05 station-head hourly T2m mean (~5 km).
    "WN3_0P05": {"publisher": "Google DeepMind", "relay": False, "coverage": "global", "step_hours": 1, "p0_feature": False},
}
PRODUCT_BY_SYSTEM = {SYSTEM_IDS[product]: product for product in FAMILY}
# Charter 201's P0 feature, gate and shadow read only these.
FAMILY_SYSTEM_IDS = frozenset(
    SYSTEM_IDS[product] for product, meta in FAMILY.items() if meta.get("p0_feature", True)
)
# Charter 267: the deterministic runs the listing-time forecast F reads.
# ARPEGE is captured but not read (补记三, user 「ARPEGE：移出」 10-11: on the
# same 440 station-days it cost F 3.6 hit points [-7.1, -0.2] and moved it no
# closer to the cluster's first YES).
F_SYSTEM_IDS = frozenset(
    SYSTEM_IDS[product] for product in ("AIFS", "IFS_HRES", "GFS", "AIGFS", "GDPS", "ICON_GLOBAL")
)
# Charter 267 补记六: the station-value F_v3 reads F's six, with the GFS member
# taken from the flux grid when that run is in hand (``GFS_SFLUX``).
F_V3_SYSTEM_IDS = F_SYSTEM_IDS | {SYSTEM_IDS["GFS_SFLUX"]}
# The local afternoon a day's maximum lives in (charter 95's peak window).
PEAK_START_HOUR, PEAK_END_HOUR = 11, 19


def global_roster(conn: sqlite3.Connection) -> list[tuple[str, float, float, str]]:
    """Every roster station with coordinates and a bound settlement timezone.

    The zone is the station's market timezone binding (AGENTS: timezones only
    from ``calibration_station_market_timezone_binding``): the registry's
    ``timezone_name`` is the seed pack's text and mislabels most stations
    ``America/New_York`` -- read until charter 267 (四), it cut every non-US
    station's local day five to thirteen hours off.  Fail-soft per station: a
    listed station without coordinates or without a binding is left out,
    never guessed -- the same rule as every capture lane that reads the roster.
    """

    from .station_registry import _COORDINATES  # noqa: PLC0415

    zones = {
        str(station).upper(): str(zone)
        for station, zone in conn.execute(
            "SELECT station_id, settlement_timezone FROM calibration_station_market_timezone_binding"
        )
    }
    return [
        (station, float(lat), float(lon), zones[station])
        for station, (lat, lon) in sorted(_COORDINATES.items())
        if station in zones
    ]


def product_roster(
    conn: sqlite3.Connection, product: str,
) -> list[tuple[str, float, float, str]]:
    """The stations a product is captured at."""

    if FAMILY[product]["coverage"] == "global":
        return global_roster(conn)
    if product in ("HRRR", "NBM"):
        from .noaa_conus_archive import CAPTURE_STATIONS as conus  # noqa: PLC0415

        return list(conus[product])
    if product == "ICON_EU":
        from .dwd_icon_eu_point_archive import CAPTURE_STATIONS as icon  # noqa: PLC0415

        return list(icon)
    if product == "MSM":
        from .jma_msm_archive import CAPTURE_STATIONS as msm  # noqa: PLC0415

        return list(msm)
    raise KeyError(product)


# Maximum span (hours) allowed when linearly interpolating local 00:00 across
# the previous-day and current-day grid steps of 3h/6h deterministic products.
_MIDNIGHT_INTERP_MAX_SPAN_SECONDS = 6.5 * 3600.0


def _parse_utc_stamp(stamp: Any) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=ZoneInfo("UTC"))
    return when.astimezone(ZoneInfo("UTC"))


def _parse_curve_utc(curve: Mapping[str, Any] | None) -> list[tuple[datetime, float]]:
    if not curve:
        return []
    pts: list[tuple[datetime, float]] = []
    for stamp, value in dict(curve).items():
        when = _parse_utc_stamp(stamp)
        if when is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        pts.append((when, number))
    pts.sort(key=lambda item: item[0])
    return pts


def _midnight_interp_c(
    in_day: Sequence[tuple[datetime, float]],
    before_day: Sequence[tuple[datetime, float]],
    start_utc: datetime,
) -> float | None:
    """Linearly interpolate temperature at ``start_utc`` (local 00:00) when a
    coarse 3h/6h grid straddles midnight without landing on it."""

    if not in_day or not before_day or in_day[0][0] <= start_utc:
        return None
    t0, v0 = before_day[-1]
    t1, v1 = in_day[0]
    if t0 >= start_utc or t1 <= start_utc:
        return None
    span = (t1 - t0).total_seconds()
    if span <= 0.0 or span > _MIDNIGHT_INTERP_MAX_SPAN_SECONDS:
        return None
    weight = (start_utc - t0).total_seconds() / span
    return v0 + weight * (v1 - v0)


def _period_max_start_utc(when: datetime, reset_hours: int) -> datetime:
    """Start of the backward-looking period-maximum window ending at ``when``.

    For NOAA GFS sflux ``TMAX:2 m`` (``reset_hours=6``), the accumulator resets
    at 00/06/12/18Z: a step landing on a 6 h boundary spans ``[when - 6h, when]``
    and an intermediate 3 h step spans ``[when - 3h, when]``.
    """

    when_utc = when.astimezone(timezone.utc)
    rem = when_utc.hour % int(reset_hours)
    span_hours = int(reset_hours) if rem == 0 else rem
    return when_utc - timedelta(hours=span_hours)


def period_point_in_local_day(
    when: datetime,
    start_utc: datetime,
    end_utc: datetime,
    period_reset_hours: int = 0,
    *,
    period_span_hours: float = 0.0,
) -> bool:
    """Whether ``when`` belongs to local day ``[start_utc, end_utc)``.

    Instantaneous products (``period_reset_hours <= 0`` and ``period_span_hours <= 0``)
    use ``start_utc <= when < end_utc``.
    Period-maximum products (e.g. GFS_SFLUX 6 h reset or UKMO_GLOBAL PT01H/PT03H
    backward windows) require the interval's midpoint to lie strictly after
    ``start_utc`` and at or before ``end_utc`` (``> 50%`` of the window inside the
    target local day), preventing previous-evening period maxima from bleeding into
    the next day's maximum while keeping the day's final ``end_utc`` period.
    """

    if float(period_span_hours) > 0.0:
        when_utc = when.astimezone(timezone.utc)
        mid = when_utc - timedelta(hours=0.5 * float(period_span_hours))
        return start_utc < mid <= end_utc
    if int(period_reset_hours) <= 0:
        return start_utc <= when < end_utc
    p_start = _period_max_start_utc(when, int(period_reset_hours))
    mid = p_start + (when - p_start) / 2
    return start_utc < mid <= end_utc


def _ukmo_point_span_hours(
    when: datetime,
    pts: Sequence[tuple[datetime, float]],
    idx: int,
    *,
    run_init_utc: datetime | str | None = None,
    hourly_last_step: int = 54,
) -> float:
    """Resolve backward window length (1 h vs 3 h) for one UKMO_GLOBAL valid timestamp."""

    when_utc = when.astimezone(timezone.utc)
    init_dt = _parse_utc_stamp(run_init_utc) if isinstance(run_init_utc, str) else (
        run_init_utc.astimezone(timezone.utc) if isinstance(run_init_utc, datetime) else None
    )
    if init_dt is not None:
        step_h = round((when_utc - init_dt).total_seconds() / 3600.0)
        return 1.0 if step_h <= int(hourly_last_step) else 3.0
    if when_utc.hour % 3 != 0:
        return 1.0
    if idx > 0 and (when_utc - pts[idx - 1][0].astimezone(timezone.utc)).total_seconds() <= 2.1 * 3600.0:
        return 1.0
    if idx + 1 < len(pts) and (pts[idx + 1][0].astimezone(timezone.utc) - when_utc).total_seconds() <= 2.1 * 3600.0:
        return 1.0
    return 3.0


def _filter_curve_in_local_day(
    pts: Sequence[tuple[datetime, float]],
    start_utc: datetime,
    end_utc: datetime,
    *,
    period_reset_hours: int = 0,
    ukmo_hourly_last_step: int = 0,
    run_init_utc: datetime | str | None = None,
) -> list[tuple[datetime, float]]:
    if int(ukmo_hourly_last_step) > 0:
        return [
            (when, val)
            for idx, (when, val) in enumerate(pts)
            if period_point_in_local_day(
                when,
                start_utc,
                end_utc,
                period_span_hours=_ukmo_point_span_hours(
                    when, pts, idx, run_init_utc=run_init_utc, hourly_last_step=int(ukmo_hourly_last_step),
                ),
            )
        ]
    reset_h = max(0, int(period_reset_hours))
    return [(when, val) for when, val in pts if period_point_in_local_day(when, start_utc, end_utc, reset_h)]


def day_maximum(
    curve: Mapping[str, Any], *, event_date: date, settlement_timezone: str,
    step_hours: int = 1, prev_curve: Mapping[str, Any] | None = None,
    period_reset_hours: int = 0, ukmo_hourly_last_step: int = 0,
    run_init_utc: datetime | str | None = None,
) -> tuple[float | None, bool]:
    """The curve's maximum over the local day, and whether it saw the afternoon.

    Complete = every valid instant the product publishes inside the local
    peak window (11:00-18:59) is on the curve -- all eight hours for an
    hourly product, every 6-hourly step that falls there for a 6-hourly one
    (at least one).  An incomplete day is never a maximum: "breakfast is not
    the day's high".

    For coarse 3h/6h instantaneous products on non-3h-multiple timezones (e.g.
    UTC+8 where local 00:00 is 16:00Z, straddled by 15:00Z and 18:00Z), linearly
    interpolate local 00:00 from ``curve`` / ``prev_curve`` and include it as a
    candidate maximum (user 2026-12-07).  Period-maximum products
    (``period_reset_hours > 0``) filter windows by midpoint-in-day and skip
    endpoint linear interpolation so previous-evening period maxima never bleed
    across midnight.
    """

    utc = ZoneInfo("UTC")
    zone = ZoneInfo(settlement_timezone)
    start = datetime.combine(event_date, datetime.min.time(), tzinfo=zone)
    end = start + timedelta(days=1)
    start_utc = start.astimezone(utc)
    end_utc = end.astimezone(utc)
    reset_h = max(0, int(period_reset_hours))
    ukmo_h_cut = max(0, int(ukmo_hourly_last_step))
    is_period_max = bool(reset_h > 0 or ukmo_h_cut > 0)

    pts = _parse_curve_utc(curve)
    in_day = _filter_curve_in_local_day(
        pts, start_utc, end_utc,
        period_reset_hours=reset_h,
        ukmo_hourly_last_step=ukmo_h_cut,
        run_init_utc=run_init_utc,
    )
    if not in_day:
        return None, False
    peak_start = start + timedelta(hours=PEAK_START_HOUR)
    peak_end = start + timedelta(hours=PEAK_END_HOUR)
    step = max(1, int(step_hours))
    wanted = []
    # Valid instants sit on whole UTC multiples of ``step`` (for step=1, this
    # aligns half-hour timezones such as Asia/Kolkata UTC+5:30 to whole UTC
    # hours inside [peak_start, peak_end) instead of requiring :30Z).
    cursor = peak_start.astimezone(utc).replace(minute=0, second=0, microsecond=0)
    while cursor.hour % step:
        cursor += timedelta(hours=1)
    while cursor < peak_end:
        if cursor >= peak_start:
            wanted.append(cursor)
        cursor += timedelta(hours=step)
    have = {when for when, _ in in_day}
    complete = bool(wanted) and all(w.astimezone(utc) in have for w in wanted)
    best = max(val for _, val in in_day)
    if complete and (not is_period_max) and int(step_hours) > 1 and in_day[0][0] > start_utc:
        before_day = [(when, val) for when, val in pts if when < start_utc]
        if prev_curve:
            before_day.extend((when, val) for when, val in _parse_curve_utc(prev_curve) if when < start_utc)
            before_day.sort(key=lambda item: item[0])
        v00 = _midnight_interp_c(in_day, before_day, start_utc)
        if v00 is not None and v00 > best:
            best = v00
    return best, complete


def feature_at(
    conn: sqlite3.Connection,
    *,
    station_id: str,
    event_date: str,
    as_of_utc: str,
    settlement_timezone: str,
    systems: Sequence[str] | None = None,
    rows: Sequence[Mapping[str, Any]] | None = None,
    prev_rows: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Per family source: the newest run knowable at ``as_of_utc`` whose curve
    covers the day's afternoon, and that run's local-day maximum.

    ``rows`` lets a caller that already read the station-day hand them in
    (one read per station-day, every decision resolving in memory);
    otherwise one ``runs_for`` read -- which applies charter 200's retired
    cells and evidence clocks.  Newest by run init: the set of knowable runs
    only grows with the clock, so the run a decision reads never goes back.

    User 2026-12-07 (midnight-peak fixes A + B):
    - (A) When the newest run initialized *after* local 00:00 (truncating the
      early-morning hours), splice in the truncated ``[00:00, first_valid)``
      segment from the newest prior run initialized at or before local 00:00.
    - (B) For coarse 3h/6h products whose grid skips local 00:00, pass the
      same run's previous-day curve so ``day_maximum`` can interpolate 00:00.
    """

    if rows is None:
        rows = runs_for(conn, station_id=station_id, event_date=event_date, as_of_utc=as_of_utc)
    wanted = set(systems) if systems is not None else set(FAMILY_SYSTEM_IDS)
    day = date.fromisoformat(str(event_date))
    utc = ZoneInfo("UTC")
    zone = ZoneInfo(settlement_timezone)
    start_utc = datetime.combine(day, datetime.min.time(), tzinfo=zone).astimezone(utc)
    end_utc = (datetime.combine(day, datetime.min.time(), tzinfo=zone) + timedelta(days=1)).astimezone(utc)

    ordered = sorted(
        (row for row in rows if str(row.get("knowable_at_utc") or "") <= str(as_of_utc)),
        key=lambda row: str(row["run_init_utc"]), reverse=True,
    )
    by_system: dict[str, list[Mapping[str, Any]]] = {}
    for row in ordered:
        system = str(row["ensemble_system_id"])
        if system in wanted and system in PRODUCT_BY_SYSTEM:
            by_system.setdefault(system, []).append(row)

    # Lazy-load previous-day runs only when at least one requested coarse-step
    # instantaneous product's grid skips local 00:00 (so UTC%step==0 stations
    # and period-maximum products pay zero extra IO).
    needs_prev = any(
        int(FAMILY[PRODUCT_BY_SYSTEM[sys_id]].get("period_max_reset_hours", 0)) == 0
        and int(FAMILY[PRODUCT_BY_SYSTEM[sys_id]].get("ukmo_hourly_last_step", 0)) == 0
        and int(FAMILY[PRODUCT_BY_SYSTEM[sys_id]]["step_hours"]) > 1
        and (start_utc.minute != 0 or start_utc.hour % int(FAMILY[PRODUCT_BY_SYSTEM[sys_id]]["step_hours"]) != 0)
        for sys_id in by_system
    )
    if prev_rows is None and needs_prev and conn is not None:
        prev_day = (day - timedelta(days=1)).isoformat()
        try:
            prev_rows = runs_for(conn, station_id=station_id, event_date=prev_day, as_of_utc=as_of_utc)
        except sqlite3.Error:
            prev_rows = ()
    prev_curve_by_key: dict[tuple[str, str], Mapping[str, Any]] = {}
    for prow in (prev_rows or ()):
        if str(prow.get("knowable_at_utc") or "") <= str(as_of_utc):
            key = (str(prow["ensemble_system_id"]), str(prow["run_init_utc"]))
            if key not in prev_curve_by_key:
                prev_curve_by_key[key] = prow["hourly_c"]

    out: dict[str, dict[str, Any]] = {}
    for system, sys_rows in by_system.items():
        product = PRODUCT_BY_SYSTEM[system]
        step_hours = int(FAMILY[product]["step_hours"])
        reset_hours = int(FAMILY[product].get("period_max_reset_hours", 0))
        ukmo_h_cut = int(FAMILY[product].get("ukmo_hourly_last_step", 0))
        is_period_max = bool(reset_hours > 0 or ukmo_h_cut > 0)
        newest_row: Mapping[str, Any] | None = None
        newest_val: float | None = None
        peak_utc: datetime | None = None
        for row in sys_rows:
            r_init_s = row.get("run_init_utc")
            prev_curve = prev_curve_by_key.get((system, str(r_init_s))) if not is_period_max else None
            value, complete = day_maximum(
                row["hourly_c"], event_date=day, settlement_timezone=settlement_timezone,
                step_hours=step_hours, prev_curve=prev_curve, period_reset_hours=reset_hours,
                ukmo_hourly_last_step=ukmo_h_cut, run_init_utc=r_init_s,
            )
            if value is not None and complete:
                newest_row = row
                newest_val = float(value)
                pts = _parse_curve_utc(row["hourly_c"])
                in_day = _filter_curve_in_local_day(
                    pts, start_utc, end_utc,
                    period_reset_hours=reset_hours,
                    ukmo_hourly_last_step=ukmo_h_cut,
                    run_init_utc=r_init_s,
                )
                if in_day:
                    best_t, best_v = max(in_day, key=lambda item: item[1])
                    peak_utc = start_utc if newest_val > best_v + 1e-9 else best_t
                break
        if newest_row is None or newest_val is None:
            continue

        # (A) Prevent post-midnight run truncation: recover [start_utc, cutoff)
        # from the newest prior run initialized <= start_utc.
        newest_init = _parse_utc_stamp(newest_row.get("run_init_utc"))
        if newest_init is not None and newest_init > start_utc:
            newest_in_day = _filter_curve_in_local_day(
                _parse_curve_utc(newest_row["hourly_c"]),
                start_utc, end_utc,
                period_reset_hours=reset_hours,
                ukmo_hourly_last_step=ukmo_h_cut,
                run_init_utc=newest_row.get("run_init_utc"),
            )
            cutoff = newest_in_day[0][0] if newest_in_day else newest_init
            if cutoff > start_utc:
                for prior in sys_rows:
                    prior_init = _parse_utc_stamp(prior.get("run_init_utc"))
                    if prior_init is None or prior_init > start_utc:
                        continue
                    prior_pts = _parse_curve_utc(prior["hourly_c"])
                    prior_in_day = _filter_curve_in_local_day(
                        prior_pts, start_utc, end_utc,
                        period_reset_hours=reset_hours,
                        ukmo_hourly_last_step=ukmo_h_cut,
                        run_init_utc=prior.get("run_init_utc"),
                    )
                    if not prior_in_day:
                        continue
                    early_pts = [(t, v) for t, v in prior_in_day if t < cutoff]
                    if (not is_period_max) and step_hours > 1 and prior_in_day[0][0] > start_utc:
                        before_day = [(t, v) for t, v in prior_pts if t < start_utc]
                        prior_prev = prev_curve_by_key.get((system, str(prior["run_init_utc"])))
                        if prior_prev:
                            before_day.extend((t, v) for t, v in _parse_curve_utc(prior_prev) if t < start_utc)
                            before_day.sort(key=lambda item: item[0])
                        v00 = _midnight_interp_c(prior_in_day, before_day, start_utc)
                        if v00 is not None:
                            early_pts.append((start_utc, v00))
                    if early_pts:
                        early_t, early_v = max(early_pts, key=lambda item: item[1])
                        if early_v > newest_val:
                            newest_val = early_v
                            peak_utc = early_t
                    break

        peak_local_hour: float | None = None
        if peak_utc is not None:
            if peak_utc >= end_utc:
                peak_local_hour = 24.0
            else:
                loc = peak_utc.astimezone(zone)
                peak_local_hour = round(loc.hour + loc.minute / 60.0, 2)

        out[system] = {
            "product": product,
            "day_max_c": float(newest_val),
            "run_init_utc": str(newest_row["run_init_utc"]),
            "knowable_at_utc": str(newest_row.get("knowable_at_utc") or ""),
            "lead_hours_to_local_day_start": float(newest_row.get("lead_hours_to_local_day_start") or 0.0),
            "peak_local_hour": peak_local_hour,
        }
    return out


__all__ = [
    "FAMILY", "FAMILY_SYSTEM_IDS", "F_SYSTEM_IDS", "F_V3_SYSTEM_IDS", "PRODUCT_BY_SYSTEM",
    "day_maximum", "feature_at", "global_roster", "period_point_in_local_day", "product_roster",
]
