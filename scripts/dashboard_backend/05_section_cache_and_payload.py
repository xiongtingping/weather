from __future__ import annotations

def collect_regional_lanes(conn: sqlite3.Connection) -> dict[str, Any]:
    """The regional capture lanes: corpus growth, race state, verdicts.

    Three questions in one section, because they are one story read at
    three moments: what the 46-pair sweep measured (the reason a lane
    exists), what each lane has captured so far (the corpus the gates
    will re-ask), and where each system stands in the OOS race (what a
    win will buy -- envelope evidence, never a membership seat).
    """

    lanes = []
    rosters = _capture_rosters()
    captured_stations: dict[str, set[str]] = {}
    # The lane P1 actually reads (charter 95 revised 2026-09-06: every run,
    # curve kept hour by hour).  This section used to count the P0 member
    # archive, which the lanes stopped feeding when they moved to P1 -- so
    # CMA, which only ever wrote here, could not appear at all, and the
    # others showed the corpus of a role they no longer have.
    per_station: dict[str, list[dict[str, Any]]] = {}
    # The corpus figures come off the (system, station, day, run) unique
    # index alone; the newest capture is one seek per pair over the local
    # days from two before its newest run (captures are for coming days:
    # identical to the whole-table maximum on all 662 pairs, 2026-10-15).
    # Read together they scanned all 184k rows (query-plan guard).
    corpus = conn.execute(
        "SELECT ensemble_system_id, station_id, MAX(run_init_utc),"
        " COUNT(DISTINCT run_init_utc)"
        " FROM calibration_regional_point_run"
        " GROUP BY ensemble_system_id, station_id"
    ).fetchall()
    regional_rows = []
    for system_id, station, last_run, runs in corpus:
        last_query = conn.execute(
            "SELECT MAX(archive_query_at_utc) FROM calibration_regional_point_run"
            " WHERE ensemble_system_id=? AND station_id=?"
            " AND target_local_date>=date(?, '-2 days')",
            (system_id, station, last_run),
        ).fetchone()[0]
        regional_rows.append((system_id, station, last_run, last_query, runs))
    for system_id, station, last_run, last_query, runs in regional_rows:
        per_station.setdefault(str(system_id), []).append({
            "station_id": str(station), "last_run_init": last_run,
            "run_age_hours": _age_hours(last_run),
            "last_capture_age_hours": _age_hours(last_query),
            "runs": runs,
        })
    # Recent runs per lane with the moment each first landed -- the page
    # head's 发布时间 table (user, 2026-09-18).  First capture, as for the
    # global families: that is when the run became available to us, and it
    # is this system's own definition of availability (knowable_at_utc is
    # written equal to it).  14k rows, one grouped pass.
    since = (_now() - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    recent_runs: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for system_id, run_init, stations_n, first_query in conn.execute(
        "SELECT ensemble_system_id, run_init_utc, COUNT(DISTINCT station_id),"
        " MIN(archive_query_at_utc) FROM calibration_regional_point_run"
        # System and station lists and the day floor let the unique index
        # (system, station, day, run) seek: a run is never for a local day
        # before its own UTC day minus one, so the floor drops nothing.
        " WHERE ensemble_system_id IN"
        " (SELECT DISTINCT ensemble_system_id FROM calibration_regional_point_run)"
        " AND station_id IN (SELECT station_id FROM calibration_station_registry)"
        " AND target_local_date >= ? AND run_init_utc >= ?"
        " GROUP BY ensemble_system_id, run_init_utc"
        " ORDER BY ensemble_system_id, run_init_utc DESC",
        ((_now() - timedelta(days=3)).strftime("%Y-%m-%d"), since),
    ).fetchall():
        recent_runs[str(system_id)].append({
            "run_utc": run_init, "capture_utc": first_query,
            "stations": stations_n,
            "run_age_hours": _age_hours(run_init),
            "capture_age_hours": _age_hours(first_query),
        })
    # The lane's newest capture is the newest of its pairs' (read above by
    # seek): asking MAX(archive_query_at_utc) over the lane's rows read every
    # row's hourly-curve JSON overflow pages to reach the column behind it --
    # 1.6 s when this section was written, 216 s by 10-21 with the
    # deterministic family's 235k rows, and 950 s on a loaded host that cut
    # off the 40 sections after it (user 2026-10-21 「继续打前端渲染」).  The
    # rest reads off the (system, station, day, run) unique index alone.
    last_query_by_system: dict[str, str] = {}
    for system_id, _station, _last_run, last_query, _runs in regional_rows:
        if last_query and str(last_query) > last_query_by_system.get(str(system_id), ""):
            last_query_by_system[str(system_id)] = str(last_query)
    for system_id, meta in REGIONAL_LANES.items():
        row = conn.execute(
            "SELECT COUNT(*), COUNT(DISTINCT station_id),"
            " COUNT(DISTINCT station_id || '|' || target_local_date),"
            " MAX(run_init_utc)"
            " FROM calibration_regional_point_run"
            " WHERE ensemble_system_id=?",
            (system_id,),
        ).fetchone()
        rows, stations, station_days, last_run = row
        last_query = last_query_by_system.get(str(system_id))
        captured_stations[system_id] = {
            entry["station_id"] for entry in per_station.get(system_id, [])
        }
        age = _age_hours(last_query)
        # A lane is judged by whether the hourly sweep is still landing
        # rows, on the clock of the product it captures (six-hourly runs,
        # a few hours of publication lag).  For the DWD lane a red is not
        # a delay but permanent loss, which the note says out loud.
        if meta.get("retired"):
            health = "retired"
            note = "2026-11-30 已退役停采（仅历史留存）"
        elif rows == 0:
            health = "amber"
            note = "道已建，等第一批行落库"
        elif age is not None and age <= 26:
            health = "green"
            note = ""
        elif age is not None and age <= 50:
            health = "amber"
            note = "超过一天没有新行"
        else:
            health = "red"
            note = (
                "断采——DWD 不留历史，错过的 run 永久丢失"
                if not meta["backfillable"]
                else "断采——归档还在，可回填"
            )
        lanes.append({
            "system_id": system_id, **meta,
            "row_count": rows, "station_count": stations,
            # The roster's size beside the count that has rows: a lane
            # at 1/10 is either young or starved, and either way that is
            # the number to look at, not the row total.
            "roster_count": len(rosters.get(system_id, set())),
            "station_days": station_days,
            "last_capture_age_hours": age,
            "last_run_init": last_run,
            "run_age_hours": _age_hours(last_run),
            "health": health, "note": note,
            **_run_rhythm(recent_runs.get(system_id, [])),
        })

    # Race state, from the worker's own OOS ingress readiness -- the same
    # rows the admission gates read, not a reimplementation of them.
    readiness = []
    if STATUS_JSON.is_file():
        try:
            status = json.loads(STATUS_JSON.read_text())
            for entry in (
                status.get("production", {})
                .get("native_ensemble_oos_ingress", {})
                .get("readiness") or []
            ):
                if entry.get("ensemble_system_id") in REGIONAL_LANES:
                    readiness.append(entry)
        except (ValueError, OSError):
            pass

    # The sweep's verdicts, pinned: which pairs earned a lane and which
    # measured reversed.  Only the four systems that HAVE lanes -- the
    # rest of the 46 pairs stay in the evidence file.
    verdicts = []
    if REGIONAL_SWEEP_JSON.is_file():
        try:
            sweep = json.loads(REGIONAL_SWEEP_JSON.read_text())
            for candidate in sweep.get("candidates") or []:
                system_id = _SWEEP_MODEL_TO_SYSTEM.get(
                    str(candidate.get("model"))
                )
                if system_id is None:
                    continue
                station = str(candidate.get("station_id"))
                morning = candidate.get("morning_argmax") or {}
                verdicts.append({
                    "system_id": system_id,
                    "system_label": REGIONAL_LANES[system_id]["label"],
                    "station_id": station,
                    "passes_all_three": bool(
                        candidate.get("passes_all_three")
                    ),
                    "gates": candidate.get("gates") or {},
                    "holdout_days": candidate.get("holdout_days"),
                    "candidate_exact": (morning.get("candidate") or {})
                    .get("exact"),
                    "incumbent_exact": (morning.get("incumbent") or {})
                    .get("exact"),
                    "candidate_within_1": (morning.get("candidate") or {})
                    .get("within_1"),
                    # Two different questions, kept apart on purpose.
                    # ``in_roster`` is the ruling (is this pair captured
                    # at all); ``has_rows`` is progress (has its turn
                    # come yet).  Collapsing them prints "measured
                    # reversed" over stations that were admitted an hour
                    # ago and simply have no rows yet.
                    "in_roster": station in rosters.get(system_id, set()),
                    "has_rows": station in captured_stations[system_id],
                })
        except (ValueError, OSError):
            pass
    verdicts.sort(
        key=lambda v: (
            not v["in_roster"], not v["has_rows"],
            -(v["candidate_exact"] or 0.0),
        )
    )

    # The bias calibration (2026-09-18, global form): the station scope's
    # fitted shift per lane, read off the served artifact.  Fitted daily,
    # served nowhere -- the feature arm is off by measurement.
    calibration: dict[str, Any] = {}
    try:
        from bayes_basket_target import regional_point_debias as rpd  # noqa: PLC0415
        artifact = rpd.load_artifact() or {}
        calibration = {
            "trained_through": artifact.get("trained_through"),
            "rule": artifact.get("rule_version"),
            "feature_arm": bool(rpd.FEATURE_CALIBRATION),
            "stations": {
                system: {
                    station: {
                        "bias_c": (scope.get("station") or {}).get("bias_c"),
                        "train_days": (scope.get("station") or {}).get("train_days"),
                        "cycle_scopes": len(scope.get("cycles") or {}),
                    }
                    for station, scope in (entry.get("stations") or {}).items()
                }
                for system, entry in (artifact.get("systems") or {}).items()
            },
        }
    except Exception:  # noqa: BLE001 - a missing fit is a blank, not a crash
        calibration = {}
    from bayes_basket_target.regional_features import (  # noqa: PLC0415
        MAX_RUN_AGE_HOURS as max_age,
        P1_FEATURE_SYSTEMS,
    )
    # Only the lanes P1 reads have a run-age limit; charter 267's F sources and
    # the collect-only lanes run 12-hourly, so their newest run is past 12 h
    # most of the day by schedule (2026-10-13: seven cards 「超过 12h · 本轮
    # 不可用」 over lanes all on time).  Their lateness is ``health``'s.
    for lane in lanes:
        lane["p1_reads"] = (not lane.get("retired")) and str(lane.get("system_id") or "") in P1_FEATURE_SYSTEMS
    for system_id, entries in per_station.items():
        fits = (calibration.get("stations") or {}).get(system_id) or {}
        for entry in entries:
            fit = fits.get(entry["station_id"]) or {}
            entry["calibration_bias_c"] = fit.get("bias_c")
            entry["calibration_train_days"] = fit.get("train_days")
            entry["in_roster"] = entry["station_id"] in rosters.get(system_id, set())
            age = entry.get("run_age_hours")
            # Whether a decision now could read this run at all: the P1
            # covariates refuse a run older than this.
            entry["usable_now"] = age is not None and age <= max_age
        entries.sort(key=lambda e: e["station_id"])
    return {
        "lanes": lanes, "readiness": readiness, "verdicts": verdicts,
        "stations": {
            system: per_station.get(system, []) for system in REGIONAL_LANES
        },
        "max_run_age_hours": max_age,
        "calibration": calibration,
    }


# ---------------------------------------------------------------------------
# Section cache
#
# A render rebuilds every section from scratch, and the hosted sweep starts
# one every thirty minutes; measured 2026-09-02 a full build took about
# fourteen minutes, most of it recomputing answers that had not moved since
# the previous build.  Sections whose inputs change on the order of hours
# keep their last value on disk and are recomputed only when it ages out.
#
# What may be cached is decided by two safety rules, not by cost:
#
#   * Nothing that feeds ``alerts`` / ``overall_health``.  The banner is the
#     one thing on this page a reader trusts to mean "now" -- production sat
#     BLOCKED_FAIL_CLOSED for eleven hours behind a healthy heartbeat on
#     2026-08-26 -- so members, chain, band stages and truth materialization
#     are rebuilt every render however long they take.
#   * Nothing about the live book.  Live readiness, open orders and the
#     whole selection payload are what the page is opened for mid-session.
#
# And every cached section carries the moment it was computed, which the
# footer prints, so a cache that quietly stops refreshing reads as stale
# rather than as current.
SECTION_CACHE_DIR = ROOT / "data" / "dashboard_section_cache"
# Bumped by hand when a helper a cached collector calls changes without the
# collector's own body changing -- the fingerprint below sees the collector
# and nothing it calls.  A bump discards every cached section.
SECTION_CACHE_EPOCH = 1
# Lifetimes, deliberately unequal.  Renders come round every thirty minutes;
# equal lifetimes would expire the whole set on one render and put the
# fourteen minutes back in a single go.
SECTION_CACHE_TTL_SEC = {
    "truth_landing": 150 * 60,
    "scorecard": 180 * 60,
    # The previous version's span is closed, so its readings move only as
    # its last event days settle; the trend reads three weeks of both
    # tables (~30s).  Offset from every other lifetime so no two expire on
    # one render.
    "scorecard_previous": 183 * 60,
    # History depth and seats per model family (collect_member_depth): walks
    # every member row, moves by days, colours no light.  A day since 10-17
    # (user 「看板轻量状态节变慢 10–30 倍」): every ~3 h it cost 515 s cold of
    # the research render's ~43,000 s a day, ~4,100 s a day for numbers that
    # move by days; staggered off chain_volume and ssot_capacity.
    "member_depth": 23 * 60 * 60 + 23 * 60,
    # Charter 206's certificate clock: its red is a certificate ending inside
    # three days or evidence a month old, so an hour's page is nothing
    # against it -- and it read for 38-208 s a render (per-scope counts over
    # the activation table).  Not one of the banner sources the section
    # cache's safety rule pins; it was put in the every-run set on
    # 2026-09-24 and taken out the same day.
    "certificate_authority": 53 * 60,
    # Row counts per chain link (collect_chain_volume): display only.
    # Five row counts that "move by the day and colour nothing" (the
    # collector's own words): a day.  At 191 min each ~500 s count fell due
    # eight times a day in a research render that could not keep up, and sat
    # 19 h "overdue" on 2026-10-02 behind the pages that change.
    "chain_volume": 23 * 60 * 60 + 47 * 60,  # a day, staggered off ssot_capacity
    "center_landing_previous": 258 * 60,
    # The served version's own span, for the board's version comparison
    # (charter 202 moved the served landing onto the evidence window).  A new
    # version settles a day at a time, so this refreshes hourly.
    "center_landing_version": 61 * 60,
    "model_accuracy_trend": 262 * 60,
    "stage_hit_rate_daily": 131 * 60,
    # 逐站校准排序's 7/30-day and cumulative windows: settled station-days are
    # the centre landing's held cells (_landing_entries), so a read is the
    # newly settled days; the key carries the date.
    "station_calibration_windows": 127 * 60,
    # Three populations of settled decisions with their books (~60s on the
    # 45GB store); every row is a settled station-day, so the reading moves
    # once a day when the truth lands.
    # The per-table growth walk counts rows over a day on ten tables, two
    # of which have no index on their time column.  The gauge above it is
    # read from status.json every build and is never cached; only the
    # composition is, and a composition that is half an hour old still
    # names the same tables.
    #
    # Measured 2026-09-17: the largest cached section of the page, by its
    # own build_sec -- 397s in the 12:14Z render, beside a production
    # cycle and a ledger rebuild; 77s read-only at 13:41Z with the disk
    # quiet.  All ten day-counts are scans (eight over covering indexes,
    # the registry and the settlement table over the table itself), and
    # the two maker_shadow tables alone are 36s of the quiet figure.  On a
    # 30-minute render clock a 45-minute TTL rebuilt the walk on nearly
    # every render, ~32 times a day.  The composition moves on the scale
    # of days -- the retention ruling reads it once a day at most -- so a
    # day costs the reading nothing (2026-10-02: six hours still left it 19 h
    # "overdue" behind the pages that change; the live gauge itself is the
    # resident's status, read on every render).
    "ssot_capacity": 24 * 60 * 60,
    # 降水分类评分: one pass over the observation archive's AWC lane
    # (~25s on the 15 GB file); the pairs move once a day, when a local
    # day closes somewhere, so three hours costs the reading nothing.
    # Seven minutes off the scorecard's three hours: cached sections expire
    # on distinct clocks so the slow ones never rebuild in the same render.
}
# Set by ``--no-section-cache`` so a reader who needs every number computed
# against this instant can have it, at the price of the long build.
SECTION_CACHE_ENABLED = True
#: Set by ``main`` for ``--compute-pages`` only; see ``RENDER_EVERY_RUN_SECTIONS``.
PAGED_RENDER = False
#: Set by ``main`` for ``--html-out`` (user ruling 2026-10-15 「页面渲染零查库，
#: 各节全搬到后端」): the page is drawn from the pages the backend compute run
#: (``--compute-pages``) and the research run keep, and opens no connection to
#: the SSOT.  A slow read can then cost a section its freshness, never the
#: page: the 07:57Z render that day was killed at 1,500 s on one section and
#: left the whole board 57 minutes old.
PAGE_READ_ONLY = False


class PageReadsNoSSOT(RuntimeError):
    """A read-only page render reached for the database."""


class _NoSSOT:
    """Stands where the connection was: any use is a bug in the page render."""

    def __getattr__(self, name: str) -> Any:
        raise PageReadsNoSSOT(
            f"the page render reads no SSOT (asked for .{name}); compute it in"
            " a section the backend run keeps"
        )
_SECTION_CACHE_LOG: dict[str, dict[str, Any]] = {}


def _loaded_source(obj: Any) -> str:
    """The source of ``obj`` as this process loaded it, never as the disk has it now.

    ``inspect.getsource`` re-reads the file whenever its mtime has moved and
    slices it at the line numbers the running code was compiled with.  A render
    takes forty minutes, and this file is edited by several sessions a day, so
    an edit landing mid-render handed the fingerprint a slice of the NEW file at
    the OLD offsets: a fragment that fails to tokenize and kills the render
    (2026-09-14: the 05:56Z run died on ``TokenError`` at 06:11Z, minutes after
    an edit to this file, and the page fell 91 minutes behind), or one that
    happens to parse and fingerprints the wrong function, which misses every
    cache and makes the render slower.

    A function defined in this module is sliced from the snapshot taken at
    import, whose line numbers are the running code's own.  Anything else goes
    through ``inspect`` and, if that fails for any reason, through its repr --
    a fingerprint is a cache key, and a render must never die computing one.
    """

    code = getattr(obj, "__code__", None)
    if code is not None and getattr(obj, "__globals__", None) is globals():
        src_lines = _LOADED_SOURCE_BY_FILE.get(str(code.co_filename)) or _LOADED_SOURCE_LINES
        if src_lines:
            start = int(code.co_firstlineno) - 1
            if 0 <= start < len(src_lines):
                try:
                    return "".join(inspect.getblock(src_lines[start:]))
                except Exception:  # noqa: BLE001 - a cache key, never a failure
                    pass
    try:
        return inspect.getsource(obj)
    except Exception:  # noqa: BLE001 - a cache key, never a failure
        return repr(obj)


def _section_fingerprint(collector: Any, salt: str = "") -> str:
    """What the cached value was computed from, as one hash.

    The collector's own source, plus whatever the caller declares it also
    reads.  Only the source is free to find; a module-level constant the
    collector merely names -- a band grid, a threshold -- is invisible here,
    so editing one would leave a stale file that still matches its
    fingerprint and keeps serving the retired shape until its TTL runs out.
    Callers pass those in as ``_salt``.
    """

    source = _loaded_source(collector)
    return hashlib.sha256(
        f"{SECTION_CACHE_EPOCH}\n{salt}\n{source}".encode("utf-8")
    ).hexdigest()


#: A section slower than this is written to stderr as it finishes.  The
#: per-section timings otherwise reach only the payload, and a render killed
#: at its deadline writes no payload: from 13:18Z on 2026-09-23 eleven
#: hours of renders died at 1,500 s and the log said nothing but "killed".
SLOW_SECTION_TRACE_SEC = 20.0


def _trace_slow_section(name: str, elapsed: float) -> None:
    if elapsed >= SLOW_SECTION_TRACE_SEC:
        print(
            f"[{_now().strftime('%Y-%m-%dT%H:%M:%SZ')}] section {name}"
            f" {elapsed:.1f}s",
            file=sys.stderr,
            flush=True,
        )


#: Paged rendering (user ruling 2026-09-24: 「能分区分页渲染吗？不要一次性，
#: 找生产的空隙」).  The page is built one section at a time, and every
#: section is a page of its own:
#:
#: * it starts reading only in a production gap -- no production cycle in
#:   flight and the store's WAL under the resident's maintenance line --
#:   so a render never reads beside a cycle and never starts a read the
#:   writer's truncating checkpoint would have to wait out;
#: * it gives its read up mid-statement if the WAL crosses that line (a
#:   progress handler interrupts it), and the section is served from its
#:   last page instead;
#: * it is written to the section cache the moment it is done, so a run
#:   that is killed or runs out of budget loses only the section in hand and
#:   the next run carries on from there;
#: * once the run's soft budget is spent, every section still due is served
#:   from its last page, with its age on the page, and the page is written.
#:
#: The render used to be one read of the whole store.  The last one to
#: finish (2026-09-23 06:53Z) took 7,337 s -- truth_landing alone 2,646 s --
#: and from 13:18Z every run was killed at the 1,500 s deadline, so the page
#: kept that payload for eighteen hours while the lamps on it went red.
#: Two of those runs were killed by hand because their reads held the WAL
#: the resident needed to truncate before it could reopen its writer.
#:
#: Only the ``--html-out`` render pages (``_PAGED_RUN`` is empty otherwise):
#: ``--json``, ``serve`` and the tests build exactly as before.
#:
#: Never paged, on every run: the sections where a stale answer is a wrong
#: answer (tests/test_dashboard_section_cache.py's two safety rules).
RENDER_EVERY_RUN_SECTIONS = frozenset({
    # The freshness lamps and clocks: a lamp that can be a page old is a
    # lamp that says green through an outage.
    "hosted_sweeps", "observation_intake", "p1_write_rate",
    # The 发布时间 table's regional and TAF rows, whose "next run due" is
    # read against the viewer's clock: served from a page, the regional
    # section was 43 hours old on 2026-09-26 (no production gap since
    # 09-24 09:54Z) and the table read 「比常态晚 40.0 小时」 for lanes whose
    # newest run had landed within the hour.  1.6 s and 0.1 s to read.
    "regional", "taf_board",
    # Everything the banner's light is derived from.
    "members", "chain", "truth_materialization",
    # What each open day's P0 seats, and the runs behind it: a page of them
    # 10.7 h and 9.4 h old on 2026-10-01 left the 入围 lamps on the night
    # before and the 发布时间 arrivals blank.  2.7 s and 1.7 s to read.
    "member_admission", "recent_runs",
    # The live book: what the page is opened for mid-session.
    "live_readiness", "live_days", "live_money",
    # Live 18h P1/SEB serving version distribution (~0.2s); stale version pills
    # after a model upgrade mislead the operator (2026-12-18 v27 rollout fix).
    "mos_bayes_live",
    # The remaining strategy lanes' money pages: the same live book, cut
    # by each lane's decision rows.  As
    # page-backed sections with a four-minute lifetime they were reached at
    # the end of the run, never inside a gap, and served "from its page (no
    # gap)" on every render from 2026-09-24 09:33Z: on 09-25 13:37Z the page
    # read 55 settled tiebreak legs at -27.45 USDC while the book held 71 at
    # -1.04, the day of the charter-146 review (user: 「但是前端显示的数据却不
    # 一样」).  A P&L a day old is a wrong P&L, not a slow one.
    # 实况偏移线 (Sub-lane A + Sub-lane B + Zone 0 control, user 2026-12-01).
    "obs_vs_fc_shift_lane",
    # SEB-BSM × P1 众数体制混合执行线 (user 2026-12-06).
    "seb_edge_stop_lane",
    # Charter 254: the lanes' shadow legs beside them -- one small table and
    # one file, read on every run like the lanes they shadow.
    "realisation_layer",
})
#: How far back a section's build costs count, and how many are kept
#: (``_page_cost``).
PAGE_COST_HISTORY_SEC = 7 * 24 * 60 * 60
PAGE_COST_HISTORY_KEEP = 6


def _page_cost(blob: Mapping[str, Any], now: datetime | None = None, *, name: str = "") -> float:
    """What a section costs to build: the least of its builds in the last
    week, else its last build.

    2026-10-20 (user 「还有很多超期的板块」): a build timed while the host
    was deep in swap -- run_cadence 454 s, certificate_authority 535 s,
    chain_volume 604 s, station_calibration_windows 1,637 s -- put the section
    in the research lane (``RESEARCH_SECTION_MIN_COST_SEC``), where a queue
    asking ~13,000 s of an hourly 1,800 s never reached it again, so no
    ordinary build ever replaced the number: they sat 54-72 hours stale.
    Rebuilt by hand on a quiet host they took 5, 25, 41 and 33 s.  One fair
    measurement in a week keeps a section where it belongs.
    """

    moment = now or _now()
    recent = []
    for entry in blob.get("cost_history") or []:
        try:
            at = _parse_utc_or_none(entry[0])
            cost = float(entry[1])
        except (TypeError, ValueError, IndexError):
            continue
        if at is not None and 0.0 <= (moment - at).total_seconds() <= PAGE_COST_HISTORY_SEC:
            recent.append(cost)
    if recent:
        # Two successive slow calibration scans can consume a whole render.
        # A fast research pass immediately makes the section eligible again.
        if name == "station_calibration_windows" and len(recent) >= 2:
            return min(recent[-2:])
        return min(recent)
    return float(blob.get("build_sec") or 0.0)


def _cost_history_after(path: Path, stamp: str, elapsed: float) -> list[list[Any]]:
    """The page's cost history with this build added, last week's only."""

    try:
        previous = json.loads(path.read_text(encoding="utf-8")).get("cost_history") or []
    except (OSError, ValueError, AttributeError):
        previous = []
    moment = _parse_utc_or_none(stamp) or _now()
    kept = [
        list(entry) for entry in previous
        if isinstance(entry, (list, tuple)) and len(entry) == 2
        and (at := _parse_utc_or_none(entry[0])) is not None
        and 0.0 <= (moment - at).total_seconds() <= PAGE_COST_HISTORY_SEC
    ]
    return (kept + [[stamp, round(elapsed, 1)]])[-PAGE_COST_HISTORY_KEEP:]


#: How long a page stays good once its window is final (``_final_after``):
#: a closed window's readings change only when a truth row is revised
#: (charter 225's settlement repair), so a week, not never.
FINAL_PAGE_TTL_SEC = 7 * 24 * 60 * 60
#: Days after a window's end before every event day it decided on has
#: settled: a decision is at most ~72 h ahead of its day, truth lands within
#: a day of it.
WINDOW_SETTLE_DAYS = 4


def _window_final_after(*untils: Any) -> str | None:
    """When a closed window's readings are final: its latest end plus
    ``WINDOW_SETTLE_DAYS``.  None for an open window (no end, or the
    open-ended ``9999`` end)."""

    ends = [
        stamp for value in untils
        if (stamp := _parse_utc_or_none(value)) is not None and stamp.year < 9000
    ]
    if not ends or len(ends) != len(untils):
        return None
    return (max(ends) + timedelta(days=WINDOW_SETTLE_DAYS)).isoformat().replace("+00:00", "Z")


def _page_is_final(blob: Mapping[str, Any], final_after: Any, now: datetime) -> bool:
    """Whether a kept page is a closed window's final reading: it declares
    the same moment of finality the caller does, that moment has passed, and
    the page was read after it (2026-10-20, user 「为什么要全量读历史」: the
    previous version's scorecard and centre landing were re-read whole every
    three to four hours over a window that had ended days before)."""

    if not final_after or blob.get("final_after_utc") != final_after:
        return False
    final_at = _parse_utc_or_none(final_after)
    computed_at = _parse_utc_or_none(blob.get("computed_at_utc"))
    return (
        final_at is not None and computed_at is not None
        and final_at <= now and computed_at >= final_at
    )


#: A section that cost at least this much last time is the research render's
#: to compute (``--refresh-research``, its own launchd clock, user ruling
#: 2026-09-24 「单开研究节渲染」): the page render serves its page and moves
#: on.  The page render's 1,500 s cannot hold them -- bias_half_life 1,249 s,
#: lambda_axis_realisation 793 s, band_residual_audit 651 s -- and a run that
#: starts one either dies at the deadline or leaves no room for the rest.
RESEARCH_SECTION_MIN_COST_SEC = 300.0
#: Dedicated research-render sweep script.  Once retired, ``--compute-pages``
#: must compute heavy sections itself rather than orphaning them into a
#: ``"research lane"`` with no worker behind it.
RESEARCH_SWEEP_SCRIPT = ROOT / "scripts" / "dashboard_research_sweep.sh"
RESEARCH_LANE_ENABLED: bool | None = None


def _research_lane_enabled() -> bool:
    if RESEARCH_LANE_ENABLED is not None:
        return bool(RESEARCH_LANE_ENABLED)
    return RESEARCH_SWEEP_SCRIPT.is_file() or not RESEARCH_SECTION_ISOLATED
#: How each paged section was last called (collector, inputs, key), written
#: by the page render so the research render calls it the same way.
RENDER_SECTION_SPECS = "_section_specs.json"
#: The every-run sections' last costs, so a paged run leaves them room.
#: Recorded as each one finishes, not at the end: a run killed before its
#: end would otherwise never record the costs that would have saved it.
RENDER_EVERY_RUN_COSTS = "_every_run_costs.json"
#: Room kept for an every-run section with no recorded cost yet.
RENDER_EVERY_RUN_DEFAULT_COST_SEC = 60.0
#: How many of each every-run section's recent costs the reserve reads, as
#: their median.  One cost alone let a single slow run starve every paged
#: section of the next: 2026-10-26 the chain read once took 648 s on a host
#: deep in swap (22 s on its own), the recorded costs summed to 1,243 s
#: against the 1,200 s budget, and from 05:20Z every paged section was served
#: 「budget」 run after run -- 40 of 50 overdue, the oldest by 37 hours (user
#: 「打前端各板块超期问题」).
RENDER_EVERY_RUN_COST_HISTORY = 5
#: Total a run may spend waiting for gaps, every section together.  A wait
#: only moves a read into a gap when one is near; the WAL line, not the wait,
#: is what protects production.  Per-section caps with no total let the
#: 03:30Z run spend 480 s of its budget waiting through back-to-back
#: catch-up cycles -- on sections fed by ``members`` (which changes every
#: run, so they never have a page) and on ones whose key moved that day.
#: 120 s since the 06:47Z run: with production cycles back to back, 240 s
#: of its 1,500 were spent waiting for gaps that did not come.
RENDER_GAP_WAIT_BUDGET_SEC = 120.0
#: How long a section without a lifetime of its own serves from its page.
#: One render interval: a section computed by one run is reused by the next
#: and recomputed by the one after, so the store is read about half as often
#: and an interrupted run resumes instead of starting over.
PAGED_SECTION_TTL_SEC = 1800
#: When the run stops computing and starts assembling.  Five minutes under
#: the sweep's 1,500 s kill, so the page is written before the deadline.
RENDER_SOFT_BUDGET_SEC = float(
    os.environ.get("PM_DASHBOARD_RENDER_SOFT_BUDGET_SEC", "1200")
)
#: When the run stops reading altogether, every-run sections included: the
#: read in hand is interrupted and each section still due is served from its
#: last value, marked overdue, so the page is written before the sweep's
#: 1,500 s kill.  The soft budget bounds only page-backed sections; the
#: every-run ones read on past it, and on a machine deep in swap one of them
#: can take ten times its usual cost -- 2026-10-01 11:25Z, 12:20Z and 13:15Z
#: were all killed at 1,500 s (regional 792 s and 691 s against its usual
#: 20-60 s, members 340 s), wrote nothing, and the whole board kept the
#: 10:54Z page: every lamp and every section frozen for three hours.
#: A page-backed section that costs no more than this reads even once the
#: soft budget is spent (the hard deadline still stops it).  2026-10-27: on a
#: host deep in swap the every-run sections alone took the whole 1,200 s, so
#: "budget" served scorecard_salt, stations_without_p0 and
#: uncertified_systems -- 0-3 s reads -- from 08:04Z pages for two hours and
#: more, each lamp flagged overdue, while the time they would have taken was
#: seconds.
PAGE_FITS_ANYWAY_SEC = 5.0
RENDER_HARD_DEADLINE_SEC = float(
    os.environ.get("PM_DASHBOARD_RENDER_HARD_DEADLINE_SEC", "1380")
)
#: Where an every-run section's last value is kept -- served only once the
#: run is past ``RENDER_HARD_DEADLINE_SEC``, always marked overdue, never as
#: this run's answer.
EVERY_RUN_LAST_DIR_NAME = "_every_run_last"
#: The resident's maintenance line (TARGET_SSOT_WARN_WAL_BYTES): above it
#: the resident tries to truncate the WAL, and a reader is what stops it.
#: No section STARTS a read above it (and the sweep does not start at all).
RENDER_MAX_WAL_BYTES = int(
    os.environ.get("PM_DASHBOARD_RENDER_MAX_WAL_BYTES", str(256 * 1024 * 1024))
)
#: The line a read already in progress gives way at (user ruling 2026-09-24
#: 「提线」; raised 384 -> 576 MiB on 2026-12-02 under user ruling 「温和档」).
#: Aligned with resource_bounds.READER_YIELD_WAL_BYTES (576 MiB), leaving
#: 192 MiB before resource_bounds.MAX_TARGET_WAL_BYTES (768 MiB), where
#: production fails closed -- the price accepted: while a render read runs,
#: the resident's truncate at 256 MiB waits for it.
RENDER_YIELD_WAL_BYTES = int(
    os.environ.get("PM_DASHBOARD_RENDER_YIELD_WAL_BYTES", str(576 * 1024 * 1024))
)
RENDER_GAP_POLL_SEC = 5.0
#: One section waits at most this long for a gap when it cannot be served
#: from a page, then reads anyway: a page with no lamps is the worse outcome.
LIVE_SECTION_GAP_CAP_SEC = 60.0
#: A status file older than this cannot say whether a cycle is in flight.
RENDER_STATUS_FRESH_SEC = 180.0
_PAGED_RUN: dict[str, Any] = {}


class SectionNotReady(Exception):
    """A collector that builds its answer over several paged runs and has
    not finished: serve its page, else its stand-in; never cache anything."""


class RenderYielded(Exception):
    """The run stepped aside for the writer: the WAL crossed the line and
    the section in hand has no page to serve instead.  The page on disk is
    kept; the next interval is the retry (and starts only under the line).

    2026-09-24 02:12Z, the first paged run: ``members`` -- an every-run
    section, then exempt from yielding on the belief that such sections read
    for seconds -- read for 254 s while the post-recovery catch-up grew the
    WAL by ~700 MB, and the resident's 02:19:30Z truncate came back busy
    with 17,533 of 180,558 frames backfilled.  Production was fail-closed
    again from 02:27Z.  Nothing reads past the line now.
    """


def _paged_run_start(db: Path) -> None:
    _PAGED_RUN.clear()
    _PAGED_RUN.update({
        "started": time.monotonic(),
        "wal": db.with_name(db.name + "-wal"),
        "armed": False,
        "yielded": False,
        "wal_checked": 0.0,
        "wal_over": False,
        "gap_wait_sec": 0.0,
        "gap_wait_left": RENDER_GAP_WAIT_BUDGET_SEC,
        "yields": 0,
        "stale": {},
        "every_run_costs": _load_every_run_costs(),
    })


def _load_every_run_cost_history() -> dict[str, list[float]]:
    """Each every-run section's recent costs, oldest first (a bare number is
    the file's older one-cost form)."""

    try:
        raw = json.loads(
            (SECTION_CACHE_DIR / RENDER_EVERY_RUN_COSTS).read_text(encoding="utf-8")
        )
        return {
            str(k): [float(x) for x in (v if isinstance(v, list) else [v])][-RENDER_EVERY_RUN_COST_HISTORY:]
            for k, v in raw.items()
            if str(k) in RENDER_EVERY_RUN_SECTIONS
        }
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def _load_every_run_costs() -> dict[str, float]:
    """What the reserve reads: the median of each section's recent costs."""

    return {k: float(statistics.median(v)) for k, v in _load_every_run_cost_history().items() if v}


def _save_every_run_costs() -> None:
    costs = _PAGED_RUN.setdefault("every_run_costs", {})
    history = _PAGED_RUN.setdefault("every_run_cost_history", _load_every_run_cost_history())
    added = _PAGED_RUN.setdefault("every_run_cost_added", set())
    for name in RENDER_EVERY_RUN_SECTIONS:
        entry = _SECTION_CACHE_LOG.get(name) or {}
        # Once a run: this is called as each section finishes and again at the end.
        if entry.get("build_sec") is not None and not entry.get("reused") and name not in added:
            added.add(name)
            history[name] = (history.get(name, []) + [float(entry["build_sec"])])[-RENDER_EVERY_RUN_COST_HISTORY:]
            costs[name] = float(statistics.median(history[name]))
    try:
        SECTION_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = SECTION_CACHE_DIR / f"{RENDER_EVERY_RUN_COSTS}.{os.getpid()}.tmp"
        tmp.write_text(json.dumps(history, sort_keys=True), encoding="utf-8")
        tmp.replace(SECTION_CACHE_DIR / RENDER_EVERY_RUN_COSTS)
    except OSError:
        pass


def _every_run_reserve_sec() -> float:
    """What the every-run sections not yet reached will cost, from last time."""

    costs = _PAGED_RUN.get("every_run_costs") or {}
    return sum(
        costs.get(name, RENDER_EVERY_RUN_DEFAULT_COST_SEC)
        for name in RENDER_EVERY_RUN_SECTIONS
        if name not in _SECTION_CACHE_LOG
    )


def _render_live_book(conn: sqlite3.Connection) -> dict[str, Any]:
    """The live book, built once per paged run and shared by its sections.

    ``live_book.build`` caches per database state (``PRAGMA data_version``),
    and production commits between any two sections, so a render rebuilt
    the same book for each of the eight sections that read it.  One book per
    run is also one answer per page: the money cards and the station rows
    no longer read books a few minutes apart.  Outside a paged run the
    module's own cache is left to decide.
    """

    if not _PAGED_RUN:
        return live_book.build(conn)
    book = _PAGED_RUN.get("live_book")
    if book is None:
        book = live_book.build(conn)
        _PAGED_RUN["live_book"] = book
    return book


def _paged_elapsed() -> float:
    return time.monotonic() - float(_PAGED_RUN["started"])


#: The render's own health review (user 2026-10-21 「系统健康增加渲染的健康审查」).
RENDER_COMPUTE_STAMP = ROOT / "data" / "dashboard_render.compute_started"
RENDER_COMPUTE_END_STAMP = ROOT / "data" / "dashboard_render.compute_ended"
RENDER_SCHEDULE_FILE = ROOT / "data" / "dashboard_render.schedule.json"
HEALTH_SWEEP_LOG = ROOT / "data" / "logs" / "dashboard_health.out.log"
RESEARCH_PAGE_OVERDUE_SEC = 24 * 3600.0


def _render_health(
    now: datetime | None = None,
    *,
    health_draw: bool | None = None,
) -> dict[str, Any]:
    """Whether the board itself is being rendered on time, read at page draw.

    Files only -- the compute run's summary (``COMPUTE_RUN_FILE``), its start
    stamp, the section pages and the health refresh's log -- so the page,
    which reads no SSOT, can judge its own freshness.  It replaces an alert
    the compute run raised in memory, which the read-only page draw (since
    2026-10-15) could never see.
    """

    moment = now or _now()
    checks: list[tuple[str, str]] = []
    compute = _load_closed_readings(COMPUTE_RUN_FILE)
    try:
        stamp = datetime.fromtimestamp(RENDER_COMPUTE_STAMP.stat().st_mtime, timezone.utc)
    except OSError:
        stamp = _parse_utc_opt(compute.get("started_at_utc"))
    try:
        ended_stamp = datetime.fromtimestamp(
            RENDER_COMPUTE_END_STAMP.stat().st_mtime, timezone.utc
        )
    except OSError:
        ended_stamp = None
    started = _parse_utc_opt(compute.get("started_at_utc"))
    summary_matches_start = (
        stamp is not None and started is not None
        and started >= stamp - timedelta(seconds=60)
        and started <= moment + timedelta(seconds=60)
    )
    run_ended = (
        stamp is not None and ended_stamp is not None and ended_stamp >= stamp
    )
    # 1. Use the scheduler's effective limits, including allowed deferrals.
    if stamp is not None:
        try:
            schedule = json.loads(RENDER_SCHEDULE_FILE.read_text(encoding="utf-8"))
            every, gap, stagger, wal_wait = (
                schedule[key] for key in ("every_sec", "gap_sec", "stagger_defer_sec", "wal_wait_sec")
            )
            if not all(type(seconds) is int and seconds >= 0
                       for seconds in (every, gap, stagger, wal_wait)):
                raise ValueError("invalid render schedule")
        except (OSError, ValueError, TypeError, KeyError):
            checks.append(("amber", "整页计算调度回执缺失或无效"))
        else:
            idle = (moment - stamp).total_seconds()
            latest = max(every, stagger)
            if run_ended:
                latest = max(latest, (ended_stamp - stamp).total_seconds() + gap)
            # launchd wakes each minute; after admission the sweep can wait out the WAL.
            deadline = latest + wal_wait + 60
            if idle >= deadline:
                level = "red" if idle >= deadline + RENDER_HARD_DEADLINE_SEC else "amber"
                checks.append((level, f"整页计算 {idle / 60:.0f} 分钟没开始"))
    # 2. The last compute: killed before it wrote its summary, or at its deadline.
    if stamp is not None and not summary_matches_start:
        if run_ended:
            checks.append(("amber", "上一轮整页计算已结束，但没有本轮结果摘要"))
        else:
            running = (moment - stamp).total_seconds()
            if running > RENDER_HARD_DEADLINE_SEC + 180:
                checks.append(("red", f"上一轮整页计算 {running / 60:.0f} 分钟没写下结果（被杀或卡住）"))
    elif summary_matches_start:
        status = str(compute.get("compute_status") or "")
        if status == "yielded":
            checks.append(("amber", "上一轮整页计算已让出给生产写者；未完成区块等待下轮"))
        elif status == "failed":
            detail = str(compute.get("compute_detail") or "").strip()
            checks.append(("red", "上一轮整页计算失败" + (f"：{detail}" if detail else "")))
        elif float(compute.get("build_sec") or 0.0) >= RENDER_HARD_DEADLINE_SEC:
            checks.append(("amber", f"上一轮整页计算撞到 {RENDER_HARD_DEADLINE_SEC:.0f} 秒截止"))
    # A summary belongs to the latest render only when it did not predate the
    # start stamp.  The Python process records its start after imports, so a
    # slow startup can put it several minutes after the shell's marker.
    # Otherwise its stale-section list describes yesterday's pass while
    # today's render may still be progressing or may have yielded.
    stale = (
        dict(((compute.get("paged") or {}).get("stale_sections")) or {})
        if summary_matches_start else {}
    )
    # 3. Every-run sections the last compute served from their last value.
    late = sorted(
        name for name, reason in stale.items()
        if str(reason).startswith("deadline") and name in RENDER_EVERY_RUN_SECTIONS
    )
    if late:
        checks.append(("amber", f"每轮必算的 {len(late)} 个区块沿用上一轮：" + "、".join(late[:6])
                       + ("…" if len(late) > 6 else "")))
    # 4. The research lane: a page never built, or a day old.
    overdue: list[tuple[str, float | None]] = []
    for name, reason in stale.items():
        if "research lane" not in str(reason):
            continue
        try:
            age = (moment.timestamp() - (SECTION_CACHE_DIR / f"{name}.json").stat().st_mtime)
        except OSError:
            age = None
        if age is None or age >= RESEARCH_PAGE_OVERDUE_SEC:
            overdue.append((name, age))
    if overdue:
        ages = [a for _n, a in overdue if a is not None]
        never = sum(1 for _n, a in overdue if a is None)
        checks.append(("amber", f"研究区块 {len(overdue)} 个超期"
                       + (f"，最旧 {max(ages) / 3600:.0f} 小时" if ages else "")
                       + (f"，{never} 个从未算出" if never else "")))
    # 5. The five-minute health refresh.
    # When dashboard_health_sweep.sh itself is drawing the page, the current
    # pass's ``page drawn`` log line is appended right after ``--html-out``
    # returns.  Skip the stale-gap check for that self-draw (e.g. first pass
    # after reboot/wake) while still surfacing a refresh failure from this pass.
    is_health_draw = (
        os.environ.get("PM_DASHBOARD_HEALTH_DRAW") == "1"
        if health_draw is None else bool(health_draw)
    )
    try:
        lines = HEALTH_SWEEP_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-6:]
    except OSError:
        lines = []
    drawn = [_parse_utc_opt(line[1:21]) for line in lines if "page drawn" in line]
    drawn = [d for d in drawn if d is not None]
    if not is_health_draw and lines and drawn and (moment - drawn[-1]).total_seconds() >= 15 * 60:
        checks.append(("amber", f"系统健康快刷 {(moment - drawn[-1]).total_seconds() / 60:.0f} 分钟没重画"))
    if lines and any("health refresh failed" in line for line in lines[-2:]):
        checks.append(("amber", "系统健康快刷上一轮失败或超时，三个区块沿用旧值"))
    level = "red" if any(h == "red" for h, _ in checks) else "amber" if checks else "green"
    reading = (
        "—" if stamp is None else f"计算 {(moment - stamp).total_seconds() / 60:.0f} 分钟前"
    ) + (f" · 沿用 {len(late)}" if late else "") + (f" · 研究超期 {len(overdue)}" if overdue else "")
    return {
        "health": level,
        "reading": reading,
        "note": "；".join(text for _h, text in checks),
        "checks": [{"health": h, "text": t} for h, t in checks],
        "compute_started_at_utc": None if stamp is None else stamp.isoformat().replace("+00:00", "Z"),
        "compute_build_sec": compute.get("build_sec") if summary_matches_start else None,
        "compute_status": compute.get("compute_status") if summary_matches_start else None,
    }


def _render_health_alerts(health: Mapping[str, Any]) -> list[dict[str, Any]]:
    if health.get("health") in (None, "green"):
        return []
    return [{"health": health["health"], "label": "看板渲染", "note": health.get("note") or ""}]


P1_WRITE_RATE_WINDOW_MINUTES = 10
P1_WRITE_RATE_INSPECT_MIN_COUNT = 60
P1_WRITE_RATE_WARN_COUNT = 180
P1_WRITE_RATE_RED_COUNT = 240
P1_WRITE_RATE_WARN_REDUNDANT_PAIRS = 2
P1_WRITE_RATE_RED_REDUNDANT_PAIRS = 5
_P1_WRITE_RATE_DEDUP_KEYS = (
    "p0_root_checkpoint_id",
    "canonical_observation_event_id",
    "reported_high_c",
    "metar_trajectory_hard_bound_c",
    "mos_bayes_seb_inference_sha256",
)


def collect_p1_write_rate(conn: sqlite3.Connection) -> dict[str, Any]:
    """Guard against P1 idempotent-dedup regressions (2026-12-11 727s cycle).

    Uses ``basket_probability_bridge_history`` index ``(stage, decision_at_utc)``
    to count P1 commits over the last 10 minutes (~50ms).  Only when volume is
    elevated (>=60 in 10 min) does it sample the 3 busiest scopes to count
    zero-change consecutive pairs (<540s apart, max_pdiff < 5e-4, identical
    business lineage), distinguishing real peak-afternoon solar-tau updates
    from broken idempotency.
    """

    try:
        has_hist = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='basket_probability_bridge_history'"
        ).fetchone()
    except sqlite3.Error:
        has_hist = None
    if has_hist is None:
        return {"available": False, "health": "green", "note": ""}

    now = _now()
    cutoff = (
        (now - timedelta(minutes=P1_WRITE_RATE_WINDOW_MINUTES))
        .isoformat()
        .replace("+00:00", "Z")
    )
    try:
        summary = conn.execute(
            "SELECT COUNT(*), COUNT(DISTINCT station_id)"
            " FROM basket_probability_bridge_history"
            " WHERE stage='P1' AND decision_at_utc >= ?",
            (cutoff,),
        ).fetchone()
        count_10m = int(summary[0] or 0) if summary else 0
        stations_10m = int(summary[1] or 0) if summary else 0
        top_scopes = [
            (str(r[0]), str(r[1]), int(r[2]))
            for r in conn.execute(
                "SELECT station_id, event_date, COUNT(*) AS n"
                " FROM basket_probability_bridge_history"
                " WHERE stage='P1' AND decision_at_utc >= ?"
                " GROUP BY station_id, event_date"
                " ORDER BY n DESC LIMIT 3",
                (cutoff,),
            ).fetchall()
        ]
    except sqlite3.Error:
        return {"available": False, "health": "green", "note": ""}

    redundant_pairs = 0
    sampled_pairs = 0
    if count_10m >= P1_WRITE_RATE_INSPECT_MIN_COUNT and top_scopes:
        for st, ev, _n in top_scopes:
            try:
                rows = conn.execute(
                    "SELECT decision_at_utc, probabilities_json, lineage_json"
                    " FROM basket_probability_envelope"
                    " WHERE station_id=? AND event_date=? AND +stage='P1'"
                    " AND state='COMMITTED' AND decision_at_utc >= ?"
                    " ORDER BY decision_at_utc DESC LIMIT 10",
                    (st, ev, cutoff),
                ).fetchall()
            except sqlite3.Error:
                continue
            rows.reverse()
            for idx in range(1, len(rows)):
                sampled_pairs += 1
                try:
                    t1 = _parse_utc_opt(rows[idx - 1][0])
                    t2 = _parse_utc_opt(rows[idx][0])
                    if t1 is None or t2 is None:
                        continue
                    dt_sec = (t2 - t1).total_seconds()
                    if dt_sec < 0.0 or dt_sec >= 540.0:
                        continue
                    p1 = json.loads(rows[idx - 1][1])
                    p2 = json.loads(rows[idx][1])
                    if not isinstance(p1, dict) or not isinstance(p2, dict) or set(p1) != set(p2):
                        continue
                    max_d = max((abs(float(p1[k]) - float(p2[k])) for k in p2), default=0.0)
                    if max_d >= 5e-4:
                        continue
                    l1 = json.loads(rows[idx - 1][2])
                    l2 = json.loads(rows[idx][2])
                    if not isinstance(l1, dict) or not isinstance(l2, dict):
                        continue
                    if all(l1.get(k) == l2.get(k) for k in _P1_WRITE_RATE_DEDUP_KEYS):
                        redundant_pairs += 1
                except (ValueError, TypeError):
                    continue

    health = "green"
    if count_10m >= P1_WRITE_RATE_RED_COUNT or redundant_pairs >= P1_WRITE_RATE_RED_REDUNDANT_PAIRS:
        health = "red"
    elif count_10m >= P1_WRITE_RATE_WARN_COUNT or redundant_pairs >= P1_WRITE_RATE_WARN_REDUNDANT_PAIRS:
        health = "amber"

    note = ""
    if health != "green":
        parts = [f"近 {P1_WRITE_RATE_WINDOW_MINUTES} 分钟写入 {count_10m} 条（{stations_10m} 站）"]
        if redundant_pairs > 0:
            parts.append(f"抽检检出 {redundant_pairs}/{sampled_pairs} 对零变化重复写入，疑幂等去重失效")
        else:
            parts.append(f"超阈值 {P1_WRITE_RATE_WARN_COUNT}")
        if top_scopes:
            parts.append("最高：" + "、".join(f"{s}×{n}" for s, _d, n in top_scopes[:3]))
        note = "；".join(parts)

    return {
        "available": True,
        "health": health,
        "window_minutes": P1_WRITE_RATE_WINDOW_MINUTES,
        "count_10m": count_10m,
        "stations_10m": stations_10m,
        "redundant_pairs": redundant_pairs,
        "sampled_pairs": sampled_pairs,
        "top_scopes": [{"station_id": s, "event_date": d, "count": n} for s, d, n in top_scopes],
        "note": note,
    }


def _p1_write_rate_alerts(health: Mapping[str, Any]) -> list[dict[str, Any]]:
    if health.get("health") in (None, "green"):
        return []
    return [{"health": health["health"], "label": "P1 写库速率", "note": health.get("note") or ""}]


VERCEL_PUBLISH_STATUS_FILE = (
    ROOT / "data" / "runtime" / "vercel_dashboard_publish_status.json"
)
VERCEL_PUBLISH_STALE_MIN = 90
VERCEL_PUBLISH_RED_CONSECUTIVE_FAILS = 3
FILE_ONLY_SECTIONS = frozenset({"hosted_sweeps", "taf_board", "fusion_candidates"})


def _vercel_publish_health(now: datetime | None = None) -> dict[str, Any]:
    """Health of the automated Vercel public dashboard publisher.

    Reads only the atomic status receipt written by
    ``scripts/publish_vercel_dashboard_sweep.sh`` (zero SSOT I/O).
    """

    moment = now or _now()
    try:
        doc = json.loads(VERCEL_PUBLISH_STATUS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {
            "available": False,
            "health": "amber",
            "status": "missing",
            "reading": "尚无回执",
            "note": "尚未收到自动发布回执（data/runtime/vercel_dashboard_publish_status.json）",
        }
    if not isinstance(doc, dict):
        return {
            "available": False,
            "health": "amber",
            "status": "invalid",
            "reading": "回执异常",
            "note": "发布回执格式异常",
        }
    status = str(doc.get("status") or "").strip().lower()
    mode = str(doc.get("mode") or "page_only")
    err = str(doc.get("error") or "").strip()
    prod_url = str(doc.get("prod_url") or "").strip()
    deploy_url = str(doc.get("deploy_url") or "").strip().rstrip('",')
    dur = doc.get("duration_sec")
    finished = _parse_utc_opt(doc.get("finished_at_utc"))
    checked = _parse_utc_opt(doc.get("checked_at_utc"))
    fresh_anchor = (
        checked if (checked is not None and (finished is None or checked > finished))
        else finished
    )
    age_min = (
        None if finished is None
        else max(0.0, (moment - finished).total_seconds() / 60.0)
    )
    fresh_age_min = (
        None if fresh_anchor is None
        else max(0.0, (moment - fresh_anchor).total_seconds() / 60.0)
    )
    age_txt = (
        "—" if age_min is None
        else (f"{age_min:.0f} 分钟前" if age_min < 120 else f"{age_min / 60.0:.1f} 小时前")
    )
    mode_zh = "全量(含站点)" if mode == "full" else "仅页面"
    dur_txt = f"{int(dur)}s" if isinstance(dur, (int, float)) else ""

    if (
        status != "disabled"
        and fresh_age_min is not None
        and fresh_age_min > VERCEL_PUBLISH_STALE_MIN
        and VERCEL_PUBLISH_STATUS_FILE == ROOT / "data" / "runtime" / "vercel_dashboard_publish_status.json"
        and not (Path.home() / "Library" / "LaunchAgents" / "com.weather.vercel_dashboard_publish.plist").is_file()
    ):
        status = "disabled"

    if status == "failed":
        last_ok = _parse_utc_opt(doc.get("last_ok_finished_at_utc"))
        last_ok_age_min = (
            None if last_ok is None
            else max(0.0, (moment - last_ok).total_seconds() / 60.0)
        )
        try:
            fail_streak = max(1, int(doc.get("consecutive_failures") or 1))
        except (TypeError, ValueError):
            fail_streak = 1
        if (
            last_ok_age_min is not None
            and last_ok_age_min <= VERCEL_PUBLISH_STALE_MIN
            and fail_streak < VERCEL_PUBLISH_RED_CONSECUTIVE_FAILS
        ):
            health = "amber"
            reading = f"暂败待重试 · 线上 {last_ok_age_min:.0f}m 前"
            note = (
                f"本轮推送暂败（{err or 'unknown'}，连续 {fail_streak} 次），"
                f"线上版本仍新鲜（{last_ok_age_min:.0f} 分钟前成功，15 分钟后自动重试）"
            )
        else:
            health = "red"
            reading = f"失败 · {age_txt}"
            note = f"线上发布失败（{err or 'unknown'}，连续 {fail_streak} 次，{age_txt}，模式 {mode_zh}）"
    elif status == "disabled":
        health = "disabled"
        reading = "已关闭"
        note = str(doc.get("note") or "Vercel 线上看板发布已关闭")
    elif status == "ok":
        if fresh_age_min is not None and fresh_age_min > VERCEL_PUBLISH_STALE_MIN:
            health = "amber"
            reading = f"超期 · {age_txt}"
            note = f"距上次成功发布/巡检已 {fresh_age_min:.0f} 分钟（超过 {VERCEL_PUBLISH_STALE_MIN} 分钟阈值，模式 {mode_zh}）"
        else:
            health = "green"
            reading = f"{age_txt}" + (f" · {dur_txt}" if dur_txt else "")
            note = f"最近自动发布成功（{age_txt}，{mode_zh}" + (f"，耗时 {dur_txt}" if dur_txt else "") + "）"
    else:
        health = "amber"
        reading = f"{status or '未知'} · {age_txt}"
        note = f"发布状态 {status or '未知'}（{err or age_txt}）"

    return {
        "available": True,
        "health": health,
        "status": status,
        "mode": mode,
        "reinflated": bool(doc.get("reinflated")),
        "reading": reading,
        "note": note,
        "error": err or None,
        "prod_url": prod_url or None,
        "deploy_url": deploy_url or None,
        "finished_at_utc": doc.get("finished_at_utc"),
        "age_min": None if age_min is None else round(age_min, 1),
        "duration_sec": dur,
    }


def _vercel_publish_health_alerts(health: Mapping[str, Any]) -> list[dict[str, Any]]:
    if health.get("health") in (None, "green", "disabled"):
        return []
    return [{"health": health["health"], "label": "线上发布", "note": health.get("note") or ""}]


def _parse_utc_opt(value: Any) -> datetime | None:
    try:
        text = str(value or "").strip()
        if not text:
            return None
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _paged_past_deadline() -> bool:
    """Past ``RENDER_HARD_DEADLINE_SEC``; latched, so every later section
    sees the same answer.  The research render (``force``) has its own
    launchd timeout and no page to write, so it never latches."""

    if not _PAGED_RUN or _PAGED_RUN.get("force"):
        return False
    if not _PAGED_RUN.get("deadline_hit") and _paged_elapsed() >= RENDER_HARD_DEADLINE_SEC:
        _PAGED_RUN["deadline_hit"] = True
    return bool(_PAGED_RUN.get("deadline_hit"))


def _every_run_last_path(name: str, collector: Any) -> Path:
    """Keyed on the collector's code, so whether a run has a last value it
    may serve is one ``stat`` -- never across a code change, as for pages."""

    fingerprint = _section_fingerprint(collector, "")[:16]
    return SECTION_CACHE_DIR / EVERY_RUN_LAST_DIR_NAME / f"{name}.{fingerprint}.json"


def _save_every_run_last(
    name: str, collector: Any, value: Any, *, state_key: str | None = None,
    unchanged_since: str | None = None,
) -> None:
    """Keep an every-run section's value for a run that hits the deadline,
    and for one whose inputs have not moved (``EVERY_RUN_STATE_KEYS``)."""

    path = _every_run_last_path(name, collector)
    now_text = _now().isoformat().replace("+00:00", "Z")
    try:
        text = json.dumps(
            {
                "schema": "dashboard_every_run_last_v1",
                "section": name,
                "code_fingerprint": _section_fingerprint(collector, ""),
                "computed_at_utc": now_text,
                "value": value,
                **({"state_key": state_key, "inputs_unchanged_since": unchanged_since or now_text}
                   if state_key else {}),
            },
            ensure_ascii=False,
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
        for older in path.parent.glob(f"{name}.*.json"):
            if older != path:
                older.unlink(missing_ok=True)
    except (OSError, TypeError, ValueError):
        pass


#: The inputs a live-book section reads, as one cheap key (user 2026-11-03
#: 「我都没开启实盘为什么还要读？」): table -> the columns whose content the
#: key hashes, or None for an insert-only table (its highest rowid moves
#: with every new row).  The intents and their reconciliations are updated in
#: place (states, fills, cancels), so their rows are hashed; they are small
#: (13.5k and 12k rows on 11-03).  The control files are the trading
#: directory.  While none moved -- with live off, for days -- the last value
#: is the value, and the run reads nothing else.
LIVE_BOOK_STATE_TABLES: dict[str, str | None] = {
    "basket_target_order_intents": "rowid, state, requested_size, requested_notional_usdc",
    "basket_target_order_events": None,
    "basket_target_order_reconciliations": (
        "rowid, exchange_order_id, state, filled_size, filled_notional_usdc, last_event_id, updated_at"
    ),
    "basket_station_day_settlement_label": None,
    "calibration_station_daily_high_truth": None,
}
#: Each lane page's own tables beyond the live book, keyed the same way:
#: rows a lane updates in place (plan states, legs) are hashed whole.
LANE_STATE_TABLES: dict[str, dict[str, str | None]] = {
    "obs_vs_fc_shift_lane": {"obs_vs_fc_shift_lane_evaluation": None},
    "seb_edge_stop_lane": {"seb_edge_stop_lane_evaluation": None},
}


def _table_state(conn: sqlite3.Connection, table: str, columns: str | None) -> Any:
    """One table's part of a state key, read once a paged run: the eight
    sections keyed on the live book share its tables."""

    held = _PAGED_RUN.setdefault("table_state", {}) if _PAGED_RUN else {}
    if (table, columns) in held:
        return held[(table, columns)]
    held[(table, columns)] = value = _table_state_read(conn, table, columns)
    return value


def _table_state_read(conn: sqlite3.Connection, table: str, columns: str | None) -> Any:
    if not _table_exists(conn, table):
        return None
    if columns is None:
        return conn.execute(f'SELECT MAX(rowid) FROM "{table}"').fetchone()[0]
    digest = hashlib.sha256()
    for row in conn.execute(f'SELECT {columns} FROM "{table}" ORDER BY rowid'):
        digest.update(repr(row).encode("utf-8"))
    return digest.hexdigest()


def _book_state_key(
    tables: Mapping[str, str | None], conn: sqlite3.Connection, *args: Any,
) -> str | None:
    if not isinstance(conn, sqlite3.Connection):
        return None
    parts: list[Any] = [[table, _table_state(conn, table, columns)] for table, columns in tables.items()]
    for path in sorted((ROOT / "config" / "trading").glob("*.json")):
        try:
            stat = path.stat()
        except OSError:
            continue
        parts.append([path.name, stat.st_mtime_ns, stat.st_size])
    # The other sections handed in (live_readiness reads station_difficulty),
    # and the ET day the daily rows are cut on.
    parts.append(json.dumps(args, sort_keys=True, default=str))
    parts.append(_now().astimezone(ZoneInfo("America/New_York")).date().isoformat())
    return hashlib.sha256(json.dumps(parts, default=str).encode("utf-8")).hexdigest()


def _live_book_state_key(conn: sqlite3.Connection, *args: Any) -> str | None:
    return _book_state_key(LIVE_BOOK_STATE_TABLES, conn, *args)


def _lane_state_key(name: str) -> Any:
    tables = {**LIVE_BOOK_STATE_TABLES, **LANE_STATE_TABLES[name]}
    return lambda conn, *args: _book_state_key(tables, conn, *args)


#: Every-run sections that are served from their last value while their
#: inputs' key is unchanged (``_cached_section_value``).  The realisation
#: layer is not here: it shows its fit's age off the clock, and reads in
#: under a second.
EVERY_RUN_STATE_KEYS = {
    "live_readiness": _live_book_state_key,
    "live_days": _live_book_state_key,
    "live_money": _live_book_state_key,
    **{name: _lane_state_key(name) for name in LANE_STATE_TABLES},
}


def _every_run_unchanged(name: str, collector: Any, key: str) -> tuple[bool, Any]:
    """The last value when it was computed under ``key``, re-stamped now:
    its inputs have not moved, so it is current, not stale."""

    path = _every_run_last_path(name, collector)
    try:
        blob = json.loads(path.read_text(encoding="utf-8"))
        if blob.get("code_fingerprint") != _section_fingerprint(collector, "") or blob.get("state_key") != key:
            return False, None
        value = blob["value"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False, None
    unchanged_since = str(blob.get("inputs_unchanged_since") or blob.get("computed_at_utc") or "")
    _save_every_run_last(name, collector, value, state_key=key, unchanged_since=unchanged_since)
    _SECTION_CACHE_LOG[name] = {
        "build_sec": 0.0, "reused": True, "cached": True,
        "inputs_unchanged_since": unchanged_since,
    }
    return True, value


def _serve_every_run_last(name: str, collector: Any) -> tuple[bool, Any]:
    """An every-run section's last value, past the deadline, marked overdue.

    ``(False, None)`` when there is none from this code: never across a code
    change, as for pages.
    """

    try:
        blob = json.loads(_every_run_last_path(name, collector).read_text(encoding="utf-8"))
        if blob.get("code_fingerprint") != _section_fingerprint(collector, ""):
            return False, None
        stamp = str(blob["computed_at_utc"])
        age = (
            _now() - datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        ).total_seconds()
        if "value" not in blob:
            return False, None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False, None
    return True, _serve_stale_page(name, blob, 0, age, "deadline")


def _render_wal_bytes() -> int:
    try:
        return int(Path(_PAGED_RUN["wal"]).stat().st_size)
    except OSError:
        return 0


def _production_gap_blocker(
    wal_line: int | None = None,
) -> str | None:
    """Why a section should not start reading right now, or None.

    ``wal_line``: the WAL size past which it may not start -- the start line
    (``RENDER_MAX_WAL_BYTES``) by default; sections with nothing else to
    serve pass the yield line instead (see ``_await_production_gap``).
    """

    wal_bytes = _render_wal_bytes()
    if wal_bytes > (RENDER_MAX_WAL_BYTES if wal_line is None else wal_line):
        return f"wal {wal_bytes}"
    try:
        status = json.loads(STATUS_JSON.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    age = _age_hours(status.get("heartbeat_at"))
    if (
        age is not None
        and age * 3600.0 <= RENDER_STATUS_FRESH_SEC
        and status.get("production_inflight")
    ):
        return "production cycle in flight"
    return None


def _await_production_gap(
    name: str, cap_sec: float, wal_line: int | None = None,
) -> str | None:
    """Wait for a production gap, at most ``cap_sec`` and at most what is
    left of the run's shared wait budget; the blocker left, if any.

    A section with a page starts only under the start line (256 MiB); one
    with nothing else to serve -- every-run, or pageless -- may start up to
    the yield line (384 MiB), the same line its read would give way at.
    Holding those to 256 made the 06:22Z run step aside whole on
    live_readiness at 305 MiB, a WAL a read already running would have been
    let through (user ruling 「提线」).
    """

    cap_sec = min(cap_sec, float(_PAGED_RUN["gap_wait_left"]))
    waited = 0.0
    blocker = _production_gap_blocker(wal_line)
    while blocker is not None:
        if waited >= cap_sec:
            break
        pause = min(RENDER_GAP_POLL_SEC, max(0.0, cap_sec - waited))
        time.sleep(pause)
        waited += pause
        blocker = _production_gap_blocker(wal_line)
    _PAGED_RUN["gap_wait_sec"] = float(_PAGED_RUN["gap_wait_sec"]) + waited
    _PAGED_RUN["gap_wait_left"] = max(
        0.0, float(_PAGED_RUN["gap_wait_left"]) - waited
    )
    if waited >= 30.0:
        print(
            f"[{_now().strftime('%Y-%m-%dT%H:%M:%SZ')}] section {name}"
            f" waited {waited:.0f}s for a production gap"
            + ("" if blocker is None else f"; still {blocker}"),
            file=sys.stderr,
            flush=True,
        )
    return blocker


def _render_yield_check() -> int:
    """Progress handler: interrupt a render read once the WAL crosses
    ``RENDER_YIELD_WAL_BYTES``.

    Checked at most once a second, and only while a section is armed --
    every section read under a paged render is.
    """

    if not _PAGED_RUN or not _PAGED_RUN.get("armed"):
        return 0
    if _PAGED_RUN.get("deadline_fallback") and _paged_past_deadline():
        _PAGED_RUN["yielded"] = True
        return 1
    now = time.monotonic()
    if now - float(_PAGED_RUN["wal_checked"]) >= 1.0:
        _PAGED_RUN["wal_checked"] = now
        _PAGED_RUN["wal_over"] = _render_wal_bytes() > RENDER_YIELD_WAL_BYTES
    if _PAGED_RUN["wal_over"]:
        _PAGED_RUN["yielded"] = True
        return 1
    return 0


def _paged_args_salt(args: tuple[Any, ...], kwargs: dict[str, Any]) -> str | None:
    """The inputs a paged section was computed from, as part of its key.

    Sections that take another section's output (``gaps`` takes members,
    stages and tables) may only reuse a page computed from the same inputs.
    None when the inputs cannot be written down: such a section is always
    computed.
    """

    if len(args) <= 1 and not kwargs:
        return ""
    try:
        text = json.dumps(
            [list(args[1:]), kwargs], sort_keys=True, ensure_ascii=False,
            default=str,
        )
    except (TypeError, ValueError):
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _serve_stale_page(
    name: str, blob: dict[str, Any], ttl: float, age: float, reason: str,
    inputs_moved: bool = False,
) -> Any:
    if inputs_moved:
        reason = f"{reason}, inputs moved"
    _SECTION_CACHE_LOG[name] = {
        "computed_at_utc": str(blob["computed_at_utc"]),
        "age_sec": round(age),
        "ttl_sec": ttl,
        "reused": True,
        "cached": True,
        "stale": True,
        "stale_reason": reason,
    }
    _PAGED_RUN["stale"][name] = reason
    print(
        f"[{_now().strftime('%Y-%m-%dT%H:%M:%SZ')}] section {name}"
        f" served from its page ({reason}), {age / 60:.0f} min old",
        file=sys.stderr,
        flush=True,
    )
    return blob["value"]


#: ``_unavailable`` default: the section declared nothing to show instead.
_NO_UNAVAILABLE = object()


class _EmptySection(dict):
    """A section the backend has not kept yet, on the read-only page.

    Empty, falsy, serialised as ``{}``, and any key read off it is another
    empty section, so the readers built for a value draw "no data" rather
    than crash -- the page has to come out on a fresh cache or the first
    draw after a code change, before the compute run has caught up.
    """

    def __getitem__(self, key: Any) -> Any:
        return _EmptySection()

    def __missing__(self, key: Any) -> Any:
        return _EmptySection()


def _serve_kept_value(
    name: str,
    collector: Any,
    unavailable: Any,
    final_after: str | None = None,
) -> Any:
    """The read-only page render's only source: what the backend kept.

    The section's page, else its last kept value, whichever is newer and from
    this code (never across a code change, as everywhere here); else what it
    declared to show without one; else None.  The age rides on the cache log
    so the section says how old it is.
    """

    code = _section_fingerprint(collector, "")
    best: tuple[float, dict[str, Any]] | None = None
    for path in (SECTION_CACHE_DIR / f"{name}.json", _every_run_last_path(name, collector)):
        try:
            blob = json.loads(path.read_text(encoding="utf-8"))
            if "value" not in blob or blob.get("code_fingerprint") != code:
                continue
            stamp = datetime.fromisoformat(
                str(blob["computed_at_utc"]).replace("Z", "+00:00")
            )
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
        age = (_now() - stamp).total_seconds()
        if best is None or age < best[0]:
            best = (age, blob)
    if best is None:
        _SECTION_CACHE_LOG[name] = {
            "reused": False, "cached": False, "unavailable": True,
            "stale_reason": "backend has not computed it yet",
        }
        if unavailable is _NO_UNAVAILABLE:
            return _EmptySection()
        return json.loads(json.dumps(unavailable))
    age, blob = best
    base_ttl = float(SECTION_CACHE_TTL_SEC.get(name) or PAGED_SECTION_TTL_SEC)
    if _page_is_final(blob, final_after, _now()):
        base_ttl = max(base_ttl, float(FINAL_PAGE_TTL_SEC))
    ttl = base_ttl
    if _PAGE_REFRESH_WINDOW:
        run_start = _PAGE_REFRESH_WINDOW["run_start"]
        refresh_by = _PAGE_REFRESH_WINDOW["refresh_by"]
        stale_in_run = _PAGE_REFRESH_WINDOW["stale_sections"]
        computed = _parse_utc_opt(blob.get("computed_at_utc"))
        if computed is not None and name not in stale_in_run:
            if computed >= run_start or (
                _PAGE_REFRESH_WINDOW["completed"]
                and computed + timedelta(seconds=base_ttl) >= run_start
            ):
                ttl = max(ttl, (refresh_by - computed).total_seconds())
    _SECTION_CACHE_LOG[name] = {
        "computed_at_utc": str(blob["computed_at_utc"]),
        "age_sec": round(age),
        "ttl_sec": int(ttl),
        "reused": True,
        "cached": True,
        **({"stale": True, "stale_reason": "backend page past its lifetime"}
           if age > ttl else {}),
    }
    return blob["value"]


def _record_section_spec(
    name: str, collector: Any, args: tuple[Any, ...],
    kwargs: dict[str, Any], salt: str, unavailable: Any,
    final_after: str | None = None,
) -> None:
    """Note how a paged section was called, for the research render.

    Only calls it can repeat: a module-level collector whose inputs past the
    connection can be written down.  The page render writes these out at the
    end of its run (``_save_section_specs``).
    """

    # Whether the call opened on the connection: the research render passes
    # its own in that seat, and only there.  fusion_candidates reads files
    # and takes none; replayed with one it raised TypeError and took the
    # whole research run down with it from 2026-10-16 12:02Z.
    # (Tests stand None in that seat.)
    takes_conn = bool(args) and (args[0] is None or isinstance(args[0], sqlite3.Connection))
    try:
        module = str(collector.__module__)
        spec = {
            # The board itself runs as __main__ under launchd and as
            # calibration_dashboard when imported; one name for both.
            "module": (
                "calibration_dashboard" if module in ("__main__", __name__)
                else module
            ),
            "collector": str(collector.__qualname__),
            "conn": takes_conn,
            "args": json.loads(json.dumps(list(args[1:] if takes_conn else args))),
            "kwargs": json.loads(json.dumps(kwargs)),
            "salt": salt,
            "unavailable": (
                None if unavailable is _NO_UNAVAILABLE
                else {"value": json.loads(json.dumps(unavailable))}
            ),
            "final_after": final_after,
        }
    except (TypeError, ValueError, AttributeError):
        return
    if "." in spec["collector"]:
        return
    specs = _PAGED_RUN.setdefault("specs", {})
    if specs.get(name) == spec:
        return
    specs[name] = spec
    # Written as each one is met, not at the end: a page render killed at
    # its deadline must still leave the research render its calls.
    on_disk = _PAGED_RUN.setdefault(
        "specs_on_disk", _load_closed_readings(RENDER_SECTION_SPECS)
    )
    if on_disk.get(name) != spec:
        on_disk[name] = spec
        _save_closed_readings(RENDER_SECTION_SPECS, on_disk)


def _save_section_specs() -> None:
    specs = _PAGED_RUN.get("specs") or {}
    if not specs:
        return
    kept = _live_specs(_load_closed_readings(RENDER_SECTION_SPECS))
    _save_closed_readings(RENDER_SECTION_SPECS, {**kept, **specs})


def _resolve_collector(spec: Mapping[str, Any]) -> Any:
    module_name = str(spec["module"])
    if module_name == "calibration_dashboard":
        module = sys.modules[__name__]
    else:
        module = sys.modules.get(module_name) or importlib.import_module(module_name)
    return getattr(module, str(spec["collector"]))


def _live_specs(specs: Mapping[str, Any]) -> dict[str, Any]:
    """The recorded calls whose collector the code still has.

    The spec file keeps every section a page render has met, and a section
    that leaves the page leaves its call behind: on 2026-09-26 the research
    render died at 16:55Z on the beta section's collector, removed from the
    page an hour earlier, and refreshed nothing.  A retired section is
    skipped here and dropped from the file at the next save.
    """

    live: dict[str, Any] = {}
    for name, spec in specs.items():
        try:
            _resolve_collector(spec)
        except (AttributeError, ImportError, KeyError, TypeError):
            continue
        live[name] = spec
    return live


#: A page the page render has not refreshed in this long is starved.  The
#: every-run sections alone spent 1,080 of the page render's 1,200 s on
#: 2026-09-26 (live_selection 408 s, live_days 221 s, live_readiness 165 s),
#: so every page-backed section met after them was served from its page run
#: after run, however cheap: the model weights (15 s), centre/width (30 s)
#: and OOS scores (17 s) sat 52 hours old and the scorecard 62, still saying
#: 「四大模型」 and printing a gate charter 228 had retired (user: 「全面检查旧
#: 的内容」).  The research render refreshes starved pages as well as heavy
#: ones, the most overdue first.
STARVED_PAGE_AGE_SEC = 3 * 3600
#: What one research run may spend: under its launchd timeout
#: (dashboard_research_sweep.sh, 3,300 s) with room for the section in hand.
RESEARCH_RUN_BUDGET_SEC = 1800.0
#: A heavy page that does not fit a run after the cheap ones is taken first
#: only while no cheap page is older than this (``research_due``).
RESEARCH_CHEAP_STARVE_CAP_SEC = 2 * STARVED_PAGE_AGE_SEC
#: The section a research run is building, written as it starts and removed
#: as it ends; found at the next run's start, it names the section the last
#: run died on (the sweep's timeout kills the process, not the section).
RESEARCH_ATTEMPT_FILE = "_research_attempt.json"
#: Sections a research run died on, with when (``RESEARCH_ATTEMPT_FILE``).
RESEARCH_KILLED_FILE = "_research_killed.json"
#: A section whose last build cost more than a whole run's budget runs alone,
#: at most this often (2026-10-17: scorecard, page-less and so infinitely
#: overdue, cost 2,133 s against the 1,800 s budget, went first every run and
#: ate it; certificate_authority, refusal_history (since retired), ssot_capacity and 34 more
#: sections, most under two minutes, went 60-100 hours without a turn).
RESEARCH_OVERSIZE_EVERY_SEC = float(os.environ.get("PM_DASHBOARD_RESEARCH_OVERSIZE_EVERY_SEC", str(6 * 3600)))
RESEARCH_OVERSIZE_FILE = "_research_oversize.json"
#: How long a section that killed a run waits behind the others.  The
#: oldest-first rotation otherwise hands it the next run straight back: on
#: 2026-10-02 bias_half_life (2,804 s last time) ran into the 3,300 s timeout
#: at 09:16Z, kept its old page, stayed the oldest, and would have taken
#: every hour after it.
RESEARCH_KILLED_BACKOFF_SEC = 6 * 3600
#: The page render, as the research sweep finds it (``pgrep -f``).
#: The heavy reader the research run steps aside for: since the page render
#: reads no SSOT (2026-10-15) that is the backend compute run.
PAGE_RENDER_PATTERN = "calibration_dashboard.py --compute-pages"
#: What the backend compute run last did, for the read-only page to show.
COMPUTE_RUN_FILE = "_compute_run.json"


def _page_render_running() -> bool:
    try:
        return subprocess.run(
            ["pgrep", "-f", PAGE_RENDER_PATTERN],
            capture_output=True, timeout=10, check=False,
        ).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def research_due(specs: Mapping[str, Any], now: datetime) -> list[tuple[float, str, float]]:
    """The sections a research run owes, most overdue first: every heavy
    section past its lifetime, and every other section whose page is older
    than ``STARVED_PAGE_AGE_SEC`` and its lifetime.  ``(age / lifetime, name,
    last build cost)``; a section with no page yet is infinitely overdue."""

    due: list[tuple[float, str, float]] = []
    _page_ages: dict[str, float] = {}
    killed_at = {
        name: stamp for name, stamp in (
            _load_closed_readings(RESEARCH_KILLED_FILE).get("killed") or {}
        ).items()
        if (stamp_at := _parse_utc_or_none(stamp)) is not None
        and (now - stamp_at).total_seconds() < RESEARCH_KILLED_BACKOFF_SEC
    }
    for name in specs:
        # The page render computes these every run and never keeps a page,
        # so a page file left from before they joined that set never ages
        # out: on 2026-10-01 tiebreak_lane, regional and taf_board ranked
        # first in every research run (overdue 333x, pages dated 09-24/25),
        # were recomputed for 5-15 minutes, saved nothing, and the run hit
        # the page render before reaching model_accuracy_trend (39 h old).
        if name in RENDER_EVERY_RUN_SECTIONS:
            continue
        path = SECTION_CACHE_DIR / f"{name}.json"
        try:
            blob = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            blob = {}
        cost = _page_cost(blob, now, name=name)
        ttl = SECTION_CACHE_TTL_SEC.get(name) or PAGED_SECTION_TTL_SEC
        if _page_is_final(blob, specs[name].get("final_after"), now):
            ttl = max(ttl, FINAL_PAGE_TTL_SEC)
        stamp = _parse_utc_or_none(blob.get("computed_at_utc"))
        age = (now - stamp).total_seconds() if stamp else float("inf")
        # A page the page render cannot serve is no page, whatever its date:
        # across a code change it is "not shown this run; it has no page
        # yet" on the board, and ranked here by its file's age it waited
        # behind older servable pages -- truth_landing, last built 09-30,
        # sat off the board through 10-02 while this read it as 48 h old.
        if blob.get("code_fingerprint"):
            try:
                current = _section_fingerprint(
                    _resolve_collector(specs[name]), ""
                )
            except Exception:  # noqa: BLE001 -- unresolvable: keep the file's age
                current = None
            if current is not None and blob.get("code_fingerprint") != current:
                age = float("inf")
        line = ttl if cost >= RESEARCH_SECTION_MIN_COST_SEC else max(ttl, STARVED_PAGE_AGE_SEC)
        if age >= line:
            due.append((age / ttl, name, cost))
            _page_ages[name] = age
    # The cheap pages first, then the heavy ones, each most overdue first.
    # By overdue alone a heavy page led every run: on 2026-10-01 run_cadence
    # took 1,972 s of one run's 1,800, and the cheap pages behind it --
    # certificate_authority 14 s, chain_volume 56 s, ssot_capacity 45 s --
    # sat 17-29 hours old on the board.  26 cheap pages cost ~1,540 s
    # together and fall due again only after STARVED_PAGE_AGE_SEC, so the
    # runs in between are the heavy pages'.
    #
    # The heavy pages among themselves go oldest page first, not most
    # overdue: their lifetimes (2.5-6 h) ask ~72,000 s of reading a day of a
    # render that has ~20,000, so every heavy page is overdue always, and by
    # age / lifetime the shortest lifetimes led every run -- on 2026-10-02
    # skill (3.5 h, 632 s) sat 56 hours old while truth_landing (2.5 h) and
    # scorecard (3 h) were refreshed again and again ahead of it.  Oldest
    # first is a rotation: no heavy page waits longer than one lap.
    #
    # The cheap pages go oldest page first too (user 2026-10-27 「打前端各板块超期
    # 问题」): by age / lifetime the 30-minute pages read 6-11x overdue after a few
    # hours and led every run, while ssot_capacity (24 h lifetime, 28 s) sat 48
    # hours old at 2.0x and member_depth's cheap neighbours behind it -- a run
    # gets 5-10 minutes before the page compute starts, so the tail never came.
    due.sort(key=lambda item: (
        item[1] in killed_at,
        item[2] >= RESEARCH_SECTION_MIN_COST_SEC,
        -_page_ages[item[1]],
        item[1],
    ))
    # But a heavy page the run's own budget rule would pass over behind the
    # others never comes round at all: cheap pages fall due every few hours,
    # so a section whose cost does not fit after them was skipped run after
    # run -- on 2026-10-02 bias_half_life (2,804 s) was 102 hours old,
    # run_cadence (1,900 s) 11 and member_depth 37.  The most overdue of the
    # pages the run would skip goes first instead, as long as no cheap page
    # has been starved past ``RESEARCH_CHEAP_STARVE_CAP_SEC`` -- one run in
    # a few is the cheap pages' alone, so neither queue starves the other.
    oldest_cheap = max(
        (_page_ages[name] for _o, name, cost in due
         if cost < RESEARCH_SECTION_MIN_COST_SEC),
        default=0.0,
    )
    # And a heavy page past the board's overdue line goes first whatever the
    # cap says, unless a cheap page is older still.  The page compute
    # starts every 1,800 s since ecee4a3d (2026-10-21) and runs 20-25 minutes,
    # so a research run has a 5-10 minute gap and stops at the next compute:
    # the cheap pages alone outran it (6 h old, past the cap above), the cap
    # handed them every run, and member_depth (403 s) and skill (1,095 s) sat
    # 25-30 hours old, flagged 「研究超期」, never once tried (user 「前端超期
    # 板块为什么还是没有渲染？」).  A run's first section runs to its end, so
    # one heavy page a run always lands; a cheap page waits one section more.
    overdue_heavy = [
        item for item in due
        if item[2] >= RESEARCH_SECTION_MIN_COST_SEC
        and item[1] not in killed_at
        and _page_ages[item[1]] >= RESEARCH_PAGE_OVERDUE_SEC
    ]
    first = max(overdue_heavy, key=lambda item: (_page_ages[item[1]], item[1]), default=None)
    if first is not None and _page_ages[first[1]] > oldest_cheap:
        due.remove(first)
        due.insert(0, first)
    elif oldest_cheap < RESEARCH_CHEAP_STARVE_CAP_SEC:
        spent, skipped = 0.0, []
        for item in due:
            if spent and spent + item[2] > RESEARCH_RUN_BUDGET_SEC:
                if (
                    item[2] >= RESEARCH_SECTION_MIN_COST_SEC
                    and item[1] not in killed_at
                ):
                    skipped.append(item)
                continue
            spent += item[2]
        if skipped:
            first = max(skipped, key=lambda item: (_page_ages[item[1]], item[1]))
            due.remove(first)
            due.insert(0, first)
    return due


#: What is left of the research run's gap-wait budget, shared by its
#: sections as the page render's are (``RENDER_GAP_WAIT_BUDGET_SEC``).  Each
#: section used to start a fresh budget, so each waited its full 60 s for a
#: gap that, with production cycles back to back, did not come: on
#: 2026-10-01 nearly every research section logged 「waited 60s ... still
#: production cycle in flight」 and then read anyway.
_RESEARCH_GAP_WAIT_LEFT: list[float] = []


def _note_research_death() -> None:
    """A section the last research run started and never finished killed it."""

    path = SECTION_CACHE_DIR / RESEARCH_ATTEMPT_FILE
    attempt = _load_closed_readings(RESEARCH_ATTEMPT_FILE)
    if not attempt:
        return
    ledger = _load_closed_readings(RESEARCH_KILLED_FILE)
    killed = dict(ledger.get("killed") or {})
    if attempt.get("name"):
        killed[str(attempt["name"])] = str(attempt.get("started_at_utc") or "")
    _save_closed_readings(RESEARCH_KILLED_FILE, {"killed": killed})
    try:
        path.unlink()
    except OSError:
        pass


#: Each research section in a process of its own (``_refresh_one_section_isolated``);
#: False computes it in this process, for tests that stand a collector up in
#: their own module.
RESEARCH_SECTION_ISOLATED = True
#: How a research section's own process reports back to the run that started
#: it (``_refresh_one_section_isolated``): one line each on stdout.
RESEARCH_SECTION_RESULT_PREFIX = "research-section-result: "
RESEARCH_SECTION_GAP_PREFIX = "research-section-gap-wait-left: "


def _refresh_one_section_isolated(db: Path, name: str, spec: Mapping[str, Any]) -> str:
    """One section in a process of its own, gone when the section is.

    2026-10-20 (user 「看板研究渲染为什么这么大」 / 「都改」): one research
    process computed every due section in turn, and since CPython hands
    little of what it allocated back to the system, it sat at the heaviest
    section's peak -- 1.2 GB with the scorecard mid-read -- for the whole
    20-40 minute run, on an 8 GB host whose production cycles were already
    swapping.  A section's own process returns everything when it exits.
    The run keeps what it decides (which section, the shared gap-wait
    budget, the page-render check); the child reports its result and the
    budget it left on stdout.
    """

    if not RESEARCH_SECTION_ISOLATED:
        _save_closed_readings(RESEARCH_ATTEMPT_FILE, {
            "name": name,
            "started_at_utc": _now().isoformat().replace("+00:00", "Z"),
        })
        try:
            return _refresh_one_section_inner(db, name, spec)
        finally:
            try:
                (SECTION_CACHE_DIR / RESEARCH_ATTEMPT_FILE).unlink()
            except OSError:
                pass
    command = [
        sys.executable, str(Path(__file__).resolve()),
        "--db", str(db), "--research-section", name,
    ]
    if _RESEARCH_GAP_WAIT_LEFT:
        command += ["--research-gap-wait-left", f"{_RESEARCH_GAP_WAIT_LEFT[0]:.1f}"]
    _save_closed_readings(RESEARCH_ATTEMPT_FILE, {
        "name": name,
        "started_at_utc": _now().isoformat().replace("+00:00", "Z"),
    })
    try:
        completed = subprocess.run(
            command, cwd=str(ROOT), stdout=subprocess.PIPE, text=True, check=False,
        )
    finally:
        try:
            (SECTION_CACHE_DIR / RESEARCH_ATTEMPT_FILE).unlink()
        except OSError:
            pass
    result: str | None = None
    for line in (completed.stdout or "").splitlines():
        if line.startswith(RESEARCH_SECTION_RESULT_PREFIX):
            result = line[len(RESEARCH_SECTION_RESULT_PREFIX):]
        elif line.startswith(RESEARCH_SECTION_GAP_PREFIX):
            try:
                left = float(line[len(RESEARCH_SECTION_GAP_PREFIX):])
            except ValueError:
                continue
            if _RESEARCH_GAP_WAIT_LEFT:
                _RESEARCH_GAP_WAIT_LEFT[0] = left
        else:
            print(line)
    if result is None:
        # Died without a word -- signal, memory, interpreter: the section
        # ended its run, as ``_note_research_death`` records a killed one.
        ledger = _load_closed_readings(RESEARCH_KILLED_FILE)
        killed = dict(ledger.get("killed") or {})
        killed[name] = _now().isoformat().replace("+00:00", "Z")
        _save_closed_readings(RESEARCH_KILLED_FILE, {"killed": killed})
        return f"{name} failed (its process exited {completed.returncode})"
    return result


def research_section_child(db: Path, name: str, gap_wait_left: float | None) -> int:
    """``--research-section``: compute one section, report, exit."""

    if gap_wait_left is not None:
        _RESEARCH_GAP_WAIT_LEFT[:] = [float(gap_wait_left)]
    specs = _live_specs(_load_closed_readings(RENDER_SECTION_SPECS))
    spec = specs.get(name)
    try:
        if spec is None:
            result = f"{name} not computed (no live spec)"
        else:
            result = _refresh_one_section_inner(db, name, spec)
    except Exception as exc:  # noqa: BLE001 -- reported to the run, as before
        traceback.print_exc(file=sys.stderr)
        result = f"{name} failed ({type(exc).__name__}: {exc})"
    if _RESEARCH_GAP_WAIT_LEFT:
        print(f"{RESEARCH_SECTION_GAP_PREFIX}{_RESEARCH_GAP_WAIT_LEFT[0]:.1f}")
    print(f"{RESEARCH_SECTION_RESULT_PREFIX}{result}", flush=True)
    return 0


def _refresh_one_section_inner(db: Path, name: str, spec: Mapping[str, Any]) -> str:
    collector = _resolve_collector(spec)
    conn = _connect(db)
    _paged_run_start(db)
    _PAGED_RUN["force"] = name
    if _RESEARCH_GAP_WAIT_LEFT:
        _PAGED_RUN["gap_wait_left"] = _RESEARCH_GAP_WAIT_LEFT[0]
    conn.set_progress_handler(_render_yield_check, 20_000)
    started = time.perf_counter()
    try:
        kwargs = dict(spec.get("kwargs") or {})
        unavailable = spec.get("unavailable")
        if unavailable is not None:
            kwargs["_unavailable"] = unavailable.get("value")
        if spec.get("final_after"):
            kwargs["_final_after"] = spec["final_after"]
        recorded = list(spec.get("args") or [])
        _cached_section(
            name, collector, *(([conn] if _spec_takes_conn(spec, collector) else []) + recorded),
            _salt=str(spec.get("salt") or ""), **kwargs,
        )
    except RenderYielded as yielded:
        return f"{name} yielded to the writer ({yielded})"
    finally:
        conn.close()
        entry = dict(_SECTION_CACHE_LOG.get(name) or {})
        if _RESEARCH_GAP_WAIT_LEFT:
            _RESEARCH_GAP_WAIT_LEFT[0] = float(_PAGED_RUN.get("gap_wait_left") or 0.0)
        _PAGED_RUN.clear()
    elapsed = time.perf_counter() - started
    if entry.get("stale") or entry.get("unavailable"):
        return f"{name} not computed ({entry.get('stale_reason')})"
    return f"{name} computed in {elapsed:.0f}s"


def _spec_takes_conn(spec: Mapping[str, Any], collector: Any) -> bool:
    """Whether a recorded call opened on the connection.

    Specs written before the page render noted it (``conn``) are read off
    the collector's signature: a connection is passed only if there is a
    positional seat left for it ahead of the recorded arguments.
    """

    if "conn" in spec:
        return bool(spec["conn"])
    try:
        seats = [
            p for p in inspect.signature(collector).parameters.values()
            if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
        ]
    except (TypeError, ValueError):
        return True
    return len(seats) > len(spec.get("args") or [])


#: How long the research render waits, after a section yielded to the
#: writer, for the WAL to be truncated before it reads the next one.
RESEARCH_WAL_WAIT_SEC = float(os.environ.get("PM_DASHBOARD_RESEARCH_WAL_WAIT_SEC", "300"))


def _research_plan(
    specs: Mapping[str, Any], *, commit: bool,
) -> tuple[list[tuple[float, str, float]], str]:
    """The sections this research run computes, or why it computes none.

    ``commit`` records the oversize section a run takes; ``research_has_work``
    asks the same question without it.
    """

    due = research_due(specs, _now())
    if not due:
        return [], "research render: nothing due"
    # Sections that fit a run go first, most overdue first; a section larger
    # than the whole budget gets a run to itself once its turn comes round.
    oversize = [d for d in due if d[2] > RESEARCH_RUN_BUDGET_SEC]
    if oversize:
        tried = dict(_load_closed_readings(RESEARCH_OVERSIZE_FILE).get("tried") or {})
        now = _now()
        def _since(name: str) -> float:
            at = _parse_utc_or_none(tried.get(name))
            return float("inf") if at is None else (now - at).total_seconds()
        ripe = [d for d in oversize if _since(d[1]) >= RESEARCH_OVERSIZE_EVERY_SEC]
        fits = [d for d in due if d[2] <= RESEARCH_RUN_BUDGET_SEC]
        if ripe:
            if commit:
                tried[ripe[0][1]] = now.isoformat().replace("+00:00", "Z")
                _save_closed_readings(RESEARCH_OVERSIZE_FILE, {"tried": tried})
            return ripe[:1], ""
        if fits:
            return fits, ""
        return [], "research render: only oversize sections due, none ripe yet"
    return due, ""


def research_has_work() -> int:
    """``--research-due``: how many sections a research run would compute
    now, read off the section-cache files alone (no SSOT).

    2026-10-27 (user 「Fix the research render's scheduling」): the sweep ran
    on a 3,600 s StartInterval, and launchd drops a start while the previous
    run is still going, so with each run waiting out the page render and the
    reader turn it started every 70-110 minutes.  It now wakes every 300 s and
    asks this first: nothing due exits at once, so a wake costs one
    interpreter start and takes no reader turn.
    """

    specs = _live_specs(_load_closed_readings(RENDER_SECTION_SPECS))
    due, _idle = _research_plan(specs, commit=False)
    return len(due)


def refresh_research_section(db: Path) -> str:
    """Refresh the overdue pages the page render cannot, most overdue first.

    The research render (``--refresh-research``; launchd
    com.weather.dashboard_research_render): every heavy section (last build
    ``RESEARCH_SECTION_MIN_COST_SEC`` or more) past its lifetime, and every
    starved one (``STARVED_PAGE_AGE_SEC``), each called exactly as the page
    render last called it (``RENDER_SECTION_SPECS``), one after another
    until ``RESEARCH_RUN_BUDGET_SEC`` -- a section whose last cost no longer
    fits is passed over for a cheaper one -- and never beside the page
    render: it stops as soon as one starts.  Same gap waits and the same WAL
    yield as the page render; it writes the sections' pages and nothing
    else, and the next page render serves them.
    """

    _note_research_death()
    specs = _live_specs(_load_closed_readings(RENDER_SECTION_SPECS))
    due, idle = _research_plan(specs, commit=True)
    if idle:
        return idle
    started = time.perf_counter()
    done: list[str] = []
    _RESEARCH_GAP_WAIT_LEFT[:] = [RENDER_GAP_WAIT_BUDGET_SEC]
    try:
        for _overdue, name, cost in due:
            spent = time.perf_counter() - started
            if done and spent + cost > RESEARCH_RUN_BUDGET_SEC:
                continue
            if done and _page_render_running():
                done.append("stopped: the page render started")
                break
            try:
                done.append(_refresh_one_section_isolated(db, name, specs[name]))
                # A section that gave its read up to the writer: wait for
                # the resident to truncate the WAL before the next read, and
                # stop the run if it does not come down -- the next section
                # would only find it past the line too (2026-10-17: whole
                # runs of "yielded to the writer (wal 41x MB)", one per
                # section, minutes apart).
                if "yield" in done[-1] or "interrupted" in done[-1]:
                    # And back it off as a killed one is: a heavy page past the
                    # overdue line leads every run, so one that cannot finish
                    # before the WAL line took every run whole -- 2026-10-27
                    # (user 「打前端各板块超期问题」) member_depth read 24 minutes,
                    # yielded, and left no budget for the 17 pages behind it,
                    # run after run.
                    ledger = _load_closed_readings(RESEARCH_KILLED_FILE)
                    killed = dict(ledger.get("killed") or {})
                    killed[name] = _now().isoformat().replace("+00:00", "Z")
                    _save_closed_readings(RESEARCH_KILLED_FILE, {"killed": killed})
                    from bayes_basket_target.resource_bounds import wait_for_wal_under  # noqa: PLC0415
                    if not wait_for_wal_under(db, RENDER_MAX_WAL_BYTES, RESEARCH_WAL_WAIT_SEC):
                        done.append("stopped: the WAL stayed past the line")
                        break
            except Exception as exc:  # noqa: BLE001 - one section's bug must not starve the rest
                # One section's error is that section's, not the run's: on
                # 2026-10-16 fusion_candidates' TypeError ended every run
                # from 12:02Z, and truth_landing, a week behind and catching
                # up one chunk a run, stayed off the board.
                traceback.print_exc(file=sys.stderr)
                done.append(f"{name} failed ({type(exc).__name__}: {exc})")
    finally:
        _RESEARCH_GAP_WAIT_LEFT.clear()
    return "research render: " + "; ".join(done)

def _serve_unavailable(name: str, value: Any, reason: str) -> Any:
    _SECTION_CACHE_LOG[name] = {
        "reused": False,
        "cached": False,
        "unavailable": True,
        "stale_reason": reason,
    }
    _PAGED_RUN["stale"][name] = f"unavailable ({reason})"
    print(
        f"[{_now().strftime('%Y-%m-%dT%H:%M:%SZ')}] section {name}"
        f" not shown this run ({reason}); it has no page yet",
        file=sys.stderr,
        flush=True,
    )
    return json.loads(json.dumps(value))


#: Each cached section's value this build, by name, so the page can say which
#: section reads which cache (user 2026-10-01: 把最下方的数据过期诊断放到各个板块).
_SECTION_CACHE_VALUES: dict[str, Any] = {}


def _cached_section(name: str, collector: Any, *args: Any, **kwargs: Any) -> Any:
    """``_cached_section_value``, and a record of what fed it.

    A section handed another section's value as an argument (members is fed
    run_cadence and member_depth) is only as fresh as that input, so the
    input's name rides on the entry as ``fed_by`` -- found by identity, the
    very object passed in, so no list of edges has to be kept by hand.
    """

    value = _cached_section_value(name, collector, *args, **kwargs)
    feeds = sorted(
        other for other, held in _SECTION_CACHE_VALUES.items()
        if held is not None and not isinstance(held, (str, int, float, bool))
        and any(held is arg for arg in args)
    )
    _SECTION_CACHE_VALUES[name] = value
    entry = _SECTION_CACHE_LOG.get(name)
    if entry is not None and feeds:
        entry["fed_by"] = feeds
    return value


def _section_cache_destinations(payload: Mapping[str, Any]) -> dict[str, Any]:
    """The cache log, each entry with the payload keys its value landed in.

    By identity again: a payload key whose value IS the cached value, or one
    of its top-level members (``daily`` is ``live_days["daily"]``).  The page
    reads these to put each section's staleness inside that section.
    """

    log = {name: dict(entry) for name, entry in _SECTION_CACHE_LOG.items()}
    for name, value in _SECTION_CACHE_VALUES.items():
        if name not in log or value is None or isinstance(value, (str, int, float, bool)):
            continue
        members = list(value.values()) if isinstance(value, dict) else []
        keys = sorted(
            key for key, held in payload.items()
            if key != "section_cache" and (
                held is value or any(held is member for member in members
                                     if not isinstance(member, (str, int, float, bool)) and member is not None)
            )
        )
        if keys:
            log[name]["payload_keys"] = keys
    return log


def _cached_section_value(
    name: str,
    collector: Any,
    *args: Any,
    _salt: str = "",
    _unavailable: Any = _NO_UNAVAILABLE,
    _final_after: str | None = None,
    **kwargs: Any,
) -> Any:
    """The collector's value, reused from disk while it is still young.

    ``_final_after``: when the section's window is closed and settled
    (``_window_final_after``); a page read after it keeps for
    ``FINAL_PAGE_TTL_SEC`` instead of the section's lifetime.

    A miss round-trips the fresh value through JSON before returning it, so
    a hit and a miss hand the rest of the build byte-identical structures --
    otherwise a tuple would reach the page as a tuple on the render that
    computed it and as a list on the five that reused it.

    Under a paged render (``_PAGED_RUN``) every section without a lifetime
    of its own gets ``PAGED_SECTION_TTL_SEC`` unless it is one of
    ``RENDER_EVERY_RUN_SECTIONS``, and every read waits for a production gap.

    ``_unavailable``: what a paged section with no page yet shows when the
    WAL keeps it from reading, instead of making the whole run step aside.
    Only for sections whose readers already cope with it -- a new section's
    first read under heavy writes (member_depth, 2026-09-24 03:17Z) should
    not keep the lamps off the page.
    """

    if PAGE_READ_ONLY:
        return _serve_kept_value(name, collector, _unavailable, final_after=_final_after)
    paged = bool(_PAGED_RUN) and SECTION_CACHE_ENABLED
    ttl = SECTION_CACHE_TTL_SEC.get(name)
    if paged and not ttl and name not in RENDER_EVERY_RUN_SECTIONS:
        args_salt = _paged_args_salt(args, kwargs)
        if args_salt is not None:
            ttl = PAGED_SECTION_TTL_SEC
            _salt = _salt + args_salt
    if not ttl or not SECTION_CACHE_ENABLED:
        # Still timed.  Only the nine sections with a TTL passed through
        # here, so the nine that were already the known-slow ones were the
        # only ones anybody could see the cost of -- and the render was 24
        # minutes on 2026-09-09 with no record of where the other minutes
        # went.  A section without a lifetime is not a section without a
        # price.
        state_key = None
        if paged and name in EVERY_RUN_STATE_KEYS:
            state_key = EVERY_RUN_STATE_KEYS[name](*args)
            if state_key is not None:
                served, value = _every_run_unchanged(name, collector, state_key)
                if served:
                    return value
        if paged and _paged_past_deadline():
            served, value = _serve_every_run_last(name, collector)
            if served:
                return value
        if paged:
            blocker = (
                None if name in FILE_ONLY_SECTIONS
                else _await_production_gap(
                    name, LIVE_SECTION_GAP_CAP_SEC, RENDER_YIELD_WAL_BYTES
                )
            )
            # A cycle in flight is only disk contention, and this section
            # has nothing else to serve; a WAL past the line is the writer
            # waiting on readers, and this run is one.
            if blocker is not None and blocker.startswith("wal"):
                raise RenderYielded(f"{name}: {blocker}")
            _PAGED_RUN["armed"] = True
            _PAGED_RUN["yielded"] = False
            # Interrupted at the deadline only if it has a last value to
            # serve instead.  One with none reads on, as before the deadline
            # existed, and keeps a last value for the next run: the first
            # run under the deadline (2026-10-01 14:10Z) cut live_days at
            # 1,380 s with nothing in its place and wrote no page at all.
            _PAGED_RUN["deadline_fallback"] = _every_run_last_path(name, collector).is_file()
        started = time.perf_counter()
        try:
            value = collector(*args, **kwargs)
        except sqlite3.OperationalError as exc:
            if paged and _PAGED_RUN["yielded"]:
                if _paged_past_deadline():
                    served, value = _serve_every_run_last(name, collector)
                    if served:
                        return value
                raise RenderYielded(f"{name}: interrupted, WAL past the line") from exc
            raise
        finally:
            if paged:
                _PAGED_RUN["armed"] = False
        if paged and _PAGED_RUN["yielded"]:
            # Caught the interrupt itself and returned what it had: a lamp
            # or a banner input read short must not be shown as fresh.
            if _paged_past_deadline():
                served, value = _serve_every_run_last(name, collector)
                if served:
                    return value
            raise RenderYielded(f"{name}: interrupted, WAL past the line")
        _SECTION_CACHE_LOG[name] = {
            "build_sec": round(time.perf_counter() - started, 1),
            "reused": False,
            "cached": False,
        }
        _trace_slow_section(name, _SECTION_CACHE_LOG[name]["build_sec"])
        if paged and name in RENDER_EVERY_RUN_SECTIONS:
            _save_every_run_costs()
        # Every value the compute run reads without a page of its own is
        # kept, not only the every-run sections': the read-only page render
        # has nothing else to draw it from.
        if paged:
            _save_every_run_last(name, collector, value, state_key=state_key)
        return value
    fingerprint = _section_fingerprint(collector, _salt)
    # The code alone, without the declared inputs: what decides whether an
    # old page has this section's shape.
    code_fingerprint = _section_fingerprint(collector, "")
    path = SECTION_CACHE_DIR / f"{name}.json"
    now = _now()
    page: dict[str, Any] | None = None
    page_age = 0.0
    page_inputs_moved = False
    # What the last build of this section cost, from whatever file is there
    # -- even one this code may not serve -- so a run can tell whether a
    # read will fit before starting it.
    last_cost = 0.0
    try:
        blob = json.loads(path.read_text(encoding="utf-8"))
        last_cost = _page_cost(blob, now, name=name)
        stamp = str(blob["computed_at_utc"])
        age = (
            now - datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        ).total_seconds()
        if "value" in blob and (
            blob.get("fingerprint") == fingerprint
            or blob.get("code_fingerprint") == code_fingerprint
        ):
            # Same code: servable as a stale page even past its lifetime,
            # and even when its declared inputs have moved since -- a date
            # in the key, a version window, another section it was fed.
            # That is an older answer, not another shape.  Never across a
            # code change.  (model_accuracy_trend's key carries the date,
            # so every morning it had no page at all and was read whole,
            # 354 s, and was what the 04:25Z run was killed on.)
            page, page_age = blob, age
            page_inputs_moved = blob.get("fingerprint") != fingerprint
        if _page_is_final(blob, _final_after, now):
            ttl = max(float(ttl or 0.0), FINAL_PAGE_TTL_SEC)
        if blob.get("fingerprint") == fingerprint and 0.0 <= age < ttl:
            _SECTION_CACHE_LOG[name] = {
                "computed_at_utc": stamp,
                "age_sec": round(age),
                "ttl_sec": ttl,
                "reused": True,
                "cached": True,
            }
            return blob["value"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    forced = paged and _PAGED_RUN.get("force") == name
    if paged:
        _record_section_spec(name, collector, args, kwargs, _salt, _unavailable, _final_after)
    if paged and not forced:
        # A heavy section with a page is the research render's to refresh,
        # provided the research-render sweep is actually installed/active.
        if _research_lane_enabled() and last_cost >= RESEARCH_SECTION_MIN_COST_SEC:
            if page is not None:
                return _serve_stale_page(name, page, ttl, page_age, "research lane", page_inputs_moved)
            if _unavailable is not _NO_UNAVAILABLE:
                return _serve_unavailable(name, _unavailable, "research lane")
        if _paged_past_deadline():
            if page is not None:
                return _serve_stale_page(name, page, ttl, page_age, "deadline", page_inputs_moved)
            if _unavailable is not _NO_UNAVAILABLE:
                return _serve_unavailable(name, _unavailable, "deadline")
        # Room left for this section: the soft budget, less what the
        # every-run sections still to come cost last time.
        remaining = (
            RENDER_SOFT_BUDGET_SEC - _paged_elapsed() - _every_run_reserve_sec()
        )
        expected = _page_cost(page or {}, now, name=name)
        if (
            page is not None and expected > remaining
            and expected > PAGE_FITS_ANYWAY_SEC
        ):
            return _serve_stale_page(name, page, ttl, page_age, "budget", page_inputs_moved)
        # No page at all and no room for what it cost last time: a section
        # that declared what to show instead shows it, rather than reading
        # whole into the deadline.  07:54Z: model_accuracy_trend, pageless
        # for the day, read from 08:09Z into the 1,500 s kill; 08:36Z: the
        # same from 08:49Z, with 432 s of budget left for a 531 s section.
        if (
            page is None and last_cost >= remaining
            and _unavailable is not _NO_UNAVAILABLE
        ):
            return _serve_unavailable(name, _unavailable, "budget")
        # A section with a page reads only if a gap is open right now; it
        # never sits waiting for one.  Waiting out the budget on the first
        # such section is what the 02:46Z and 03:08Z runs did (run_cadence,
        # 360 s each, while the catch-up cycles ran back to back) -- a run
        # that then serves every page anyway, only later.  Without a page
        # there is nothing else to serve: wait a lamp's while at most, then
        # read -- unless the WAL is what is in the way.
        cap = 0.0 if page is not None else LIVE_SECTION_GAP_CAP_SEC
        # A pageless section that declared what to show instead is held to
        # the start line: it has something to serve.
        line = (
            None if page is not None or _unavailable is not _NO_UNAVAILABLE
            else RENDER_YIELD_WAL_BYTES
        )
        blocker = (
            None if name in FILE_ONLY_SECTIONS
            else _await_production_gap(name, cap, line)
        )
        # A cycle in flight does not stop a section with a page: only the
        # WAL does.  Production cycles now run back to back, so on
        # 2026-10-02 the page render served 115 pages "no gap" against 62
        # reads (nearly all every-run), and certificate_authority, gaps and
        # truth_coverage sat 2-4 hours old although the every-run sections
        # and the research render read through those same cycles.  A reader
        # costs the writer nothing under WAL; the budget above already
        # bounds what this run reads.
        if blocker is not None and page is not None and blocker.startswith("wal"):
            return _serve_stale_page(name, page, ttl, page_age, "no gap", page_inputs_moved)
        if blocker is not None and page is not None:
            blocker = None
        if blocker is not None and blocker.startswith("wal"):
            if _unavailable is not _NO_UNAVAILABLE:
                return _serve_unavailable(name, _unavailable, blocker)
            raise RenderYielded(f"{name}: {blocker}")
        _PAGED_RUN["armed"] = True
        _PAGED_RUN["yielded"] = False
        _PAGED_RUN["deadline_fallback"] = (
            page is not None or _unavailable is not _NO_UNAVAILABLE
        )
        # Stamped when the read starts, not when the section was reached:
        # a page is as old as the snapshot it read.
        now = _now()
    elif forced:
        blocker = (
            None if name in FILE_ONLY_SECTIONS
            else _await_production_gap(name, LIVE_SECTION_GAP_CAP_SEC, RENDER_YIELD_WAL_BYTES)
        )
        if blocker is not None and blocker.startswith("wal"):
            raise RenderYielded(f"{name}: {blocker}")
        _PAGED_RUN["armed"] = True
        _PAGED_RUN["yielded"] = False
        now = _now()
    started = time.perf_counter()
    try:
        value = collector(*args, **kwargs)
    except SectionNotReady as exc:
        if not paged:
            raise
        _trace_slow_section(name, time.perf_counter() - started)
        if page is not None:
            return _serve_stale_page(name, page, ttl, page_age, f"catching up: {exc}", page_inputs_moved)
        if _unavailable is not _NO_UNAVAILABLE:
            return _serve_unavailable(name, _unavailable, f"catching up: {exc}")
        raise RenderYielded(f"{name}: {exc}") from exc
    except sqlite3.OperationalError as exc:
        if paged and _PAGED_RUN["yielded"]:
            _PAGED_RUN["yields"] = int(_PAGED_RUN["yields"]) + 1
            if page is not None:
                return _serve_stale_page(name, page, ttl, page_age, "yielded", page_inputs_moved)
            if _unavailable is not _NO_UNAVAILABLE:
                return _serve_unavailable(name, _unavailable, "interrupted")
            raise RenderYielded(f"{name}: interrupted, WAL past the line") from exc
        raise
    finally:
        if paged:
            _PAGED_RUN["armed"] = False
    elapsed = time.perf_counter() - started
    _trace_slow_section(name, elapsed)
    if paged and _PAGED_RUN["yielded"]:
        # The collector caught the interrupt itself and returned what it
        # had: a degraded value.  Never cache it as a page.
        _PAGED_RUN["yields"] = int(_PAGED_RUN["yields"]) + 1
        if page is not None:
            return _serve_stale_page(name, page, ttl, page_age, "yielded", page_inputs_moved)
        if _unavailable is not _NO_UNAVAILABLE:
            return _serve_unavailable(name, _unavailable, "interrupted")
        raise RenderYielded(f"{name}: interrupted, WAL past the line")
    stamp = now.isoformat().replace("+00:00", "Z")
    _SECTION_CACHE_LOG[name] = {
        "computed_at_utc": stamp,
        "age_sec": 0,
        "ttl_sec": ttl,
        "reused": False,
        "cached": True,
        "build_sec": round(elapsed, 1),
    }
    try:
        value = json.loads(json.dumps(value, ensure_ascii=False))
    except (TypeError, ValueError):
        # Not representable, so it cannot be cached either.  Serve it and
        # say so rather than pretending the section is cached.
        _SECTION_CACHE_LOG[name]["reused"] = False
        _SECTION_CACHE_LOG[name]["uncacheable"] = True
        return value
    try:
        SECTION_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        for stale in SECTION_CACHE_DIR.glob(f"{path.name}.*.tmp"):
            # A render killed mid-write leaves one of these; nothing reads
            # them, so they would accumulate silently forever.
            try:
                if stale.stat().st_mtime < time.time() - 6 * 3600:
                    stale.unlink()
            except OSError:
                pass
        # Unique per process: the hosted sweep and a hand-run render can
        # overlap (measured: two builds in flight at 04:10 on 2026-09-02),
        # and a shared temp name lets one replace the file the other is
        # still writing.  Distinct names make last-writer-wins the only
        # outcome, and both writers leave a complete file behind.
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(
            json.dumps(
                {
                    "schema": "dashboard_section_cache_v1",
                    "section": name,
                    "fingerprint": fingerprint,
                    "code_fingerprint": code_fingerprint,
                    "computed_at_utc": stamp,
                    "build_sec": round(elapsed, 1),
                    "cost_history": _cost_history_after(path, stamp, elapsed),
                    "final_after_utc": _final_after,
                    "value": value,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        tmp.replace(path)
    except (OSError, TypeError, ValueError):
        pass
    return value


_PAGE_REFRESH_WINDOW: dict[str, Any] | None = None


def _page_refresh_window() -> dict[str, Any] | None:
    """Validity window for backend-kept sections on the read-only page.

    Any section computed during/after the last ``--compute-pages`` pass -- or
    still within its base TTL when that completed pass inspected and reused it
    (and absent from ``stale_sections``) -- cannot be replaced before the next
    permitted pass finishes (``refresh_by``).  Once real time passes
    ``refresh_by`` without a new pass completing, ``(refresh_by - computed) <
    age`` so genuine overdue status fires immediately.
    """
    summary = _load_closed_readings(COMPUTE_RUN_FILE)
    start = _parse_utc_opt(summary.get("started_at_utc"))
    end = _parse_utc_opt(summary.get("finished_at_utc"))
    if not start or not end or end < start:
        return None
    try:
        schedule = json.loads(RENDER_SCHEDULE_FILE.read_text(encoding="utf-8"))
        every, gap, stagger, wal = (
            schedule[key] for key in ("every_sec", "gap_sec", "stagger_defer_sec", "wal_wait_sec")
        )
        if not all(type(v) is int and v >= 0 for v in (every, gap, stagger, wal)):
            return None
    except (OSError, TypeError, ValueError, KeyError):
        return None
    next_start = max(start + timedelta(seconds=max(every, stagger)), end + timedelta(seconds=gap))
    refresh_by = next_start + timedelta(seconds=wal + 60 + RENDER_HARD_DEADLINE_SEC)
    try:
        inflight_stamp = datetime.fromtimestamp(
            RENDER_COMPUTE_STAMP.stat().st_mtime, timezone.utc
        )
    except OSError:
        inflight_stamp = None
    if inflight_stamp is not None and inflight_stamp > end:
        try:
            ended_stamp = datetime.fromtimestamp(
                RENDER_COMPUTE_END_STAMP.stat().st_mtime, timezone.utc
            )
        except OSError:
            ended_stamp = None
        if ended_stamp is None or ended_stamp < inflight_stamp:
            refresh_by = max(
                refresh_by,
                inflight_stamp + timedelta(seconds=RENDER_HARD_DEADLINE_SEC + 120),
            )
    stale_sections = dict(((summary.get("paged") or {}).get("stale_sections")) or {})
    return {
        "run_start": start,
        "run_end": end,
        "refresh_by": refresh_by,
        "completed": str(summary.get("compute_status") or "") == "completed",
        "stale_sections": stale_sections,
    }


def _build_payload(conn: sqlite3.Connection, db: Path) -> dict[str, Any]:
    from bayes_basket_target.current_model_scope import version_scope  # noqa: PLC0415

    global _PAGE_REFRESH_WINDOW
    _PAGE_REFRESH_WINDOW = _page_refresh_window() if PAGE_READ_ONLY else None
    _SECTION_CACHE_LOG.clear()
    _SECTION_CACHE_VALUES.clear()
    cadence = _cached_section("run_cadence", collect_run_cadence, conn)
    recent_runs = _cached_section("recent_runs", collect_recent_runs, conn)
    member_depth = _cached_section(
        "member_depth", collect_member_depth, conn, _unavailable={}
    )
    members = _cached_section(
        "members", collect_members, conn,
        _merge_recent_runs(cadence, recent_runs), member_depth,
    )
    member_admission = _cached_section(
        "member_admission", collect_member_admission, conn, members
    )
    # The every-run sections first (RENDER_EVERY_RUN_SECTIONS: the lamps, the
    # banner's inputs, the live book), so a paged run spends its budget on
    # them before any page-backed section, and a page is written on every run
    # that is not killed.  Until 2026-09-24 most of them sat at the end and
    # were what the 1,500 s deadline cut off (03:30Z and 04:25Z runs).
    #
    # Charter 162's two doors, and charters 153/154's cycle journal: both
    # read every render -- a freshness lamp that can be an hour stale is a
    # lamp that says green through an outage.
    observation_intake = _cached_section(
        "observation_intake", collect_observation_intake, conn
    )
    hosted_sweeps = _cached_section(
        "hosted_sweeps", collect_hosted_sweeps, conn
    )
    p1_write_rate = _cached_section(
        "p1_write_rate", collect_p1_write_rate, conn,
        _unavailable={"available": False, "health": "green", "note": ""},
    )
    # The 发布时间 table's regional and TAF rows (every run, see
    # RENDER_EVERY_RUN_SECTIONS).
    regional = _cached_section("regional", collect_regional_lanes, conn)
    taf_board = _cached_section("taf_board", collect_taf_board, conn)
    certificate_authority = _cached_section(
        "certificate_authority", collect_certificate_authority, conn
    )
    chain_volume = _cached_section(
        "chain_volume", collect_chain_volume, conn, _unavailable={}
    )
    chain = _cached_section("chain", collect_chain, conn, chain_volume)
    truth_coverage = _cached_section(
        "truth_coverage", collect_truth_coverage, conn,
        _unavailable={"rows": [], "unavailable": True},
    )
    truth = _cached_section(
        "truth_materialization", collect_truth_materialization, conn,
        truth_coverage,
    )
    live_readiness = _cached_section(
        "live_readiness", collect_live_readiness, conn,
    )
    live_money = _cached_section("live_money", collect_live_money, conn)
    # The strategy lanes' money pages: every-run, on the live book the
    # sections above already built this run.
    obs_vs_fc_shift_lane = _cached_section(
        "obs_vs_fc_shift_lane", collect_obs_vs_fc_shift_lane, conn
    )
    seb_edge_stop_lane = _cached_section(
        "seb_edge_stop_lane", collect_seb_edge_stop_lane, conn
    )
    # Keep displayed strategy rules/thresholds synced to live JSON immediately
    # even when PAGE_READ_ONLY reuses cached evaluation rows (zero SQLite).
    _overlay_live_lane_settings(obs_vs_fc_shift_lane, seb_edge_stop_lane)
    realisation_layer = _cached_section(
        "realisation_layer", collect_realisation_layer, conn
    )
    # The heaviest live read comes after the money and the lanes
    # (2026-10-09): live_days and the since-retired live_selection took
    # 98-586 s a run, and at 12:29Z their 856 s left the lanes, the live
    # book's money and its readiness to the deadline -- served an hour old --
    # on a run nothing in them depended on.  A run that runs out now loses
    # this one first.
    # 每日统计 and 逐站逐日明细 read the live book (user ruling, 2026-09-16).
    live_days = _cached_section("live_days", collect_live_days, conn)
    previous_windows = _cached_section(
        "previous_windows", _previous_version_windows, conn, _unavailable={},
    )
    previous_salt = json.dumps(previous_windows, sort_keys=True)
    center_landing_previous = _cached_section(
        "center_landing_previous", collect_center_landing, conn,
        windows=previous_windows, _salt=previous_salt + _center_landing_salt(),
        _final_after=_window_final_after(
            *(window.get("until") for window in previous_windows.values())
        ),
    ) if previous_windows else {}
    # Charter 202: the served landing now reads the lanes' evidence window,
    # which spans every bump since the stage's epoch; the board's version
    # comparison ("本版 against 上一版") keeps reading the version itself.
    current_windows = {
        stage: {"since": window["until"], "until": "9999-12-31T00:00:00Z"}
        for stage, window in (previous_windows or {}).items()
    }
    center_landing_version = _cached_section(
        "center_landing_version", collect_center_landing, conn,
        windows=current_windows,
        _salt=json.dumps(current_windows, sort_keys=True) + _center_landing_salt(),
    ) if current_windows else {}
    trend_since = (
        _now() - timedelta(days=MODEL_ACCURACY_TREND_DAYS)
    ).strftime("%Y-%m-%dT00:00:00Z")
    model_accuracy_trend = _cached_section(
        "model_accuracy_trend", collect_model_accuracy_trend, conn,
        # Every reader on the page guards each field (``|| {}``, ``|| []``).
        _unavailable={},
        since=trend_since, _salt=trend_since + _center_landing_salt(),
    )
    stage_hit_rate_daily = _cached_section(
        "stage_hit_rate_daily", collect_stage_hit_rate_daily, conn,
        _unavailable={"available": False},
        _salt=_now().strftime("%Y-%m-%d"),
    )
    station_calibration_windows = _cached_section(
        "station_calibration_windows", collect_station_calibration_windows,
        conn,
        _unavailable={},
        # The windows end today: a new day is a new answer, and the active
        # P0/P1 architecture epochs bound the cumulative window.
        _salt=(
            _now().strftime("%Y-%m-%d")
            + CHARTER_281_P0_NGR_LIVE_START_UTC
            + CHARTER_285_MOS_LIVE_START_UTC
            + _loaded_source(_station_rank_stage_floor)
            + _center_landing_salt()
        ),
    )
    scorecard_previous = _cached_section(
        "scorecard_previous", collect_calibration_scorecard, conn,
        window_override=previous_windows.get("P0"), _salt=previous_salt,
        _final_after=_window_final_after((previous_windows.get("P0") or {}).get("until")),
        # Heavy: built by the research render.  Without a page (first build,
        # or after a code change) the page render shows "not available"
        # instead of reading it whole past its deadline -- on 2026-10-02
        # scorecard_previous, pageless after 3ffee5a0, was read after the
        # deadline and the page render was killed three runs running.
        _unavailable={"available": False},
    ) if previous_windows.get("P0") else {"available": False}
    single_system_width = _cached_section(
        "single_system_width", collect_single_system_width, conn
    )
    regional_usage = _cached_section(
        "regional_usage", collect_regional_usage, conn
    )
    tables = _cached_section(
        "correction_and_weights", collect_correction_and_weights, conn
    )
    ssot_capacity = _cached_section(
        "ssot_capacity", collect_ssot_capacity, conn,
        _unavailable={"available": False, "tables": []},
    )
    # The gauge is the resident's live status, read every render; only the
    # per-table composition is the cached daily page.  The lamp read the
    # page's copy until 2026-10-02, so a daily page would have held the
    # ceiling warning a day stale (and showed "3 天" from a one-hour growth
    # window long after the guard said 20.7).
    live_guard = _live_ssot_guard()
    if live_guard:
        ssot_capacity = {**(ssot_capacity or {}), **live_guard, "available": True}
    serving_weights = _cached_section(
        "serving_weights", collect_serving_weights, conn
    )
    gaps = _cached_section(
        "gaps", collect_gaps, conn, members, serving_weights
    )
    scorecard = _cached_section(
        "scorecard", collect_calibration_scorecard, conn,
        _salt=_cached_section(
            "scorecard_salt", _scorecard_salt, conn, _unavailable="",
        ),
        _unavailable={"available": False},
    )
    # The legacy truth-landing cache did not bind the inner P0 version and
    # cannot be displayed as this segment; the current bucket reading serves
    # the marginal card without another hot-path read.
    truth_landing = {}
    worker = {}
    if STATUS_JSON.is_file():
        try:
            status = json.loads(STATUS_JSON.read_text())
            mos_status_doc = None
            mos_status_path = ROOT / "data" / "mos_bayes_production" / "status.json"
            if mos_status_path.is_file():
                try:
                    mos_status_doc = json.loads(mos_status_path.read_text())
                except (ValueError, OSError):
                    mos_status_doc = None
            worker = {
                "heartbeat_at": status.get("heartbeat_at"),
                "heartbeat_age_hours": _age_hours(
                    status.get("heartbeat_at")
                ),
                "pid": status.get("pid"),
                "live_submit_authorized": status.get(
                    "live_submit_authorized"
                ),
                # A section the backend computes: the page render reads no
                # SSOT, and reading it here failed every page draw from
                # 2026-10-18 01:31Z -- the board redrew that payload for two
                # and a half days (user 2026-10-20 「改」).
                **_production_health(
                    status,
                    _cached_section(
                        "stations_without_p0", _stations_without_p0_section, conn,
                        _unavailable=[],
                    ),
                    mos_status=mos_status_doc,
                ),
                **_taf_capture_health(status),
                **_nwp_rotation_health(status),
                **_official_native_family_coverage(
                    status, _cached_section(
                        "uncertified_systems", _uncertified_member_systems,
                        conn, _unavailable=[],
                        # The rule lives one call down and in follow_run's
                        # seat gate; without them the page kept a value
                        # computed before the 2026-10-22 seat-gate change.
                        _salt=_loaded_source(_systems_without_certificate)
                        + _uncertified_seat_gate_salt(),
                    ),
                ),
                **_settlement_source_health(status),
            }
        except (ValueError, OSError):
            worker = {}
    render_health = _render_health()
    vercel_publish_health = _vercel_publish_health()
    # The banner used to say "something below is red" and leave the reader
    # to scroll sixteen sections for the one red word.  Collect the
    # non-green rows from exactly the four sources the light is computed
    # from, so the banner can name them -- and derive the light from this
    # list, so the two can never disagree.
    alerts = (
        [
            {"health": m["health"], "label": f"模型 {m['label']}",
             "note": m.get("note") or ""}
            for m in members if m["health"] != "green"
        ]
        + [
            {"health": c["health"], "label": f"链路·{c['name']}",
             "note": c.get("note") or ""}
            for c in chain if c["health"] != "green"
        ]
        + (
            [{"health": truth["health"], "label": "真值物化",
              "note": truth.get("note") or ""}]
            if truth["health"] != "green" else []
        )
        # The resident's own health.  It was absent from this list until
        # 2026-08-26, when production sat BLOCKED_FAIL_CLOSED for eleven
        # hours behind a healthy heartbeat: the page showed a live pid and
        # a fresh timestamp while nothing was being produced, and the
        # outage surfaced only because someone audited refusals by hand.
        # A heartbeat says the process is alive; it does not say the
        # pipeline is working.
        + (
            [{"health": worker["production_health"],
              "label": "生产周期",
              "note": worker.get("production_note") or ""}]
            if worker.get("production_health") not in (None, "green") else []
        )
        # Supply, beside production.  A stalled TAF lane does not stop the
        # cycle -- it makes the cycle refuse scopes for a reason that names
        # the probability stage, so it has to be reported where the refusal
        # is read rather than left to be inferred from it.
        + (
            [{"health": worker["taf_capture_health"],
              "label": "TAF 采集",
              "note": worker.get("taf_capture_note") or ""}]
            if worker.get("taf_capture_health") not in (None, "green") else []
        )
        # The resident's maintenance lanes.  A lane that is taking its turn
        # and failing takes everyone behind it down with it under an
        # exclusive write domain, and it had no symptom anywhere on this
        # page until 2026-09-10.  Only the red ones, and a merely starved
        # lane only once the generation has lived an hour: every lane looks
        # starved a minute after a restart, and saying so would train the
        # banner to be ignored on exactly the days it matters.
        + [
            {"health": "red", "label": f"扫描车道·{lane['name']}",
             "note": lane.get("note") or ""}
            for lane in (hosted_sweeps.get("lanes") or [])
            if lane.get("health") == "red"
            and (
                lane.get("stuck")
                or (lane.get("last_state") or "ok") != "ok"
                or (hosted_sweeps.get("generation_age_sec") or 0.0) >= 3600.0
            )
        ]
        # Charter 206: a P0 certificate never simply ends, so the thing to
        # say is which scopes serve on renewed (unrefreshed) evidence and
        # which the renewal lane has not reached.
        + (
            [{"health": certificate_authority.get("health") or "amber",
              "label": "P0 证书有效期",
              "note": certificate_authority.get("note") or ""}]
            if certificate_authority.get("health") != "green" else []
        )
        # The other supply lane, and the one whose stall has no other
        # symptom on this page: a stopped NWP rotation surfaces three layers
        # downstream as latest_stage_stale_fail_closed, which names a stage
        # selector and says nothing about a capture that never happened.
        + (
            [{"health": worker["nwp_rotation_health"],
              "label": "NWP 轮转",
              "note": worker.get("nwp_rotation_note") or ""}]
            if worker.get("nwp_rotation_health") not in (None, "green") else []
        )
        # A packet that shipped short of families.  Distinct from every row
        # above: the rotation advanced, the lane is alive, each family is
        # inside its own cadence, and the packets a decision reads still
        # carry two of four.  On 2026-09-10 that was true of all 37 of the
        # D+2 packets while this banner stayed silent.
        + (
            [{"health": worker["native_inbox_health"],
              "label": "包里的家族数",
              "note": "；".join(
                  f"{row['event_date']} 只有 {row['family_count']}"
                  f"/{row['expected_family_count']} 家"
                  + (f"（缺 {'、'.join(row['absent'])}）"
                     if row["absent"] else "")
                  + (f"（{'、'.join(row.get('certifying') or [])} 攒证书中）"
                     if row.get("certifying") else "")
                  for row in (worker.get("native_inbox_coverage") or [])
                  if row["event_date"]
                  in (worker.get("native_inbox_short_near_dates") or [])
              )}]
            if worker.get("native_inbox_health") not in (None, "green") else []
        )
        # Charter 205: whether the markets still settle on what the truth
        # lane computes.  The 08-23 NOAA rewording starved the fleet for a
        # day with nothing on this page.
        + (
            [{"health": worker["settlement_source_health"],
              "label": "结算源",
              "note": worker.get("settlement_source_note") or ""}]
            if worker.get("settlement_source_health") not in (None, "green")
            else []
        )
        # Charter 197: whether the world is reachable and whether the P0 a
        # decision reads is fresh -- the two things that failed on
        # 2026-09-21/22 while every row above stayed green.
        + _supply_watch_alerts(db=db)
        + _p1_write_rate_alerts(p1_write_rate)
        + _render_health_alerts(render_health)
        + _vercel_publish_health_alerts(vercel_publish_health)
    )
    overall = (
        "red" if any(a["health"] == "red" for a in alerts)
        else ("amber" if alerts else "green")
    )
    _scope_now = version_scope()
    return {
        "schema": "calibration_dashboard_v2",
        "model_version_scope": _scope_now,
        "p0_mos_bayes_version": _scope_now.get("p1_posterior_version"),
        "generated_at_utc": _now().isoformat().replace("+00:00", "Z"),
        "overall_health": overall,
        "alerts": alerts,
        "p1_write_rate": p1_write_rate,
        "render_health": render_health,
        "vercel_publish_health": vercel_publish_health,
        "daily": live_days["daily"],
        "live_roster": live_days["roster"],
        "members": members,
        "member_depth": member_depth,
        "chain_volume": chain_volume,
        "member_admission": member_admission,
        "recent_runs": recent_runs,
        "single_system_width": single_system_width,
        # One short name per system for the page's own tables (the fusion
        # seat column cut ids at the first "_": two ECMWFs, two NOAAs).
        "system_labels": dict(MEMBER_FAMILY_LABELS),
        "taf_board": taf_board,
        "observation_intake": observation_intake,
        "regional_usage": regional_usage,
        "mos_bayes": collect_mos_bayes(_cached_section("mos_bayes_live", collect_mos_bayes_live, conn)),
        "tables": tables,
        "truth_landing": truth_landing,
        "live_readiness": live_readiness,
        "board_evidence": collect_board_evidence(),
        "l2_eval_panel": collect_l2_eval_panel(),
        "expansion_temp_monitor": collect_expansion_temp_monitor(),
        # Charter 279: one file read, for the P0 / P0-M cards' shadow comparison.
        "p0_ngr": collect_p0_ngr(_cached_section("p0_ngr_fleet", collect_p0_ngr_fleet, conn)),
        "obs_vs_fc_shift_lane": obs_vs_fc_shift_lane,
        "seb_edge_stop_lane": seb_edge_stop_lane,
        "basket_shadow": collect_basket_shadow(),
        "traded_calibration": collect_traded_calibration(),
        "bucket_calibration": collect_bucket_calibration(),
        "realisation_layer": realisation_layer,
        "chain": chain,
        "hosted_sweeps": hosted_sweeps,
        "ssot_capacity": ssot_capacity,
        "certificate_authority": certificate_authority,
        "gaps": gaps,
        "truth": truth,
        "serving_weights": serving_weights,
        "scorecard": scorecard,
        # The version before the served one, over its own span, for the
        # side-by-side (user, 2026-09-18: 显示，做对比).
        "previous_version_windows": previous_windows,
        "center_landing_previous": center_landing_previous,
        "center_landing_version": center_landing_version,
        "scorecard_previous": scorecard_previous,
        "model_accuracy_trend": model_accuracy_trend,
        "stage_hit_rate_daily": stage_hit_rate_daily,
        "station_calibration_windows": station_calibration_windows,
        # 48 index seeks; the link on every station name.
        # The LIVE switch's first state, off the intent file itself: a file
        # read, so the read-only page draws it whatever the sections hold.
        "live_intent": _read_live_intent(),
        "station_markets": _cached_section(
            "station_markets", collect_station_markets, conn, _unavailable={},
        ),
        # The account, off the live book (user ruling, 2026-09-16).  The
        # paper book's own risk metrics and nine numbers left the page with
        # it: the ledger is a rule comparator, not the account.
        "live_money": live_money,
        "regional": regional,
        "worker": worker,
        "section_cache": dict(_SECTION_CACHE_LOG),
    }


