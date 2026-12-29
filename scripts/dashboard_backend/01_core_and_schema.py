from __future__ import annotations



def _bridge_envelope_payload(conn, checkpoint_id, sha, stored) -> dict:
    """History rows since 2026-08-26 carry no inline envelope body."""

    from bayes_basket_target.probability_bridge import (  # noqa: PLC0415
        history_envelope_payload,
    )
    return history_envelope_payload(
        conn,
        checkpoint_id=str(checkpoint_id),
        envelope_content_sha256=str(sha),
        stored=str(stored) if stored else None,
    )

# The native families that can hold a P0 seat, with the archive each one is
# fed from and whether a missed day can ever be recovered.  The roster is
# production's own (``OFFICIAL_ARCHIVE_SCOPE_CONTRACTS``, the formal product
# registry): until 2026-09-26 it was four hand-written rows here, so the page
# kept reading 「四大模型」 for two days after charters 204 and 212 seated
# AIFS ENS and AIGEFS.  Only the board's short names are written here, and a
# product the registry adds shows under its own id until it is given one.
from bayes_basket_target.native_ensemble_oos import (  # noqa: E402
    OFFICIAL_ARCHIVE_SCOPE_CONTRACTS as _FORMAL_FAMILIES,
)
MEMBER_FAMILY_LABELS = {
    "ECMWF_IFS_ENS_OPEN_PF50": "ECMWF",
    "ECMWF_AIFS_ENS_GLOBAL": "AIFS",
    "NOAA_GEFS_05": "GEFS",
    "NOAA_AIGEFS_OPS_025": "AIGEFS",
    "ECCC_GEM_GLOBAL_ENS": "ECCC",
    "DWD_ICON_GLOBAL_EPS": "ICON",
}
#: DWD keeps only the newest run per cycle: a missed ICON day is gone.
MEMBER_FAMILIES_WITHOUT_ARCHIVE = frozenset({"DWD_ICON_GLOBAL_EPS"})
MEMBER_FAMILIES = tuple(
    (
        system_id,
        MEMBER_FAMILY_LABELS.get(system_id, system_id),
        str(_FORMAL_FAMILIES[system_id]["transport_provider_id"]),
        system_id not in MEMBER_FAMILIES_WITHOUT_ARCHIVE,
    )
    for system_id in sorted(
        _FORMAL_FAMILIES,
        key=lambda sid: (
            list(MEMBER_FAMILY_LABELS).index(sid)
            if sid in MEMBER_FAMILY_LABELS else len(MEMBER_FAMILY_LABELS),
            sid,
        ),
    )
)
STAGE_MEANING = {
    "P0": "开仓：模型融合出的第一版概率，交易据此建仓",
    "P1": "盯盘：当天实测气温不断进来后对概率的滚动更新",
}

# How far back the model-skill sections score.  Bounded rather than
# open-ended: the member table is append-only and grows by tens of thousands
# of rows a day, and this is the one read on the page that has to touch all
# of it -- an unbounded window makes the render slower every day it runs,
# forever.  Anchored on the newest settled truth rather than on the wall
# clock, so a stalled truth lane shows a thin window instead of an empty one.
SKILL_WINDOW_DAYS = 60
# The lead axis is the hour bucket, derived here from each run's own
# initialisation against each station's own local day start -- never the
# stored d0/d1/d2 label.  Those two disagree badly: measured over this same
# archive, d1 and d2 overlap across 18-31h and d2 alone spans 37 hours, so
# grouping skill by the calendar label mixes runs issued a day apart.
LEAD_LABELS = (
    ("h00_12", "0–12 小时"),
    ("h12_24", "12–24 小时"),
    ("h24_48", "24–48 小时"),
    ("h48_plus", "48 小时以上"),
)


def _odds_from_mean_cost(costs: list[float]) -> float | None:
    """Net odds implied by an average ticket price.

    Never the average of each ticket's own ``(1-c)/c``.  That function is
    convex, so the mean of it is dominated by whichever basket was
    cheapest rather than by the money at stake: over this book on
    2026-09-10 the per-row mean was 14.7x and the money bought 1.53x, and
    one day's row printed 32.8x.  Averaging the price first and inverting
    once gives the odds a reader can multiply their stake by.
    """

    priced = [c for c in costs if c and c > 0]
    if not priced:
        return None
    mean = sum(priced) / len(priced)
    return (1.0 - mean) / mean if mean > 0 else None


#: Read as their whole history on every connection to the production SSOT
#: (charter 284 补记三): the landing, settled windows and counts list their
#: station-days off the bridge history itself, so once its rows go cold after
#: three days a hot-only read would drop those days from the page without a
#: word.  Its cold half is small.  The envelopes are not here: the sections
#: that need old ones recompute through ``_history_conn``.
MAIN_COLD_TABLES = ("basket_probability_bridge_history", "basket_probability_bridge_bucket_probability")


def _connect(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=60.0)
    conn.execute("PRAGMA busy_timeout=60000")
    if Path(db).resolve() == COLD_TIER_STORE.resolve():
        from bayes_basket_target.market_ws_store import attach_market_ws_store  # noqa: PLC0415
        from bayes_basket_target.regional_point_store import attach_regional_point_store  # noqa: PLC0415
        from scripts.ssot_cold_offload import attach_cold_history  # noqa: PLC0415

        attach_market_ws_store(conn, read_only=True, required_for_default_target=False)
        attach_regional_point_store(conn, read_only=True)
        attach_cold_history(conn, MAIN_COLD_TABLES)
    return conn


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _age_hours(stamp: str | None) -> float | None:
    if not stamp:
        return None
    try:
        text = str(stamp).replace("Z", "+00:00")
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return (_now() - moment).total_seconds() / 3600.0


#: Lane-level failures worth waking someone for, keyed by the ingress the
#: resident publishes them under.  Per-candidate refusals are deliberately
#: NOT here: "no solvable support window" is the objective declining a
#: station-day, which is ordinary business and already has its own section.
#: What belongs here is a lane that could not run at all.
_PRODUCTION_LANES = (
    ("resident_probability_chain", "概率链"),
    ("resident_p0_ingress", "P0"),
    ("resident_p1_ingress", "P1"),
    ("market_ingress", "行情入口"),
    ("native_ensemble_ingress", "模型入口"),
    ("regime_ingress", "政权入口"),
)


# The NWP rotation advances only when the forecast lane wins a writer turn,
# and a lane that has stopped winning them is the failure this reads for.
# Three consecutive turns missed is not a slow lane, it is a stopped one; six
# is a whole lap's worth of turns lost, and the lap is what has to fit inside
# the P0 freshness window.
NWP_POLL_NOMINAL_SEC = 600.0
NWP_ROTATION_STALLED_SEC = 3.0 * NWP_POLL_NOMINAL_SEC
NWP_ROTATION_STOPPED_SEC = 6.0 * NWP_POLL_NOMINAL_SEC
NWP_ROTATION_STATE = (
    ROOT / "data" / "runtime" / "bayes_basket_target_nwp" / "rotation_state.json"
)


def _nwp_rotation_health(status: Mapping[str, Any]) -> dict[str, Any]:
    """Whether the official-native rotation is still advancing at all.

    Read from the rotation state file, not from the lane's own receipt.  The
    receipt is published inside ``run_target_forecast_refresh_cycle``, which
    is reached only when the forecast lane wins a writer turn against the
    production cycle and the hosted sweeps -- so the one state it cannot
    report is the one that matters, and it reports it by being absent.
    Measured 2026-09-09: the resident restarted 12:35:22Z and eighteen
    minutes later the lane had taken no turn at all, sweep_health unpublished
    and the cursor unset, while 2026-09-10's 45 packets stayed expired.  The
    same shape as the TAF card two hours earlier, and the same remedy: read
    the file that outlives the process.

    This is the direct measure of the thing that went wrong.  A date's
    packets are re-captured only when the cursor reaches one of its scopes,
    so how long the cursor has been still IS how long re-capture has been
    impossible -- no samples, no median, no contention factor required.
    """

    try:
        rotation = json.loads(NWP_ROTATION_STATE.read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(rotation, Mapping):
        return {}
    age_hours = _age_hours(str(rotation.get("updated_at_utc") or ""))
    if age_hours is None:
        return {}
    age_sec = age_hours * 3600.0
    health = (
        "red" if age_sec >= NWP_ROTATION_STOPPED_SEC
        else "amber" if age_sec >= NWP_ROTATION_STALLED_SEC
        else "green"
    )
    note = (
        f"轮转已 {age_sec / 60:.0f} 分钟没有推进"
        f"（名义 {NWP_POLL_NOMINAL_SEC / 60:.0f} 分钟一轮，"
        f"{int(rotation.get('catalog_scope_count') or 0)} 个 scope）"
    )
    # The lane's own reading when it has one: the lap it actually achieves,
    # which the file cannot say because the file only records advances.
    prefetch = status.get("forecast_prefetch")
    prefetch = prefetch if isinstance(prefetch, Mapping) else {}
    capture = prefetch.get("resident_nwp_capture")
    capture = capture if isinstance(capture, Mapping) else {}
    sweep = capture.get("sweep_health")
    if isinstance(sweep, Mapping) and sweep.get("sweep_achieved_hours"):
        # Measured or declared, said in the word.  With no interval samples
        # the reading falls back to the nominal 600s, and calling that "一圈
        # 实测" would present the declaration as the measurement -- which is
        # the exact substitution this whole card was built after.  Samples
        # need two polls inside one process, so every restart starts here.
        measured = int(sweep.get("poll_interval_sample_count") or 0) > 0
        note += (
            f"；一圈{'实测' if measured else '按名义推算'}"
            f" {float(sweep['sweep_achieved_hours']):.1f}h"
            f"（新鲜期 {float(sweep.get('p0_freshness_hours') or 0):.0f}h"
        )
        note += (
            f"，争用 {float(sweep.get('contention_factor') or 0):.1f}×）"
            if measured else "，尚无实测轮次间隔）"
        )
        if (
            measured
            and sweep.get("fits_freshness_window") is False
            and health == "green"
        ):
            health = "amber"
    return {
        "nwp_rotation_health": health,
        "nwp_rotation_note": note,
        "nwp_rotation_age_minutes": round(age_sec / 60.0, 1),
    }


#: Charter 205.  The registry refreshes every five minutes and a Gamma
#: timeout is routine, so one failed refresh is not an unchecked source; six
#: in a row is.
SETTLEMENT_SOURCE_UNCHECKED_SEC = 1800.0
_SETTLEMENT_FIELD_WORDS = {
    "family": "结算页面", "reading": "读数", "station_id": "站点",
    "unit": "单位", "hourly_data_only": "只看整点", "finality": "定稿时刻",
}
_SETTLEMENT_VALUE_WORDS = {
    "NOAA_WRH_TIMESERIES": "NOAA", "WU_DAILY_OBSERVATIONS": "WU",
    "TEMP_COLUMN_MAX": "Temp 列最高", "DAILY_OBSERVATIONS_TABLE": "逐报表",
    "NEXT_DAY_FIRST_DATAPOINT": "次日首条", True: "是", False: "否", "": "（没写）",
    "AWC_ROUTINE_METAR": "AWC 例行报", "ROUTINE_METAR_MAX": "例行报最高（不含 SPECI）",
}


def _settlement_source_health(status: Mapping[str, Any]) -> dict[str, Any]:
    """Whether every market still settles on what the truth lane computes.

    Charter 205: the registry refresh reads each market's rules against the
    verified per-city baseline.  Red is a market taken out of the registry
    because its rules now settle on a number we do not compute (a reading,
    unit or sub-hourly admission we do not reproduce); amber is a move we
    can still settle -- a city onto another page, another station -- or a
    baseline city with no market, which the baseline has to be re-verified
    for either way.
    """

    refresh = status.get("registry_refresh")
    refresh = refresh if isinstance(refresh, Mapping) else {}
    check = refresh.get("settlement_source")
    if not isinstance(check, Mapping):
        registry = status.get("registry")
        age = (
            registry.get("registry_age_sec")
            if isinstance(registry, Mapping) else None
        )
        if refresh.get("ok") is False and (
            age is None or float(age) >= SETTLEMENT_SOURCE_UNCHECKED_SEC
        ):
            return {
                "settlement_source_health": "amber",
                "settlement_source_note": (
                    "注册表刷新连续失败，结算源"
                    + (f" {float(age) / 60:.0f} 分钟" if age is not None else "")
                    + f"没核对（{str(refresh.get('error') or '')[:80]}）"
                ),
            }
        return {}

    def word(value: Any) -> str:
        # A field can hold a list (several values on the page): each word in turn.
        if isinstance(value, (list, tuple)):
            return "、".join(word(v) for v in value) or "—"
        if isinstance(value, dict):
            return str(value)
        return _SETTLEMENT_VALUE_WORDS.get(value, str(value))

    parts = [
        f"{line.get('city_slug')}/{line.get('station_id')} "
        f"{_SETTLEMENT_FIELD_WORDS.get(line.get('field'), line.get('field'))}"
        f" 基线 {word(line.get('expected'))} → 页面 {word(line.get('observed'))}"
        f"（{'、'.join(str(day)[5:] for day in line.get('event_dates') or [])}"
        f"{'，已拦' if line.get('blocking') else ''}）"
        for line in check.get("deviations") or []
        if isinstance(line, Mapping)
    ]
    absent = list(check.get("baseline_cities_without_market") or [])
    if absent:
        parts.append(f"基线城市没有挂牌：{'、'.join(absent)}")
    blocked = int(check.get("blocked_market_count") or 0)
    if blocked:
        health = "red"
        parts.insert(0, f"{blocked} 个市场的结算口径我们算不了，已拦下")
    elif parts:
        health = "amber"
    else:
        health = "green"
        families = check.get("families") or {}
        parts.append(
            "、".join(f"{word(k)} {v} 城" for k, v in families.items())
            + "，与基线一致"
        )
    return {
        "settlement_source_health": health,
        "settlement_source_note": "；".join(parts),
    }


# A capture lane that has produced NOTHING is a different failure from a
# family that is behind, and until 2026-09-10 the page could only show the
# second.  Measured that day: ECCC's newest run read 32.6h old and the card
# said "one family is late" -- but the lane had written no archive for ANY
# family between 09-09T15:23Z and 09-10T02:09Z, ten hours and forty-six
# minutes in which nothing was asked.  Family age cannot say that: each
# family's own cadence absorbs it (ECMWF looked fine at 8.6h because its
# next run had since landed), and the one number that says it out loud is
# how long since the lane last landed ANYTHING.
#
# Against the P0 freshness window, not an invented threshold: a lane idle
# for longer than that window has, by then, let every packet it holds
# expire.  Half the window is the point where the next lap has to start.
NATIVE_CAPTURE_IDLE_STALLED_HOURS = 3.0
NATIVE_CAPTURE_IDLE_STOPPED_HOURS = 6.0


def _systems_without_certificate(
    conn: sqlite3.Connection | None, system_ids: Sequence[str]
) -> set[str]:
    """Systems with no valid single-system certificate a packet could seat.

    Charter 270: a newly registered system (the operational AIGEFS) rides no
    packet until it earns its own certificates -- about ten closed days -- so
    its absence is the warm-up, not a short packet.  A certificate alone is
    not the end of it: the follow lane seats a run only on a fit of at least
    ``FOLLOW_RUN_MIN_FIT_CASES`` cases with a recency-weighted size of at
    least ``FOLLOW_RUN_MIN_EFFECTIVE_CASES`` (charter 270 (四)).  The
    operational AIGEFS held 138 certificates from 2026-10-22 04:50Z, every
    one on 8 cases, and the board called its absence a short packet.  One
    indexed probe per absent system, only when some family is absent; a read
    failure leaves the system counted as absent, which is the louder answer.
    """

    from bayes_basket_target.follow_run import (  # noqa: PLC0415
        FOLLOW_RUN_MIN_EFFECTIVE_CASES,
        FOLLOW_RUN_MIN_FIT_CASES,
    )

    if conn is None or not system_ids:
        return set()
    now = _now().strftime("%Y-%m-%dT%H:%M:%SZ")
    out: set[str] = set()
    for system_id in system_ids:
        try:
            row = conn.execute(
                # The station list lets the (artifact_kind, station_id,
                # system) unique index seek: 0.07 s, against 1 s (161k rows)
                # filtered on artifact_kind alone.
                "SELECT 1 FROM calibration_native_ensemble_activation a "
                "JOIN calibration_native_ensemble_system_artifact s "
                "ON s.system_artifact_id=a.artifact_id "
                "WHERE a.station_id IN "
                "(SELECT station_id FROM calibration_station_registry) "
                "AND a.artifact_kind='NATIVE_ENSEMBLE_SYSTEM_CALIBRATION' "
                "AND a.ensemble_system_id_or_star=? "
                "AND a.authority_scope='PRODUCTION_NO_LIVE_ONLY' "
                "AND a.valid_from_utc<=? AND a.valid_until_utc>? "
                "AND json_extract(s.reliability_parameters_json,'$.fit_case_count')>=? "
                "AND json_extract(s.reliability_parameters_json,'$.train_n_effective')>=? "
                "LIMIT 1",
                (system_id, now, now, FOLLOW_RUN_MIN_FIT_CASES, FOLLOW_RUN_MIN_EFFECTIVE_CASES),
            ).fetchone()
        except sqlite3.Error:
            continue
        if row is None:
            out.add(system_id)
    return out


def _certified_open_station_count(
    conn: sqlite3.Connection,
    system_id: str,
    open_stations: set[str],
    now_iso: str,
) -> int | None:
    """Count how many ``open_stations`` hold an active single-system certificate
    satisfying Charter 270's follow-run case floors, or None if the activation
    tables are absent in fixture DBs."""
    from bayes_basket_target.follow_run import (  # noqa: PLC0415
        FOLLOW_RUN_MIN_EFFECTIVE_CASES,
        FOLLOW_RUN_MIN_FIT_CASES,
    )

    if conn is None or not open_stations:
        return 0
    if not (
        _table_exists(conn, "calibration_native_ensemble_activation")
        and _table_exists(conn, "calibration_native_ensemble_system_artifact")
    ):
        return None
    st_list = sorted(open_stations)
    placeholders = ",".join("?" for _ in st_list)
    try:
        row = conn.execute(
            "SELECT COUNT(DISTINCT a.station_id) "
            "FROM calibration_native_ensemble_activation a "
            "JOIN calibration_native_ensemble_system_artifact s "
            "ON s.system_artifact_id=a.artifact_id "
            f"WHERE a.station_id IN ({placeholders}) "
            "AND a.artifact_kind='NATIVE_ENSEMBLE_SYSTEM_CALIBRATION' "
            "AND a.ensemble_system_id_or_star=? "
            "AND a.authority_scope='PRODUCTION_NO_LIVE_ONLY' "
            "AND a.valid_from_utc<=? AND a.valid_until_utc>? "
            "AND json_extract(s.reliability_parameters_json,'$.fit_case_count')>=? "
            "AND json_extract(s.reliability_parameters_json,'$.train_n_effective')>=?",
            (*st_list, system_id, now_iso, now_iso, FOLLOW_RUN_MIN_FIT_CASES, FOLLOW_RUN_MIN_EFFECTIVE_CASES),
        ).fetchone()
        return int(row[0] or 0) if row else 0
    except sqlite3.Error:
        return None


def _read_live_intent() -> dict[str, Any]:
    """The arming flag as the intent file holds it (no SSOT read)."""

    try:
        raw = json.loads(
            (ROOT / "config" / "trading" / "live_intent_v1.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return {}
    return {"live_enabled": bool(raw.get("live_enabled"))} if isinstance(raw, dict) else {}


def _uncertified_seat_gate_salt() -> str:
    from bayes_basket_target.follow_run import (  # noqa: PLC0415
        FOLLOW_RUN_MIN_EFFECTIVE_CASES,
        FOLLOW_RUN_MIN_FIT_CASES,
    )

    return f"|{FOLLOW_RUN_MIN_FIT_CASES}|{FOLLOW_RUN_MIN_EFFECTIVE_CASES}"


def _uncertified_member_systems(conn: sqlite3.Connection) -> list[str]:
    """The seatable families holding no valid certificate (charter 270)."""

    return sorted(_systems_without_certificate(
        conn, [system_id for system_id, *_rest in MEMBER_FAMILIES]
    ))


def _official_native_family_coverage(
    status: Mapping[str, Any],
    uncertified: Sequence[str] = (),
) -> dict[str, Any]:
    """How many of the four families each serving packet actually carries.

    Counted off the inbox the compiler reads, not off the member ledger and
    not off the worker's receipt.  The ledger answers a different question
    (when did this family last land anything, anywhere) and absorbs a
    shortfall inside each family's own cadence; the receipt is published
    from inside a poll whose shape varies -- ``official_native_capture``
    is present on a per-scope poll and absent on a rotation-level one -- so
    a page rendered on the wrong poll would show nothing and read as fine.
    The inbox is a file, it outlives every process, and it is the thing P0
    is actually served from.

    This is the number that was missing on 2026-09-10.  The strip said
    "3/4 families arriving, oldest ECCC 32.6h" while the 2026-09-12 packets
    -- 37 of them, the ones a D+2 decision would read -- carried exactly
    two families, and nothing on the page said so.  The worker had recorded
    who held on every pass since ``families_held_on_earlier_run`` was
    written; no consumer had ever read it.

    Reported, not judged.  A family whose own run for a lead has not been
    issued yet is holding for the right reason -- 2026-09-10T08:41Z, ECCC
    held ``eccc_geps_archive_scope_invalid`` on a 12Z run the clock had not
    reached -- and a D+2 date legitimately runs short of families for most
    of the day.  Colouring the strip on that would light it every morning,
    and a light that is always on is not a light.
    """

    try:
        inbox = json.loads(NATIVE_FORWARD_INBOX.read_text())
    except (OSError, ValueError):
        return {}
    packets = inbox.get("packets") if isinstance(inbox, Mapping) else None
    if not isinstance(packets, list) or not packets:
        return {}
    by_system = {
        system_id: label for system_id, label, _t, _b in MEMBER_FAMILIES
    }
    per_date: dict[str, dict[str, Any]] = {}
    for packet in packets:
        if not isinstance(packet, Mapping):
            continue
        event_date = str(packet.get("event_date") or "")
        if not event_date:
            continue
        row = per_date.setdefault(event_date, {
            "event_date": event_date,
            "packets": 0,
            "families": set(),
            "newest_received_utc": "",
        })
        row["packets"] += 1
        for system in packet.get("systems") or []:
            system_id = str(
                system.get("ensemble_system_id")
                if isinstance(system, Mapping) else system
            )
            # The four ensemble families only.  TAF rides the same packet
            # and is a different kind of evidence; counting it would make
            # a two-family packet read as three.
            if system_id in by_system:
                row["families"].add(by_system[system_id])
        received = str(packet.get("received_at_utc") or "")
        if received > row["newest_received_utc"]:
            row["newest_received_utc"] = received
    expected = [label for _s, label, _t, _b in MEMBER_FAMILIES]
    ever_absent = {
        label for row in per_date.values() for label in expected
        if label not in row["families"]
    }
    certifying = {
        by_system[system_id] for system_id in uncertified
        if system_id in by_system and by_system[system_id] in ever_absent
    }
    rows = []
    for event_date in sorted(per_date):
        row = per_date[event_date]
        present = row["families"]
        rows.append({
            "event_date": event_date,
            "packets": row["packets"],
            "family_count": len(present),
            "expected_family_count": len(expected),
            "families": [label for label in expected if label in present],
            "absent": [
                label for label in expected
                if label not in present and label not in certifying
            ],
            # Charter 270: absent because it holds no certificate yet.
            "certifying": [
                label for label in expected
                if label not in present and label in certifying
            ],
            "newest_received_utc": row["newest_received_utc"],
            "received_age_hours": _age_hours(row["newest_received_utc"]),
        })
    # Why the shortest packet is short, when the worker's receipt happens to
    # be the shape that carries it.  Enrichment only: the counts above stand
    # without it, which is the point of counting them off the file.
    prefetch = status.get("forecast_prefetch")
    prefetch = prefetch if isinstance(prefetch, Mapping) else {}
    capture = prefetch.get("resident_nwp_capture")
    capture = capture if isinstance(capture, Mapping) else {}
    official = capture.get("official_native_capture")
    official = official if isinstance(official, Mapping) else {}
    last = official.get("last_completed")
    last = last if isinstance(last, Mapping) else {}
    held_raw = last.get("families_held_on_earlier_run")
    held_raw = held_raw if isinstance(held_raw, Mapping) else {}
    by_transport = {
        transport: label for _s, label, transport, _b in MEMBER_FAMILIES
    }
    held = [
        {
            "label": by_transport.get(str(name), str(name)),
            # The first line is the exception class and its message; the
            # rest is a stack of URL.  The class is what separates "not
            # issued yet" from "the fetch failed", which is the question.
            "reason": str(value).split("\n", 1)[0][:120],
        }
        for name, value in sorted(held_raw.items())
    ]
    # The light, and the one rule it follows.  A D+2 date legitimately runs
    # short for most of its first day -- ECCC's 12Z and ICON's own run land
    # in the evening -- so lighting on the farthest date would light every
    # morning.  A date at D+1 or nearer is past every family's publication
    # hour, and short there means short.  Every date's count is printed
    # either way; only the colour is restricted.
    near_floor = (_now() + timedelta(days=1)).strftime("%Y-%m-%d")
    near_short = [
        row for row in rows
        if row["event_date"] <= near_floor and row["absent"]
    ]
    return {
        "native_inbox_coverage": rows,
        "native_inbox_health": "amber" if near_short else "green",
        "native_inbox_short_near_dates": [
            row["event_date"] for row in near_short
        ],
        "native_inbox_near_floor": near_floor,
        "native_inbox_held_event_date": str(last.get("event_date") or ""),
        "native_inbox_held_families": held,
    }


# A TAF round lands every 19 to 33 minutes when the lane is healthy -- the
# rotation module's own measurement, after the writers were serialised.  Two
# missed rounds is a lane worth naming; four is a lane that has stopped.
TAF_ROUND_OVERDUE_SEC = 66.0 * 60.0
TAF_ROUND_STOPPED_SEC = 132.0 * 60.0
NATIVE_FORWARD_INBOX = (
    ROOT / "data" / "runtime" / "bayes_basket_target_nwp"
    / "official_native_ensemble_forward_inbox.json"
)
TAF_ROTATION_STATE = (
    ROOT / "data" / "runtime" / "bayes_basket_target_nwp"
    / "taf_rotation_state.json"
)


#: Charter 197: the watch file older than this means its sweep is not running.
SUPPLY_WATCH_STALE_SEC = 15.0 * 60.0


def _supply_watch_alerts(
    *, db: Path | None = None, run_inline: Any = None,
) -> list[dict[str, Any]]:
    """Charter 197's two readings as banner rows: egress and served P0 supply.

    2026-09-21 16:04Z to 2026-09-22 08:55Z every light on this page stayed
    green while the proxy tunnel carried nothing and, from 19:42Z, no D+1 P0
    was fresh anywhere: the rotation advanced, the packets kept four families,
    the cycle kept committing.  These rows measure the outage itself.

    Read from the watch's own file.  When that file is missing or older than
    fifteen minutes -- its sweep is not running (before the restart that
    registers it, or with the resident down) -- the board runs the same pass
    itself and says so, so the light never depends on the process whose
    silence it may be reporting.
    """

    from bayes_basket_target import supply_watch

    if db is not None and Path(db).resolve() != Path(supply_watch.DEFAULT_DB).resolve():
        # A fixture or research database: the watch describes production
        # only, and must never probe or write from a render of anything else.
        return []
    payload = supply_watch.read_previous(supply_watch.DEFAULT_OUTPUT)
    age_hours = _age_hours(payload.get("generated_at_utc"))
    ran_inline = False
    if age_hours is None or age_hours * 3600.0 >= SUPPLY_WATCH_STALE_SEC:
        try:
            payload = (run_inline or supply_watch.run)()
            ran_inline = True
        except Exception as exc:  # noqa: BLE001 -- a failed pass is itself a row
            return [{
                "health": "amber", "label": "守望失效",
                "note": f"守望本轮失败：{type(exc).__name__}: {str(exc)[:80]}"
                "；发单闸按失效安全放行（不拦单）",
            }]
    rows = [
        {"health": row["health"], "label": row["label"], "note": row["note"]}
        for row in payload.get("alerts") or []
        if isinstance(row, Mapping) and row.get("health") in ("red", "amber")
    ]
    if ran_inline:
        # Charter 197 amendment: the send gate fails OPEN on a silent watch,
        # so the silence itself has to be a light.
        rows.append({
            "health": "amber", "label": "守望失效",
            "note": (
                "守望文件缺失" if age_hours is None
                else f"守望扫描 {age_hours * 60:.0f} 分钟没有跑"
            ) + "：发单闸按失效安全放行（不拦单）；本轮由看板代跑",
        })
    return rows


def _taf_rotation_staleness() -> dict[str, Any]:
    """When the TAF poll last completed a round, from the file that outlives it."""

    try:
        rotation = json.loads(TAF_ROTATION_STATE.read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(rotation, Mapping):
        return {}
    updated = str(rotation.get("updated_at_utc") or "")
    age_hours = _age_hours(updated)
    if age_hours is None:
        return {}
    age_sec = age_hours * 3600.0
    if age_sec < TAF_ROUND_OVERDUE_SEC:
        return {
            "taf_capture_health": "green",
            "taf_capture_note": f"上一轮 {age_hours:.1f} 小时前（回执待发布）",
        }
    return {
        "taf_capture_health": (
            "red" if age_sec >= TAF_ROUND_STOPPED_SEC else "amber"
        ),
        "taf_capture_note": (
            f"轮询已 {age_hours:.1f} 小时没有完成一轮"
            f"（健康时 19-33 分钟一轮）；常驻回执未发布，"
            f"读的是轮转状态文件"
        ),
    }


#: The capture-lag p90 at which the TAF card turns amber on its own.
TAF_CAPTURE_LAG_AMBER_MINUTES = 180.0


def _taf_capture_health(status: Mapping[str, Any]) -> dict[str, Any]:
    """Whether forecaster bulletins are still arriving, per station-day.

    The board reported the TAF poll -- how many scopes it selected, how it
    classed them, whether the round failed -- and never reported arrivals.
    Those are different questions and they disagreed for three days: the
    rotation selected twelve scopes a round and reported no failures while
    sixteen of forty-three stations received one bulletin a day instead of
    eight to eleven.  The consequence surfaced two layers downstream, as
    ``resident_p0m_replay_required`` on scopes whose newest TAF predated the
    model run their P0 root was built on, and nothing on this page connected
    the two.

    Reads the daemon's own receipt rather than the capture table: the age is
    measured at the poll, against the catalogue the poll actually held.
    """

    prefetch = status.get("forecast_prefetch")
    prefetch = prefetch if isinstance(prefetch, Mapping) else {}
    capture = prefetch.get("forward_taf_capture")
    capture = capture if isinstance(capture, Mapping) else {}
    freshness = capture.get("capture_freshness")
    if not isinstance(freshness, Mapping) or not freshness.get("scope_count"):
        # The receipt lives in the resident's process and is gone the moment
        # it restarts, so keying the card on it means the card DISAPPEARS --
        # not goes green, disappears -- for as long as the first round after
        # a restart takes.  Measured 2026-09-09 09:12Z, the day this card was
        # added: the lane had not completed a round since 07:34Z, two
        # restarts had happened in between, and the page rendered at 07:52Z
        # said green with no alerts at all.
        #
        # The rotation state file outlives the process and stamps every
        # completed round, so it answers the one question the receipt cannot
        # after a restart: when did this lane last run.
        return _taf_rotation_staleness()
    scopes = int(freshness.get("scope_count") or 0)
    stale = int(freshness.get("stale_scope_count") or 0)
    never = int(freshness.get("never_captured_count") or 0)
    after = float(freshness.get("stale_after_hours") or 3.0)
    worst = [
        item for item in (freshness.get("worst_scopes") or [])
        if isinstance(item, Mapping)
    ]
    # Two populations, and the card used to merge them into one sentence.
    # "Stale" is a scope that had bulletins and stopped getting them.
    # "Never captured" is a scope with no age at all -- and most of those
    # are simply a future day that has entered the catalogue, which has
    # never been captured by definition.  Merged, the line said
    # "88/111 個 scope 超過 3 小時沒有新報文（中位 0.5h，最久 1.1h）" on
    # 2026-09-10: a sentence contradicted by its own parentheses, red at
    # 88/111, while the number of scopes that had actually gone three hours
    # without a bulletin was zero.
    measured = freshness.get("measured_scope_count")
    measured = (
        int(measured) if measured is not None else max(0, scopes - never)
    )
    never_by_date = freshness.get("never_captured_by_event_date")
    never_by_date = never_by_date if isinstance(never_by_date, Mapping) else {}
    scopes_by_date = freshness.get("scope_count_by_event_date")
    scopes_by_date = (
        scopes_by_date if isinstance(scopes_by_date, Mapping) else {}
    )
    # The nearest event date in the catalogue is the day being traded now.
    # Its scopes having no bulletin at all is a supply fact; a later day's
    # is a day that has only just entered.
    nearest = min(scopes_by_date) if scopes_by_date else ""
    blind_near = int(never_by_date.get(nearest) or 0)
    near_total = int(scopes_by_date.get(nearest) or 0)
    stale_share = stale / measured if measured else 0.0
    blind_share = blind_near / near_total if near_total else 0.0
    # A third of the population quiet past an issuing cycle is a supply
    # problem, not a slow lap.  Two thirds is the lane having stopped.
    share = max(stale_share, blind_share)
    health = "red" if share >= 0.66 else "amber" if share >= 0.34 else "green"
    # Slow is not silent, and the share above cannot see it: a lane that
    # captures every bulletin hours late never has a scope past the overdue
    # line.  Measured 09-04..09-13 the lag's p90 ran two to four and a half
    # hours; three hours at p90 is a lane routinely a synoptic half-cycle
    # behind the forecaster, which is worth a light of its own.
    lag = freshness.get("capture_lag")
    lag = lag if isinstance(lag, Mapping) else {}
    lag_p90 = lag.get("p90_minutes")
    if (
        health == "green"
        and int(lag.get("sample_count") or 0) > 0
        and lag_p90 is not None
        and float(lag_p90) >= TAF_CAPTURE_LAG_AMBER_MINUTES
    ):
        health = "amber"
    missing_word = (
        "新签发的报文" if freshness.get("age_basis") == "issued" else "新的"
    )
    note = (
        f"{measured} 个 scope 有过报文，其中 {stale} 个超过 {after:.0f} 小时"
        f"没有{missing_word}"
    )
    if freshness.get("median_age_hours") is not None:
        note += f"（中位 {float(freshness['median_age_hours']):.1f}h"
        if freshness.get("max_age_hours") is not None:
            note += f"，最久 {float(freshness['max_age_hours']):.1f}h"
        note += "）"
    if stale and worst:
        note += "：" + "、".join(
            f"{item.get('scope')} {float(item.get('age_hours') or 0):.1f}h"
            for item in worst[:3]
        )
    if near_total:
        note += (
            f"；{nearest} 这一天 {near_total} 个 scope 里 "
            f"{blind_near} 个从未收到过报文"
        )
    later_blind = never - blind_near
    if later_blind > 0:
        note += f"；另有 {later_blind} 个未来日期的 scope 从未收到过（新入目录）"
    if int(lag.get("sample_count") or 0) > 0 and lag.get("p50_minutes") is not None:
        note += (
            f"；过去 {float(lag.get('lookback_hours') or 24):.0f}h 报文发布到入库"
            f"中位 {float(lag['p50_minutes']):.0f} 分钟"
            + (
                f"、p90 {float(lag_p90):.0f} 分钟" if lag_p90 is not None else ""
            )
        )
    return {
        "taf_capture_health": health,
        "taf_capture_note": note,
        "taf_capture_stale_scope_count": stale,
        "taf_capture_measured_scope_count": measured,
        "taf_capture_never_captured_count": never,
        "taf_capture_scope_count": scopes,
    }


def _stations_without_p0_section(conn: sqlite3.Connection) -> list[dict[str, str]]:
    """``_stations_without_p0`` against the resident's status file, as a
    section the backend computes every run."""

    try:
        status = json.loads(STATUS_JSON.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        status = {}
    return _no_p0_or_empty(status if isinstance(status, Mapping) else {}, conn)


def _no_p0_or_empty(status: Mapping[str, Any], conn: sqlite3.Connection) -> list[dict[str, str]]:
    try:
        return _stations_without_p0(status, conn)
    except (sqlite3.Error, ValueError, KeyError, TypeError):
        return []


#: Why a station's open day has no P0, from the compile's own refusal
#: (``native_ensemble_p0``'s FAIL_CLOSED_NO_P0 codes).
NO_P0_REASON_LABELS = {
    "native_cross_oos_evaluation_not_passing": "OOS 不过气候基线",
    "native_cross_oos_evaluation_not_exact": "OOS 评估缺失",
    "native_current_pointer_not_bound": "当前激活未绑定",
    "native_cross_ensemble_activation_not_exact": "没有匹配的组合激活",
}


def _stations_without_p0(
    status: Mapping[str, Any], conn: sqlite3.Connection, now: datetime | None = None,
) -> list[dict[str, str]]:
    """Stations whose open day has no P0 at all, why, and since which event
    day (user 2026-10-18 「把看板「生产周期」那行改成直接写出没有 P0 的站和原因」,
    after WSSS sat three days behind a single "envelope missing" count).

    The resident's scope-serving table marks an open day with no probability
    root (``resident_target_ws_open_scope_rootless``); the first day of the
    unbroken run up to today is "since".  The reason is the P0 compile's own
    refusal for that station in the status file.  Read-only, index reads."""

    now = now or datetime.now(timezone.utc)
    zones = dict(conn.execute(
        "SELECT station_id, settlement_timezone FROM calibration_station_market_timezone_binding"))
    days: dict[str, set[str]] = {}
    for station, day in conn.execute(
        "SELECT station_id, event_date FROM basket_target_ws_scope_serving_state"
        " WHERE actionable=0 AND scope_blocker='resident_target_ws_open_scope_rootless'"
    ):
        days.setdefault(str(station), set()).add(str(day))
    ingress = ((status.get("production") or {}).get("native_ensemble_ingress") or {})
    failures = ((ingress.get("active_activation_p0_replay") or {}).get("failures") or [])
    reasons: dict[str, str] = {}
    for f in failures:
        if isinstance(f, Mapping) and f.get("station_id") and str(f.get("station_id")) not in reasons:
            code = str(f.get("reason") or "").split("FAIL_CLOSED_NO_P0:")[-1]
            reasons[str(f["station_id"])] = NO_P0_REASON_LABELS.get(code, code[:40] or "原因未记录")
    out = []
    for station in sorted(days):
        zone = zones.get(station)
        if not zone:
            continue
        today = now.astimezone(ZoneInfo(zone)).date()
        if today.isoformat() not in days[station]:
            continue
        first = today
        while (first - timedelta(days=1)).isoformat() in days[station]:
            first -= timedelta(days=1)
        out.append({"station_id": station,
                    "reason": reasons.get(station) or _no_p0_certificate_reason(conn, station, now),
                    "since": first.isoformat()})
    return out


def _no_p0_certificate_reason(conn: sqlite3.Connection, station: str, now: datetime) -> str:
    """Why a station the P0 compile never reached has no P0: it holds no
    cross-system certificate yet (a new station still earning one -- KDEN
    from 2026-10-23 sat at 「原因未记录」 with 24 GEFS certificates and no
    second family), or else the reason is genuinely unrecorded."""

    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        cross = conn.execute(
            "SELECT 1 FROM calibration_native_ensemble_activation"
            " WHERE artifact_kind='CROSS_NATIVE_ENSEMBLE' AND station_id=?"
            " AND authority_scope='PRODUCTION_NO_LIVE_ONLY'"
            " AND valid_from_utc<=? AND valid_until_utc>? LIMIT 1",
            (station, stamp, stamp),
        ).fetchone()
        if cross is not None:
            return "原因未记录"
        families = [
            str(row[0]) for row in conn.execute(
                "SELECT DISTINCT ensemble_system_id_or_star FROM calibration_native_ensemble_activation"
                " WHERE artifact_kind='NATIVE_ENSEMBLE_SYSTEM_CALIBRATION' AND station_id=?"
                " AND authority_scope='PRODUCTION_NO_LIVE_ONLY'"
                " AND valid_from_utc<=? AND valid_until_utc>?",
                (station, stamp, stamp),
            )
        ]
    except sqlite3.Error:
        return "原因未记录"
    return (
        f"还没有跨系统证书（单系统证书 {len(families)} 家，至少要两家）"
        if families else "还没有任何证书"
    )


def _summarize_mos_p1_alert(
    status: Mapping[str, Any],
    mos_status: Mapping[str, Any] | None,
) -> str | None:
    """Return a concise red-alert note when ResidentMOS / P1 silently blackouts."""
    if not isinstance(mos_status, Mapping):
        return None
    started_h = _age_hours(status.get("started_at"))
    if started_h is not None and started_h * 3600.0 < 300.0:
        return None
    fatal_subs = (
        "physical_json_",
        "physical_fact_",
        "mos_runtime_config_",
        "mos_runtime_stored_envelope_hash_mismatch",
        "artifact_sha256",
        "seb_artifact",
        "ImportError",
        "SyntaxError",
        "AttributeError",
        "NameError",
        "TypeError",
    )
    benign_subs = (
        "mos_runtime_canonical_bounds_missing",
        "mos_runtime_p0_missing",
        "mos_runtime_p0_stale",
        "mos_runtime_sidecar_superseded",
    )
    raw_errors = mos_status.get("errors")
    station_errors: dict[str, str] = {}
    if isinstance(raw_errors, Mapping):
        for k, v in raw_errors.items():
            ks = str(k or "").strip()
            if len(ks) == 4 and ks.isalnum() and ks.upper() == ks:
                station_errors[ks] = str(v or "")
    fatal_hits = [msg for msg in station_errors.values() if any(s in msg for s in fatal_subs)]
    if len(fatal_hits) >= 3:
        code = fatal_hits[0].split(":")[-1][:48]
        return f"P1/ResidentMOS 异常断流：{len(fatal_hits)} 站报 {code}"
    non_benign = [msg for msg in station_errors.values() if not any(b in msg for b in benign_subs)]
    if len(non_benign) >= 10:
        code = non_benign[0].split(":")[-1][:48]
        return f"P1/ResidentMOS 大面积报错：{len(non_benign)} 站（{code}）"
    if len(station_errors) >= 20:
        code = next(iter(station_errors.values())).split(":")[-1][:48]
        return f"P1/ResidentMOS 全网报错：{len(station_errors)} 站（{code}）"
    mos_age_h = _age_hours(mos_status.get("at_utc"))
    if mos_age_h is not None and mos_age_h * 3600.0 > 600.0:
        return f"P1/ResidentMOS 状态已停更 {mos_age_h * 60.0:.0f} 分钟"
    fr = status.get("fast_react")
    fr_age_h = _age_hours(fr.get("at_utc")) if isinstance(fr, Mapping) else None
    if fr_age_h is not None and fr_age_h * 3600.0 > 2400.0:
        return f"P1 信封已断流 {fr_age_h * 60.0:.0f} 分钟无新提交"
    if fr is None and started_h is not None and started_h * 3600.0 > 2400.0:
        return f"P1 启动后已 {started_h * 60.0:.0f} 分钟零信封提交"
    return None


def _production_health(
    status: Mapping[str, Any],
    no_p0: Sequence[Mapping[str, str]] = (),
    *,
    mos_status: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Whether the pipeline is producing, not merely whether it is alive.

    The heartbeat only says the process still runs its loop.  On
    2026-08-26 that was true for eleven hours while every ingress reported
    ``database is locked`` and the cycle produced nothing -- one station's
    TAF with no temperature group had taken P0-M to BLOCKED_FAIL_CLOSED,
    and an ungated third writer was holding the SQLite lock.  Both were
    plainly visible in the resident's own status file; nothing read them.
    """

    production = status.get("production")
    inflight = status.get("production_inflight")
    if not isinstance(production, Mapping) or not production:
        # A cycle in flight replaces the completed receipt with an
        # ``production_inflight`` marker, so "no receipt" is the ordinary
        # state for most of a cycle, not a fault -- but the marker carries
        # its own overdue flag, which is the stall signal this card exists
        # for.  Reading only the completed receipt made the card report
        # "未发布" on every render taken mid-cycle.
        if isinstance(inflight, Mapping):
            elapsed = inflight.get("elapsed_sec")
            overdue = bool(inflight.get("overdue"))
            seconds = (
                float(elapsed) if isinstance(elapsed, (int, float)) else None
            )
            note = (
                f"本轮进行中 {seconds:.0f} 秒"
                if seconds is not None else "本轮进行中"
            )
            if overdue:
                after = inflight.get("overdue_after_sec")
                note += (
                    f"，已超时（上限 {float(after):.0f} 秒）"
                    if isinstance(after, (int, float)) else "，已超时"
                )
            # The page is a render, not a live view: this card is read off
            # status.json when the build starts and shown until the next
            # render lands, 30-80 minutes later at current render times.
            # On 2026-09-17 "本轮进行中 1151 秒，已超时" stayed on the page
            # for half an hour after that cycle had finished (1197s at
            # 12:35Z) and a restarted resident had run four more.  A counter
            # that says when it was read is a reading; one that does not is
            # an alarm about a cycle that may no longer exist.
            seen_at = status.get("heartbeat_at")
            if isinstance(seen_at, str) and len(seen_at) >= 16:
                note += f"；状态快照 {seen_at[11:16]}Z"
            mos_alert = _summarize_mos_p1_alert(status, mos_status)
            blocked_lanes: list[str] = []
            if mos_alert:
                note = f"{mos_alert}；{note}"
                blocked_lanes.append(mos_alert)
            return {
                "production_health": (
                    "red" if (mos_alert or (seconds is not None and seconds > 900.0))
                    else ("amber" if overdue else "green")
                ),
                "production_note": note,
                "production_state": "in_flight",
                "production_cycle_seconds": (
                    round(seconds, 1) if seconds is not None else None
                ),
                "production_blocked_lanes": blocked_lanes,
            }
        return {
            "production_health": "amber",
            "production_note": "常驻未发布 production receipt",
        }
    # The receipt's own verdict, before any lane is inspected.  A worker
    # that cannot open the SSOT never reaches a lane, so it publishes a
    # receipt with no lane maps at all: `state=blocked_fail_closed`,
    # `ok=false`, a reason, and `cycle_total` of a fraction of a
    # millisecond because it bailed immediately.  Every test below then
    # passes -- no blocked lanes, no stale `worker_checked_at` (the key is
    # absent on this shape), no slow cycle -- and the card printed
    # "周期正常产出" over a pipeline that had produced nothing for
    # nineteen hours.  Measured 2026-08-31: last decision 08-30T17:18Z,
    # every cycle since fail-closed on
    # `target_database_wal_checkpoint_busy`.  This function's docstring is
    # about catching exactly this and it was reading past it.
    state_word = str(production.get("state") or "").upper()
    fail_closed = (
        production.get("ok") is False
        or "BLOCK" in state_word
        or "FAIL" in state_word
    )
    # A cycle that committed nothing because every scope it judged was a
    # rule saying "not now" -- the P1 entry window, no decision moment, a
    # basket the economics held -- is the cycle doing its job.  The worker
    # still writes it ``blocked_fail_closed`` (it committed nothing), and
    # this branch used to return red before the expected-reason set below
    # was ever read: 2026-10-12 16:01Z the page's banner carried
    # 「生产回执 fail-closed：…all_scopes_refused:p1_entry_window_not_openx4」
    # over four tomorrow scopes waiting for their window (user 「有问题吧」),
    # the shape the 09-25 fix had already cleared for a partial cycle.  Only
    # that shape is let through, to the staleness and lane checks below; a
    # refusal outside the set, a fleet-wide defect or a worker-level failure
    # still reads red here.
    refusals = production.get("blocked_scope_reasons")
    waiting_only = bool(
        fail_closed
        and str(production.get("reason") or "").startswith("all_scopes_refused:")
        and isinstance(refusals, Mapping)
        and refusals
        and all(name in BLOCKED_SCOPE_EXPECTED_REASONS for name in refusals)
    )
    if fail_closed and not waiting_only:
        reason = str(production.get("reason") or "").strip()
        recovery = production.get("connection_recovery")
        if not reason and isinstance(recovery, Mapping):
            reason = str(recovery.get("reason") or "")
        note = "生产回执 fail-closed：" + (
            str(production.get("state") or "未命名状态")
        )
        if reason:
            # A colon chain, and a reader needs three things out of it: the
            # condition, the SUBJECT it happened to, and the innermost
            # cause.  Head-and-tail kept the first segment and the last and
            # dropped everything between -- which is exactly where the
            # subject lives.  Measured 2026-09-10, the card read
            #
            #   生产回执 fail-closed：blocked_fail_closed·
            #   official_ws_evidence_complete_scope_missing…no_registry_scope
            #
            # off a reason that ran
            # ``…scope_missing:1 skipped:<station>:ContractError:
            # …scope_missing:no_registry_scope``.  Head and tail were the
            # SAME phrase, so the line spent both its slots saying one
            # thing twice and dropped the only datum naming what to fix.
            #
            # So: drop a segment that merely repeats an earlier one, drop a
            # bare exception class sitting between two conditions, and
            # print what is left.  Head-and-tail survives as the last
            # resort for a chain still too long to show.
            parts = [seg.strip() for seg in reason.split(":") if seg.strip()]
            seen: set[str] = set()
            kept = [
                seg for seg in parts
                if not (seg in seen or seen.add(seg))
            ]
            lean = [seg for seg in kept if not seg.endswith("Error")] or kept
            joined = ":".join(lean)
            note += "·" + (
                joined if len(joined) <= 120
                else f"{lean[0][:40]}…{':'.join(lean[-2:])[:70]}"
            )
        return {
            "production_health": "red",
            "production_note": note,
            "production_state": str(production.get("state") or ""),
            "production_checked_at": production.get("worker_checked_at"),
            "production_cycle_seconds": None,
            "production_blocked_lanes": [note],
        }
    stale_hours = _age_hours(production.get("worker_checked_at"))
    blocked: list[str] = []
    locked = 0
    for key, label in _PRODUCTION_LANES:
        lane = production.get(key)
        if not isinstance(lane, Mapping):
            continue
        state = str(lane.get("state") or "").upper()
        if "BLOCK" not in state and "FAIL" not in state:
            continue
        reason = str(lane.get("reason") or "")
        detail = reason.split(":")[-1][:40] if reason else ""
        if not detail:
            # A scoped halt (P1 correction/revision, one station-day)
            # carries no lane-level reason -- the detail lives only in the
            # ``blockers`` list, and the status file is overwritten every
            # cycle.  The 2026-08-29 16:03 P1 flap was undiagnosable an
            # hour later because this note read just "P1".
            scoped = [
                b for b in lane.get("blockers") or []
                if isinstance(b, Mapping)
            ]
            if scoped:
                first = scoped[0]
                reason = str(first.get("reason") or "")
                detail = (
                    f"{first.get('station_id')}|{first.get('event_date')}"
                    f"·{reason.split(':')[-1][:40]}"
                )
                if len(scoped) > 1:
                    detail += f" 等{len(scoped)}个站日"
        if not detail:
            # The probability chain is the one lane that blocks on behalf of
            # something else.  It carries no reason and no blockers of its
            # own: it names the stage that failed in ``blocked_stages`` and
            # keeps that stage's blockers one level down.  Reading only the
            # top level printed a bare "概率链" over a fully diagnosed P0-M
            # halt -- three station-days named, in the same document.
            stages = [
                str(item) for item in lane.get("blocked_stages") or []
                if str(item or "").strip()
            ]
            for stage in stages:
                nested = lane.get(stage.replace("-", "").lower())
                scoped = [
                    b for b in (
                        nested.get("blockers")
                        if isinstance(nested, Mapping) else None
                    ) or []
                    if isinstance(b, Mapping)
                ]
                if not scoped:
                    continue
                first = scoped[0]
                nested_reason = str(first.get("reason") or "")
                detail = (
                    f"{stage}·{first.get('station_id')}"
                    f"|{first.get('event_date')}"
                    f"·{nested_reason.split(':')[-1][:40]}"
                )
                if len(scoped) > 1:
                    detail += f" 等{len(scoped)}个站日"
                break
            if not detail and stages:
                detail = "、".join(stages)[:40]
        blocked.append(f"{label}{'·' + detail if detail else ''}")
        if "locked" in reason:
            locked += 1
    notes: list[str] = []
    health = "green"
    mos_alert = _summarize_mos_p1_alert(status, mos_status)
    if mos_alert:
        health = "red"
        notes.append(mos_alert)
        blocked.append(mos_alert)
    # A station with no P0 on its open day leads the line, named with its
    # reason and since when (user 2026-10-18): it is a whole station out,
    # not one scope among the cycle's ordinary waits.
    for row in no_p0:
        notes.append(f"{row['station_id']} 无 P0：{row['reason']}，自 {str(row['since'])[5:]}")
        health = "amber"
    # Partial commitment is the fleet's normal shape: some scopes always sit
    # in a soft per-station refusal.  Name the split instead of painting the
    # whole cycle red -- committed count first, then the top refusal reasons,
    # so the reader sees "the cycle works, these scopes are waiting" rather
    # than an outage banner over nine committed live decisions.
    blocked_scope_count = int(production.get("blocked_scope_count") or 0)
    committed_scope_count = int(production.get("committed_scope_count") or 0)
    if waiting_only:
        notes.append(
            f"本轮无落账：{blocked_scope_count} 个 scope 都在等（"
            + "、".join(
                f"{BLOCKED_SCOPE_REASON_LABELS.get(name, name)}×{count}"
                for name, count in sorted(refusals.items(), key=lambda kv: -kv[1])[:3]
            )
            + "）"
        )
    if blocked_scope_count and committed_scope_count:
        reasons = production.get("blocked_scope_reasons") or {}
        top = "、".join(
            f"{BLOCKED_SCOPE_REASON_LABELS.get(name, name)}×{count}"
            for name, count in sorted(
                reasons.items(), key=lambda kv: -kv[1]
            )[:3]
        )
        # A scope waiting for its window, or one the economics chose to
        # hold, is the cycle doing its job; the split is still named.  Only
        # a reason outside that set -- a stale stage, an expired quote, one
        # nobody has labelled -- makes the lamp amber.  2026-09-25: all 14
        # blocked scopes read "P1 入场窗未开" and the banner carried the cycle
        # as an alert anyway (user: 「还有告警条」).
        if not reasons or any(
            name not in BLOCKED_SCOPE_EXPECTED_REASONS for name in reasons
        ):
            health = "amber"
        notes.append(
            f"{committed_scope_count} 个 scope 落账，"
            f"{blocked_scope_count} 个逐站阻断"
            + (f"（{top}）" if top else "")
        )
    if stale_hours is not None and stale_hours > 1.0:
        health = "red"
        notes.append(f"周期已 {stale_hours:.1f} 小时没有完成")
    if locked:
        health = "red"
        notes.append(f"{locked} 条车道被写锁挡住（单写者门失效？）")
    elif blocked:
        # A blocked lane with no lock error is a genuine fault too, but the
        # kind that usually names one station -- amber, not red.  Escalate
        # only: a stale cycle already went red above and a single blocked
        # lane must not talk it back down.
        if len(blocked) >= 3:
            health = "red"
        elif health == "green":
            health = "amber"
        notes.append("阻断车道：" + "、".join(blocked[:4]))
    # Blocking, beside latency.  The card below names where the seconds
    # inside a cycle went; until 2026-09-09 nothing on this page said a word
    # about the cycles that could not start.  The two are different faults
    # with the same symptom: a round of 533s against a 300s target is worth
    # one line, and the 35-to-53 minute gaps between those rounds -- one
    # capture sweep holding the single writer for its whole 1800s subprocess
    # timeout -- were worth rather more, and got a staleness note that named
    # nobody.  Waiting is judged against the same declared numbers as
    # running: a lane made to wait longer than the whole cycle is meant to
    # take is late by definition.
    overdue_sec = float(
        (
            production.get("target_cycle_runtime")
            if isinstance(production.get("target_cycle_runtime"), Mapping)
            else {}
        ).get("overdue_seconds") or 720.0
    )
    target_for_wait = float(
        (
            production.get("target_cycle_runtime")
            if isinstance(production.get("target_cycle_runtime"), Mapping)
            else {}
        ).get("target_seconds") or 300.0
    )
    waiting = status.get("production_waiting")
    waited = status.get("production_wait")
    wait_sec = None
    wait_by: list[str] = []
    wait_word = ""
    if isinstance(waiting, Mapping) and isinstance(
        waiting.get("waiting_sec"), (int, float)
    ):
        wait_sec = float(waiting["waiting_sec"])
        wait_by = [str(x) for x in (waiting.get("blocked_by") or [])]
        wait_word = "正在等写入轮次"
    elif isinstance(waited, Mapping) and isinstance(
        waited.get("waited_sec"), (int, float)
    ):
        wait_sec = float(waited["waited_sec"])
        wait_by = [str(x) for x in (waited.get("blocked_by") or [])]
        wait_word = "上轮开始前等了"
    if wait_sec is not None and wait_sec > target_for_wait:
        if wait_sec > overdue_sec:
            health = "red"
        elif health == "green":
            health = "amber"
        notes.append(
            f"{wait_word} {wait_sec:.0f} 秒"
            + (f"（被 {'、'.join(wait_by[:3])} 占住）" if wait_by else "")
        )
    cycle_ms = (production.get("stage_timings_ms") or {}).get("cycle_total")
    # From the receipt, so the board judges against what the running daemon
    # targets rather than a number typed here.  The fallbacks are the values
    # declared 2026-09-01 and only apply to a receipt written before they
    # were published.
    cycle_runtime = production.get("target_cycle_runtime")
    cycle_runtime = (
        cycle_runtime if isinstance(cycle_runtime, Mapping) else {}
    )
    target_sec = float(cycle_runtime.get("target_seconds") or 300.0)
    warn_sec = float(cycle_runtime.get("warn_seconds") or 450.0)
    if isinstance(cycle_ms, (int, float)) and cycle_ms > warn_sec * 1000:
        # Judged against the declared target, not against a number typed here.
        # This line used to read "> 600s（常态约 200-350）" -- a threshold and
        # a normal range that agreed with nothing else in the system, so a
        # cycle drifting from 350s to 850s said nothing until it passed 600.
        # That drift happened on 2026-09-01 and took 21 of 28 scopes with it:
        # the compile loop outran a sixty-second quote lease.
        health = "amber" if health == "green" else health
        # Name where the seconds went, on the same line that says there were
        # too many of them.  An overrun used to report only its total, so
        # every diagnosis started by asking the status file a question it had
        # already answered -- and the answer was usually read instead off the
        # point-in-time statement probe, which names whichever query happened
        # to be running, not whichever stage owns the cycle.  Three weeks of
        # "fixed again" came out of that gap.  ``unattributed`` is in the
        # ranking on purpose: a stage added after the last mark shows up here
        # as the biggest consumer rather than as silence.
        stages = production.get("stage_timings_ms") or {}
        top_stages = "、".join(
            f"{name} {float(value) / 1000:.0f}s"
            for name, value in sorted(
                (
                    (str(k), float(v))
                    for k, v in stages.items()
                    if k != "cycle_total" and isinstance(v, (int, float))
                ),
                key=lambda item: -item[1],
            )[:3]
            if value >= 1000.0
        )
        notes.append(
            f"单轮 {cycle_ms / 1000:.0f} 秒"
            f"（目标 {target_sec:.0f}，告警 {warn_sec:.0f}）"
            + (f"：{top_stages}" if top_stages else "")
        )
    return {
        "production_health": health,
        "production_note": "；".join(notes) or "周期正常产出",
        "production_state": str(production.get("state") or ""),
        "production_checked_at": production.get("worker_checked_at"),
        "production_cycle_seconds": (
            round(cycle_ms / 1000.0, 1)
            if isinstance(cycle_ms, (int, float)) else None
        ),
        "production_blocked_lanes": blocked,
        "production_wait_seconds": wait_sec,
        "production_wait_blocked_by": wait_by,
    }


#: The store whose cold tier ``_history_conn`` attaches (charter 238).
COLD_TIER_STORE = ROOT / "data" / "bayes_basket_target_ssot.db"


def _history_conn(conn: sqlite3.Connection, tables: Sequence[str]) -> sqlite3.Connection:
    """The same store, read-only, with ``tables`` read as their whole history.

    User ruling 2026-10-01 (「在外置硬盘」): a section that has to recompute
    days whose rows the cold tier has taken (charter 238) reads them there.
    Only that recompute opens this -- an ordinary paged render reads its
    cached closed days and the SSOT's recent rows, and never the volume.  A
    volume that cannot be read is a section that is not ready (the page
    serves what it had), never a shorter history.
    """

    from scripts.ssot_cold_offload import attach_cold_history  # noqa: PLC0415

    path = next(
        (str(row[2]) for row in conn.execute("PRAGMA database_list") if row[1] == "main"),
        "",
    )
    # The cold tier is the production SSOT's; any other store (a fixture, a
    # copy) has no cold rows and is read as it is.  Callers close only a
    # connection that is not the one they passed.
    if not path or Path(path).resolve() != COLD_TIER_STORE.resolve():
        return conn
    history = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=60.0)
    # It reads the SSOT as much as the section's own connection does, so it
    # yields at the same line (2026-10-16): without the handler a
    # whole-history recompute held its snapshot to the end whatever the WAL
    # did -- the hole a long reader slips through.
    history.set_progress_handler(_render_yield_check, 20_000)
    try:
        attach_cold_history(history, tables)
        history.execute("PRAGMA query_only=1")
    except Exception as exc:  # noqa: BLE001 -- volume missing, refused, or unreadable
        history.close()
        raise SectionNotReady(f"cold_tier_unavailable:{type(exc).__name__}:{str(exc)[:120]}") from exc
    return history


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone() is not None


def _median(values: list[float]) -> float | None:
    return median(values) if values else None


# How many days of runs the cadence read looks back over.  Long enough that a
# family publishing twice a day still yields a handful of intervals, short
# enough that a schedule change from last month does not set the expectation
# for today.
RUN_CADENCE_WINDOW_DAYS = 6


def collect_run_cadence(
    conn: sqlite3.Connection,
) -> dict[str, list[dict[str, Any]]]:
    """Recent runs per family: when each was issued and when it landed.

    ``collect_recent_runs`` over ``RUN_CADENCE_WINDOW_DAYS``.  This used to
    be its own read, grouping six days of member rows by run with the
    capture time fetched off every row (no index carries it): 58 s on a
    quiet disk on 2026-10-01, 1,541-1,972 s on the swapping machine, and on
    the page's default half-hour lifetime it alone asked the research render
    for 3,000 s an hour while the render had ~800 to give -- every other
    heavy page starved behind it.  The recent-runs read answers the same
    question off ``calibration_native_member_skill_idx`` and two rowid
    lookups per (run, day): 5.5 s for the same six days.  ``stations`` is the
    run's largest single-day count, as the recent read already reports it;
    the cadence medians read only the run and capture times.
    """

    return collect_recent_runs(
        conn, window_hours=RUN_CADENCE_WINDOW_DAYS * 24
    )


#: How far back the every-run read of recent runs looks.  The cadence read
#: above walks six days of member rows (58 s on 2026-10-01) and so lives on a
#: page; served from that page when production leaves no gap it was 9.4 h old
#: that afternoon, the newest run of every family was missing from it, and
#: the 发布时间 table printed 「—」 for every global model's arrival.  Thirty-six
#: hours covers every run an open day can still be served from.
RECENT_RUNS_WINDOW_HOURS = 36
#: Per (run, target day): stations, and the first and last row's rowid --
#: rows land in capture order, so the first row's ``archive_query_at_utc`` is
#: the run's arrival for that day and the last row's is its newest top-up.
#: A covering range on ``calibration_native_member_skill_idx`` (1.7 s for six
#: families on 2026-10-01); only the two rowids per group are looked up.
#: The recent runs' groups kept between paged runs (``_recent_run_groups``).
RECENT_RUN_GROUPS_FILE = "_recent_run_groups.json"
#: A first read, per family: each (run, target day, station) with its first
#: and last rowid, as of ``top``.
RECENT_RUN_STATIONS_SQL = (
    "SELECT native_run_init_utc, target_local_date, station_id, MIN(rowid), MAX(rowid)"
    " FROM calibration_native_ensemble_historical_member_run"
    " INDEXED BY calibration_native_member_skill_idx"
    " WHERE ensemble_system_id=? AND transport_provider_id=?"
    " AND qc_status IN ('ACCEPTED','QUARANTINED')"
    " AND target_local_date>=? AND native_run_init_utc>=? AND rowid<=?"
    " GROUP BY native_run_init_utc, target_local_date, station_id"
)


def _recent_run_groups(
    conn: sqlite3.Connection, since_day: str, since_run: str,
) -> dict[tuple[str, str, str], tuple[set[str], int, int]]:
    """Each family's (run, target day): its stations and first/last rowid.

    User 2026-11-03 「前端所有都是改为只读按日增量的部分」: every half hour the
    36-hour GROUP BY re-read every member row of every recent run (14 s
    warm, 355 s under load).  The member table only grows, so a paged run
    keeps the groups with the highest rowid folded and reads only the rows
    past it; a group leaves once its run or day falls out of the window.
    """

    families = {(system_id, transport) for system_id, _l, transport, _b in MEMBER_FAMILIES}
    salt = hashlib.sha256(json.dumps(sorted(families)).encode("utf-8")).hexdigest()
    top = int(conn.execute(
        "SELECT COALESCE(MAX(rowid), 0) FROM calibration_native_ensemble_historical_member_run"
    ).fetchone()[0])
    memo = _load_closed_readings(RECENT_RUN_GROUPS_FILE) if _PAGED_RUN else {}
    groups: dict[tuple[str, str, str], list[Any]] = {}

    def _fold(system_id: str, run: Any, day: Any, station: Any, first: int, last: int) -> None:
        slot = groups.setdefault((system_id, str(run), str(day)), [set(), first, last])
        slot[0].add(str(station))
        slot[1] = min(slot[1], first)
        slot[2] = max(slot[2], last)

    if (
        memo.get("salt") == salt and isinstance(memo.get("top_rowid"), int)
        and memo["top_rowid"] <= top and isinstance(memo.get("groups"), list)
    ):
        for system_id, run, day, stations, first, last in memo["groups"]:
            groups[(system_id, run, day)] = [set(stations), int(first), int(last)]
        for system_id, transport, run, day, station, rowid in conn.execute(
            "SELECT ensemble_system_id, transport_provider_id, native_run_init_utc,"
            " target_local_date, station_id, rowid"
            " FROM calibration_native_ensemble_historical_member_run"
            " WHERE rowid>? AND rowid<=? AND qc_status IN ('ACCEPTED','QUARANTINED')",
            (int(memo["top_rowid"]), top),
        ):
            if (str(system_id), str(transport)) in families and run is not None:
                _fold(str(system_id), run, day, station, int(rowid), int(rowid))
    else:
        for system_id, transport in sorted(families):
            for run, day, station, first, last in conn.execute(
                RECENT_RUN_STATIONS_SQL, (system_id, transport, since_day, since_run, top)
            ):
                _fold(system_id, run, day, station, int(first), int(last))
    kept = {
        key: slot for key, slot in groups.items()
        if key[2] >= since_day and key[1] >= since_run
    }
    if _PAGED_RUN:
        _save_closed_readings(RECENT_RUN_GROUPS_FILE, {
            "salt": salt, "top_rowid": top,
            "groups": [[*key, sorted(slot[0]), slot[1], slot[2]] for key, slot in sorted(kept.items())],
        })
    return {key: (slot[0], int(slot[1]), int(slot[2])) for key, slot in kept.items()}


def collect_recent_runs(
    conn: sqlite3.Connection,
    *,
    window_hours: float = RECENT_RUNS_WINDOW_HOURS,
) -> dict[str, list[dict[str, Any]]]:
    """The last day and a half of runs per family, read every render.

    Same row shape as ``collect_run_cadence`` plus ``days``: per target day
    the run was read for, how many stations it holds.  A run read for a day
    only for the stations listed at the time shows here as the short count
    it is (ICON's 10-03 00Z held 4 of 44 until 2026-10-01 13:33Z).
    """

    since = _now() - timedelta(hours=window_hours)
    since_run = since.strftime("%Y-%m-%dT%H:%M:%SZ")
    since_day = since.date().isoformat()
    grouped: dict[str, dict[str, dict[str, Any]]] = {
        system_id: {} for system_id, _l, _t, _b in MEMBER_FAMILIES
    }
    rowids: list[int] = []
    for (system_id, run, day), (stations, first_id, last_id) in sorted(
        _recent_run_groups(conn, since_day, since_run).items()
    ):
        entry = grouped[system_id].setdefault(run, {"days": {}, "first": [], "last": []})
        entry["days"][day] = len(stations)
        entry["first"].append(first_id)
        entry["last"].append(last_id)
        rowids.extend((first_id, last_id))
    query_at: dict[int, str] = {}
    for start in range(0, len(rowids), 500):
        chunk = rowids[start:start + 500]
        query_at.update(
            (int(rowid), str(at))
            for rowid, at in conn.execute(
                "SELECT rowid, archive_query_at_utc"
                " FROM calibration_native_ensemble_historical_member_run"
                f" WHERE rowid IN ({','.join('?' * len(chunk))})",
                chunk,
            )
        )
    out: dict[str, list[dict[str, Any]]] = {}
    for system_id, runs in grouped.items():
        rows = []
        for run in sorted(runs, reverse=True):
            entry = runs[run]
            firsts = [query_at[i] for i in entry["first"] if i in query_at]
            lasts = [query_at[i] for i in entry["last"] if i in query_at]
            capture = min(firsts) if firsts else None
            rows.append({
                "run_utc": run,
                "stations": max(entry["days"].values()),
                "capture_utc": capture,
                "last_capture_utc": max(lasts) if lasts else None,
                "run_age_hours": _age_hours(run),
                "capture_age_hours": _age_hours(capture),
                "days": dict(sorted(entry["days"].items())),
            })
        out[system_id] = rows
    return out


def _merge_recent_runs(
    cadence: Mapping[str, list[dict[str, Any]]],
    recent: Mapping[str, list[dict[str, Any]]],
) -> dict[str, list[dict[str, Any]]]:
    """The paged cadence with its last day and a half replaced by a fresh read.

    A run in both is taken from the fresh read; older runs keep the page's
    rows, which only feed the cycle and delay medians.
    """

    merged: dict[str, list[dict[str, Any]]] = {}
    for system_id in set(cadence) | set(recent):
        fresh = list(recent.get(system_id) or [])
        seen = {row["run_utc"] for row in fresh}
        rows = fresh + [
            row for row in cadence.get(system_id) or []
            if row.get("run_utc") not in seen
        ]
        rows.sort(key=lambda row: str(row.get("run_utc") or ""), reverse=True)
        merged[system_id] = rows
    return merged


MEMBER_SEAT_COUNTS_FILE = "_member_seat_counts.json"


def _seat_set_counts(conn: sqlite3.Connection) -> list[tuple[str, int]]:
    """Evidence rows per selected member set, counted incrementally.

    The selection evidence is append-only and has no index on the member set,
    so the GROUP BY read all 739k rows every time (query-plan guard,
    2026-10-15).  The counts up to the last rowid read are kept beside the
    section pages and only rows past it are read, by rowid.  Rows moved out
    by the retention lane stay counted: the figure is how often a family was
    selected, not how many of those rows are still on disk.
    """

    kept = _load_closed_readings(MEMBER_SEAT_COUNTS_FILE)
    counts: dict[str, int] = {
        str(k): int(v) for k, v in (kept.get("counts") or {}).items()
    }
    last = int(kept.get("last_rowid") or 0)
    newest = last
    for rowid, members in conn.execute(
        "SELECT rowid, selected_system_ids_json"
        " FROM calibration_cross_native_ensemble_selection_evidence"
        " WHERE rowid>?",
        (last,),
    ):
        key = str(members or "")
        counts[key] = counts.get(key, 0) + 1
        newest = max(newest, int(rowid))
    if newest != last:
        _save_closed_readings(
            MEMBER_SEAT_COUNTS_FILE, {"last_rowid": newest, "counts": counts}
        )
    return sorted(counts.items())


#: Per family and target day: rows, stations and the highest rowid, kept
#: across paged runs by ``_member_depth_counts``.
RENDER_MEMBER_DEPTH_DAYS = "_member_depth_days.json"
#: Bumped when what a kept day holds changes.
MEMBER_DEPTH_MEMO_VERSION = 1
#: Target days older than this are counted again every run: the cold
#: offload (scripts/ssot_cold_offload.py, MEMBER_RUN_HOT_DAYS = 90) moves
#: member rows past its hot window out of the store, and that is the only
#: path that removes one (the table's trigger refuses a DELETE otherwise).
#: Five days inside the offload's line, so a day it is still taking from is
#: in the recount.  Pinned against the offload's constant by the test.
MEMBER_DEPTH_RECOUNT_OLDER_THAN_DAYS = 85


def _member_depth_counts(conn: sqlite3.Connection) -> dict[str, tuple[int, int, int, int | None]]:
    """Per family: rows, stations, target days and the highest rowid.

    2026-10-27 (user 「把成员深度和真值落位改成增量读」): the counts walked
    every family's whole slice of ``calibration_native_member_skill_idx``
    -- ~10M entries -- every run, and on the swapping host one walk took 24
    minutes, crossed the WAL yield line and never landed (the page sat 44
    hours old).  The member table only grows, except the cold offload taking
    days past its hot window, so a paged run keeps each family's per-day
    rows and stations with the table's highest rowid at the time; the next
    run adds the rows above that rowid and counts the days near the offload
    line again.  A family is built whole the first time, and kept as soon
    as it is, so a build cut short by a yield is not started over.
    """

    top = int(conn.execute(
        "SELECT (SELECT COALESCE(MAX(rowid), 0) FROM calibration_native_ensemble_historical_member_run)"
    ).fetchone()[0])
    memo = _load_closed_readings(RENDER_MEMBER_DEPTH_DAYS) if _PAGED_RUN else {}
    families: dict[str, Any] = (
        dict(memo.get("families") or {})
        if memo.get("version") == MEMBER_DEPTH_MEMO_VERSION else {}
    )
    recount_before = (
        _now().date() - timedelta(days=MEMBER_DEPTH_RECOUNT_OLDER_THAN_DAYS)
    ).isoformat()

    def save() -> None:
        if _PAGED_RUN:
            _save_closed_readings(RENDER_MEMBER_DEPTH_DAYS, {
                "version": MEMBER_DEPTH_MEMO_VERSION, "families": families,
            })

    def usable(entry: Any, transport: str) -> bool:
        return (
            isinstance(entry, dict) and entry.get("transport") == transport
            and isinstance(entry.get("top_rowid"), int) and entry["top_rowid"] <= top
            and isinstance(entry.get("days"), dict)
        )

    # The rows above each kept family's rowid: one rowid range per distinct
    # kept rowid (families built in different runs hold different ones).
    kept = {
        system_id: families[system_id]
        for system_id, _l, transport, _b in MEMBER_FAMILIES
        if usable(families.get(system_id), transport)
    }
    for since in sorted({int(entry["top_rowid"]) for entry in kept.values()}):
        if since >= top:
            continue
        for system_id, transport, day, station, qc, rows, last in conn.execute(
            "SELECT ensemble_system_id, transport_provider_id, target_local_date,"
            " station_id, qc_status, COUNT(*), MAX(rowid)"
            " FROM calibration_native_ensemble_historical_member_run"
            " WHERE rowid > ? AND rowid <= ? GROUP BY 1,2,3,4,5",
            (since, top),
        ):
            entry = kept.get(str(system_id))
            if entry is None or entry["transport"] != str(transport) or int(entry["top_rowid"]) != since:
                continue
            if str(qc) not in entry["qc"]:
                entry["qc"].append(str(qc))
            held = entry["days"].setdefault(str(day), [0, [], 0])
            held[0] += int(rows)
            if str(station) not in held[1]:
                held[1].append(str(station))
            held[2] = max(int(held[2]), int(last))
    for system_id, entry in kept.items():
        entry["top_rowid"] = top
        # The days the offload may have taken from, counted again.
        old = sorted(day for day in entry["days"] if day < recount_before)
        for start in range(0, len(old), 200):
            chunk = old[start:start + 200]
            for day in chunk:
                entry["days"].pop(day, None)
            if not entry["qc"]:
                continue
            for day, station, rows, last in conn.execute(
                "SELECT target_local_date, station_id, COUNT(*), MAX(rowid)"
                " FROM calibration_native_ensemble_historical_member_run"
                " INDEXED BY calibration_native_member_skill_idx"
                " WHERE ensemble_system_id=? AND transport_provider_id=?"
                f" AND qc_status IN ({','.join('?' * len(entry['qc']))})"
                f" AND target_local_date IN ({','.join('?' * len(chunk))})"
                " AND rowid <= ? GROUP BY 1,2",
                (system_id, entry["transport"], *entry["qc"], *chunk, top),
            ):
                held = entry["days"].setdefault(str(day), [0, [], 0])
                held[0] += int(rows)
                held[1].append(str(station))
                held[2] = max(int(held[2]), int(last))
    if kept:
        save()
    # A family with nothing kept is read whole, and kept at once.
    for system_id, _label, transport, _backfillable in MEMBER_FAMILIES:
        if system_id in kept:
            continue
        entry = {"transport": transport, "top_rowid": top, "qc": [], "days": {}}
        for qc, day, station, rows, last in conn.execute(
            "SELECT qc_status, target_local_date, station_id, COUNT(*), MAX(rowid)"
            " FROM calibration_native_ensemble_historical_member_run"
            " INDEXED BY calibration_native_member_skill_idx"
            " WHERE ensemble_system_id=? AND transport_provider_id=? AND rowid <= ?"
            " GROUP BY 1,2,3",
            (system_id, transport, top),
        ):
            if str(qc) not in entry["qc"]:
                entry["qc"].append(str(qc))
            held = entry["days"].setdefault(str(day), [0, [], 0])
            held[0] += int(rows)
            if str(station) not in held[1]:
                held[1].append(str(station))
            held[2] = max(int(held[2]), int(last))
        families[system_id] = entry
        kept[system_id] = entry
        save()
    out: dict[str, tuple[int, int, int, int | None]] = {}
    for system_id, entry in kept.items():
        days = {day: held for day, held in entry["days"].items() if int(held[0]) > 0}
        stations = {station for held in days.values() for station in held[1]}
        out[system_id] = (
            sum(int(held[0]) for held in days.values()),
            len(stations),
            len(days),
            max((int(held[2]) for held in days.values()), default=None),
        )
    return out


def collect_member_depth(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """Per family: how deep its training history is, and how many seats it won.

    Split out of ``collect_members`` on 2026-09-24.  None of these numbers
    colour the banner light -- they move by days -- so they are a
    slow-moving section of their own and ``members`` keeps only what the
    light is computed from.

    The counts come off ``calibration_native_member_skill_idx``, whose
    (system, transport) prefix covers station and target day, and the
    newest capture is the one row at the family's highest rowid (rows land
    in capture order, which ``collect_recent_runs`` relies on too).  The
    seats are one pass over the selection evidence grouped by its member
    set.  The old reads fetched every member row for its capture time and
    scanned the evidence once per family: 187-500 s a render on 2026-09-24,
    1,396 s on 2026-10-02 on the swapping machine, against ~40 s for the
    index walk plus ~20 s for the one evidence pass.
    """

    seat_sets = _seat_set_counts(conn)
    counts = _member_depth_counts(conn)
    depth: dict[str, dict[str, Any]] = {}
    for system_id, _label, _transport, _backfillable in MEMBER_FAMILIES:
        rows, stations, days, last_rowid = counts[system_id]
        latest = None
        if last_rowid is not None:
            found = conn.execute(
                "SELECT archive_query_at_utc"
                " FROM calibration_native_ensemble_historical_member_run"
                " WHERE rowid=?",
                (last_rowid,),
            ).fetchone()
            latest = found[0] if found else None
        depth[system_id] = {
            "member_rows": rows,
            "stations": stations,
            "training_days": days,
            "latest_capture_utc": latest,
            "seats_won": sum(
                int(count) for members, count in seat_sets
                if system_id in str(members or "")
            ),
        }
    return depth


#: The newest run per family, off ``calibration_native_member_skill_idx``'s
#: (system, transport, qc_status, target_local_date) prefix: a range over
#: the last few target days, both qc values -- the index entries of recent
#: days only.  A run cannot forecast a day before its own, so a family's
#: newest run has rows at or after its init date; one inside the window is
#: found here, and a family with nothing in the window (it has stopped
#: arriving) falls back to the exact read below.  Replaced on 2026-09-24 a
#: read of the member table's last 300,000 rows (8.5 s on a quiet disk,
#: 43-154 s on the saturated one), which itself replaced the exact read per
#: family (4 s quiet, 462 s saturated).  Pinned in test_dashboard_query_shapes.
MEMBER_RECENT_RUN_SQL = (
    "SELECT MAX(native_run_init_utc)"
    " FROM calibration_native_ensemble_historical_member_run"
    " WHERE ensemble_system_id=? AND transport_provider_id=?"
    " AND qc_status IN ('ACCEPTED','QUARANTINED') AND target_local_date>=?"
)
MEMBER_RECENT_RUN_DAYS = 3
#: The exact read, for a family with nothing in the recent window (one
#: that has stopped arriving): a covering search of
#: ``calibration_native_member_skill_idx`` over every row it ever captured.
MEMBER_LATEST_RUN_SQL = (
    "SELECT MAX(native_run_init_utc)"
    " FROM calibration_native_ensemble_historical_member_run"
    " WHERE ensemble_system_id=? AND transport_provider_id=?"
)


def collect_members(
    conn: sqlite3.Connection,
    cadence: dict[str, list[dict[str, Any]]],
    depth: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Per family: is it still arriving, how deep is its training history.

    "Still arriving" is judged against the family's own observed rhythm, not
    a shared hour count.  The families publish on different schedules and
    land with different delays -- a fixed threshold either lets a six-hourly
    family sleep through a missed cycle or paints a twice-daily one amber
    every afternoon.  The history depth comes from ``collect_member_depth``.
    """

    rows = []
    recent_floor = (
        _now() - timedelta(days=MEMBER_RECENT_RUN_DAYS)
    ).strftime("%Y-%m-%d")
    for system_id, label, transport, backfillable in MEMBER_FAMILIES:
        latest_run = conn.execute(
            MEMBER_RECENT_RUN_SQL, (system_id, transport, recent_floor)
        ).fetchone()[0]
        if latest_run is None:
            latest_run = conn.execute(
                MEMBER_LATEST_RUN_SQL, (system_id, transport)
            ).fetchone()[0]
        family = depth.get(system_id) or {}
        record = (
            family.get("member_rows"), family.get("stations"),
            family.get("training_days"), latest_run,
            family.get("latest_capture_utc"),
        )
        seats = family.get("seats_won")
        run_age = _age_hours(record[3])
        recent = cadence.get(system_id, [])
        latest = recent[0] if recent else None
        # The gap between issue times is the family's publication rhythm; the
        # gap between issue and capture is how long its archive takes to
        # publish and us to pull.  The next run is only late once both have
        # elapsed.
        gaps = [
            a["run_age_hours"] - b["run_age_hours"]
            for a, b in zip(recent[1:], recent[:-1])
            if a["run_age_hours"] is not None and b["run_age_hours"] is not None
        ][:8]
        lags = [
            r["run_age_hours"] - r["capture_age_hours"]
            for r in recent[:8]
            if r["run_age_hours"] is not None
            and r["capture_age_hours"] is not None
        ]
        cycle_hours = _median([g for g in gaps if g > 0])
        lag_hours = _median([lag for lag in lags if lag >= 0])
        due_in_hours = None
        overdue_hours = None
        if run_age is not None and cycle_hours and lag_hours is not None:
            due_in_hours = cycle_hours + lag_hours - run_age
            overdue_hours = -due_in_hours
        if run_age is None:
            health = "red"
            note = "从未入库"
        elif overdue_hours is None:
            # Not enough history to know the rhythm -- fall back to the hour
            # count, which is all we can say without it.
            health = ("red" if run_age > 36
                      else "amber" if run_age > 18 else "green")
            note = (f"最新 run {run_age:.0f} 小时前"
                    + ("，慢于常态" if run_age > 18 else ""))
        # A run that is late by less than one whole cycle has not cost us a
        # cycle yet -- publication times wander by hours and a light that
        # comes on for that is on most of the day.  Amber is one missed
        # cycle, red is more than two.
        elif overdue_hours > 2.5 * cycle_hours:
            health = "red"
            note = (f"已漏掉 {overdue_hours / cycle_hours:.0f} 轮，"
                    f"最新 run 是 {run_age:.0f} 小时前的")
        elif overdue_hours > cycle_hours:
            health = "amber"
            note = (f"漏了一轮：按 {cycle_hours:.0f} 小时一轮，"
                    f"下一轮已晚 {overdue_hours:.1f} 小时")
        else:
            health = "green"
            note = (f"按 {cycle_hours:.0f} 小时一轮在更新"
                    if overdue_hours <= 0 else
                    f"按 {cycle_hours:.0f} 小时一轮在更新，"
                    f"下一轮晚了 {overdue_hours:.1f} 小时，仍在正常抖动内")
        rows.append({
            "label": label,
            "system_id": system_id,
            "member_rows": record[0],
            "stations": record[1],
            "training_days": record[2],
            "latest_run_utc": record[3],
            "latest_capture_utc": record[4],
            "run_age_hours": run_age,
            "latest_capture_age_hours": (
                latest["capture_age_hours"] if latest
                else _age_hours(record[4])
            ),
            "latest_run_stations": latest["stations"] if latest else None,
            "previous_run_utc": recent[1]["run_utc"] if len(recent) > 1 else None,
            "cycle_hours": cycle_hours,
            "publish_lag_hours": lag_hours,
            "due_in_hours": due_in_hours,
            "overdue_hours": overdue_hours,
            "runs_recent": recent[:6],
            "runs_window_days": RUN_CADENCE_WINDOW_DAYS,
            "seats_won": seats,
            "backfillable": backfillable,
            "health": health,
            "note": note,
        })
    return rows


ADMISSION_OPEN_DECISION_HOURS = 12.0
ADMISSION_UNSEATED_GRACE_HOURS = 1.0


def collect_member_admission(
    conn: sqlite3.Connection,
    members: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Per family and open event day: the run P0 actually serves (入围).

    The family lamps say what was CAPTURED -- the newest run in the member
    table, whatever day it was fetched for.  That is not what a decision
    reads.  2026-09-18: ICON's 00Z run landed at 09:49Z for 09-18 and the
    lamp read fresh, while every P0 for 09-19 kept serving ICON's 09-17 12Z
    run all day, because the 09-19 fetch of the 00Z run failed on a cut
    transfer.  Read off each station's newest committed P0 per event day:
    which run of each family it seats (weight > 0), on how many stations,
    against the newest run captured for that day and the family's newest run
    overall.

    Lit only for days at D+1 or nearer, the same floor the packet-coverage
    lamp uses: a D+2 day legitimately runs on older cycles for most of the
    day.  Amber for a run captured for the day an hour ago and still not
    seated, or for a day served an OLDER run than a nearer day is -- the
    run the nearer day got covers this one too, so this day's own fetch of
    it failed or never ran (the 09-18 ICON case: 09-18 on 00Z, 09-19 still
    on the day before's 12Z).  Comparing against the family's newest run
    instead would light every evening, when a 12Z run lands for D+2 only by
    contract.  Red when fewer than half the day's stations seat the family.
    """

    now = _now()
    today = now.date()
    decided_floor = (
        now - timedelta(hours=ADMISSION_OPEN_DECISION_HOURS)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    near_floor = (today + timedelta(days=1)).isoformat()
    by_family = {
        system_id: (label, transport)
        for system_id, label, transport, _b in MEMBER_FAMILIES
    }
    member_by_system = {
        str(m.get("system_id")): m for m in members or []
        if isinstance(m, Mapping)
    }
    try:
        station_tz: dict[str, str] = {
            str(st): str(tz)
            for st, tz in conn.execute(
                "SELECT station_id, settlement_timezone"
                " FROM calibration_station_market_timezone_binding"
                " WHERE settlement_timezone IS NOT NULL"
            ).fetchall()
            if st and tz
        }
    except sqlite3.Error:
        station_tz = {}
    try:
        member_run_cols = {
            str(r[1])
            for r in conn.execute(
                "PRAGMA table_info(calibration_native_ensemble_historical_member_run)"
            ).fetchall()
        }
    except sqlite3.Error:
        member_run_cols = set()
    has_member_station_col = "station_id" in member_run_cols
    try:
        has_activation_table = bool(
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table'"
                " AND name='calibration_native_ensemble_activation'"
            ).fetchone()
        )
    except sqlite3.Error:
        has_activation_table = False

    def _station_day_open(station: str, day: str) -> bool:
        tz_name = station_tz.get(station)
        if not tz_name:
            return True
        try:
            return now.astimezone(ZoneInfo(tz_name)).date().isoformat() <= day
        except (KeyError, ValueError, OSError):
            return True

    days: dict[str, dict[str, Any]] = {}
    for offset in range(0, 4):
        day = (today + timedelta(days=offset)).isoformat()
        latest = conn.execute(
            "SELECT station_id, MAX(decision_at_utc)"
            " FROM basket_probability_envelope"
            " WHERE state='COMMITTED' AND event_date=? AND stage='P0'"
            " GROUP BY station_id",
            (day,),
        ).fetchall()
        if not latest or max(str(r[1]) for r in latest) < decided_floor:
            continue
        # Only stations whose local calendar day has not ended yet can still
        # advance to newer runs for ``day``.  Between ~16Z and 24Z UTC the 32
        # eastern-hemisphere stations have already closed ``today`` on older
        # runs while the 16 western-hemisphere stations are still live on
        # newer runs; pooling closed stations into the mode pinned ``served``
        # to 00Z and falsely lit ``captured_not_seated`` every evening.
        open_latest = [
            (str(st), str(dec))
            for st, dec in latest
            if _station_day_open(str(st), day)
        ]
        if not open_latest:
            continue
        seated: dict[str, Counter] = {s: Counter() for s in by_family}
        station_runs: dict[str, dict[str, str]] = {s: {} for s in by_family}
        for station, decided in open_latest:
            row = conn.execute(
                "SELECT json_extract(lineage_json,'$.run_init_utc_by_system_json'),"
                " json_extract(lineage_json,'$.system_weights_json')"
                " FROM basket_probability_envelope"
                " WHERE station_id=? AND event_date=? AND state='COMMITTED'"
                " AND decision_at_utc=? AND stage='P0' LIMIT 1",
                (station, day, decided),
            ).fetchone()
            if row is None:
                continue
            try:
                runs = json.loads(row[0] or "{}")
                weights = json.loads(row[1] or "{}")
            except (TypeError, ValueError):
                continue
            for system_id in by_family:
                if float(weights.get(system_id) or 0.0) > 0.0 and runs.get(system_id):
                    run_str = str(runs[system_id])
                    seated[system_id][run_str] += 1
                    station_runs[system_id][station] = run_str
        days[day] = {
            "stations": len(open_latest),
            "open_stations": {st for st, _ in open_latest},
            "seated": seated,
            "station_runs": station_runs,
        }
    families = []
    for system_id, (label, transport) in by_family.items():
        member = member_by_system.get(system_id, {})
        newest = member.get("latest_run_utc")
        rows = []
        worst = "green"
        worst_note = ""
        nearer_newest: str | None = None
        # Charter 270: a system with no certificate yet seats nowhere by
        # design (the operational AIGEFS, about ten closed days).
        certifying = None
        for day, info in sorted(days.items()):
            counts: Counter = info["seated"][system_id]
            open_stations: set[str] = info["open_stations"]
            served_by_station: dict[str, str] = info["station_runs"][system_id]
            served, served_n = (counts.most_common(1)[0] if counts else (None, 0))
            if has_member_station_col and open_stations:
                open_list = sorted(open_stations)
                placeholders = ",".join("?" for _ in open_list)
                captured = conn.execute(
                    "SELECT MAX(native_run_init_utc)"
                    " FROM calibration_native_ensemble_historical_member_run"
                    " WHERE ensemble_system_id=? AND transport_provider_id=?"
                    " AND qc_status='ACCEPTED' AND target_local_date=?"
                    f" AND station_id IN ({placeholders})",
                    (system_id, transport, day, *open_list),
                ).fetchone()[0]
                captured_at = None
                if captured:
                    captured_at = conn.execute(
                        "SELECT MIN(archive_query_at_utc)"
                        " FROM calibration_native_ensemble_historical_member_run"
                        " WHERE ensemble_system_id=? AND transport_provider_id=?"
                        " AND qc_status='ACCEPTED' AND target_local_date=?"
                        " AND native_run_init_utc=?"
                        f" AND station_id IN ({placeholders})",
                        (system_id, transport, day, captured, *open_list),
                    ).fetchone()[0]
            else:
                captured = conn.execute(
                    "SELECT MAX(native_run_init_utc)"
                    " FROM calibration_native_ensemble_historical_member_run"
                    " WHERE ensemble_system_id=? AND transport_provider_id=?"
                    " AND qc_status='ACCEPTED' AND target_local_date=?",
                    (system_id, transport, day),
                ).fetchone()[0]
                captured_at = None
                if captured:
                    captured_at = conn.execute(
                        "SELECT MIN(archive_query_at_utc)"
                        " FROM calibration_native_ensemble_historical_member_run"
                        " WHERE ensemble_system_id=? AND transport_provider_id=?"
                        " AND qc_status='ACCEPTED' AND target_local_date=?"
                        " AND native_run_init_utc=?",
                        (system_id, transport, day, captured),
                    ).fetchone()[0]
            seated_n = sum(counts.values())
            flag, health, note = "ok", "green", ""
            behind_h = None
            if served and newest:
                try:
                    behind_h = (
                        datetime.fromisoformat(str(newest).replace("Z", "+00:00"))
                        - datetime.fromisoformat(str(served).replace("Z", "+00:00"))
                    ).total_seconds() / 3600.0
                except ValueError:
                    behind_h = None
            captured_age = _age_hours(captured_at)
            near = day <= near_floor
            if info["stations"] and seated_n * 2 < info["stations"] and (
                certifying := (
                    certifying if certifying is not None
                    else system_id in _systems_without_certificate(conn, [system_id])
                )
            ):
                flag = "certifying"
                note = "攒证书中：还没有在役证书，约 10 个闭日后入座"
            elif info["stations"] and seated_n * 2 < info["stations"]:
                cert_open = _certified_open_station_count(
                    conn, system_id, open_stations, now.strftime("%Y-%m-%dT%H:%M:%SZ")
                )
                if cert_open is not None and cert_open * 2 < info["stations"]:
                    flag = "certifying"
                    health = "green"
                    note = f"开放站仅 {cert_open}/{info['stations']} 站持有在役证书，攒证书中"
                else:
                    flag = "absent"
                    # The far day's own contract run (ICON/ECCC D-2 12Z) lands in
                    # the evening, and only certified earlier runs seat before it
                    # -- so short there is expected for part of the day, but not
                    # invisible: 2026-10-01 audit, 9 in 10 P0s 48-60 h out lacked
                    # ECCC or ICON while this lamp read green.
                    health = "red" if near else "amber"
                    note = f"{seated_n}/{info['stations']} 站的 P0 里有这家"
            elif captured and served and captured > served and (
                captured_age is None
                or captured_age >= ADMISSION_UNSEATED_GRACE_HOURS
            ):
                flag = "captured_not_seated"
                health = "amber" if near else "green"
                note = "这一天已采到更新的一轮，P0 还没用上"
            elif info["stations"] and seated_n * 10 < info["stations"] * 9:
                # 2026-10-01 14Z: AIGEFS, ECCC and ICON each sat in 30-31 of
                # the 45 D+1 P0s and every lamp read green -- only "fewer
                # than half" was ever lit.  Same-day runs that cannot cover a
                # station's started day cost two or three stations, not ten.
                flag = "short"
                health = "amber"
                note = f"{seated_n}/{info['stations']} 站的 P0 里有这家"
            elif served and nearer_newest and served < nearer_newest:
                flag = "day_behind"
                health = "amber" if near else "green"
                note = (f"比更近的一天用的轮次旧（那边已是 {nearer_newest[5:13]}Z）"
                        + ("，这一天没采到新一轮" if captured == served else ""))
            # Follow-run admission check: when every open station that captured
            # ``captured`` and is NOT yet seated on ``>= captured`` is legitimately
            # ineligible under ``follow_serving_ready`` (e.g. ICON 06Z/18Z partial
            # station certificates, or AIGEFS/AIFS/ECCC same-day runs whose scope is
            # trained by a longer lead), all eligible stations are already seated.
            if (flag == "captured_not_seated" and has_member_station_col
                    and has_activation_table and captured):
                from bayes_basket_target.follow_run import (  # noqa: PLC0415
                    AIFS_FAMILY,
                    AIGEFS_FAMILY,
                    ECCC_FAMILY,
                    ICON_FAMILY,
                    follow_serving_ready,
                )
                follow_family: str | None = None
                if system_id == "DWD_ICON_GLOBAL_EPS" and str(captured)[11:13] in {"06", "18"}:
                    follow_family = ICON_FAMILY
                elif system_id == "NOAA_AIGEFS_OPS_025":
                    follow_family = AIGEFS_FAMILY
                elif system_id == "ECMWF_AIFS_ENS_GLOBAL":
                    follow_family = AIFS_FAMILY
                elif system_id == "ECCC_GEM_GLOBAL_ENS":
                    follow_family = ECCC_FAMILY
                if follow_family is not None:
                    captured_stations = [
                        (str(st), str(tz or station_tz.get(str(st)) or ""))
                        for st, tz in conn.execute(
                            "SELECT DISTINCT r.station_id, z.settlement_timezone "
                            "FROM calibration_native_ensemble_historical_member_run r "
                            "LEFT JOIN calibration_station_market_timezone_binding z "
                            "ON z.station_id=r.station_id "
                            "WHERE r.ensemble_system_id=? AND r.transport_provider_id=? "
                            "AND r.qc_status='ACCEPTED' AND r.target_local_date=? AND r.native_run_init_utc=?",
                            (system_id, transport, day, captured),
                        ).fetchall()
                        if str(st) in open_stations
                    ]
                    unseated_stations = [
                        (st, tz) for st, tz in captured_stations
                        if (served_by_station.get(st) or "") < str(captured)
                    ]
                    run_init = _parse_utc_opt(captured)
                    as_of_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
                    if run_init and unseated_stations and all(
                        tz and not follow_serving_ready(
                            conn, family=follow_family, station_id=st, event_date=day,
                            settlement_timezone=tz, run_init=run_init, as_of_utc=as_of_iso,
                        ) for st, tz in unseated_stations
                    ):
                        flag, health, note = (
                            "awaiting_certificate",
                            "green",
                            "未入座的开放站均未通过跟轮准入",
                        )
            if (flag in {"short", "absent"}
                    and system_id in {"DWD_ICON_GLOBAL_EPS", "ECCC_GEM_GLOBAL_ENS"}
                    and day == (today + timedelta(days=2)).isoformat()):
                from bayes_basket_target.nwp_arrival_probe import ECCC_FAMILY, ICON_FAMILY, SPECS
                probe_family = ICON_FAMILY if system_id == "DWD_ICON_GLOBAL_EPS" else ECCC_FAMILY
                contract_run = now.replace(hour=12, minute=0, second=0, microsecond=0)
                first_probe = contract_run + timedelta(
                    hours=SPECS[probe_family].earliest_after_init_hours[12])
                if now < first_probe and (not captured or str(captured)[:13] < contract_run.isoformat()[:13]):
                    flag, health = "awaiting_contract_run", "green"
                    note += " · 等待 D-2 12Z 发布"
            rows.append({
                "event_date": day,
                "stations": info["stations"],
                "stations_seated": seated_n,
                "served_run_utc": served,
                "served_run_stations": served_n,
                "other_runs": {
                    run: n for run, n in counts.items() if run != served
                },
                "served_run_age_hours": _age_hours(served),
                "captured_run_utc": captured,
                "captured_at_utc": captured_at,
                "newest_run_utc": newest,
                "behind_newest_hours": behind_h,
                "flag": flag,
                "health": health,
                "note": note,
            })
            if served and (nearer_newest is None or served > nearer_newest):
                nearer_newest = served
            rank = {"green": 0, "amber": 1, "red": 2}
            if rank[health] > rank[worst]:
                worst, worst_note = health, f"{day[5:]} {note}"
        focus = next(
            (r for r in rows if r["health"] == worst and worst != "green"),
            next((r for r in rows if r["event_date"] == near_floor), rows[0] if rows else None),
        )
        families.append({
            "label": label,
            "system_id": system_id,
            "health": worst,
            "note": worst_note or next(
                (r["note"] for r in rows if r["flag"] == "certifying"), ""
            ),
            "focus_event_date": focus["event_date"] if focus else None,
            "days": rows,
        })
    return {
        "open_event_dates": sorted(days),
        "near_floor": near_floor,
        "families": families,
    }


SINGLE_SYSTEM_LEADS = ("h00_12", "h12_24", "h24_48", "h48_plus")
WN3_WIDTH_SYSTEM_ID = "GOOGLE_WN3_0P05_STAT_MEAN"
WN3_WIDTH_LABEL = "WN3"
WN3_WIDTH_MIN_DAYS = 5


def _lead_bucket_from_hours(lead_hours: float) -> str:
    if lead_hours < 12.0:
        return "h00_12"
    if lead_hours < 24.0:
        return "h12_24"
    if lead_hours < 48.0:
        return "h24_48"
    return "h48_plus"


def _collect_wn3_single_system_width_rows(
    conn: sqlite3.Connection,
    *,
    spread_lo: float,
    spread_hi: float,
    station_seasons: Mapping[str, str],
) -> list[dict[str, Any]]:
    """Compute WeatherNext 3 (GOOGLE_WN3) single-system width calibration rows.

    Uses the exact same debiased residual-sigma definition as native ensembles:
      - raw ensemble spread: ``max(0.25, (max_p90 - max_p10) / 2.5631)`` over the
        station's local day (matching ``p0_ngr.wn3_spread_sigma``)
      - error = ``official_tmax_c - forecast_tmax_c`` (1 newest pre-day complete
        run per station-day per lead band over the latest 60 closed truth days)
      - ``residual_sigma_c = sqrt(mean((err - bias_c)^2))``,
        ``rmse_c = sqrt(mean(err^2))``,
        ``spread_factor = clip(residual_sigma_c / max(member_spread_c, 0.1), lo, hi)``.
    """

    try:
        from bayes_basket_target.p0_ngr import (  # noqa: PLC0415
            WN3_SIGMA_FLOOR_C,
            WN3_Z90_MINUS_Z10,
        )
    except Exception:  # noqa: BLE001
        WN3_SIGMA_FLOOR_C = 0.25
        WN3_Z90_MINUS_Z10 = 2.5631031310892007

    try:
        floor_hint = (_now().date() - timedelta(days=SKILL_WINDOW_DAYS + 15)).isoformat()
        truth_raw = conn.execute(
            "SELECT station_id, local_date, official_tmax_c"
            " FROM calibration_station_daily_high_truth"
            " WHERE local_date>=? AND source_lane IN " + FORMAL_TRUTH_LANES_SQL
            + " AND qc_status='ACCEPTED'"
            " ORDER BY revision_no",
            (floor_hint,),
        ).fetchall()
        if not truth_raw:
            truth_raw = conn.execute(
                "SELECT station_id, local_date, official_tmax_c"
                " FROM calibration_station_daily_high_truth"
                " WHERE source_lane IN " + FORMAL_TRUTH_LANES_SQL
                + " AND qc_status='ACCEPTED'"
                " ORDER BY revision_no"
            ).fetchall()
        if not truth_raw:
            return []
        latest_day = max(str(r[1]) for r in truth_raw)
        since_day = (
            date.fromisoformat(latest_day) - timedelta(days=SKILL_WINDOW_DAYS - 1)
        ).isoformat()
        truth: dict[tuple[str, str], float] = {}
        stations_set: set[str] = set()
        for st, dy, val in truth_raw:
            s_dy = str(dy)
            if s_dy < since_day or val is None:
                continue
            s_st = str(st)
            truth[(s_st, s_dy)] = float(val)
            stations_set.add(s_st)
        if not truth:
            return []

        best: dict[tuple[str, str, str], tuple[float, str, float]] = {}
        for st in sorted(stations_set):
            for dy, rinit, lh, fmax in conn.execute(
                "SELECT target_local_date, run_init_utc,"
                " lead_hours_to_local_day_start, forecast_tmax_c"
                " FROM calibration_regional_point_run"
                " WHERE ensemble_system_id=? AND station_id=?"
                " AND target_local_date BETWEEN ? AND ?"
                " AND remaining_peak_complete=1"
                " AND lead_hours_to_local_day_start>=0",
                (WN3_WIDTH_SYSTEM_ID, st, since_day, latest_day),
            ):
                s_dy = str(dy)
                if (st, s_dy) not in truth or fmax is None or lh is None:
                    continue
                flh = float(lh)
                lb = _lead_bucket_from_hours(flh)
                key = (st, lb, s_dy)
                prev = best.get(key)
                if prev is None or flh < prev[0] or (flh == prev[0] and str(rinit) > prev[1]):
                    best[key] = (flh, str(rinit), float(fmax))
        if not best:
            return []

        wanted_by_st: dict[str, set[tuple[str, str]]] = defaultdict(set)
        for (st, _lb, s_dy), (_lh, rinit, _fmax) in best.items():
            wanted_by_st[st].add((s_dy, rinit))

        q_map: dict[tuple[str, str, str], tuple[str, str]] = {}
        for st, wanted in wanted_by_st.items():
            for dy, rinit, p10_j, p90_j in conn.execute(
                "SELECT target_local_date, run_init_utc,"
                " hourly_p10_json, hourly_p90_json"
                " FROM calibration_regional_point_run_quantiles"
                " WHERE ensemble_system_id=? AND station_id=?"
                " AND target_local_date BETWEEN ? AND ?",
                (WN3_WIDTH_SYSTEM_ID, st, since_day, latest_day),
            ):
                s_dy, s_rinit = str(dy), str(rinit)
                if (s_dy, s_rinit) in wanted and p10_j and p90_j:
                    q_map[(st, s_dy, s_rinit)] = (str(p10_j), str(p90_j))
    except sqlite3.Error:
        return []

    groups: dict[tuple[str, str], list[tuple[float, float]]] = defaultdict(list)
    for (st, lb, s_dy), (_lh, rinit, fmax) in best.items():
        qp = q_map.get((st, s_dy, rinit))
        if not qp:
            continue
        try:
            p10 = json.loads(qp[0])
            p90 = json.loads(qp[1])
            if not isinstance(p10, Mapping) or not isinstance(p90, Mapping):
                continue
            v10 = [float(v) for v in p10.values() if v is not None]
            v90 = [float(v) for v in p90.values() if v is not None]
            if not v10 or not v90:
                continue
            raw_spread = max(
                float(WN3_SIGMA_FLOOR_C),
                (max(v90) - max(v10)) / float(WN3_Z90_MINUS_Z10),
            )
        except (TypeError, ValueError):
            continue
        if not math.isfinite(raw_spread):
            continue
        groups[(st, lb)].append((truth[(st, s_dy)] - fmax, raw_spread))

    wn3_rows: list[dict[str, Any]] = []
    for (st, lb), cases in groups.items():
        if len(cases) < WN3_WIDTH_MIN_DAYS:
            continue
        n = len(cases)
        bias_c = sum(e for e, _ in cases) / n
        rmse_c = math.sqrt(sum(e * e for e, _ in cases) / n)
        residual_sigma_c = math.sqrt(sum((e - bias_c) ** 2 for e, _ in cases) / n)
        member_spread_c = sum(s for _, s in cases) / n
        spread_factor = min(
            spread_hi,
            max(spread_lo, residual_sigma_c / max(member_spread_c, 0.1)),
        )
        wn3_rows.append({
            "station_id": st,
            "system_id": WN3_WIDTH_SYSTEM_ID,
            "label": WN3_WIDTH_LABEL,
            "lead": lb,
            "cycle": "ALL",
            "season": str(station_seasons.get(st, "")),
            "spread_factor": float(spread_factor),
            "member_spread_c": float(member_spread_c),
            "residual_sigma_c": float(residual_sigma_c),
            "rmse_c": float(rmse_c),
            "bias_c": float(bias_c),
        })
    return wn3_rows


def collect_single_system_width(conn: sqlite3.Connection) -> dict[str, Any]:
    """Each model's own width calibration (单系统宽度校准).

    Every single-system fit carries ``spread_parameters``: the members' own
    mean spread over the training days, the residual sigma the calibrated
    member cloud is scaled to, and the factor between them
    (``spread_factor`` = residual sigma / member spread).  A factor of 1.7
    says the model's members disagree 1.0C where its errors run 1.7C -- the
    ensemble is over-confident and its cloud is spread 1.7 times.  Read off
    the fit each (station, system, lead, cycle) serves now: the newest valid
    activation, whose season is the one the station is in.
    """

    now = _now().strftime("%Y-%m-%dT%H:%M:%SZ")
    families = {system_id: label for system_id, label, _t, _b in MEMBER_FAMILIES}
    families[WN3_WIDTH_SYSTEM_ID] = WN3_WIDTH_LABEL
    latest: dict[tuple[str, str, str, str], tuple] = {}
    try:
        cursor = conn.execute(
            "SELECT a.station_id, a.ensemble_system_id_or_star, a.lead_bucket,"
            " a.run_cycle, a.season_bin, a.generation, a.valid_from_utc,"
            " f.spread_parameters_json, f.bias_parameters_json"
            " FROM calibration_native_ensemble_activation a"
            " JOIN calibration_native_ensemble_system_artifact f"
            "   ON f.system_artifact_id=a.artifact_id"
            "  AND f.ensemble_system_id=a.ensemble_system_id_or_star"
            " WHERE a.artifact_kind='NATIVE_ENSEMBLE_SYSTEM_CALIBRATION'"
            " AND a.authority_scope='PRODUCTION_NO_LIVE_ONLY'"
            " AND a.valid_from_utc<=? AND a.valid_until_utc>?",
            (now, now),
        )
        for row in cursor:
            system = str(row[1])
            lead = str(row[2])
            if system not in families or lead not in SINGLE_SYSTEM_LEADS:
                continue
            key = (str(row[0]), system, lead, str(row[3]))
            rank = (str(row[6]), int(row[5] or 0))
            if key not in latest or rank > latest[key][0]:
                latest[key] = (rank, row)
    except sqlite3.Error:
        return {"available": False}
    rows: list[dict[str, Any]] = []
    station_seasons: dict[str, str] = {}
    for (station, system, lead, cycle), (_rank, row) in latest.items():
        try:
            spread = json.loads(row[7] or "{}")
            bias = json.loads(row[8] or "{}")
        except (TypeError, ValueError):
            continue
        factor = spread.get("spread_factor")
        if factor is None:
            continue
        season_str = str(row[4] or "")
        if season_str and station not in station_seasons:
            station_seasons[station] = season_str
        rows.append({
            "station_id": station, "system_id": system,
            "label": families[system], "lead": lead, "cycle": cycle,
            "season": season_str,
            "spread_factor": float(factor),
            "member_spread_c": spread.get("train_mean_spread_c"),
            "residual_sigma_c": spread.get("train_residual_sigma_c"),
            "rmse_c": spread.get("train_rmse_c"),
            "bias_c": bias.get("bias_c"),
        })

    def _quantile(values: list[float], q: float) -> float | None:
        if not values:
            return None
        ordered = sorted(values)
        return ordered[min(len(ordered) - 1, int(q * (len(ordered) - 1) + 0.5))]

    try:
        from bayes_basket_target.native_ensemble_oos import (  # noqa: PLC0415
            LOGLOSS_REFIT_SPREAD_BOUNDS,
        )
        spread_lo, spread_hi = float(LOGLOSS_REFIT_SPREAD_BOUNDS[0]), float(LOGLOSS_REFIT_SPREAD_BOUNDS[1])
    except Exception:  # noqa: BLE001
        spread_lo, spread_hi = 0.5, 5.0

    rows.extend(
        _collect_wn3_single_system_width_rows(
            conn,
            spread_lo=spread_lo,
            spread_hi=spread_hi,
            station_seasons=station_seasons,
        )
    )

    summary = []
    for system_id, label in families.items():
        for lead in SINGLE_SYSTEM_LEADS:
            group = [r for r in rows if r["system_id"] == system_id and r["lead"] == lead]
            if not group:
                continue
            factors = [r["spread_factor"] for r in group]
            pick = lambda key: [float(r[key]) for r in group if r.get(key) is not None]  # noqa: E731
            biases = pick("bias_c")
            bias_sd = round(statistics.pstdev(biases), 3) if len(biases) >= 2 else (0.0 if biases else None)
            # True in-sample debiased width calibration ratio:
            # train_residual_sigma_c / (spread_factor * train_mean_spread_c) (ideal ~= 1.0x).
            # Never conflate un-debiased train_rmse_c (= sqrt(sigma^2 + bias^2)) with debiased sigma.
            width_ratios = [
                float(r["residual_sigma_c"]) / (float(r["spread_factor"]) * float(r["member_spread_c"]))
                for r in group
                if r.get("residual_sigma_c") is not None
                and r.get("member_spread_c") is not None
                and float(r["spread_factor"]) > 1e-6
                and float(r["member_spread_c"]) > 1e-6
            ]
            raw_ratios = [
                float(r["rmse_c"]) / float(r["residual_sigma_c"])
                for r in group
                if r.get("rmse_c") is not None and r.get("residual_sigma_c") is not None and float(r["residual_sigma_c"]) > 1e-6
            ]
            summary.append({
                "label": label, "system_id": system_id, "lead": lead,
                "fits": len(group),
                "stations": len({r["station_id"] for r in group}),
                "factor_p10": _quantile(factors, 0.1),
                "factor_median": _quantile(factors, 0.5),
                "factor_p90": _quantile(factors, 0.9),
                "over_confident_share": sum(1 for f in factors if f > 1.05) / len(factors),
                "under_confident_share": sum(1 for f in factors if f < 0.95) / len(factors),
                "extreme_factor_n": sum(1 for f in factors if f <= spread_lo + 1e-9 or f >= spread_hi - 1e-9),
                "member_spread_c": _quantile(pick("member_spread_c"), 0.5),
                "residual_sigma_c": _quantile(pick("residual_sigma_c"), 0.5),
                "rmse_c": _quantile(pick("rmse_c"), 0.5),
                "debiased_width_ratio": _quantile(width_ratios, 0.5),
                "raw_rmse_to_sigma": _quantile(raw_ratios, 0.5),
                "bias_median": _quantile(biases, 0.5),
                "bias_sd": bias_sd,
            })
    rows.sort(key=lambda r: (r["label"], r["lead"], -r["spread_factor"]))
    return {
        "available": bool(rows),
        "spread_factor_bounds": [spread_lo, spread_hi],
        "summary": summary,
        "rows": rows,
    }


BOARD_EVIDENCE_PATH = ROOT / "config" / "ui" / "board_evidence_v1.json"
L2_EVAL_MANIFEST_PATH = Path("/Users/xiong/weather_hot/cache/live_regime_l2_clob_current.json")
L2_EVAL_BACKTEST_PATH = Path("/Users/xiong/weather_hot/cache/live_regime_l2_clob_backtest_summary.json")
L2_ARCHIVE_DIR = Path("/Users/xiong/weather_hot/l2_archive")
EXPANSION_TEMP_MONITOR_PATH = Path("/Users/xiong/weather_hot/runtime/expansion_temp_monitor_v1.json")
MOS_BAYES_PROD_CFG_PATH = ROOT / "config" / "trading" / "mos_bayes_production_v1.json"
STRATEGY_LANES_CFG_PATH = ROOT / "config" / "trading" / "strategy_lanes_v1.json"


def collect_expansion_temp_monitor(
    monitor_path: Path = EXPANSION_TEMP_MONITOR_PATH,
    archive_dir: Path = L2_ARCHIVE_DIR,
) -> dict[str, Any]:
    """Read-only JSON sidecar for the dual-track expansion temperature markets (`Daily T_min` + `NASA GISS`).

    Zero SQLite reads, zero network calls: reads only `expansion_temp_monitor_v1.json`
    and `expansion_temp_latest_status.json`.
    """
    out: dict[str, Any] = {"available": False, "path": str(monitor_path)}
    try:
        doc = json.loads(monitor_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        out["reason"] = f"{type(exc).__name__}: {exc}"
        return out
    if not isinstance(doc, dict):
        out["reason"] = "invalid_monitor_sidecar"
        return out
    out.update(doc)
    out["available"] = True
    # Overlay freshest 5m L2 archiver status if newer than 30m monitor build
    st_p = archive_dir / "expansion_temp_latest_status.json"
    if st_p.is_file():
        try:
            st_doc = json.loads(st_p.read_text(encoding="utf-8"))
            if isinstance(st_doc, dict) and int(st_doc.get("slots") or 0) >= int((out.get("l2_archiver") or {}).get("slots_accumulated") or 0):
                slots = int(st_doc.get("slots") or 0)
                tgt = int((out.get("l2_archiver") or {}).get("target_slots_14d") or 4032)
                out["l2_archiver"] = {
                    **(out.get("l2_archiver") or {}),
                    "available": True,
                    "slots_accumulated": slots,
                    "accumulation_pct_14d": round(min(100.0, 100.0 * slots / max(1, tgt)), 2),
                    "rows": int(st_doc.get("rows") or 0),
                    "first_slot_utc": str(st_doc.get("first_slot_utc") or ""),
                    "last_slot_utc": str(st_doc.get("last_slot_utc") or ""),
                    "size_mb": float(st_doc.get("size_mb") or 0.0),
                }
        except (OSError, ValueError):
            pass
    return out


def _collect_l2_archiver_summary(archive_dir: Path) -> dict[str, Any]:
    """Read-only JSON sidecar summary of live 5-min official WS L2 archives.

    Reads only ``latest_status.json`` (written atomically by
    ``scripts/archive_official_l2_frames.py``) so page rendering never opens
    any SQLite connection.
    """

    out: dict[str, Any] = {
        "available": False,
        "files": 0,
        "latest_file": "",
        "rows": 0,
        "slots": 0,
        "first_slot_utc": "",
        "last_slot_utc": "",
        "size_mb": 0.0,
    }
    status_path = archive_dir / "latest_status.json"
    try:
        doc = json.loads(status_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        out["reason"] = f"{type(exc).__name__}: {exc}"
        return out
    if not isinstance(doc, dict):
        out["reason"] = "invalid_status"
        return out
    out.update({
        "available": True,
        "files": int(doc.get("files") or 0),
        "latest_file": str(doc.get("latest_file") or ""),
        "rows": int(doc.get("rows") or 0),
        "slots": int(doc.get("slots") or 0),
        "first_slot_utc": str(doc.get("first_slot_utc") or ""),
        "last_slot_utc": str(doc.get("last_slot_utc") or ""),
        "size_mb": float(doc.get("size_mb") or 0.0),
        "updated_at_utc": str(doc.get("updated_at_utc") or ""),
    })
    return out


def _compute_strategy_lanes_sha256(lanes_path: Path) -> str:
    try:
        doc = json.loads(lanes_path.read_text(encoding="utf-8"))
        lanes = (doc.get("lanes") if isinstance(doc, dict) else None) or {}
        payload = {
            "obs_vs_fc_shift": lanes.get("obs_vs_fc_shift") or {},
            "seb_edge_stop": lanes.get("seb_edge_stop") or {},
        }
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()
    except (OSError, ValueError):
        return ""


def _collect_l2_backtest_summary(
    backtest_path: Path,
    *,
    panel_ver: str,
    panel_sha: str,
    live_lanes_sha: str = "",
) -> dict[str, Any]:
    """Read-only JSON summary of current vs previous L2 backtest results."""

    out: dict[str, Any] = {"available": False, "in_sync": False, "path": str(backtest_path)}
    try:
        doc = json.loads(backtest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        out["reason"] = f"{type(exc).__name__}: {exc}"
        return out
    if not isinstance(doc, dict) or not isinstance(doc.get("current"), dict):
        out["reason"] = "invalid_backtest_summary"
        return out
    cur = doc["current"]
    prev = doc.get("previous") if isinstance(doc.get("previous"), dict) else None
    bt_ver = str(cur.get("posterior_version") or "").strip()
    bt_sha = str(cur.get("artifact_sha256") or "").strip()
    bt_lanes_sha = str(doc.get("strategy_lanes_sha256") or cur.get("strategy_lanes_sha256") or "").strip()
    lanes_ok = (not bt_lanes_sha) or (not live_lanes_sha) or (bt_lanes_sha == live_lanes_sha)
    in_sync = bool(panel_ver and bt_ver == panel_ver and (not bt_sha or bt_sha == panel_sha) and lanes_ok)
    out.update({
        "available": True,
        "in_sync": in_sync,
        "lanes_in_sync": lanes_ok,
        "strategy_lanes_sha256": bt_lanes_sha,
        "strategy_lanes_sha256_short": bt_lanes_sha[:12],
        "live_lanes_sha256_short": live_lanes_sha[:12],
        "schema": str(doc.get("schema") or ""),
        "protocol": str(doc.get("protocol") or ""),
        "n_active_stations": int(doc["n_active_stations"]) if doc.get("n_active_stations") is not None else None,
        "rule_label": str(doc.get("rule_label") or ""),
        "evaluated_at_utc": str(doc.get("evaluated_at_utc") or ""),
        "disclosure": str(doc.get("disclosure") or ""),
        "current": cur,
        "previous": prev,
        "calibration_history": list(doc.get("calibration_history") or []),
    })
    return out


def collect_l2_eval_panel(
    manifest_path: Path = L2_EVAL_MANIFEST_PATH,
    prod_cfg_path: Path = MOS_BAYES_PROD_CFG_PATH,
    archive_dir: Path = L2_ARCHIVE_DIR,
    backtest_path: Path = L2_EVAL_BACKTEST_PATH,
    lanes_cfg_path: Path | None = None,
    p0_fit_path: Path | None = None,
) -> dict[str, Any]:
    """Read-only status of the SHA256-synced L2 evaluation panel and live archiver.

    Strictly reads small JSON metadata and a JSON sidecar written by
    `scripts/archive_official_l2_frames.py`; never loads any `.pkl` panel or opens SQLite.
    """
    import hashlib  # noqa: PLC0415

    archiver = _collect_l2_archiver_summary(archive_dir)
    if lanes_cfg_path is not None:
        eff_lanes_path = lanes_cfg_path
    else:
        try:
            from bayes_basket_target import strategy_lanes as _lanes_mod  # noqa: PLC0415

            eff_lanes_path = _lanes_mod.config_path()
        except Exception:  # noqa: BLE001
            eff_lanes_path = STRATEGY_LANES_CFG_PATH
    live_lanes_sha = _compute_strategy_lanes_sha256(eff_lanes_path)
    live_ver = ""
    live_art_ver = ""
    live_sha = ""
    try:
        prod_doc = json.loads(prod_cfg_path.read_text(encoding="utf-8"))
        if isinstance(prod_doc, dict):
            live_ver = str(prod_doc.get("posterior_version") or "").strip()
            live_sha = str(prod_doc.get("seb_artifact_content_sha256") or "").strip()
            art_rel = str(prod_doc.get("seb_artifact_path") or "").strip()
            if art_rel:
                art_p = (ROOT / art_rel).resolve()
                if art_p.is_file():
                    art_doc = json.loads(art_p.read_text(encoding="utf-8"))
                    if isinstance(art_doc, dict):
                        live_art_ver = str(art_doc.get("posterior_version") or "").strip()
    except (OSError, ValueError):
        pass

    if p0_fit_path is not None:
        eff_p0_path = p0_fit_path
    else:
        try:
            from bayes_basket_target import p0_ngr as _p0_ngr_mod  # noqa: PLC0415

            eff_p0_path = _p0_ngr_mod.resolve_active_fit_artifact_path()
        except Exception:  # noqa: BLE001
            eff_p0_path = ROOT / "data" / "runtime" / "bayes_basket_target_nwp" / "p0_ngr_fit.json"
    live_p0_sha = ""
    try:
        if eff_p0_path.is_file():
            live_p0_sha = hashlib.sha256(eff_p0_path.read_bytes()).hexdigest()
    except OSError:
        pass

    out: dict[str, Any] = {
        "available": False,
        "in_sync": False,
        "manifest_path": str(manifest_path),
        "live_posterior_version": live_ver,
        "live_sha256": live_sha,
        "live_sha256_short": live_sha[:12],
        "live_p0_fit_sha256": live_p0_sha,
        "live_p0_fit_sha256_short": live_p0_sha[:12],
        "p0_in_sync": None,
        "mismatch_reasons": [],
        "archiver": archiver,
    }
    try:
        doc = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        out["reason"] = f"{type(exc).__name__}: {exc}"
        out["backtest"] = _collect_l2_backtest_summary(backtest_path, panel_ver="", panel_sha="", live_lanes_sha=live_lanes_sha)
        return out
    if not isinstance(doc, dict):
        out["reason"] = "invalid_manifest"
        out["backtest"] = _collect_l2_backtest_summary(backtest_path, panel_ver="", panel_sha="", live_lanes_sha=live_lanes_sha)
        return out

    panel_ver = str(doc.get("posterior_version") or "").strip()
    panel_sha = str(doc.get("artifact_sha256") or "").strip()
    panel_p0_sha = str(doc.get("p0_fit_sha256") or "").strip()
    panel_path_str = str(doc.get("panel_path") or "").strip()
    panel_exists = bool(panel_path_str) and Path(panel_path_str).is_file()
    contract = doc.get("a2_a3_contract_stats") if isinstance(doc.get("a2_a3_contract_stats"), dict) else {}

    mismatches: list[str] = []
    if not panel_exists:
        mismatches.append("panel_file_missing")
    allowed_vers = {v for v in (live_ver, live_art_ver) if v}
    if allowed_vers and panel_ver not in allowed_vers:
        mismatches.append("posterior_version_mismatch")
    if live_sha and panel_sha != live_sha:
        mismatches.append("sha256_mismatch")
    p0_in_sync: bool | None = None
    if live_p0_sha and (panel_p0_sha or p0_fit_path is not None):
        p0_in_sync = bool(panel_p0_sha) and (panel_p0_sha == live_p0_sha)
        if not p0_in_sync:
            mismatches.append("p0_fit_sha256_mismatch")

    out.update({
        "available": True,
        "in_sync": not mismatches and bool(panel_ver) and bool(panel_sha),
        "schema": str(doc.get("schema") or ""),
        "posterior_version": panel_ver,
        "artifact_sha256": panel_sha,
        "artifact_sha256_short": panel_sha[:12],
        "p0_fit_sha256": panel_p0_sha,
        "p0_fit_sha256_short": panel_p0_sha[:12],
        "p0_in_sync": p0_in_sync,
        "p0_families": list(doc.get("p0_families") or []),
        "p0_theta_dim": int(doc["p0_theta_dim"]) if doc.get("p0_theta_dim") is not None else None,
        "zero_leakage_built_at_utc": str(doc.get("zero_leakage_built_at_utc") or ""),
        "feature_profile": str(doc.get("feature_profile") or ""),
        "panel_path": panel_path_str,
        "panel_exists": panel_exists,
        "built_at_utc": str(doc.get("built_at_utc") or ""),
        "n_frames": int(doc["n_frames"]) if doc.get("n_frames") is not None else None,
        "n_mp_books": int(doc["n_mp_books"]) if doc.get("n_mp_books") is not None else None,
        "n_frames_fallback": int(doc["n_frames_fallback"]) if doc.get("n_frames_fallback") is not None else None,
        "n_a2_applied": int(contract["n_a2_applied"]) if contract.get("n_a2_applied") is not None else None,
        "max_ssot_err": float(contract["max_ssot_err"]) if contract.get("max_ssot_err") is not None else None,
        "mismatch_reasons": mismatches,
        "backtest": _collect_l2_backtest_summary(backtest_path, panel_ver=panel_ver, panel_sha=panel_sha, live_lanes_sha=live_lanes_sha),
    })
    return out


def collect_traded_calibration() -> dict[str, Any]:
    """交易概率校准（第二层）-- charter 259 (user 2026-10-09: 把「校准」明确拆成
    两层).  A file read of what the backend board-readings job wrote
    (``board_readings.traded_calibration``): on the buckets the lanes
    actually bought, our served probability's binary log loss and
    reliability beside the market's mid on the same legs.  The board scores
    nothing itself.
    """

    from bayes_basket_target.board_readings import load_reading  # noqa: PLC0415

    from bayes_basket_target.current_model_scope import scope_matches  # noqa: PLC0415

    reading = load_reading("traded_calibration_current")
    if not reading or not scope_matches(reading.get("value")):
        return {"available": False, "error": "当前版本待积累"}
    value = dict(reading.get("value") or {})
    return {"available": True, "computed_at_utc": reading.get("computed_at_utc"),
            "build_sec": reading.get("build_sec"), **value}


def collect_bucket_calibration() -> dict[str, Any]:
    """校准每个桶的发生概率 (user 2026-10-09 「前端合适位置增加“校准每个桶的发生
    概率”统计，用指标binary logloss」).  A file read of what the backend
    board-readings job wrote (``board_readings.bucket_calibration``): every
    bucket of the ladder, our served P(T=k) and the market's, binary log loss.
    The board scores nothing itself.
    """

    from bayes_basket_target.board_readings import load_reading  # noqa: PLC0415

    from bayes_basket_target.current_model_scope import scope_matches  # noqa: PLC0415

    reading = load_reading("bucket_calibration_current")
    if not reading or not scope_matches(reading.get("value")):
        return {"available": False, "error": "当前版本待积累"}
    value = dict(reading.get("value") or {})
    return {"available": True, "computed_at_utc": reading.get("computed_at_utc"),
            "build_sec": reading.get("build_sec"), **value}


def collect_basket_shadow() -> dict[str, Any]:
    """The basket's shadow ladder, as the backend board-readings job wrote it
    (``board_readings.basket_shadow``; user 2026-10-05 「前端增加篮子策略（梯
    子）的显示和评估」).  A file read: the board selects no bucket itself.

    Each station-day is cut to what the page draws; the per-leg asks travel
    only on the latest plan, the one the current ladder table prints.
    """

    from bayes_basket_target.board_readings import load_reading  # noqa: PLC0415

    reading = load_reading("basket_shadow")
    if not reading:
        return {"available": False, "error": "后端读数任务还没写出这一项"}
    value = reading.get("value") or {}
    state = value.get("state") or {}

    def window(w: Any, *, legs: bool) -> dict[str, Any] | None:
        if not isinstance(w, dict):
            return None
        keep = ("buckets", "all_in_price", "win_probability", "market_mid", "at")
        out = {k: w.get(k) for k in keep if k in w}
        if legs:
            out["legs"] = w.get("legs") or {}
        return out

    rows = []
    for rec in (state.get("station_days") or {}).values():
        latest = rec.get("latest") or {}
        rows.append({
            "station_id": rec.get("station_id"),
            "event_date": rec.get("event_date"),
            "plans": rec.get("plans"),
            "windowed_plans": rec.get("windowed_plans"),
            "activated_plans": rec.get("activated_plans"),
            "gates": rec.get("gates") or {},
            "settled_bucket": rec.get("settled_bucket"),
            "first_window": window(rec.get("first_window"), legs=False),
            "open": rec.get("open"),
            "latest": {
                "at": latest.get("at"),
                "gate": latest.get("gate"),
                "activated": latest.get("activated"),
                "legs": latest.get("legs") or [],
                "window": window(latest.get("window"), legs=True),
            },
        })
    rows.sort(key=lambda r: (str(r["event_date"]), str(r["station_id"])), reverse=True)
    lanes = _load_strategy_lanes()
    basket_lane = (lanes.get("lanes") or {}).get("basket") or {}
    return {
        "available": True,
        "computed_at_utc": reading.get("computed_at_utc"),
        "build_sec": reading.get("build_sec"),
        "caught_up": bool(state.get("caught_up")),
        "cursor": state.get("cursor"),
        "cursor_top": state.get("cursor_top"),
        "stage": value.get("stage"),
        "days_kept": value.get("days_kept"),
        "lane_enabled": basket_lane.get("enabled"),
        "score": value.get("score") or {},
        "rows": rows,
    }


def collect_board_evidence(path: Path = BOARD_EVIDENCE_PATH) -> dict[str, Any]:
    """The dated readings the page prints beside its live numbers.

    A measurement made once -- a replay, a survey, a review -- used to be
    typed into the template as prose, where it outlived the rule it
    described (the tiebreak paragraph still opened "v2.1 规则" two versions
    later; the Δq table's top band said "≥0.85" after charter 96 moved it).
    The registry holds each reading with the day it was made and where the
    working is; the page reads it here and prints "依据未登记" for an id
    the file does not carry (user ruling 2026-09-23 「读payload」).
    """

    out: dict[str, Any] = {"available": False, "path": str(path), "entries": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        out["reason"] = f"{type(exc).__name__}: {exc}"
        return out
    entries = raw.get("entries") if isinstance(raw, dict) else None
    if not isinstance(entries, dict):
        out["reason"] = "no entries"
        return out
    for key, entry in entries.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("values"), dict):
            continue
        out["entries"][str(key)] = {
            "measured_on": str(entry.get("measured_on") or ""),
            "window": str(entry.get("window") or ""),
            "source": str(entry.get("source") or ""),
            "values": entry["values"],
        }
    out["available"] = bool(out["entries"])
    out["schema"] = str(raw.get("schema") or "")
    return out


def collect_consensus_bridge(conn: sqlite3.Connection) -> dict[str, Any]:
    """The consensus bridge (共识桥) on each station's newest P0 per open day.

    When the calibrated system centres sit far apart, the linear pool is
    bimodal where the truth usually lands between them, so a consensus
    component is blended in: nothing under a 1.5C gap, full weight 0.4 by
    2.0C (``cross_consensus.CONSENSUS_BRIDGE_*``).  Read off the receipt
    each envelope carries, never recomputed.
    """

    try:
        from bayes_basket_target import cross_consensus as cc  # noqa: PLC0415
        rule = {
            "gap_start_c": cc.CONSENSUS_BRIDGE_GAP_START_C,
            "gap_full_c": cc.CONSENSUS_BRIDGE_GAP_FULL_C,
            "lambda_max": cc.CONSENSUS_BRIDGE_LAMBDA_MAX,
        }
    except (ImportError, AttributeError):
        rule = {}
    today = _now().date()
    try:
        from bayes_basket_target.cross_consensus import (  # noqa: PLC0415
            CONSENSUS_BRIDGE_RULES_BY_P0_VERSION as rule_table,
            consensus_bridge_rule_for_p0_version as rule_for,
        )
    except ImportError:
        rule_table = ()

        def rule_for(_version: str) -> dict[str, float] | None:
            return None

    def bridge_day(day: str) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        """Each station's newest P0 bridge receipt for one event day, and
        the day's summary."""

        rows: list[dict[str, Any]] = []
        for station, decided in conn.execute(
            "SELECT station_id, MAX(decision_at_utc)"
            " FROM basket_probability_envelope"
            " WHERE state='COMMITTED' AND event_date=? AND stage='P0'"
            " GROUP BY station_id",
            (day,),
        ).fetchall():
            found = conn.execute(
                "SELECT json_extract(lineage_json,'$.consensus_bridge_json'),"
                " json_extract(lineage_json,'$.native_calibrated_system_centers_c_json'),"
                " json_extract(lineage_json,'$.model_center_c'), posterior_version"
                " FROM basket_probability_envelope"
                " WHERE station_id=? AND event_date=? AND state='COMMITTED'"
                " AND decision_at_utc=? AND stage='P0' LIMIT 1",
                (station, day, decided),
            ).fetchone()
            if found is None:
                continue
            try:
                bridge = json.loads(found[0] or "{}") or {}
                centres = json.loads(found[1] or "{}") or {}
            except (TypeError, ValueError):
                bridge, centres = {}, {}
            if not bridge:
                continue
            values = [float(v) for v in centres.values()]
            rows.append({
                "station_id": str(station), "event_date": day,
                "gap_c": bridge.get("center_gap_c"),
                "lambda": bridge.get("lambda"),
                "consensus_center_c": bridge.get("consensus_center_c"),
                "model_center_c": found[2],
                # The board's short names, one per system: the first token of
                # the id put IFS and AIFS both under "ECMWF" and GEFS and
                # AIGEFS both under "NOAA", so six seated systems showed as
                # four columns (2026-10-02).
                "centres": {
                    MEMBER_FAMILY_LABELS.get(str(k), str(k)): round(float(v), 2)
                    for k, v in centres.items()
                },
                "centre_range_c": (max(values) - min(values)) if values else None,
                "posterior_version": found[3],
            })
        group = [r for r in rows if r["gap_c"] is not None]
        if not group:
            return rows, None
        gaps = sorted(float(r["gap_c"]) for r in group)
        lambdas = [float(r["lambda"] or 0) for r in group]
        # The ramp in force that day, by the posterior version most of the
        # day's newest envelopes carry (charter 246 moved it on 2026-10-02;
        # the receipt holds no threshold of its own).
        versions = Counter(str(r["posterior_version"]) for r in group)
        day_rule = rule_for(versions.most_common(1)[0][0]) or {}
        return rows, {
            "gap_start_c": day_rule.get("gap_start_c"),
            "gap_full_c": day_rule.get("gap_full_c"),
            "posterior_versions": dict(versions),
            "event_date": day,
            "stations": len(group),
            "opened": sum(1 for v in lambdas if v > 0),
            "gap_median_c": gaps[len(gaps) // 2],
            "gap_p90_c": gaps[min(len(gaps) - 1, int(0.9 * len(gaps)))],
            "gap_max_c": gaps[-1],
            "lambda_mean": sum(lambdas) / len(lambdas),
            "near_threshold": sum(
                1 for g in gaps
                if day_rule.get("gap_start_c") is not None
                and g >= day_rule["gap_start_c"] - 0.3
            ),
        }

    # The trend (user, 2026-10-03 「共识桥：日期改为趋势变化」): every event
    # day of the last CONSENSUS_BRIDGE_TREND_DAYS through D+2.  A past day's
    # newest P0 never changes, so in paged runs every day before yesterday
    # is kept across renders and only the last few are read again.
    code = _section_fingerprint(
        collect_consensus_bridge, inspect.getsource(rule_for) + repr(rule_table)
    )
    kept: dict[str, Any] = {}
    if _PAGED_RUN:
        held = _load_closed_readings(RENDER_CONSENSUS_BRIDGE_DAYS)
        if held.get("code") == code:
            kept = dict(held.get("days") or {})
    closed_before = (today - timedelta(days=1)).isoformat()
    rows: list[dict[str, Any]] = []
    summary: list[dict[str, Any]] = []
    for offset in range(-CONSENSUS_BRIDGE_TREND_DAYS + 1, 3):
        day = (today + timedelta(days=offset)).isoformat()
        if day < closed_before and day in kept:
            if kept[day]:
                summary.append(kept[day])
            continue
        day_rows, day_summary = bridge_day(day)
        kept[day] = day_summary
        if day_summary is not None:
            summary.append(day_summary)
        if offset >= 0:
            rows.extend(day_rows)
    if _PAGED_RUN:
        _save_closed_readings(RENDER_CONSENSUS_BRIDGE_DAYS, {"code": code, "days": {
            day: value for day, value in kept.items() if day < closed_before
        }})
    rows.sort(key=lambda r: (r["event_date"], -(r["gap_c"] or 0)))
    return {
        "available": bool(summary), "rule": rule, "summary": summary,
        "rows": rows, "trend_days": CONSENSUS_BRIDGE_TREND_DAYS,
    }


#: Event days of the consensus-bridge trend, through D+2.
CONSENSUS_BRIDGE_TREND_DAYS = 21
RENDER_CONSENSUS_BRIDGE_DAYS = "_consensus_bridge_days.json"


TAF_INBOX_PATH = ROOT / "data" / "bayes_basket_target_taf_revision_inbox.json"
TAF_RAW_ARCHIVE_DIR = ROOT / "data" / "runtime" / "taf_raw_archive"
TAF_RAW_ARCHIVE_LOOKBACK_DAYS = 5
TAF_FRESH_HOURS = 6.5
TAF_STALE_HOURS = 9.0
#: A station's own usual wait for its next TAF after one issued near the same
#: UTC time of day, from the inbox's days (user 2026-10-16: 「发布时间」红了 --
#: EGLC, London City, closes at night: its last TAF lands ~10:55Z and the next
#: ~02:00Z, fifteen hours every day, which the fleet's 9 h line called stale
#: every evening).  Only widens the fleet lines, never tightens them.
TAF_USUAL_GAP_WINDOW_MINUTES = 120
TAF_USUAL_GAP_MIN_SAMPLES = 2


def _taf_usual_gap_hours(
    issued_at_utc: Sequence[str],
    latest: str,
    available_at_utc: Mapping[str, str] | None = None,
    history_issued_at_utc: Sequence[str] | None = None,
) -> float | None:
    """Median hours from the end of a historical issue cluster near ``latest``'s
    UTC time of day to the station's next issue (or next upstream bulletin
    arrival when ``available_at_utc`` is supplied); None under the sample floor.

    Same-cycle ``TAF AMD`` amendments (e.g. EGLC 10:58Z -> 11:16Z -> 12:18Z)
    fall inside the same UTC window and used to inject short 0.3h–1.1h gaps
    that collapsed the overnight median back to the fleet 9h line.  We skip
    predecessors within the anchor's own window and collapse each historical
    cluster to its last issue before measuring the wait to the next cycle.
    When ``available_at_utc`` maps an issue timestamp to its upstream GTS/AWC
    publication time (e.g. CAAC ``Z*`` bulletins stamped ``03:03Z`` and
    transmitted to WMO/AWC at ``05:10Z``), the expected wait from ``latest``'s
    issue clock includes that normal relay offset so stations do not flash
    false ``late`` every cycle before AWC receives the next bulletin.
    When ``history_issued_at_utc`` provides multi-week history, also compute
    the same-weekday median wait for ``latest``'s UTC window (ignoring archive
    breaks >48h) so airports with regular weekly curfews (e.g. Saturday-to-Sunday
    18h closure after the 08Z bulletin) widen only on that weekday without
    loosening weekday thresholds or hardcoding any station code.
    """

    def parse(text: str) -> datetime | None:
        try:
            return datetime.fromisoformat(str(text).replace("Z", "+00:00"))
        except ValueError:
            return None

    avail_by_issue: dict[datetime, datetime] = {}
    if available_at_utc:
        for iss_str, avail_str in available_at_utc.items():
            iss_dt = parse(iss_str)
            avail_dt = parse(avail_str)
            if iss_dt is not None and avail_dt is not None and avail_dt > iss_dt:
                prev_avail = avail_by_issue.get(iss_dt)
                if prev_avail is None or avail_dt < prev_avail:
                    avail_by_issue[iss_dt] = avail_dt

    times = sorted({t for t in (parse(x) for x in issued_at_utc) if t is not None})
    anchor = parse(latest)
    if anchor is None:
        return None
    minute = anchor.hour * 60 + anchor.minute
    window_sec = TAF_USUAL_GAP_WINDOW_MINUTES * 60
    cluster_sec = 2 * window_sec

    def _cluster_median(
        series: Sequence[datetime],
        *,
        same_weekday: int | None = None,
        max_gap_hours: float | None = None,
    ) -> float | None:
        clusters: list[tuple[datetime, float]] = []
        for earlier, later in zip(series, series[1:]):
            if (anchor - earlier).total_seconds() <= window_sec:
                break
            if same_weekday is not None and earlier.weekday() != same_weekday:
                continue
            offset = abs(earlier.hour * 60 + earlier.minute - minute)
            if min(offset, 1440 - offset) <= TAF_USUAL_GAP_WINDOW_MINUTES:
                later_ready = avail_by_issue.get(later, later)
                gap_h = (later_ready - earlier).total_seconds() / 3600.0
                if gap_h <= 0.0 or (max_gap_hours is not None and gap_h > max_gap_hours):
                    continue
                if clusters and (earlier - clusters[-1][0]).total_seconds() <= cluster_sec:
                    clusters[-1] = (earlier, gap_h)
                else:
                    clusters.append((earlier, gap_h))
        gaps = sorted(g for _, g in clusters)
        if len(gaps) < TAF_USUAL_GAP_MIN_SAMPLES:
            return None
        middle = len(gaps) // 2
        return gaps[middle] if len(gaps) % 2 else (gaps[middle - 1] + gaps[middle]) / 2.0

    base_gap = _cluster_median(times)
    weekday_gap: float | None = None
    if history_issued_at_utc:
        hist_times = sorted(
            {t for t in (parse(x) for x in history_issued_at_utc) if t is not None} | set(times)
        )
        weekday_gap = _cluster_median(hist_times, same_weekday=anchor.weekday(), max_gap_hours=48.0)

    candidates = [g for g in (base_gap, weekday_gap) if g is not None]
    if candidates:
        return max(candidates)
    if len(avail_by_issue) >= TAF_USUAL_GAP_MIN_SAMPLES:
        relays = sorted(
            (avail_dt - iss_dt).total_seconds() / 3600.0
            for iss_dt, avail_dt in avail_by_issue.items()
        )
        mid_r = len(relays) // 2
        med_relay = relays[mid_r] if len(relays) % 2 else (relays[mid_r - 1] + relays[mid_r]) / 2.0
        if med_relay >= 0.5:
            return 6.0 + med_relay
    return None


_TAF_CNL_RE = re.compile(r"\bCNL\b")


def _is_taf_cancelled(raw: str) -> bool:
    """True when the airport's newest TAF is an official ICAO CNL cancellation."""

    return bool(raw and _TAF_CNL_RE.search(raw))


def _taf_effective_age_hours(
    age_hours: float | None,
    *,
    raw: str = "",
    valid_until_utc: str = "",
    now: datetime | None = None,
) -> float | None:
    """Effective age for freshness judgment (user 2026-11-28: 「发布时间是红的」).

    When an airport issues ``TAF AMD <ICAO> ... CNL`` (e.g. LFPB cancelling its
    TAF through ``valid_until_utc``), official sources intentionally stop
    issuing new TAFs for that window.  Treat the station as within its expected
    window until ``valid_until_utc`` passes, then measure age from
    ``valid_until_utc`` so a real post-cancellation outage still turns late/stale.
    Missing or unparseable ``valid_until_utc`` fails closed to raw ``age_hours``.
    """

    if age_hours is None or not _is_taf_cancelled(raw) or not valid_until_utc:
        return age_hours
    try:
        until = datetime.fromisoformat(str(valid_until_utc).replace("Z", "+00:00"))
    except ValueError:
        return age_hours
    if until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)
    ref = now if now is not None else _now()
    if ref <= until:
        return 0.0
    return (ref - until).total_seconds() / 3600.0


def _taf_freshness(age_hours: float | None, usual_gap_hours: float | None) -> str:
    """fresh / late / stale against the fleet lines, widened to the station's
    own usual wait when that is longer."""

    if age_hours is None:
        return "stale"
    fresh = TAF_FRESH_HOURS
    stale = TAF_STALE_HOURS
    if usual_gap_hours is not None:
        fresh = max(fresh, usual_gap_hours + 0.5)
        stale = max(stale, usual_gap_hours + 3.0)
    return "fresh" if age_hours <= fresh else "late" if age_hours <= stale else "stale"
METAR_FRESH_MINUTES = 75.0
METAR_STALE_MINUTES = 150.0
# How far back the report-to-probability latency reads (charters 153/154).
LATENCY_WINDOW_HOURS = 12


# Which of NOAA's two doors the fleet's live observations came through, and
# how fresh they are (charter 162, 2026-09-20).
#
# aviationweather.gov's own certificate expired at 2026-09-19T23:59:59Z and
# all four AWC channels validate it, so they failed in the same second: the
# fleet's observation intake stopped, P1's reported high froze eight hours
# back, and nothing on this page said so.  The METAR freshness counts live
# inside the station-day table, one tab away, and TAF capture health only
# raises an alert chip when it is already not green.  So: a standing lamp,
# in the upstream row, that reads the door as well as the clock.
#
# The lane stays ``awc`` when TGFTP serves (charter 162: the lane is the
# station's roster binding, not the transport), so the door has to be read
# off the origin row rather than the lane.
OBSERVATION_DOORS = {
    "global_noaa_awc_relay": "AWC",
    "global_noaa_tgftp_relay": "NOAA TGFTP",
    "noaa_madis_hfmetar": "MADIS 高频",
    "noaa_asos_1min": "ASOS 一分钟",
}


def collect_observation_intake(conn: sqlite3.Connection) -> dict[str, Any]:
    """Each station's newest observation: which door, how old, how long it
    took to land."""

    try:
        archive = sqlite3.connect(
            f"file:{ROOT / 'data' / 'archive.db'}?mode=ro", uri=True, timeout=10
        )
    except sqlite3.Error:
        return {"available": False}
    now = _now()
    floor = (now - timedelta(hours=18)).strftime("%Y-%m-%dT%H:%M:%SZ")
    # The event-date bound only makes it a seek (publisher_scope_idx is
    # state, event_date, ...): a P1 moves while its event day is open, so
    # one decided in the last 18 h is for a day no older than two before
    # the floor's.  1.6 s -> 0.02 s live, the same 45 stations.
    day_floor = (now - timedelta(hours=18, days=2)).strftime("%Y-%m-%d")
    try:
        roster = [
            str(row[0]) for row in conn.execute(
                "SELECT DISTINCT station_id FROM basket_probability_envelope"
                " WHERE state='COMMITTED' AND event_date>=? AND stage='P1'"
                " AND decision_at_utc>=?",
                (day_floor, floor),
            )
        ]
    except sqlite3.Error:
        roster = []
    if not roster:
        return {"available": False}
    stations: list[dict[str, Any]] = []
    doors: Counter = Counter()
    for station in sorted(roster):
        try:
            # One seek per station on
            # ``idx_reported_trajectory_observations_station_time``; the
            # origin is a primary-key lookup off the row it returns.
            row = archive.execute(
                "SELECT o.observation_id, o.valid_at, o.canonical_committed_at,"
                " o.report_type, g.origin_source_id, g.origin_transport,"
                " g.fallback_used, g.fallback_reason, o.first_seen_at"
                " FROM reported_trajectory_observations o"
                " LEFT JOIN reported_trajectory_observation_origins g"
                "   ON g.observation_id=o.observation_id"
                " WHERE o.source_lane='awc' AND o.station_id=?"
                " ORDER BY o.valid_at DESC LIMIT 1",
                (station,),
            ).fetchone()
        except sqlite3.Error:
            row = None
        if row is None:
            stations.append({"station_id": station, "door": None, "age_minutes": None})
            doors["没有观测"] += 1
            continue
        age = _age_minutes(now, row[1])
        landed = _age_minutes(_parse_utc_or_none(row[2]) or now, row[1])
        source = str(row[4] or "")
        door = OBSERVATION_DOORS.get(source, source or "未知")
        doors[door] += 1
        stations.append({
            "station_id": station,
            "valid_at_utc": str(row[1]), "committed_at_utc": str(row[2] or ""),
            "report_type": str(row[3] or ""),
            "door": door, "origin_source_id": source,
            "origin_transport": str(row[5] or ""),
            "fallback_used": bool(row[6]) if row[6] is not None else None,
            "fallback_reason": str(row[7] or ""),
            "age_minutes": age,
            # Observed -> in our store.  Most of this is the publisher's own
            # delay, which is why it is stated rather than alarmed on.
            "landing_minutes": landed,
            # Charter 170: observed -> the stamp on the report when we first
            # held it, which is the number the fast lane can move.  The
            # committed stamp above adds the ingress transaction to it, and
            # reading only that one hid which of the two a change touched.
            "arrival_minutes": _age_minutes(
                _parse_utc_or_none(row[8]) or now, row[1]
            ),
            "first_seen_at_utc": str(row[8] or ""),
        })
    # Which doors carried the fleet over the window, not just at this
    # instant: AWC came back this morning, and a lamp that only reads the
    # newest report would show no trace of the eight hours TGFTP carried.
    recent: Counter = Counter()
    window = (now - timedelta(hours=LATENCY_WINDOW_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for station in sorted(roster):
        try:
            for (source,) in archive.execute(
                "SELECT g.origin_source_id"
                " FROM reported_trajectory_observations o"
                " LEFT JOIN reported_trajectory_observation_origins g"
                "   ON g.observation_id=o.observation_id"
                " WHERE o.source_lane='awc' AND o.station_id=? AND o.valid_at>=?",
                (station, window),
            ):
                recent[OBSERVATION_DOORS.get(str(source or ""), str(source or "") or "未知")] += 1
        except sqlite3.Error:
            break
    archive.close()
    ages = [e["age_minutes"] for e in stations if e["age_minutes"] is not None]
    stale = [e for e in stations if (e["age_minutes"] or 0) > METAR_STALE_MINUTES]
    late = [
        e for e in stations
        if METAR_FRESH_MINUTES < (e["age_minutes"] or 0) <= METAR_STALE_MINUTES
    ]
    fallback = [e for e in stations if e["door"] and e["door"] != "AWC"
                and e["door"] != "MADIS 高频" and e["door"] != "ASOS 一分钟"]
    if not ages:
        health, note = "red", "一站都没有观测"
    elif len(stale) * 3 >= len(stations):
        health = "red"
        note = f"{len(stale)}/{len(stations)} 站的最新观测超过 {METAR_STALE_MINUTES:.0f} 分钟"
    elif stale or fallback:
        health = "amber"
        note = "；".join(filter(None, [
            f"{len(stale)} 站陈旧" if stale else "",
            f"{len(fallback)} 站走的是备用门" if fallback else "",
        ]))
    else:
        health, note = "green", f"{len(stations)} 站都在 {METAR_FRESH_MINUTES:.0f} 分钟内"
    landings = [e["landing_minutes"] for e in stations if e.get("landing_minutes") is not None]
    arrivals = [
        e["arrival_minutes"] for e in stations if e.get("arrival_minutes") is not None
    ]
    # Charter 170: the fast lane publishes its own clock and the schedule it
    # learned, and the board reads it off the resident's status rather than
    # re-deriving it -- the lane's window is what it actually polled on, not
    # what this process would compute now.
    fast_lane: dict[str, Any] = {"available": False}
    try:
        status = json.loads(STATUS_JSON.read_text())
        lane = status.get("awc_fast_lane")
        if isinstance(lane, Mapping):
            schedule = lane.get("arrival_schedule")
            schedule = schedule if isinstance(schedule, Mapping) else {}
            us_minutes = set(schedule.get("us_minutes") or ())
            hot_minutes = set(schedule.get("hot_minutes") or ())
            unscheduled = set(schedule.get("unscheduled_stations") or ())
            for entry in stations:
                station_id = str(entry.get("station_id") or "")
                own = schedule.get("stations", {}).get(station_id)
                entry["arrival_minutes_learned"] = list(own) if own else None
                entry["fast_lane_tier"] = (
                    "无惯例" if station_id in unscheduled
                    else "US 五秒" if own and set(own) & us_minutes
                    else "队列十五秒" if own and set(own) & hot_minutes
                    else None
                )
            fast_lane = {
                "available": True,
                "state": str(lane.get("state") or ""),
                "window": str(lane.get("window") or ""),
                "interval_sec": lane.get("interval_sec"),
                "rounds": lane.get("rounds"),
                "new_observation_count": lane.get("new_observation_count"),
                "errors": lane.get("errors"),
                "last_error": str(lane.get("last_error") or ""),
                "last_round_at": str(lane.get("last_round_at") or ""),
                "round_duration_sec": lane.get("round_duration_sec"),
                "upstream_slower_than_interval": bool(
                    lane.get("upstream_slower_than_interval")
                ),
                "schedule_available": bool(schedule.get("available")),
                "scheduled_station_count": schedule.get("scheduled_station_count"),
                "hot_minute_count": len(hot_minutes),
                "us_minute_count": len(us_minutes),
                "us_minutes": sorted(us_minutes),
                "unscheduled_stations": sorted(unscheduled),
                "learned_at_utc": str(schedule.get("learned_at_utc") or ""),
            }
    except (OSError, ValueError):
        fast_lane = {"available": False}
    return {
        "available": True,
        "fast_lane": fast_lane,
        "median_arrival_minutes": median(arrivals) if arrivals else None,
        "stations": stations,
        "doors": dict(doors),
        "recent_doors": dict(recent), "recent_hours": LATENCY_WINDOW_HOURS,
        "health": health, "note": note,
        "fleet": len(stations),
        "fresh_minutes": METAR_FRESH_MINUTES, "stale_minutes": METAR_STALE_MINUTES,
        "oldest_minutes": max(ages) if ages else None,
        "median_minutes": median(ages) if ages else None,
        "late": len(late), "stale": len(stale), "fallback": len(fallback),
        "median_landing_minutes": median(landings) if landings else None,
        "measured_at_utc": now.isoformat().replace("+00:00", "Z"),
    }


def _parse_utc_or_none(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _age_minutes(now: datetime, stamp: Any) -> float | None:
    when = _parse_utc_or_none(stamp)
    if when is None:
        return None
    return round((now - when).total_seconds() / 60.0, 1)


# Where a production cycle's time goes, and how long a report waits before
# the probability moves (charters 153/154, 2026-09-19).
#
# The resident journals every cycle to
# ``data/runtime/production_cycle_history.jsonl`` -- total, per-stage
# milliseconds, the longest spans inside them, and what it waited on -- and
# nothing read it.  The page carried one number, "生产周期 N 秒", red only
# past an hour, so the 1,678-second cycle on 2026-09-20 (early_p0m alone
# 729s, ``p0m_taf_fact_ingress`` 694s of it) read as green.
#
# And the two numbers charters 153 and 154 exist to move -- how long a TAF
# waits for a P0-M and an observation for a P1 -- were nowhere.  Both are
# read off what production already wrote: the P1 envelope names the instant
# its closing observation was committed, and the TAF capture row names when
# it was received.
CYCLE_HISTORY_PATH = ROOT / "data" / "runtime" / "production_cycle_history.jsonl"
CYCLE_HISTORY_READ = 60


def _served_shape(probabilities: Mapping[str, Any], lineage: Mapping[str, Any]) -> dict[str, Any] | None:
    """Mean and mode of a served vector on its own bucket intervals."""

    try:
        intervals = json.loads(str(lineage.get("bucket_intervals_c_json") or "{}"))
    except (TypeError, ValueError):
        return None
    total = sum(float(v) for v in probabilities.values())
    if not intervals or total <= 0:
        return None

    def centre(key: str) -> float | None:
        bounds = intervals.get(key)
        if not bounds:
            return None
        lo, hi = bounds
        if lo is None and hi is None:
            return None
        if lo is None:
            return float(hi) - 0.5
        if hi is None:
            return float(lo) + 0.5
        return (float(lo) + float(hi)) / 2.0

    mean = 0.0
    for key, value in probabilities.items():
        c = centre(str(key))
        if c is None:
            return None
        mean += c * float(value) / total
    mode = max(probabilities, key=lambda k: float(probabilities[k]))
    return {"mean_c": round(mean, 2), "mode": str(mode),
            "mode_p": round(float(probabilities[mode]) / total, 3)}


def _latest_envelope(conn, station: str, day: str, stage: str):
    row = conn.execute(
        "SELECT decision_at_utc, probabilities_json, lineage_json"
        " FROM basket_probability_envelope"
        " WHERE station_id=? AND event_date=? AND state='COMMITTED' AND stage=?"
        " ORDER BY decision_at_utc DESC LIMIT 1",
        (station, day, stage),
    ).fetchone()
    if row is None:
        return None
    try:
        probabilities = json.loads(row[1] or "{}")
        lineage = json.loads(row[2] or "{}")
    except (TypeError, ValueError):
        return None
    return {"decided_at_utc": str(row[0]), "probabilities": probabilities,
            "lineage": lineage, "shape": _served_shape(probabilities, lineage)}


def _station_zone(conn: sqlite3.Connection, station: str) -> str | None:
    try:
        row = conn.execute(
            "SELECT settlement_timezone FROM calibration_station_market_timezone_binding"
            " WHERE station_id=? LIMIT 1", (station,),
        ).fetchone()
    except sqlite3.Error:
        return None
    return str(row[0]) if row and row[0] else None


def collect_taf_board(conn: sqlite3.Connection) -> dict[str, Any]:
    """Each station's newest three TAFs, taken apart, read for temperature,
    and how fresh the feed is -- the raw half of the station Bayes card
    (what the TAF did to P0-M is read there, off the likelihood's receipt).

    User, 2026-09-18: 每个站点只展示最新的 3 条（特殊报文重点强调）；每一个报文
    要带总结分析，对于温度的影响；显示最新更新时间、是否陈旧.  The raw text
    is the resident TAF inbox's own capture; the effect is the newest P0-M
    against the newest P0 for the day the TX falls on, off their envelopes.
    """

    try:
        import report_explain as rex  # noqa: PLC0415
        inbox = json.loads(TAF_INBOX_PATH.read_text(encoding="utf-8"))
    except (ImportError, OSError, ValueError):
        return {"available": False}
    by_station: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for capture in inbox.get("captures") or []:
        revision = capture.get("forecast_revision") or {}
        station = str(revision.get("station_id") or "")
        raw = str(capture.get("raw_taf") or "").strip()
        if not station or not raw:
            continue
        key = str(capture.get("raw_taf_sha256") or raw)
        entry = by_station[station].get(key)
        if entry is not None:
            entry["event_dates"].add(str(revision.get("event_date") or ""))
        if entry is None or str(revision.get("event_date")) > entry["event_date"]:
            by_station[station][key] = {
                "event_dates": (entry or {}).get("event_dates", set()) | {str(revision.get("event_date") or "")},
                "raw": raw,
                "issued_at_utc": str(revision.get("issued_at_utc") or ""),
                "received_at_utc": str(capture.get("local_received_at_utc") or ""),
                "provider_available_at_utc": str(capture.get("provider_available_at_utc") or ""),
                "valid_from_utc": str(revision.get("valid_from_utc") or ""),
                "valid_until_utc": str(revision.get("valid_until_utc") or ""),
                "event_date": str(revision.get("event_date") or ""),
                "native_kind": str(capture.get("native_revision_kind") or revision.get("revision_kind") or "TAF"),
            }
    now = _now()
    # Supplement each active station with raw bulletins already captured in
    # ``taf_raw_archive`` over the same rolling window.  Short evening TAFs
    # (e.g. EGLC 16:56Z valid 18Z–22Z) do not cover a daytime peak window and
    # are skipped by the revision inbox, even though AWC published normally
    # and the resident captured them; without them the freshness check reads
    # the earlier morning bulletin and triggers a false stale red lamp.
    raw_dir_env = str(os.environ.get("PM_TAF_RAW_ARCHIVE_DIR") or "").strip()
    raw_archive_dir: Path | None = (
        None if raw_dir_env.lower() == "off"
        else (Path(raw_dir_env).expanduser() if raw_dir_env else TAF_RAW_ARCHIVE_DIR)
    )
    if raw_archive_dir is not None and raw_archive_dir.is_dir() and by_station:
        for offset in range(TAF_RAW_ARCHIVE_LOOKBACK_DAYS + 1):
            archive_file = raw_archive_dir / f"{(now.date() - timedelta(days=offset)).isoformat()}.jsonl"
            if not archive_file.is_file():
                continue
            try:
                lines = archive_file.read_text(encoding="utf-8", errors="ignore").splitlines()
            except OSError:
                continue
            for line in lines:
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                station = str(item.get("station_id") or "").strip().upper()
                if station not in by_station:
                    continue
                raw = str(item.get("raw_taf") or "").strip()
                issued = str(item.get("issue_time_utc") or "").strip()
                if not raw or not issued:
                    continue
                # Normalize ``2026-12-09T16:56:00.000Z`` -> ``2026-12-09T16:56:00Z``
                # so lexicographic sorting matches inbox timestamps.
                issued_dt = _parse_utc_or_none(issued)
                if issued_dt is None:
                    continue
                issued_iso = issued_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                key = str(item.get("raw_taf_sha256") or raw)
                if key in by_station[station]:
                    continue
                awc_row = item.get("awc_row") if isinstance(item.get("awc_row"), Mapping) else {}
                valid_from_iso = ""
                valid_until_iso = ""
                try:
                    vf = awc_row.get("validTimeFrom")
                    if vf is not None:
                        valid_from_iso = datetime.fromtimestamp(float(vf), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                    vt = awc_row.get("validTimeTo")
                    if vt is not None:
                        valid_until_iso = datetime.fromtimestamp(float(vt), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                except (TypeError, ValueError, OSError):
                    pass
                by_station[station][key] = {
                    "event_dates": {issued_iso[:10]},
                    "raw": raw,
                    "issued_at_utc": issued_iso,
                    "received_at_utc": str(item.get("received_at_utc") or ""),
                    "provider_available_at_utc": str(item.get("db_pop_time_utc") or issued_iso),
                    "valid_from_utc": valid_from_iso,
                    "valid_until_utc": valid_until_iso,
                    "event_date": issued_iso[:10],
                    "native_kind": "TAF",
                }
    hist_issued_by_station: dict[str, list[str]] = defaultdict(list)
    try:
        for h_st, h_ts in conn.execute(
            "SELECT DISTINCT station_id, issued_at_utc FROM calibration_forward_taf_capture"
        ):
            if h_st and h_ts:
                hist_issued_by_station[str(h_st)].append(str(h_ts))
    except sqlite3.Error:
        pass
    stations = []
    for station in sorted(by_station):
        reports = sorted(by_station[station].values(), key=lambda r: r["issued_at_utc"], reverse=True)[:3]
        if not reports:
            continue
        newest = reports[0]
        tz_name = None
        # Each report is read against the model's mean for its own day,
        # before the TAF: the newest P0 (P0-M has already taken the TAF in,
        # so reading the TAF against it is circular), else the newest P0-M.
        # One station's three TAFs often straddle two days, and yesterday's
        # TX against tomorrow's mean reads as a signal that is not there.
        comparators: dict[str, tuple[float | None, str]] = {}

        def comparator(day: str) -> tuple[float | None, str]:
            if day not in comparators:
                found: tuple[float | None, str] = (None, "")
                for stage in ("P0",):
                    try:
                        served = _latest_envelope(conn, station, day, stage)
                    except sqlite3.Error:
                        served = None
                    mean = ((served or {}).get("shape") or {}).get("mean_c")
                    if mean is not None:
                        found = (mean, f"{day[5:]} 的 {stage} 均值")
                        break
                comparators[day] = found
            return comparators[day]

        zone_name = tz_name or _station_zone(conn, station)

        def tx_day(parsed: Mapping[str, Any], report: Mapping[str, Any]) -> str:
            """The local day the TX falls on.  One TAF is filed under every
            day it covers; the one to read it against is where its TX is."""

            fallback = report["event_date"]
            at = parsed.get("tx_day_hour")
            if not at or not zone_name:
                return fallback
            try:
                from zoneinfo import ZoneInfo  # noqa: PLC0415
                issued = datetime.fromisoformat(report["issued_at_utc"].replace("Z", "+00:00"))
                year, month = issued.year, issued.month
                if at[0] < issued.day:          # TX on the next month's first days
                    year, month = (year + 1, 1) if month == 12 else (year, month + 1)
                stamp = datetime(year, month, at[0], tzinfo=timezone.utc) + timedelta(hours=at[1])
                local = stamp.astimezone(ZoneInfo(zone_name)).strftime("%Y-%m-%d")
            except (ValueError, KeyError, OSError):
                return fallback
            return local if local in report["event_dates"] else fallback

        rows = []
        for report in reports:
            parsed = rex.explain_taf(report["raw"])
            day = tx_day(parsed, report)
            model_mean, model_label = comparator(day)
            rows.append({
                **{k: report[k] for k in ("raw", "issued_at_utc", "received_at_utc",
                                          "valid_from_utc", "valid_until_utc")},
                "event_date": day,
                "kind": parsed["kind"],
                "special": parsed["kind"] != "TAF",
                "tokens": parsed["tokens"],
                "tx_c": parsed["tx_c"], "tx_at": parsed["tx_at"],
                "compared_with": model_label or None,
                "reading": rex.taf_temperature_reading(
                    parsed, model_mean, model_label=model_label or "模型均值"),
            })
        age = _age_hours(newest["issued_at_utc"])
        lag_min = None
        try:
            lag_min = round((
                datetime.fromisoformat(newest["received_at_utc"].replace("Z", "+00:00"))
                - datetime.fromisoformat(newest["provider_available_at_utc"].replace("Z", "+00:00"))
            ).total_seconds() / 60.0, 1)
        except ValueError:
            lag_min = None
        usual_gap = _taf_usual_gap_hours(
            [r["issued_at_utc"] for r in by_station[station].values()],
            newest["issued_at_utc"],
            available_at_utc={
                r["issued_at_utc"]: r["provider_available_at_utc"]
                for r in by_station[station].values()
                if r.get("provider_available_at_utc")
            },
            history_issued_at_utc=hist_issued_by_station.get(station),
        )
        effective_age = _taf_effective_age_hours(
            age,
            raw=newest["raw"],
            valid_until_utc=newest["valid_until_utc"],
            now=now,
        )
        freshness = _taf_freshness(effective_age, usual_gap)
        stations.append({
            "station_id": station, "timezone": tz_name,
            "latest_issued_at_utc": newest["issued_at_utc"],
            "age_hours": age, "freshness": freshness, "capture_lag_minutes": lag_min,
            "usual_gap_hours": usual_gap,
            "cancelled_active": bool(_is_taf_cancelled(newest["raw"]) and effective_age == 0.0),
            "reports": rows,
        })
    order = {"stale": 0, "late": 1, "fresh": 2}
    stations.sort(key=lambda s: (order[s["freshness"]], not any(r["special"] for r in s["reports"]), s["station_id"]))
    return {
        "available": bool(stations), "stations": stations,
        "fresh_hours": TAF_FRESH_HOURS, "stale_hours": TAF_STALE_HOURS,
        "counts": dict(Counter(s["freshness"] for s in stations)),
        "special_stations": sum(1 for s in stations if any(r["special"] for r in s["reports"])),
        "generated_at_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


# ---------------------------------------------------------------------------
# 降水分类评分 (user, 2026-09-23: 「增加：降水分类评分」).
#
# Six scores off one 2×2 contingency table: every forecast-observation pair
# is classed wet or dry at 1.0 mm.  The forecast is the day's precipitation
# sum the physics table captured from Open-Meteo -- an aggregator
# republisher, a reference covariate only, the same row the radiation term
# reads -- resolved as-of a cut the way the radiation term resolves its own
# value (bayes_basket_target.forecast_physics_asof).  The observation is the
# official METAR/SPECI of the station's local day, off the archive.
#
# Two observation readings, kept apart and never pooled, because the report
# carries an amount only in the United States.  An ASOS hourly METAR reports
# the past hour's precipitation in hundredths of an inch in its remarks
# (``P0012``; ``P0000`` is a trace; absent means none fell), and the hours add
# up to the day, so those eleven stations get the 1.0 mm gate on both sides.
# Everywhere else the present-weather group says whether it was raining at
# observation time and nothing about how much, so the other thirty-four get a
# presence reading -- wet if any report of the day carries precipitation --
# against a forecast still gated at 1.0 mm.  A presence day and a millimetre
# day are not the same fact, so each has its own card.
#
# A reading, not a rule: nothing downstream reads it.
PRECIP_WET_THRESHOLD_MM = 1.0
# Hours of the local day that have to carry an hourly METAR before the day
# is paired: with fewer, an hourly amount is a lower bound and a presence
# reading can miss a shower between two reports.
PRECIP_COVERAGE_MIN_HOURS = 22
# A station whose METARs carry the automated-station remark (``AO1``/``AO2``/``AO2A``)
# on at least this share of them is read as ASOS: on such a station an
# absent P group means zero, not unknown.
PRECIP_ASOS_REMARK_SHARE = 0.9
PRECIP_INCH_HUNDREDTH_MM = 0.254
# Each lead is an as-of cut on the physics version table: the latest forward
# capture at or before it.  The version table began keeping forward captures
# on 2026-09-21; before that a day's row was rewritten until the evening of
# the day, so the earlier leads fill in from that date on.
PRECIP_LEADS = (
    ("same_day", "当天内",
     "当地日结束前的最后一次前向捕获（多为当天 12Z 那一轮）"),
    ("d1", "提前 1 天", "当地日开始前的最后一次前向捕获"),
    ("d2", "提前 2 天", "当地日开始前 24 小时之前的最后一次前向捕获"),
    ("d3", "提前 3 天", "当地日开始前 48 小时之前的最后一次前向捕获"),
    ("after", "事后取回",
     "当地日结束后才取回的短提前量存档（历史预报接口，或日子过完才捕获的前向行）；"
     "不是任何决策时刻的 as-of 值"),
)
_PRECIP_HOURLY_GROUP = re.compile(r"(?<![A-Z0-9])P(\d{4})(?![A-Z0-9])")
_PRECIP_PRESENT_TOKEN = re.compile(
    # Falling precipitation only: SH/TS/FZ are the descriptors that go with
    # a precipitation type; BLSN and DRSN are snow lifted off the ground.
    r"^[-+]?(?:SH|TS|FZ)?(?:DZ|RA|SN|SG|IC|PL|GR|GS|UP)+$"
)
_PRECIP_BODY_STOP = frozenset({"RMK", "BECMG", "TEMPO", "NOSIG"})
# ``AO2A`` is the augmented form the military fields file (KBKF: 399 of
# its last 400 METARs).
_PRECIP_ASOS_REMARK = re.compile(r"(?<![A-Z0-9])AO[12]A?(?![A-Z0-9])")


def metar_precipitation_reading(raw: str) -> dict[str, Any]:
    """What one METAR/SPECI says about precipitation.

    ``present`` reads the present-weather groups of the body -- a
    precipitation type, optionally with intensity and a descriptor -- and
    stops at the remarks and at the trend groups (a ``TEMPO SHRA`` is a
    forecast, not an observation).  Vicinity (``VCSH``) and recent (``RERA``)
    weather are not precipitation at the station at observation time and do
    not count.  ``hourly_mm`` is the remarks' ``Pxxxx`` group -- the past
    hour's precipitation in hundredths of an inch -- as millimetres, or None
    when the report carries no such group.  ``asos`` is whether the remarks
    carry the automated-station code ``AO1``/``AO2`` (or ``AO2A``).
    """

    body, _sep, remarks = str(raw or "").partition(" RMK ")
    present = False
    for token in body.split():
        if token in _PRECIP_BODY_STOP:
            break
        if _PRECIP_PRESENT_TOKEN.fullmatch(token):
            present = True
            break
    hourly = None
    if remarks:
        groups = _PRECIP_HOURLY_GROUP.findall(remarks)
        if groups:
            hourly = int(groups[-1]) * PRECIP_INCH_HUNDREDTH_MM
    return {
        "present": present,
        "hourly_mm": hourly,
        "asos": bool(remarks) and _PRECIP_ASOS_REMARK.search(remarks) is not None,
    }


def precip_classification_scores(
    a: int, b: int, c: int, d: int
) -> dict[str, float | int | None]:
    """The six scores of a 2×2 table: ``a`` hits, ``b`` misses, ``c`` false
    alarms, ``d`` correct negatives.  A score whose denominator is zero is
    None rather than a number."""

    def ratio(num: float, den: float) -> float | None:
        return (num / den) if den else None

    n = a + b + c + d
    a_r = ((a + b) * (a + c) / n) if n else None
    return {
        "n": n,
        "pod": ratio(a, a + b),
        "far": ratio(c, a + c),
        "csi": ratio(a, a + b + c),
        "ets": ratio(a - a_r, a + b + c - a_r) if a_r is not None else None,
        "hss": ratio(2 * (a * d - b * c), (a + b) * (b + d) + (a + c) * (c + d)),
        "bias": ratio(a + c, a + b),
    }


def _precip_contingency(pairs: Sequence[tuple[bool, bool]]) -> dict[str, Any]:
    a = b = c = d = 0
    for forecast_wet, observed_wet in pairs:
        if forecast_wet and observed_wet:
            a += 1
        elif observed_wet:
            b += 1
        elif forecast_wet:
            c += 1
        else:
            d += 1
    return {"a": a, "b": b, "c": c, "d": d, **precip_classification_scores(a, b, c, d)}


def _precip_instant(value: Any) -> datetime | None:
    text = str(value or "")
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _precip_forecast_at(
    versions: Sequence[tuple[datetime, float, str]],
    lead: str,
    start: datetime,
    end: datetime,
) -> float | None:
    """The forecast this lead reads for one station-day, or None when no
    version was known by its cut."""

    if lead == "after":
        known = [v for v in versions if v[2] == "historical" or v[0] > end]
    else:
        cut = {
            "same_day": end,
            "d1": start,
            "d2": start - timedelta(hours=24),
            "d3": start - timedelta(hours=48),
        }[lead]
        known = [v for v in versions if v[2] == "forward" and v[0] <= cut]
    if not known:
        return None
    return max(known, key=lambda v: (v[0], v[1]))[1]


#: Each closed station-day's AWC observation summary, kept by paged runs
#: (``collect_precip_classification``), and the day it is complete through.
RENDER_CLOSED_PRECIP_DAYS = "_closed_precip_days.json"
#: How far back a local day is closed for the precipitation summaries: past
#: every timezone's midnight and the reports' arrival.
PRECIP_CLOSED_DAYS = 3


def collect_precip_classification(conn: sqlite3.Connection) -> dict[str, Any]:
    """Every closed station-day with an official report record and an
    Open-Meteo daily precipitation forecast, paired at each lead and classed
    wet or dry at 1.0 mm; the 2×2 table and its six scores per observation
    reading, per lead, and per station.

    Cost: one pass over the physics version table (9k rows) and one over the
    AWC lane of the observation archive (~100k rows, ~25 s on the 15 GB
    file).  The pairs move once a day, when a local day closes.
    """

    version_table = "calibration_station_forecast_physics_version"
    try:
        rows = conn.execute(
            "SELECT station_id, local_date, precipitation_sum, capture_mode,"
            " captured_at_utc, settlement_timezone"
            f" FROM {version_table}"
            " WHERE source_id='OPEN_METEO_MODEL_FORECAST'"
            " AND precipitation_sum IS NOT NULL"
        ).fetchall()
    except sqlite3.Error:
        return {"available": False, "reason": "no_forecast_physics_versions"}
    if not rows:
        return {"available": False, "reason": "no_forecast_physics_versions"}
    zones: dict[str, Any] = {}
    versions: dict[tuple[str, str], list[tuple[datetime, float, str]]] = defaultdict(list)
    for station, day, mm, mode, captured, zone_name in rows:
        instant = _precip_instant(captured)
        if instant is None:
            continue
        station = str(station)
        if station not in zones:
            try:
                zones[station] = ZoneInfo(str(zone_name))
            except (KeyError, ValueError, OSError):
                zones[station] = None
        if zones[station] is None:
            continue
        versions[(station, str(day))].append((instant, float(mm), str(mode)))
    if not versions:
        return {"available": False, "reason": "no_forecast_physics_versions"}
    try:
        archive = sqlite3.connect(
            f"file:{ROOT / 'data' / 'archive.db'}?mode=ro", uri=True, timeout=10
        )
    except sqlite3.Error:
        return {"available": False, "reason": "no_observation_archive"}
    first_day = min(day for _station, day in versions)
    floor = (date.fromisoformat(first_day) - timedelta(days=1)).isoformat()
    days: dict[tuple[str, str], dict[str, Any]] = {}
    metar_counts: Counter[str] = Counter()
    asos_counts: Counter[str] = Counter()
    # A closed local day's observation summary is read once (user 2026-10-20
    # 「为什么要全量读历史」 / 「改」): every build re-read and re-parsed every
    # AWC report since the first forecast day, a window that only grows.  A
    # paged run keeps each station-day through ``through`` -- three days back,
    # past every timezone's close and the reports' arrival -- and reads from
    # the day before ``through`` on (a day of margin covers the local day
    # after it in any timezone); a summary is the floor's, so a new floor
    # rebuilds them all.
    memo_salt = hashlib.sha256(json.dumps([
        "precip_day_memo_v1", floor, _loaded_source(metar_precipitation_reading),
    ]).encode("utf-8")).hexdigest()
    memo = _load_closed_readings(RENDER_CLOSED_PRECIP_DAYS) if _PAGED_RUN else {}
    through = (
        str(memo["through"])
        if memo.get("salt") == memo_salt and isinstance(memo.get("days"), dict)
        and memo.get("through") else None
    )
    if through:
        for memo_key, held in memo["days"].items():
            station, day = memo_key.split("|", 1)
            days[(station, day)] = {
                "hours": set(held["hours"]),
                "hourly_mm": {int(hour): mm for hour, mm in held["hourly_mm"].items()},
                "present": bool(held["present"]), "reports": int(held["reports"]),
            }
            metar_counts[station] += int(held["metar"])
            asos_counts[station] += int(held["asos"])
    read_from = (
        (date.fromisoformat(through) - timedelta(days=1)).isoformat() if through else floor
    )
    fresh_metar: Counter[tuple[str, str]] = Counter()
    fresh_asos: Counter[tuple[str, str]] = Counter()
    try:
        cursor = archive.execute(
            "SELECT station_id, report_type, valid_at, raw_text"
            " FROM reported_trajectory_observations"
            " WHERE source_lane='awc' AND valid_at>=?",
            (read_from + "T00:00:00Z",),
        )
        for station, report_type, valid_at, raw in cursor:
            zone = zones.get(str(station))
            if zone is None:
                continue
            instant = _precip_instant(valid_at)
            if instant is None:
                continue
            local = instant.astimezone(zone)
            key = (str(station), local.strftime("%Y-%m-%d"))
            if through and key[1] <= through:
                continue
            entry = days.get(key)
            if entry is None:
                entry = days[key] = {
                    "hours": set(), "hourly_mm": {}, "present": False, "reports": 0,
                }
            reading = metar_precipitation_reading(raw)
            entry["reports"] += 1
            if reading["present"]:
                entry["present"] = True
            if str(report_type) != "METAR":
                continue
            entry["hours"].add(local.hour)
            # Two METARs in one hour (a COR beside its original) must not add
            # up: the hour reads the larger of what they say.
            entry["hourly_mm"][local.hour] = max(
                entry["hourly_mm"].get(local.hour, 0.0), reading["hourly_mm"] or 0.0
            )
            metar_counts[str(station)] += 1
            fresh_metar[key] += 1
            if reading["asos"]:
                asos_counts[str(station)] += 1
                fresh_asos[key] += 1
    except sqlite3.Error:
        return {"available": False, "reason": "no_observation_archive"}
    finally:
        archive.close()
    if _PAGED_RUN:
        new_through = (_now().date() - timedelta(days=PRECIP_CLOSED_DAYS)).isoformat()
        if new_through != through:
            kept_days = dict(memo["days"]) if through else {}
            for (station, day), entry in days.items():
                if (through and day <= through) or day > new_through:
                    continue
                kept_days[f"{station}|{day}"] = {
                    "hours": sorted(entry["hours"]),
                    "hourly_mm": {str(hour): mm for hour, mm in entry["hourly_mm"].items()},
                    "present": entry["present"], "reports": entry["reports"],
                    "metar": fresh_metar[(station, day)], "asos": fresh_asos[(station, day)],
                }
            _save_closed_readings(RENDER_CLOSED_PRECIP_DAYS, {
                "salt": memo_salt, "through": new_through, "days": kept_days,
            })
    asos = {
        station for station, count in metar_counts.items()
        if count and asos_counts[station] >= PRECIP_ASOS_REMARK_SHARE * count
    }
    now = _now()
    threshold = PRECIP_WET_THRESHOLD_MM
    lead_keys = [key for key, _label, _note in PRECIP_LEADS]
    pairs: dict[str, dict[str, list[dict[str, Any]]]] = {
        "mm": {k: [] for k in lead_keys}, "wx": {k: [] for k in lead_keys},
    }
    excluded: dict[str, dict[str, Counter[str]]] = {
        "mm": {k: Counter() for k in lead_keys}, "wx": {k: Counter() for k in lead_keys},
    }
    open_days = 0
    unpaired_days = 0
    for (station, day), obs in days.items():
        zone = zones[station]
        try:
            start = datetime.fromisoformat(day).replace(tzinfo=zone)
        except ValueError:
            continue
        end = start + timedelta(days=1)
        if end.astimezone(timezone.utc) > now:
            open_days += 1
            continue
        known = versions.get((station, day))
        if not known:
            unpaired_days += 1
            continue
        covered = len(obs["hours"]) >= PRECIP_COVERAGE_MIN_HOURS
        observed_mm = float(sum(obs["hourly_mm"].values()))
        for lead in lead_keys:
            forecast = _precip_forecast_at(known, lead, start, end)
            for definition in ("mm", "wx"):
                if forecast is None:
                    excluded[definition][lead]["no_forecast"] += 1
                    continue
                if not covered:
                    excluded[definition][lead]["coverage"] += 1
                    continue
                if definition == "mm" and station not in asos:
                    excluded[definition][lead]["not_asos"] += 1
                    continue
                observed_wet = (
                    observed_mm >= threshold if definition == "mm" else bool(obs["present"])
                )
                pairs[definition][lead].append({
                    "station_id": station, "day": day,
                    "forecast_mm": round(float(forecast), 2),
                    "observed_mm": round(observed_mm, 2) if definition == "mm" else None,
                    "observed_present": bool(obs["present"]),
                    "forecast_wet": float(forecast) >= threshold,
                    "observed_wet": observed_wet,
                    "hours": len(obs["hours"]),
                })

    def summary(items: list[dict[str, Any]], lead: str, definition: str) -> dict[str, Any]:
        table = _precip_contingency([(p["forecast_wet"], p["observed_wet"]) for p in items])
        by_station: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for p in items:
            by_station[p["station_id"]].append(p)
        stations = []
        for station in sorted(by_station):
            own = by_station[station]
            cell = _precip_contingency([(p["forecast_wet"], p["observed_wet"]) for p in own])
            stations.append({
                "station_id": station,
                **{k: cell[k] for k in ("n", "a", "b", "c", "d", "pod", "far", "csi", "bias")},
                "observed_wet_days": sum(1 for p in own if p["observed_wet"]),
                "forecast_wet_days": sum(1 for p in own if p["forecast_wet"]),
            })
        ordered = sorted(items, key=lambda p: (p["day"], p["station_id"]), reverse=True)
        return {
            **table,
            "observed_wet_share": (
                sum(1 for p in items if p["observed_wet"]) / len(items) if items else None
            ),
            "forecast_wet_share": (
                sum(1 for p in items if p["forecast_wet"]) / len(items) if items else None
            ),
            "first_day": ordered[-1]["day"] if ordered else None,
            "last_day": ordered[0]["day"] if ordered else None,
            "stations": stations,
            "excluded": dict(excluded[definition][lead]),
            "recent": ordered[:40] if lead == "same_day" else [],
        }

    definitions = [
        {
            "key": "mm",
            "label": f"① 两侧都按 {threshold:g} mm：美国 ASOS 站，逐小时 P 组求和",
            "note": (
                "观测＝当地日内每份整点 METAR 备注里的 Pxxxx（过去一小时降水量，百分之一英寸）"
                f"相加换算成毫米，≥ {threshold:g} mm 记为有雨；"
                f"预报＝Open-Meteo 当日降水量 ≥ {threshold:g} mm。"
                f"只有备注带 AO1/AO2/AO2A 的自动站参与（{len(asos)} 站），"
                f"当地日要有 ≥ {PRECIP_COVERAGE_MIN_HOURS} 个整点报文。"
            ),
            "stations_eligible": len(asos),
            "leads": {lead: summary(pairs["mm"][lead], lead, "mm") for lead in lead_keys},
        },
        {
            "key": "wx",
            "label": "② 观测只看有没有下：全部站，现在天气组",
            "note": (
                "报文不带降水量的站只能这样读：当地日内任一 METAR/SPECI 的现在天气组含降水"
                "（DZ/RA/SN/SG/IC/PL/GR/GS/UP，含 SH/TS/FZ 描述；不算 VC 附近、RE 近时和 BL/DR 吹雪）"
                f"就记为有雨，预报仍按 ≥ {threshold:g} mm。观测侧连毛毛雨也算，"
                "所以这张表天然偏向漏报（b 偏大、POD 偏低），"
                "它回答的是「模型说会下 ≥ 1 mm 的日子，站上到底有没有下」。"
            ),
            "stations_eligible": len({s for s in metar_counts}),
            "leads": {lead: summary(pairs["wx"][lead], lead, "wx") for lead in lead_keys},
        },
    ]
    return {
        "available": True,
        "threshold_mm": threshold,
        "coverage_min_hours": PRECIP_COVERAGE_MIN_HOURS,
        "forecast_source": "OPEN_METEO_MODEL_FORECAST",
        "observation_lane": "awc",
        "asos_stations": sorted(asos),
        "stations_with_forecast": len([s for s, z in zones.items() if z is not None]),
        "leads": [{"key": k, "label": l, "note": n} for k, l, n in PRECIP_LEADS],
        "definitions": definitions,
        "open_days": open_days,
        "days_without_forecast": unpaired_days,
        "generated_at_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


