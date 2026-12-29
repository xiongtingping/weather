from __future__ import annotations



#: The build's own start time, written into the first line of the document.
#: The guard below compares these rather than file mtimes; see it for why.
RENDER_STAMP_RE = re.compile(r"<!--render-start:([0-9.]+)-->")
PAYLOAD_STAMP_RE = re.compile(r"<!--payload-start:([0-9.]+)-->")


_HTML_OMIT_TOP_KEYS: frozenset[str] = frozenset({
    "p1_tail_lane",
    "p1_consensus_lane",
    "live_roster",
    "basket_shadow",
    "member_hit_curve",
    "live_money",
    "precip_classification",
    "serving_weights",
    "consensus_bridge",
    "p1_path_skill",
    "daily",
    "p1_joint_likelihood",
    "skill",
    "recent_runs",
})


def _encode_inline_payload_js(payload: dict[str, Any]) -> str:
    """Serialize ``payload`` as ``JSON.parse("...")`` so V8 uses its fast C++
    JSON parser instead of parsing megabytes of JS object literal syntax."""

    raw_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    # Escape ``</`` so an embedded ``</script>`` can never terminate the tag.
    js_str = json.dumps(raw_json, ensure_ascii=False).replace("</", "<\\/")
    return f"JSON.parse({js_str})"


def _decode_inline_payload_js(html: str, start: int) -> tuple[dict[str, Any], int] | None:
    """Decode either ``JSON.parse("...")`` or a legacy bare JSON object."""

    decoder = json.JSONDecoder()
    if html.startswith("JSON.parse(", start):
        str_start = start + len("JSON.parse(")
        try:
            raw_json, str_end = decoder.raw_decode(html, str_start)
        except ValueError:
            return None
        if not isinstance(raw_json, str) or not html.startswith(")", str_end):
            return None
        try:
            payload = json.loads(raw_json)
        except ValueError:
            return None
        return (payload, str_end + 1) if isinstance(payload, dict) else None
    try:
        payload, end = decoder.raw_decode(html, start)
    except ValueError:
        return None
    return (payload, end) if isinstance(payload, dict) else None


def render_html(
    payload: dict[str, Any],
    started_at: float | None = None,
    payload_started_at: float | None = None,
) -> str:
    """The page: this template around ``payload``, with both vintages stamped.

    ``started_at`` is the page's code vintage -- when the template it was
    drawn with was read -- and ``payload_started_at`` the data's, when the
    build that produced the payload began.  A full render has one moment for
    both; a hot update (``reinflate``) draws a new template around the last
    payload, so the two part company and the page says so.
    """

    # Hot updates can reuse a payload built before retired/unused panes were
    # removed.  Strip keys the active page never renders (the full payload
    # remains untouched in the sidecar JSON).
    payload = {
        key: value for key, value in payload.items()
        if key not in _HTML_OMIT_TOP_KEYS
    }
    if isinstance(payload.get("live_readiness"), dict):
        readiness = dict(payload["live_readiness"])
        readiness.pop("live_orders", None)
        payload["live_readiness"] = readiness
    if isinstance(payload.get("taf_board"), dict):
        tb = dict(payload["taf_board"])
        if isinstance(tb.get("stations"), list):
            tb["stations"] = [
                {k: s[k] for k in ("station_id", "freshness", "age_hours") if k in s}
                for s in tb["stations"] if isinstance(s, dict)
            ]
        payload["taf_board"] = tb
    if isinstance(payload.get("regional"), dict):
        reg = dict(payload["regional"])
        reg.pop("stations", None)
        reg.pop("calibration", None)
        payload["regional"] = reg
    page = time.time() if started_at is None else started_at
    data = page if payload_started_at is None else payload_started_at
    return HTML_TEMPLATE.replace(
        "__PAYLOAD__", _encode_inline_payload_js(payload)
    ).replace(
        "__RENDER_STARTED__", f"{page:.3f}"
    ).replace(
        "__PAYLOAD_STARTED__", f"{data:.3f}"
    )


def _head_stamp(target: Path, pattern: re.Pattern[str]) -> float | None:
    """A stamp from the first line of a rendered page, if the page carries it.

    Only the first line is read: the stamps sit before anything else in the
    document precisely so this check never touches the megabytes behind it.
    """

    try:
        with target.open("r", encoding="utf-8") as handle:
            head = handle.read(300)
    except OSError:
        return None
    match = pattern.search(head)
    if match is None:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def _render_started_at(target: Path) -> float | None:
    """When the template on this page was read."""

    return _head_stamp(target, RENDER_STAMP_RE)


def _payload_started_at(target: Path) -> float | None:
    """When the build behind this page's data began.

    A page written before the data stamp existed was a full render, whose
    template and data share one start, so its render stamp stands in.
    """

    stamp = _head_stamp(target, PAYLOAD_STAMP_RE)
    return _render_started_at(target) if stamp is None else stamp


def _newer_payload_landed(target: Path, payload_started_at: float) -> bool:
    """Whether the page on disk carries data from a build newer than this one.

    A full render takes twenty minutes and two run on different clocks, so
    the guard's job is that an older build never puts older numbers back on
    the page.  It compared code vintages until 2026-09-16, because a render
    used to draw its page with whatever template it had imported when it
    started -- a sweep that began before an edit put pre-edit HTML back
    (2026-08-26), and comparing write times instead let the older process
    win whenever it finished last (2026-09-09).  Since the hot update every
    page is drawn with the template on disk at the moment it is written, so
    the code can no longer regress and only the data vintage is left to
    guard.  Files with no stamp at all fall back to the mtime test, which is
    right for them: an unstamped file is older than any of this.
    """

    try:
        existing_mtime = target.stat().st_mtime
    except OSError:
        return False
    landed = _payload_started_at(target)
    if landed is None:
        return existing_mtime > payload_started_at
    # The page's stamp is written to the millisecond, the sidecar keeps the
    # full float: read at one precision, or a build's own page reads as
    # newer than its own payload whenever the rounding went up -- 698.590
    # against 698.5898612 on 2026-09-17, which refused every template save
    # until the next full render.
    return round(landed, 3) > round(payload_started_at, 3)


def _payload_sidecar(target: Path) -> Path:
    """The last full build's payload, beside the page it was drawn into."""

    return target.with_name(target.stem + "_payload.json")


def _version_sidecar(target: Path) -> Path:
    """The page's version, as a script the open page can poll from file://."""

    return target.with_name(target.stem + "_version.js")


def _atomic_write(path: Path, text: str) -> None:
    """Write beside, then rename: a browser reloading mid-write never reads
    half a page."""

    scratch = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    scratch.write_text(text, encoding="utf-8")
    os.replace(scratch, path)


def _save_payload(
    target: Path, payload: dict[str, Any], started_at: float
) -> bool:
    """Keep this build's payload for hot updates, unless a newer one is kept.

    The build start is serialised first so the check reads a few bytes, not
    the whole payload.
    """

    sidecar = _payload_sidecar(target)
    try:
        with sidecar.open("r", encoding="utf-8") as handle:
            head = handle.read(80)
        match = re.search(r'"build_started_at":\s*([0-9.]+)', head)
        if match and float(match.group(1)) > started_at:
            return False
    except OSError:
        pass
    _atomic_write(sidecar, json.dumps(
        {"build_started_at": started_at, "payload": payload},
        ensure_ascii=False,
    ))
    return True


def _inline_script_error(html: str) -> str | None:
    """Why the page's inline script would not run, or None.

    A hot update fires on every save of this file, including a save in the
    middle of an edit.  A template whose script does not parse draws a blank
    page, so it never reaches the page on disk; the previous page stays up
    and the next save tries again.  Without node there is nothing to check
    with, and the page is written as before.
    """

    node = shutil.which("node")
    if node is None:
        return None
    bodies = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
    with tempfile.TemporaryDirectory() as scratch:
        for index, body in enumerate(bodies):
            script = Path(scratch) / f"inline_{index}.js"
            script.write_text(body, encoding="utf-8")
            done = subprocess.run(
                [node, "--check", str(script)],
                capture_output=True, text=True, timeout=60,
            )
            if done.returncode != 0:
                lines = [line for line in done.stderr.splitlines() if line.strip()]
                return f"inline script #{index}: " + " | ".join(lines[-3:])
    return None


def _payload_in_page(target: Path) -> tuple[dict[str, Any], float] | None:
    """The payload a rendered page was drawn with, and its data vintage.

    Decoded with the JSON parser from where the template put it, rather than
    scanned for a closing brace: section labels contain braces, and a scan
    that stops at the first one cuts the payload short.
    """

    try:
        html = target.read_text(encoding="utf-8")
    except OSError:
        return None
    marker = HTML_TEMPLATE.split("__PAYLOAD__", 1)[0].rsplit("\n", 1)[-1]
    start = html.find(marker)
    stamp = _payload_started_at(target)
    if start < 0 or stamp is None:
        return None
    decoded = _decode_inline_payload_js(html, start + len(marker))
    if decoded is None:
        return None
    payload, _end = decoded
    return (payload, stamp)


def _renderer_on_disk() -> Any:
    """``render_html`` as the dashboard files read NOW, not as imported.

    A full render imports the template when it starts and finishes twenty
    minutes later; any edit to the entry file, backend modules, or frontend
    assets in between is on disk and not in memory.  When nothing changed on
    disk this process's own function is returned directly.
    """

    source = Path(__file__)
    if not _dashboard_files_changed_on_disk():
        return render_html
    spec = importlib.util.spec_from_file_location(
        "_calibration_dashboard_on_disk", source
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001 -- a redraw must not fail the build
        # The file on disk is re-executed, its sibling modules are not: they
        # are the ones this process imported twenty minutes ago.  An edit
        # that moves both (2026-10-05: the lane classifier into live_book)
        # failed the whole render at its last step, payload already saved.
        # Draw with the template this process has; the hot-update watch
        # redraws with the new one on the next save.
        print(
            f"on-disk template did not load ({type(exc).__name__}: "
            f"{str(exc)[:160]}); drawing with the imported one",
            file=sys.stderr,
        )
        return render_html
    return module.render_html


#: 系统健康快刷 (user 2026-10-21 「系统健康的渲染提高优先级」): the health page's
#: cheap every-run sections -- the sweeps' clocks, the observation doors and
#: the TAF rows, 0.7 s, 7 s and 26 s -- recomputed on their own five-minute
#: clock (``scripts/dashboard_health_sweep.sh``) instead of the half-hourly
#: compute run, whose twenty-odd minutes left the lamps up to an hour old.
#: The page is then drawn read-only, which re-reads the resident's status
#: file for the banner's own lamps (heartbeat, cycle, settlement source).
#: The two live lanes' pages ride the same clock (user 2026-12-08 「车道评估表
#: 一有新行，就让看板这一块数据重算」: a 05:05Z ZSQD fill sat behind the
#: 04:50Z page for half an hour, the station-day panel read 「暂无评估记录」).
#: Their ``EVERY_RUN_STATE_KEYS`` key (evaluation MAX(rowid) + live book) is
#: read first, so a run with no new row reuses the last value at ~0 s.
HEALTH_REFRESH_SECTIONS = (
    "hosted_sweeps", "observation_intake", "p1_write_rate", "taf_board",
    "live_readiness", "mos_bayes_live", "seb_edge_stop_lane", "obs_vs_fc_shift_lane",
)
HEALTH_REFRESH_GAP_WAIT_SEC = 30.0


def refresh_health_sections(db: Path) -> str:
    """Recompute ``HEALTH_REFRESH_SECTIONS`` under the paged run's rules
    (WAL yield, production-gap wait) and keep them for the next page draw."""

    collectors = {
        "hosted_sweeps": collect_hosted_sweeps,
        "observation_intake": collect_observation_intake,
        "p1_write_rate": collect_p1_write_rate,
        "taf_board": collect_taf_board,
        "live_readiness": collect_live_readiness,
        "mos_bayes_live": collect_mos_bayes_live,
        "seb_edge_stop_lane": collect_seb_edge_stop_lane,
        "obs_vs_fc_shift_lane": collect_obs_vs_fc_shift_lane,
    }
    conn = _connect(db)
    _SECTION_CACHE_LOG.clear()
    _SECTION_CACHE_VALUES.clear()
    _paged_run_start(db)
    # Its own, smaller wait for production gaps: two sections at the
    # compute run's 60 s each put the first pass past its five-minute slot.
    _PAGED_RUN["gap_wait_left"] = HEALTH_REFRESH_GAP_WAIT_SEC
    conn.set_progress_handler(_render_yield_check, 20_000)
    done: list[str] = []
    try:
        for name in HEALTH_REFRESH_SECTIONS:
            try:
                _cached_section(name, collectors[name], conn)
            except RenderYielded as yielded:
                return f"health refresh yielded at {name} ({yielded}); kept {done}"
            entry = _SECTION_CACHE_LOG.get(name) or {}
            done.append(f"{name} {entry.get('build_sec', '—')}s")
    finally:
        _PAGED_RUN.clear()
        conn.close()
    return "health sections refreshed: " + ", ".join(done)


def _compute_run_summary(
    started_at: float,
    *,
    render: Mapping[str, Any] | None = None,
    status: str,
    detail: str | None = None,
) -> dict[str, Any]:
    """Persist the outcome even when a paged render yields or fails.

    Each completed section already has its own durable page.  The run record
    is the matching index for the health reader, so omitting it on a normal
    WAL yield made that reader mistake the previous run for this one.
    """

    result = dict(render or {})
    if render is None:
        slowest = sorted(
            (
                {
                    "section": name,
                    "build_sec": float(entry["build_sec"]),
                    "cached": bool(entry.get("cached")),
                }
                for name, entry in _SECTION_CACHE_LOG.items()
                if entry.get("build_sec") is not None
            ),
            key=lambda row: -row["build_sec"],
        )
        result.update({
            "generated_at_utc": None,
            "build_sec": round(max(0.0, time.time() - started_at), 1),
            "computed_sec": round(sum(row["build_sec"] for row in slowest), 1),
            "computed_sections": len(slowest),
            "reused_sections": sum(
                1 for entry in _SECTION_CACHE_LOG.values() if entry.get("reused")
            ),
            "slowest": slowest[:12],
        })
        if _PAGED_RUN:
            result["paged"] = {
                "gap_wait_sec": round(float(_PAGED_RUN.get("gap_wait_sec") or 0.0), 1),
                "yields": int(_PAGED_RUN.get("yields") or 0),
                "stale_sections": dict(_PAGED_RUN.get("stale") or {}),
                "soft_budget_sec": RENDER_SOFT_BUDGET_SEC,
            }
    result.update({
        "started_at_utc": datetime.fromtimestamp(started_at, timezone.utc)
        .isoformat().replace("+00:00", "Z"),
        "finished_at_utc": _now().isoformat().replace("+00:00", "Z"),
        "compute_status": status,
    })
    if detail:
        result["compute_detail"] = " ".join(detail.split())[:240]
    return result


def reinflate(target: Path, renderer: Any | None = None) -> str:
    """Hot update: the template on disk around the last full build's payload.

    User ruling, 2026-09-16: 前端改为热更新.  The page is data and template
    in one file, and the data takes twenty minutes to build, so a change to
    a section's HTML used to wait for the next full render to be seen.  The
    template alone draws in a second.  A launchd watch on this file runs
    this on every save, and every full render ends with it too, so the page
    on disk always carries the newest template around the newest payload.

    A section that needs a payload field the last build did not have draws
    its empty state until the next full render supplies it.
    """

    sidecar = _payload_sidecar(target)
    loaded_from_sidecar = False
    blob: dict[str, Any] = {}
    try:
        blob = json.loads(sidecar.read_text(encoding="utf-8"))
        payload = blob["payload"]
        payload_started = float(blob["build_started_at"])
        loaded_from_sidecar = True
    except (OSError, ValueError, KeyError, TypeError):
        # No saved payload yet -- the page was drawn before builds kept one.
        # The page carries its own, verbatim, so read it back out.
        recovered = _payload_in_page(target)
        if recovered is None:
            return f"{target}: skipped, no saved payload at {sidecar.name}"
        payload, payload_started = recovered
    if _newer_payload_landed(target, payload_started):
        return f"{target}: skipped, the page carries newer data than {sidecar.name}"
    is_live_board = "expansion_temp_monitor" in payload
    if not is_live_board:
        try:
            is_live_board = target.resolve() == (ROOT / "tmp" / "cal_dashboard.html").resolve()
        except OSError:
            is_live_board = False
    if is_live_board:
        payload["expansion_temp_monitor"] = collect_expansion_temp_monitor()
        if isinstance(payload.get("mos_bayes"), dict):
            try:
                from bayes_basket_target import mos_bayes_runtime as _mbr_reinf  # noqa: PLC0415
                payload["mos_bayes"] = dict(
                    payload["mos_bayes"],
                    seb=_collect_seb_bayes_whitebox(_mbr_reinf.load_config()),
                )
            except Exception:  # noqa: BLE001
                pass
    now = time.time()
    render = renderer or _renderer_on_disk()
    html = render(payload, started_at=now, payload_started_at=payload_started)
    error = _inline_script_error(html)
    if error is not None:
        return f"{target}: skipped, the template does not parse -- {error}"
    _atomic_write(target, html)
    if is_live_board and loaded_from_sidecar and isinstance(blob, dict):
        blob["payload"] = payload
        blob["sidecar_stamp"] = now
        _atomic_write(sidecar, json.dumps(blob, ensure_ascii=False))
    _atomic_write(
        _version_sidecar(target),
        f'window.__BOARD_VERSION__ = "{now:.3f}";\n',
    )
    return str(target)


def serve(db: Path, port: int) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/api"):
                body = json.dumps(
                    build_payload(db), ensure_ascii=False
                ).encode()
                content_type = "application/json; charset=utf-8"
            else:
                body = render_html(build_payload(db)).encode()
                content_type = "text/html; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"系统健康看板: http://127.0.0.1:{port}/  (Ctrl-C 停止)")
    server.serve_forever()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--html-out", type=Path)
    parser.add_argument(
        "--reinflate",
        type=Path,
        help=(
            "hot update: redraw this page with the template on disk around"
            " the payload its last full render saved, in seconds"
        ),
    )
    parser.add_argument(
        "--compute-pages",
        action="store_true",
        help=(
            "the backend compute run: read the SSOT, keep every section's"
            " value, draw nothing (the page render reads only what it kept)"
        ),
    )
    parser.add_argument(
        "--refresh-research",
        action="store_true",
        help=(
            "compute the one most overdue heavy section and keep its page"
            " (the research render, on its own launchd clock)"
        ),
    )
    parser.add_argument(
        "--research-due",
        action="store_true",
        help="print how many sections a research run would compute now (reads no SSOT)",
    )
    parser.add_argument(
        "--refresh-health",
        action="store_true",
        help=(
            "recompute the system-health page's cheap every-run sections and"
            " keep them (the health refresh, on its own five-minute clock)"
        ),
    )
    parser.add_argument(
        "--research-section",
        help="(internal) compute this one research section in its own process",
    )
    parser.add_argument("--research-gap-wait-left", type=float)
    parser.add_argument(
        "--no-section-cache",
        action="store_true",
        help=(
            "recompute every section against this instant instead of"
            " reusing the slow-moving ones from data/dashboard_section_cache"
        ),
    )
    args = parser.parse_args()
    global SECTION_CACHE_ENABLED, PAGED_RENDER, PAGE_READ_ONLY
    SECTION_CACHE_ENABLED = not args.no_section_cache
    # The backend compute run on its timer is the paged build; the page
    # render draws from what it kept and reads no SSOT (user ruling
    # 2026-10-15); a hand-run --json or the server keeps the one-pass build.
    PAGED_RENDER = bool(args.compute_pages) and SECTION_CACHE_ENABLED
    PAGE_READ_ONLY = bool(args.html_out) and SECTION_CACHE_ENABLED
    if args.reinflate:
        print(reinflate(args.reinflate, renderer=render_html))
        return 0
    if args.research_due:
        print(research_has_work())
        return 0
    database = args.db.expanduser().resolve(strict=True)
    if args.research_section:
        return research_section_child(
            database, args.research_section, args.research_gap_wait_left,
        )
    if args.refresh_research:
        print(refresh_research_section(database))
        return 0
    if args.refresh_health:
        print(refresh_health_sections(database))
        return 0
    if args.compute_pages:
        started_at = time.time()
        try:
            payload = build_payload(database)
        except RenderYielded as yielded:
            summary = _compute_run_summary(
                started_at, status="yielded", detail=str(yielded),
            )
            _save_closed_readings(COMPUTE_RUN_FILE, summary)
            _save_every_run_costs()
            _PAGED_RUN.clear()
            print(f"compute yielded to the writer ({yielded}); kept what it read")
            return 0
        except Exception as exc:  # noqa: BLE001 -- record, then preserve failure
            summary = _compute_run_summary(
                started_at, status="failed", detail=f"{type(exc).__name__}: {exc}",
            )
            _save_closed_readings(COMPUTE_RUN_FILE, summary)
            _PAGED_RUN.clear()
            raise
        summary = _compute_run_summary(
            started_at, render=dict(payload.get("render") or {}), status="completed",
        )
        _save_closed_readings(COMPUTE_RUN_FILE, summary)
        print(f"computed in {summary.get('build_sec')}s")
        return 0
    if args.json:
        print(json.dumps(
            build_payload(database), ensure_ascii=False, sort_keys=True
        ))
        return 0
    if args.html_out:
        # Build the payload, keep it, then draw the page with the template
        # as it is on disk NOW (user ruling 2026-09-16, hot update).  A build
        # takes twenty minutes and an edit landing inside them used to be
        # thrown away or to throw this build away (see
        # ``_newer_payload_landed``); drawing at the end with the current
        # template means neither happens, and the payload stays behind for
        # the watch to redraw on the next save.
        started_at = time.time()
        try:
            payload = build_payload(database)
        except RenderYielded as yielded:
            print(
                f"render yielded to the writer ({yielded}); the page keeps"
                " the previous render"
            )
            return 0
        target = args.html_out
        if not _save_payload(target, payload, started_at):
            print(
                f"{target}: skipped, a newer build's payload landed while "
                "this one was building"
            )
            return 0
        print(reinflate(target))
        return 0
    serve(database, args.port)
    return 0


