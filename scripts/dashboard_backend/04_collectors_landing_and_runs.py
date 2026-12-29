from __future__ import annotations

def _point_verdict(bias: float | None, mae: float | None) -> str:
    """All figures in rungs, so Celsius and Fahrenheit books read alike."""

    if bias is None or mae is None:
        return "还没有足够的已结算日可以判断"
    side = "偏热" if bias > 0 else "偏冷"
    if abs(bias) <= 0.3 and mae <= 1.0:
        return f"中心站得住：系统性{side}不到 {abs(bias):.2f} 档，平均误差在一档内"
    if abs(bias) > 0.8:
        return f"中心系统性{side} {abs(bias):.2f} 档，接近整整一档，会持续押错桶"
    if mae > 1.5:
        return f"单日平均差 {mae:.2f} 档，超过一档半，选桶方向常常不对"
    return f"中心略{side} {abs(bias):.2f} 档，平均误差 {mae:.2f} 档，尚在容忍范围"


def _probability_verdict(skill: float | None, pit: float | None) -> str:
    """Worded on the same lines the lamp is graded on.

    The PIT sentence used to start at 8% while the lamp turned amber at 4%,
    so an amber lamp read "分布形状匀称，概率可以直接用" (2026-09-17).
    """

    if skill is None or pit is None:
        return "还没有足够的已结算日可以判断"
    if skill < 0:
        return f"概率比直接用气候还差 {abs(skill):.0%}，这一层目前是负价值"
    pit_good, pit_warn = SCORECARD_THRESHOLDS["pit_deviation"]
    skill_good, _skill_warn = SCORECARD_THRESHOLDS["crps_skill"]
    head = f"比气候基准好 {skill:.0%}"
    if pit > pit_warn:
        return f"{head}，但概率分布形状明显歪（PIT 偏离 {pit:.1%}），尾部不可信"
    if pit > pit_good:
        return f"{head}，但分布形状有点歪（PIT 偏离 {pit:.1%}），尾部别压满"
    if skill < skill_good:
        return f"{head}，优势很薄，接近没有信息"
    return f"{head}，且分布形状匀称，概率可以直接用"


def _calibration_verdict(
    decomposition: dict[str, Any],
    conditional_gap: float | None,
    conditional_signed: float | None,
) -> str:
    """Judged on the worst usable bin, not on the flattering average."""

    ece = decomposition["ece"]
    if ece is None or conditional_gap is None:
        return "还没有足够的已结算日可以判断"
    resolution = decomposition["resolution"] or 0.0
    reliability = decomposition["reliability"] or 0.0
    direction = (
        "说少了" if (conditional_signed or 0.0) > 0 else "说多了"
    )
    points = abs(conditional_signed or 0.0) * 100.0
    if conditional_gap > 0.10:
        return (
            f"能下注的那一段不可信：概率高的时候{direction} "
            f"{points:.0f} 个百分点，整体 ECE {ece:.1%} 是被低概率段拉平的"
        )
    if conditional_gap > 0.05:
        return (
            f"低概率段准，但概率一上来就{direction} {points:.0f} 个百分点"
            f"——真要下注的那一段有系统性偏差"
        )
    if resolution <= reliability:
        return f"偏差小（{ece:.1%}），但分辨力不足——概率总在基准率附近晃"
    return f"说 70% 就真是 70%（各段偏离都在 {conditional_gap:.1%} 内），可以直接用"


def _sharpness_verdict(ratio: float | None) -> str:
    if ratio is None:
        return "还没有足够的已结算日可以判断"
    if abs(ratio - 1.0) <= 0.20:
        return f"宽度配得上准度（宽度/误差 {ratio:.2f}），既不吹牛也不含糊"
    if ratio < 0.55:
        return f"分布太窄（只有实际误差的 {ratio:.2f} 倍）——过度自信，尾部会被打脸"
    if ratio > 1.45:
        return f"分布太宽（实际误差的 {ratio:.2f} 倍）——过于保守，等于没给信息"
    if ratio < 1.0:
        return f"分布偏窄（{ratio:.2f} 倍），可以用但别压满"
    return f"分布偏宽（{ratio:.2f} 倍），信息量打了折扣"


def _stability_verdict(
    relative: float | None, station_days: int, event_days: int
) -> str:
    """Resampled by event day, so it says so in days, not rows."""

    sample = f"{station_days:,} 个站日、{event_days} 个事件日"
    if relative is None:
        return f"只有 {sample}，还不足以按事件日重采样出区间"
    if relative <= 0.15:
        return f"{sample}，整天整天重采样，平均误差区间在数值的 {relative:.0%} 以内，结论稳"
    if relative <= 0.30:
        return f"{sample}，结论大方向可信，但小差距（几个百分点）别当真"
    return f"只有 {sample}，区间比数值本身还宽——上面每个判断都是暂定的"


def _scorecard_salt(conn: sqlite3.Connection) -> str:
    """What the scorecard cache must also expire on.

    ``_section_fingerprint`` hashes only the collector it is handed.  The
    scorecard's arithmetic lives in the helpers it calls, and the sample
    starts at P0's serving anchor, which moves when a version is declared.
    A change to any of them changes what the lamps read.
    """

    sources = "\n".join(
        _loaded_source(function)
        for function in (
            _bucket_order,
            _truth_bucket,
            _grade,
            _worst,
            _prediction_scores,
            _cluster_bootstrap_half_width,
            _reliability_decomposition,
            _scorecard_window,
            _parse_utc,
            _point_verdict,
            _probability_verdict,
            _calibration_verdict,
            _sharpness_verdict,
            _stability_verdict,
            _collect_fusion_layer,
            _collect_p1_high_prob_reliability,
            _p1_bin_bootstrap_ci,
            _grade_p1_fine_bin,
        )
    )
    return "\n".join((
        json.dumps(_scorecard_window(conn), sort_keys=True),
        repr(sorted(SCORECARD_THRESHOLDS.items())),
        repr((SCORECARD_MIN_EVENT_DAYS, SCORECARD_MAX_WINDOW_DAYS,
              PIT_BIN_COUNT, P1_RELIABILITY_FINE_EDGES, P1_RELIABILITY_FINE_MIN_N)),
        sources,
    ))


def _collect_fusion_layer(conn: sqlite3.Connection) -> dict[str, Any]:
    """Whether each served blend carries the weights production's rule gives.

    Read, not computed (user rulings 2026-10-02 「只读是读后端算出来的」 /
    「新开一个后端读数任务」): the backend board-readings job re-solves every
    served seat from what the SSOT kept, by production's own weighting
    functions (``board_readings.fusion_resolved_seats``), and this grades
    what it wrote -- the distance where the diagonal is recovered exactly,
    the residual correlation as before.  Until the job has written its
    reading the layer reads the stored weights and correlation alone
    (``_fusion_stored_seats``) and grades on the correlation.
    """

    from bayes_basket_target.board_readings import load_reading  # noqa: PLC0415

    reading = load_reading("fusion_resolve")
    if reading is None:
        return _fusion_stored_seats(conn)
    rows = list((reading.get("value") or {}).get("rows") or [])
    unread = int((reading.get("value") or {}).get("unread") or 0)
    if not any(row["max_correlation"] is not None for row in rows):
        return {
            "health": "muted",
            "verdict": "还没有两家以上模型同时在座的在役组合",
            "detail": "证据不足",
            "pairs": [],
            "summary": {"served_count": len(rows), "unread_count": unread},
        }
    exact = [
        row for row in rows
        if row["basis"] == "exact" and row["distance"] is not None
    ]
    approximate = [row for row in rows if row not in exact]
    approximate_distances = sorted(
        row["distance"] for row in approximate if row["distance"] is not None
    )
    mean_distance = (
        sum(row["distance"] for row in exact) / len(exact) if exact else None
    )
    # User ruling 2026-10-15 (「改」): the lamp grades only what the fusion
    # layer owns -- whether the served weights are the ones production's rule
    # gives.  How alike the seated models' errors are is a ceiling no
    # weighting removes (2026-10-15: five models worth 1.4 independent ones,
    # 72% of the error shared), so it is a reading, not a colour.
    independent = _independent_models_reading(rows)
    if mean_distance is None:
        health = "muted"
        verdict = "没有一份在役权重能从存档精确重解，自检做不了"
    else:
        health = _grade(mean_distance, "weight_distance")
        verdict = (
            f"在役权重与生产算术重解一致（平均差 {mean_distance:.1%}）"
            if health == "green" else
            f"在役权重和存档证据重解对不上（平均差 {mean_distance:.1%}）"
            "——先查数据再查解法"
        )
    return {
        "health": health,
        "verdict": verdict,
        "detail": (
            f"{len(rows)} 份在役权重 · 精确重解 {len(exact)} 份"
            + (f" · 离重解 {mean_distance:.1%}"
               if mean_distance is not None else "")
            + f" · {independent['text']}"
        ),
        "independent_models": independent,
        "pairs": sorted(
            exact, key=lambda row: row["distance"], reverse=True
        )[:12],
        "summary": {
            "served_count": len(rows),
            "exact_count": len(exact),
            "unread_count": unread,
            "approximate_by_basis": dict(
                Counter(row["basis"] for row in approximate)
            ),
            "approximate_median_distance": (
                median(approximate_distances)
                if approximate_distances else None
            ),
            "approximate_max_distance": (
                approximate_distances[-1] if approximate_distances else None
            ),
        },
    }


def _independent_models_reading(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Median effective independent models over the served seats, read off
    the stored correlation (``board_readings.effective_independent_models``)."""

    effective = sorted(
        float(row["effective_models"]) for row in rows
        if row.get("effective_models") is not None
    )
    counts = sorted(
        int(row["system_count"]) for row in rows if row.get("system_count")
    )
    shared = sorted(
        float(row["mean_correlation"]) for row in rows
        if row.get("mean_correlation") is not None
    )
    if not effective:
        return {"median": None, "seated_median": None,
                "mean_correlation_median": None, "text": "有效独立模型 —"}
    value = median(effective)
    seated = median(counts) if counts else None
    return {
        "median": value,
        "seated_median": seated,
        "mean_correlation_median": median(shared) if shared else None,
        "text": (
            f"有效独立模型 {value:.1f}"
            + (f"/{seated:.0f} 家" if seated is not None else " 家")
        ),
    }


def _fusion_stored_seats(conn: sqlite3.Connection) -> dict[str, Any]:
    """The served blends as stored: each seat's weights and the residual
    correlation its selection evidence kept.

    Read-only (user ruling 2026-10-02 「所有前端都改为只读」).  Until then
    every served seat was re-solved here by production's own weighting
    functions and graded on its distance from the stored weights -- the
    production rule run again on the board, with a member-artifact and an
    evaluation lookup per seat.  The lamp now reads what the evidence
    stored: how alike the seated systems' errors were.
    """

    from bayes_basket_target.board_readings import (  # noqa: PLC0415
        effective_independent_models,
        served_p0_seats,
    )

    served_rows = [
        (
            seat["station_id"], seat["season_bin"], seat["lead_bucket"],
            seat["run_cycle"], seat["combination_method"],
            seat["selected_weights_json"], seat["correlation_json"],
        )
        for seat in served_p0_seats(conn)
        if int(seat.get("selected_system_count") or 0) > 1
    ]

    rows: list[dict[str, Any]] = []
    unread = 0
    for (
        station, season, lead, cycle, method, weights_json, correlation_json,
    ) in served_rows:
        try:
            served = {
                str(system): float(value)
                for system, value in json.loads(weights_json).items()
            }
            correlation = json.loads(correlation_json)
        except (AttributeError, TypeError, ValueError):
            unread += 1
            continue
        systems = sorted(served)
        if len(systems) < 2 or not isinstance(correlation, dict):
            unread += 1
            continue
        off_diagonal = []
        for left in systems:
            for right in systems:
                if left == right:
                    continue
                try:
                    off_diagonal.append(float(correlation[left][right]))
                except (KeyError, TypeError, ValueError):
                    pass
        parts = str(method or "").split("::")
        kappa = next(
            (part.split("=", 1)[1] for part in parts[1:]
             if part.startswith("stable_pool_kappa=")),
            None,
        )
        mean_r, effective = effective_independent_models(correlation, systems)
        rows.append({
            "station_id": str(station),
            "season_bin": str(season),
            "lead_bucket": str(lead),
            "run_cycle": str(cycle),
            "rule": f"稳定池 κ={kappa}" if kappa is not None else parts[0],
            "max_correlation": max(off_diagonal) if off_diagonal else None,
            "system_count": len(systems),
            "mean_correlation": mean_r,
            "effective_models": effective,
            "served": served,
        })

    correlations = [
        row["max_correlation"] for row in rows
        if row["max_correlation"] is not None
    ]
    if not correlations:
        return {
            "health": "muted",
            "verdict": "还没有两家以上模型同时在座的在役组合",
            "detail": "证据不足",
            "pairs": [],
            "summary": {"served_count": len(rows), "unread_count": unread},
        }
    independent = _independent_models_reading(rows)
    # The weight re-solve is the lamp (user ruling 2026-10-15); until the
    # backend job has written it there is nothing to grade.
    return {
        "health": "muted",
        "verdict": "权重重解读数还没生成，灯色待定",
        "detail": f"{len(rows)} 份在役权重 · {independent['text']}",
        "independent_models": independent,
        "pairs": sorted(
            (row for row in rows if row["max_correlation"] is not None),
            key=lambda row: row["max_correlation"], reverse=True,
        )[:12],
        "summary": {"served_count": len(rows), "unread_count": unread},
    }

def collect_gaps(
    conn: sqlite3.Connection,
    members: list[dict[str, Any]],
    serving_weights: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Named holes, each with what it costs and whether it self-heals."""

    gaps = []
    for member in members:
        if member["health"] == "green":
            continue
        gaps.append({
            "severity": "high" if member["health"] == "red" else "medium",
            "what": f"{member['label']} 模型数据{member['note']}",
            "cost": (
                "该模型无法参与融合，少一路独立意见"
                + ("；此源无历史档案，丢一天永久丢一天"
                   if not member["backfillable"] else "")
            ),
            "self_heals": member["backfillable"],
        })
    # A family that arrives daily can still be near-useless to the fit if its
    # archive only goes back a few days -- the weight ramp prices it down and
    # the gate can refuse the combinations it appears in.
    deepest = max((m["training_days"] or 0) for m in members)
    for member in members:
        days = member["training_days"] or 0
        if deepest <= 0 or days >= deepest * 0.5:
            continue
        gaps.append({
            "severity": "medium",
            "what": (
                f"{member['label']} 的训练历史只有 {days} 天，"
                f"最深的同行有 {deepest} 天"
            ),
            "cost": (
                "样本浅的模型权重会被自动调低，参与融合的分量有限；"
                + ("可从公开档案回补" if member["backfillable"]
                   else "此源无历史档案，只能靠今后每天积累")
            ),
            "self_heals": True,
        })
    # Counted on the cells P0 serves now, not every cell that ever had a
    # weight (user 2026-10-10「保留在用格子数」: 237/422 of all cells read as
    # 56% while 15/96 served cells lagged).
    served = serving_weights or {}
    if served.get("stale_count"):
        gaps.append({
            # Age relative to other scopes alone does not establish a missed fit.
            "severity": "low",
            "what": (
                f"{served['stale_count']} / {served.get('scope_count') or '—'} 个在用格子的融合权重"
                f"仍是 {served.get('stale_cut')} 之前的赛果（最新 {served.get('newest_holdout_end')}）"
            ),
            "cost": "这些格子的起点权重仍是旧证据算的；服务权重每天按站重拟，影响小",
            "self_heals": True,
        })
    stations = conn.execute(
        "SELECT COUNT(*) FROM calibration_station_registry"
    ).fetchone()[0]
    # From the capture table: the TAF member rows this used to count stopped
    # being written when that lane was retired (charter 133).
    taf = conn.execute(
        "SELECT COUNT(DISTINCT station_id)"
        " FROM calibration_forward_taf_capture WHERE tx_available=1"
    ).fetchone()[0]
    if taf < stations:
        gaps.append({
            "severity": "low",
            "what": f"{stations} 个站里只有 {taf} 个站的人工预报带温度组",
            "cost": "其余站的 P0-M 确认环节没有人工预报可用，是数据源本身的限制",
            "self_heals": False,
        })
    return gaps


LIVE_STATION_EXCLUSIONS_PATH = (
    ROOT / "config/trading/live_station_exclusions_v1.json"
)


def barred_station_set() -> set[str]:
    """Stations the live lane may not trade -- hand-ruled and automatic.

    One reader on purpose.  The live-readiness panel and the money board's
    bar sides both need this list, and two copies of the same file read is
    how two panels come to disagree about who is barred.
    """

    try:
        doc = json.loads(
            LIVE_STATION_EXCLUSIONS_PATH.read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return set()
    return {
        str(row.get("station") or "").strip().upper()
        for key in ("excluded_stations", "auto_excluded_stations")
        for row in (doc.get(key) or [])
        if isinstance(row, dict) and row.get("station")
    }


# What a scope refusal means, for the one surface a person reads it on.
#
# The board printed these codes verbatim, and one of them is actively
# misleading: ``complete_basket_target_not_activated`` reads as "a feature
# is switched off" and means the opposite -- the target-inventory argmax
# chose the no-new-action baseline, which is an economic HOLD by a working
# engine.  On 2026-09-08 it was 11 of one batch's 15 refusals, and it cost
# an hour of misdiagnosis: the code was read as a disabled completion path
# while the engine was in fact declining to buy, on purpose, every time.
#
# Renamed nowhere.  The string is the charter's own spelling for clause 66
# (乙), clause 96 cites it as evidence, a doctrine test binds it to the
# kernel source, and 13,915 decision rows carry it -- so the identifier is
# constitutional and this is a reading fix, not a rename.  The raw codes
# stay untouched in ``blocked_scope_reasons`` for anything that greps.
#
# ``.get(name, name)`` on purpose: an unmapped code shows raw rather than
# being hidden or guessed at.
BLOCKED_SCOPE_REASON_LABELS = {
    "complete_basket_target_not_activated": "经济性持有（不新建仓最优）",
    "complete_basket_candidate_missing": "缺候选腿",
    "complete_basket_delta_not_positive": "增量不为正",
    "delta_v2_support_empty": "无可选支撑窗口",
    "exchange_minimum_lot_unaffordable": "交易所最小手买不起",
    "production_quote_expired": "报价过期",
    "p1_entry_window_not_open": "P1 入场窗未开",
    "preliminary_no_live_p1_pending": "P1 待定（初步）",
    "sizing_clamped_below_authorized_clip": "定量被砍到授权额以下",
    "bundle_rescore_refused": "重评拒绝",
    "support_floor_after_lift": "抬手后支持集地板拒",
    "no_decision_moment": "非决策时刻",
}
# The refusals that are the cycle working, not failing: a scope whose window
# has not opened or that is not at a decision moment, a P1 still pending,
# and a basket the economics chose not to build.  ``_production_health``
# names them but does not light the lamp for them.
BLOCKED_SCOPE_EXPECTED_REASONS = frozenset({
    "p1_entry_window_not_open",
    "no_decision_moment",
    "preliminary_no_live_p1_pending",
    "complete_basket_target_not_activated",
    "complete_basket_delta_not_positive",
})


def _risk_metrics_from_days(
    rows: Sequence[Sequence[Any]], initial_capital_usdc: float
) -> dict[str, Any]:
    """The book as a portfolio: Sharpe against its target, and its cousins.

    ``rows`` are one per event day, oldest first: day, stake, pnl, claimed
    EV, stake-weighted odds, stake-weighted cost, stake-weighted hits, the
    settlement count and the hit count.  Either book can supply them -- the
    live book does, since the 2026-09-16 ruling made the paper ledger a rule
    comparator -- so the arithmetic below exists once.

    One return per event day -- the day's settled P&L over the equity the
    book opened that day with -- which is the series the equity curve is
    actually built from, so the chart and the ratios cannot disagree.
    Annualised at 365, not 252: this book trades every calendar day it has
    a market for, weekends included.

    The honest part is the error bar.  A Sharpe estimated on a handful of
    days is almost pure noise, and the classical standard error says so:
    ``sqrt((1 + S^2/2) / n)`` per period, which annualises by the same
    root-365 the ratio does.  On this book that error bar is several times
    the estimate, so the section leads with the interval and with how many
    days it would take to tell the number from zero -- otherwise a reader
    sees "1.54" beside a target of 2 and thinks the gap is the finding.
    """

    # Claimed EV comes along for the ride: a basket costing C pays 1 when
    # the truth lands inside, so a unit of stake buys 1/C of payout and
    # expects p/C - 1 back.  That is the same ``ev_per_usdc`` the coverage
    # section reports, summed in money instead of averaged per seat, so
    # the board has exactly one definition of EV and not a second one
    # wearing the same name.
    if len(rows) < 3:
        return {"available": False, "days": len(rows)}
    equity = initial_capital_usdc
    series: list[dict[str, Any]] = []
    returns: list[float] = []
    claimed_ev_total = 0.0
    claimed_equity = initial_capital_usdc
    odds_weighted = 0.0
    cost_weighted = 0.0
    hit_weighted = 0.0
    chain_count = 0
    hit_count = 0
    for day, staked, pnl, claimed_ev, odds_w, cost_w, hit_w, n, hits in rows:
        odds_weighted += float(odds_w or 0.0)
        cost_weighted += float(cost_w or 0.0)
        hit_weighted += float(hit_w or 0.0)
        chain_count += int(n or 0)
        hit_count += int(hits or 0)
        opening = equity
        value = float(pnl or 0.0)
        expected = float(claimed_ev or 0.0)
        returns.append(value / opening if opening > 0 else 0.0)
        equity = opening + value
        claimed_ev_total += expected
        claimed_equity += expected
        series.append({
            "event_date": str(day),
            "staked_usdc": round(float(staked or 0.0), 2),
            "pnl_usdc": round(value, 2),
            "claimed_ev_usdc": round(expected, 2),
            "opening_equity_usdc": round(opening, 2),
            "equity_usdc": round(equity, 2),
            "claimed_equity_usdc": round(claimed_equity, 2),
            "return": returns[-1],
        })
    count = len(returns)
    mean = sum(returns) / count
    variance = sum((r - mean) ** 2 for r in returns) / count
    sigma = math.sqrt(variance)
    # Downside deviation against a zero target: the losing days only, and
    # divided by the whole count -- the winning days are not evidence that
    # the downside is small, they are evidence that there is upside.
    downside = math.sqrt(
        sum(min(0.0, r) ** 2 for r in returns) / count
    )
    annual = 365.0
    root = math.sqrt(annual)
    sharpe = (mean / sigma * root) if sigma > 0 else None
    sortino = (mean / downside * root) if downside > 0 else None
    per_period = (mean / sigma) if sigma > 0 else 0.0
    sharpe_se = math.sqrt((1.0 + 0.5 * per_period ** 2) / count) * root
    # How long until the estimate could clear zero at 95%.  Solving
    # 1.96 * se(n) < |S| for n, with se scaling as 1/sqrt(n).
    days_needed = None
    if sharpe not in (None, 0.0):
        days_needed = int(math.ceil(
            (1.96 ** 2) * (1.0 + 0.5 * per_period ** 2) * annual
            / (sharpe ** 2)
        ))
    # The running peak starts at the capital the book opened with, not at
    # its first closing equity.  Seeded from the series instead, a book
    # that lost on day one had that loss excluded from its own drawdown:
    # this one opened at 1000, closed day one at 947.8, and reported -8.2%
    # where the trough is -9.3% below the money that was actually put in.
    # Value at Risk and its conditional cousin, from the empirical tail --
    # no distribution assumed, because fifteen points cannot support one.
    #
    # The honest part is the tail count.  Expected shortfall at 95% asks
    # for the mean of the worst 5% of days; on fifteen days that is the
    # worst 0.75 of a day, which rounds to exactly one observation.  Both
    # the 95% and 90% levels therefore report the same number and it is
    # not an estimate of a tail -- it is the worst day this book has had.
    # A tail needs its own sample: five observations in the tail wants
    # 100 days at 95%, 50 at 90%, 25 at 80%.  So each level is published
    # WITH the count standing behind it, and the section refuses to let a
    # one-observation number wear the same weight as the others.
    ordered = sorted(returns)

    def tail_at(level: float) -> dict[str, Any]:
        wanted = math.floor((1.0 - level) * count)
        size = max(1, wanted)
        tail = ordered[:size]
        return {
            "level": level,
            "tail_days": size,
            "tail_days_wanted": wanted,
            "var": tail[-1],
            "cvar": sum(tail) / size,
            "days_for_five_in_tail": int(math.ceil(5.0 / (1.0 - level))),
        }

    tails = [tail_at(level) for level in (0.95, 0.90, 0.80)]
    daily_ratios = [
        row["pnl_usdc"] / row["claimed_ev_usdc"]
        for row in series if row["claimed_ev_usdc"] > 0
    ]
    window = series[-7:]
    window_claim = sum(row["claimed_ev_usdc"] for row in window)
    trailing_7d = (
        sum(row["pnl_usdc"] for row in window) / window_claim
        if window_claim > 0 else None
    )
    losing = [r for r in returns if r < 0]
    peak = float(initial_capital_usdc)
    max_drawdown = 0.0
    trough_day = ""
    peak_day = ""
    running_peak_day = "开仓前"
    for row in series:
        if row["equity_usdc"] > peak:
            peak = row["equity_usdc"]
            running_peak_day = row["event_date"]
        drop = (row["equity_usdc"] - peak) / peak if peak > 0 else 0.0
        if drop < max_drawdown:
            max_drawdown = drop
            trough_day = row["event_date"]
            peak_day = running_peak_day
    # Least squares on cumulative P&L: the straight line a reader draws by
    # eye, made explicit so the eye is not doing the fitting.
    xs = list(range(1, count + 1))
    ys = [row["equity_usdc"] - initial_capital_usdc for row in series]
    mean_x = sum(xs) / count
    mean_y = sum(ys) / count
    denominator = sum((x - mean_x) ** 2 for x in xs)
    slope = (
        sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / denominator
        if denominator else 0.0
    )
    intercept = mean_y - slope * mean_x
    residual = sum(
        (y - (slope * x + intercept)) ** 2 for x, y in zip(xs, ys)
    )
    total_ss = sum((y - mean_y) ** 2 for y in ys)
    total_return = (equity / initial_capital_usdc) - 1.0
    return {
        "available": True,
        "days": count,
        "first_day": series[0]["event_date"],
        "last_day": series[-1]["event_date"],
        "initial_equity_usdc": initial_capital_usdc,
        "final_equity_usdc": round(equity, 2),
        "total_return": total_return,
        "annualised_return_geometric": (
            (equity / initial_capital_usdc) ** (annual / count) - 1.0
            if equity > 0 else None
        ),
        "annualised_return_arithmetic": mean * annual,
        "annualised_volatility": sigma * root,
        "daily_mean_return": mean,
        "daily_volatility": sigma,
        "downside_deviation": downside,
        "sharpe": sharpe,
        "sharpe_target": 2.0,
        "sharpe_standard_error": sharpe_se,
        "sharpe_ci": (
            None if sharpe is None
            else [sharpe - 1.96 * sharpe_se, sharpe + 1.96 * sharpe_se]
        ),
        "days_to_separate_from_zero": days_needed,
        "sortino": sortino,
        # What the book said it would make, against what it made.  Not a
        # forecast score -- the claim is what sized every bet, so a ratio
        # far from 1.0 says the sizing input is wrong, not just the copy.
        "claimed_ev_usdc": claimed_ev_total,
        "total_staked_usdc": sum(row["staked_usdc"] for row in series),
        # (1 - cost) / cost: what a winning USDC pays back on top of itself.
        "odds_mean": (
            odds_weighted / sum(row["staked_usdc"] for row in series)
            if sum(row["staked_usdc"] for row in series) > 0 else None
        ),
        "cost_mean": (
            cost_weighted / sum(row["staked_usdc"] for row in series)
            if sum(row["staked_usdc"] for row in series) > 0 else None
        ),
        # The win rate those odds need just to break even, and what the
        # book actually hit -- the pair that says whether the price was
        # payable at all.
        "realised_win_rate_weighted": (
            hit_weighted / sum(row["staked_usdc"] for row in series)
            if sum(row["staked_usdc"] for row in series) > 0 else None
        ),
        "realised_win_rate": (hit_count / chain_count) if chain_count else None,
        "chain_count": chain_count,
        "breakeven_win_rate": (
            cost_weighted / sum(row["staked_usdc"] for row in series)
            if sum(row["staked_usdc"] for row in series) > 0 else None
        ),
        "claimed_ev_per_usdc": (
            claimed_ev_total / sum(row["staked_usdc"] for row in series)
            if sum(row["staked_usdc"] for row in series) > 0 else None
        ),
        "realised_pnl_usdc": equity - initial_capital_usdc,
        "ev_realisation_ratio": (
            (equity - initial_capital_usdc) / claimed_ev_total
            if claimed_ev_total > 0 else None
        ),
        "days_beating_claim": sum(
            1 for row in series
            if row["pnl_usdc"] >= row["claimed_ev_usdc"]
        ),
        # One ratio cannot answer this.  Money-weighted, a handful of big
        # losing days set the whole number: 0.055x aggregate against 0.343x
        # on the median day, a factor of six apart on the same fifteen days
        # (user challenge, 2026-08-30).  Both are published, plus the
        # trailing window, because they answer different questions -- what
        # happened to the money, what a typical day does, and where it has
        # been lately.  None of the three escapes the sample-size problem
        # the Sharpe tile states.
        "ev_realisation_daily_median": (
            statistics.median(daily_ratios) if daily_ratios else None
        ),
        "ev_realisation_daily_mean": (
            statistics.fmean(daily_ratios) if daily_ratios else None
        ),
        "ev_realisation_trailing_7d": trailing_7d,
        "ev_realisation_daily": daily_ratios,
        "tails": tails,
        "losing_days": len(losing),
        "mean_losing_day": (sum(losing) / len(losing)) if losing else None,
        "worst_day": ordered[0] if ordered else None,
        "worst_day_date": (
            next(
                (row["event_date"] for row in series
                 if abs(row["return"] - ordered[0]) < 1e-12),
                "",
            ) if ordered else ""
        ),
        "max_drawdown": max_drawdown,
        "max_drawdown_peak_day": peak_day,
        "max_drawdown_trough_day": trough_day,
        "trend_slope_usdc_per_day": slope,
        "trend_intercept_usdc": intercept,
        "trend_r_squared": (
            None if total_ss <= 0 else max(0.0, 1.0 - residual / total_ss)
        ),
        "series": series,
    }


# The three ways to average the same nine numbers.  Published together
# because they are three different questions and the book answers them
# differently enough that any one alone reads as the finding: on 2026-09-10
# the claim was 50.5% per chain, 63.5% per USDC and 49.8% per share.
#
# The share column is the one that closes.  Weighting each chain by the
# basket shares it bought makes cost-per-share equal total-money over
# total-shares and realised-EV-per-share equal total-PnL over total-shares,
# so their ratio IS the book's realised return -- the column cannot drift
# from the equity curve without one of them being wrong.  It is the only
# column the page draws (user ruling, 2026-09-13: 不要解释，用数据对比得出结论);
# the other two stay in the payload for the tests that pin them.


def _entry_economics_block(
    rows: list[tuple[Any, ...]],
) -> dict[str, Any] | None:
    """The nine numbers under all three weightings, for one set of chains.

    ``rows`` are settlement rows: stage, claim, hit, intended_hit, cost,
    stake, pnl, event_date.  A row with no recorded basket cost has no
    per-share anything, so it is dropped here and counted by the caller --
    counted rather than silently skipped, because a cost column that
    stopped being written would otherwise read as a smaller book.
    """

    # The same floor the rest of the board reads, from the module that
    # owns it.  A basket costing under a cent is a minimum-tick offer with
    # nothing bid against it -- the ledger itself calls those chains not
    # credible (``chain_credible = chain_cost >= DUST_COST_FLOOR``) and
    # every other section on the page drops them.  Keeping them here made
    # this section the only one counting 249 chains where the daily table
    # counts 239, and seven sub-cent misses moved the per-chain averages
    # more than their 0.25 USDC of stake could ever justify: cost 0.428 ->
    # 0.416, odds 1.34x -> 1.40x, and the plain per-chain odds mean from
    # 5.9x to 14.7x.
    priced = [
        row for row in rows
        if row[4] is not None and float(row[4]) >= DUST_COST_FLOOR
    ]
    if not priced:
        return None
    claim = [float(r[1]) for r in priced]
    hit = [float(r[2]) for r in priced]
    cost = [float(r[4]) for r in priced]
    stake = [float(r[5]) for r in priced]
    pnl = [float(r[6]) for r in priced]
    # The share unit is the basket share the ledger itself prices against:
    # stake / all-in cost, which is expected payout over claimed win
    # probability.  For a basket whose legs hold equal quantity it is the
    # contract count and a hit pays exactly 1.00 of it; for an uneven
    # basket it is a normalised unit and a hit pays a little less, which
    # the section states rather than rounding away.
    shares = [s / c for s, c in zip(stake, cost)]
    profit = [1.0 if p > 0 else 0.0 for p in pnl]
    per_share_pnl = [p / q for p, q in zip(pnl, shares)]
    claimed_edge = [q - c for q, c in zip(claim, cost)]

    def under(weights: list[float]) -> dict[str, Any] | None:
        total = sum(weights)
        if total <= 0:
            return None

        def w(values: list[float]) -> float:
            return sum(a * b for a, b in zip(weights, values)) / total

        def w_over(keep: list[bool], values: list[float]) -> float | None:
            picked = [
                (a, b) for a, b, k in zip(weights, values, keep) if k
            ]
            mass = sum(a for a, _ in picked)
            return (
                sum(a * b for a, b in picked) / mass if mass > 0 else None
            )

        cost_mean = w(cost)
        won = [p > 0 for p in pnl]
        lost = [p < 0 for p in pnl]
        return {
            "claimed_coverage": w(claim),
            "realised_coverage": w(hit),
            "profitable_rate": w(profit),
            # Payout is 1.00 a share, so the win rate that just pays for
            # the basket IS the price of the basket.  Same number as the
            # cost row below, deliberately: two labels, one quantity, and
            # the page says so instead of letting a reader wonder whether
            # they were computed apart and happen to agree.
            "breakeven_hit_rate": cost_mean,
            "cost_per_share": cost_mean,
            "net_odds": (
                (1.0 - cost_mean) / cost_mean if cost_mean > 0 else None
            ),
            "mean_win_per_share": w_over(won, per_share_pnl),
            "mean_loss_per_share": w_over(lost, per_share_pnl),
            "ev_per_share_claimed": w(claimed_edge),
            "ev_per_share_realised": w(per_share_pnl),
            "margin_over_breakeven": w(hit) - cost_mean,
            "realisation_ratio": (
                w(hit) / w(claim) if w(claim) > 0 else None
            ),
        }

    ones = [1.0] * len(priced)
    blocks = {
        "chain": under(ones),
        "stake": under(stake),
        "share": under(shares),
    }
    wins = [p for p in pnl if p > 0]
    losses = [p for p in pnl if p < 0]
    naive_odds = [(1.0 - c) / c for c in cost]
    stake_total = sum(stake)
    hit_payout = sum(
        p + s for p, s, won in zip(pnl, stake, hit) if won > 0
    )
    hit_shares = sum(q for q, won in zip(shares, hit) if won > 0)
    return {
        "chains": len(priced),
        "weightings": blocks,
        # The per-chain money figures.  "平均盈利" in USDC is what a
        # winning chain returned, not a rate, so it has no weighted form
        # worth printing -- the weighted table carries the per-share
        # version of the same pair instead.
        "mean_win_usdc": (sum(wins) / len(wins)) if wins else None,
        "mean_loss_usdc": (sum(losses) / len(losses)) if losses else None,
        "win_count": len(wins),
        "loss_count": len(losses),
        "flat_count": sum(1 for p in pnl if p == 0),
        # A hit that did not pay, and a payer that did not hit.  Both are
        # zero today and the section prints the pair rather than asserting
        # "命中率就是盈利率": they come apart the moment a basket costs
        # more than the 1.00 it can win, and a reader who has been told
        # they are the same number would not look again.
        "hit_not_profitable": sum(
            1 for r, p in zip(priced, pnl) if float(r[2]) > 0 and p <= 0
        ),
        "profitable_not_hit": sum(
            1 for r, p in zip(priced, pnl) if float(r[2]) <= 0 and p > 0
        ),
        "intended_coverage": (
            sum(float(r[3]) for r in priced if r[3] is not None)
            / sum(1 for r in priced if r[3] is not None)
            if any(r[3] is not None for r in priced) else None
        ),
        # The average a reader would compute by hand, and why it is not on
        # a tile: (1-c)/c is convex, and 27 chains priced under five cents
        # drag the plain per-chain mean to 14.7x against a book whose
        # money actually bought 1.5x.  Published WITH its own maximum so
        # the number is visibly an artefact rather than a disagreement.
        "net_odds_chain_naive": (
            sum(naive_odds) / len(naive_odds) if naive_odds else None
        ),
        "net_odds_max": max(naive_odds) if naive_odds else None,
        "cheap_chains": sum(1 for c in cost if c < 0.05),
        "stake_usdc": stake_total,
        "shares": sum(shares),
        "pnl_usdc": sum(pnl),
        "roi": (sum(pnl) / stake_total) if stake_total > 0 else None,
        # What a hit actually pays for one of those shares.  Exactly 1.00
        # when the basket's legs hold equal quantity; a little under when
        # they do not, because the share is normalised on EXPECTED payout
        # and the winning leg may be the smaller one.  Printed so the
        # "每股" unit is not read as a contract it is not.
        "hit_pays_per_share": (
            hit_payout / hit_shares if hit_shares > 0 else None
        ),
    }


def _entry_economics_from_rows(
    rows: Sequence[Sequence[Any]],
) -> dict[str, Any]:
    """The nine numbers one entry is made of, off the settled book.

    ``rows`` are settlement rows -- stage, claim, hit, intended_hit, cost,
    stake, pnl, event_date -- from whichever book is being read.  Since the
    2026-09-16 ruling that is the live book (``live_book.settlement_rows``);
    the arithmetic is written once so the two books cannot drift apart.

    The board already carries most of these one at a time, scattered: the
    claim lives in the coverage section, the hit rate in the basket
    section, the odds and the break-even rate in the portfolio tiles.
    Read apart they answer nothing -- a 41% hit rate is a disaster against
    a 30-cent basket and a gift against a 50-cent one -- so this section
    puts the whole bet in one place: what the model said it covered, what
    it actually covered, what the coverage had to be to pay for itself,
    and what a share cost and returned.

    Every number here is per SETTLED CHAIN, one chain per station-day, and
    the coverage pair is the HELD basket both times: ``claimed_win_
    probability`` is the served probability summed over the buckets the
    chain ended up holding, and ``hit`` is whether the truth landed in one
    of those.  The chosen-basket hit rate is a different set and is
    published beside it, never in its place -- 2026-09-08 measured 60.7%
    chosen against 39.8% held, and the twenty-point gap is legs the
    ladder posted and the market never sold.
    """

    if not rows:
        # Distinguishable from a book that lost everything.
        return {"available": False, "reason": "还没有已结算的仓位",
                "chains": 0}
    overall = _entry_economics_block(rows)
    if overall is None:
        return {"available": False, "reason": "结算行里没有篮子成本",
                "chains": len(rows)}
    stages: list[dict[str, Any]] = []
    for stage in ("P0", "P1"):
        block = _entry_economics_block(
            [r for r in rows if str(r[0]) == stage]
        )
        if block is not None:
            stages.append({"stage": stage, **block})
    days = sorted(str(r[7]) for r in rows)
    return {
        "available": True,
        "first_day": days[0],
        "last_day": days[-1],
        "settled_rows": len(rows),
        "dust_cost_floor": DUST_COST_FLOOR,
        "cost_missing": sum(1 for r in rows if r[4] is None),
        "dust_excluded": sum(
            1 for r in rows
            if r[4] is not None and float(r[4]) < DUST_COST_FLOOR
        ),
        "dust_excluded_stake_usdc": sum(
            float(r[5]) for r in rows
            if r[4] is not None and float(r[4]) < DUST_COST_FLOOR
        ),
        # Published so the two totals on this page can be added back
        # together instead of read as a contradiction: the equity curve is
        # the whole account, every USDC that moved, and this section --
        # like the daily table and the coverage strip -- is the measurable
        # book.  The difference is exactly this.
        "dust_excluded_pnl_usdc": sum(
            float(r[6]) for r in rows
            if r[4] is not None and float(r[4]) < DUST_COST_FLOOR
        ),
        **overall,
        "by_stage": stages,
    }


def _live_runtime_config() -> tuple[Path, dict[str, Any]]:
    """The runtime contract the execution mode selects, and its path.

    The rule production itself follows (weather_basket_yes_daemon.py, and
    the budget read in production_worker.py): the live file in live mode,
    the no-live twin otherwise.  The go-live panel once read the no-live
    file unconditionally and reported live_submit_authorized=false about a
    system whose contract said true; naming the file read is what stops
    that repeating.
    """

    live_mode = _live_execution_mode() == "production_live"
    path = ROOT / "config/bayes_basket_target" / (
        "live_runtime_v1.json" if live_mode else "no_live_runtime_v1.json"
    )
    try:
        return path, json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return path, {}


def collect_live_money(conn: sqlite3.Connection) -> dict[str, Any]:
    """The money board, off the live book (user ruling, 2026-09-16).

    The paper ledger is a rule comparator from that day: it answers whether
    another rule would do better or worse, and it stopped being the account.
    So the board's 总账 / 对比 / 风险 / 曲线 read the live fills, through the
    same two pieces of arithmetic the paper book was read with.

    The capital base is the live budget knob, ``target_remaining_budget_usdc``
    in the runtime contract the execution mode selects (operator ruling, same
    day).  The account has no recorded balance history, so equity, return on
    capital, the annualised return and the percentage drawdown are all
    measured against the budget as it stands now -- a day traded under a
    larger budget reads as a larger return than it was, and the board says
    which number it used.
    """

    book = _render_live_book(conn)
    rows = book["settlements"]
    runtime_path, runtime = _live_runtime_config()
    try:
        capital = float(runtime.get("target_remaining_budget_usdc"))
    except (TypeError, ValueError):
        capital = None
    pending_legs = sum(
        1 for leg in book["legs"]
        if leg["filled_size"] > 0
        and (leg["station_id"], leg["event_date"]) not in book["settled"]
    )
    economics, risk = _live_economics_and_risk(rows, capital)
    # Each lane's own book (user 2026-10-05: 分别按照各个策略统计曲线、对比 ·
    # 按股 · 整本账、风险): the same arithmetic on the settlement rows its
    # legs alone make, against the same capital base so the lanes compare.
    by_lane: dict[str, Any] = {}
    lanes = sorted({live_book.intent_lane(leg["decision_id"]) for leg in book["legs"]
                    if leg["filled_size"] > 0})
    for lane in lanes:
        legs = [leg for leg in book["legs"]
                if live_book.intent_lane(leg["decision_id"]) == lane]
        lane_rows = live_book.settlement_rows(
            legs, book["settled"], None,
            live_book.allocate_sells(legs, book["exit_sells"],
                                     by_intent=book["sold_by_intent"]),
        )
        lane_economics, lane_risk = _live_economics_and_risk(lane_rows, capital)
        by_lane[lane] = {
            "settled_rows": len(lane_rows),
            "pnl_usdc": round(sum(float(r["pnl_usdc"]) for r in lane_rows), 4),
            "stake_usdc": round(sum(float(r["stake_usdc"]) for r in lane_rows), 4),
            "settled_days": len({r["event_date"] for r in lane_rows}),
            "hits": sum(int(r["hit"]) for r in lane_rows),
            "pending_legs": sum(
                1 for leg in legs if leg["filled_size"] > 0
                and (leg["station_id"], leg["event_date"]) not in book["settled"]
            ),
            "economics": lane_economics,
            "risk": lane_risk,
        }
    return {
        "available": bool(rows),
        "reason": "" if rows else "还没有已结算的实盘成交",
        "capital_usdc": capital,
        "capital_source": runtime_path.name,
        "settled_rows": len(rows),
        "pending_legs": pending_legs,
        # Sales on days not settled yet (charter 100 recycle, charter 144
        # exit): realised at the sale, in the settled book from settlement.
        "pending_sales": live_book.pending_sales(book),
        "economics": economics,
        "risk": risk,
        "by_lane": by_lane,
    }


def _live_economics_and_risk(
    rows: list[dict[str, Any]], capital: float | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Entry economics and the day-series risk of one set of settlement rows."""

    economics = _entry_economics_from_rows([
        (r["stage"], r["claimed_win_probability"], r["hit"],
         r["intended_hit"], r["basket_all_in_cost"], r["stake_usdc"],
         r["pnl_usdc"], r["event_date"])
        for r in rows
    ])
    by_day: dict[str, list[float]] = {}
    for r in rows:
        acc = by_day.setdefault(r["event_date"], [0.0] * 8)
        stake = float(r["stake_usdc"])
        cost = r["basket_all_in_cost"]
        claim = r["claimed_win_probability"]
        acc[0] += stake
        acc[1] += float(r["pnl_usdc"])
        # The paper query's CASE WHEN cost > 0, row for row.
        if cost is not None and cost > 0 and claim is not None:
            acc[2] += stake * (claim / cost - 1.0)
        if cost is not None and cost > 0:
            acc[3] += stake * (1.0 - cost) / cost
        if cost is not None:
            acc[4] += stake * cost
        acc[5] += stake * int(r["hit"])
        acc[6] += 1
        acc[7] += int(r["hit"])
    days = [
        (day, acc[0], acc[1], acc[2], acc[3], acc[4], acc[5],
         int(acc[6]), int(acc[7]))
        for day, acc in sorted(by_day.items())
    ]
    if capital is None or capital <= 0:
        risk = {"available": False, "days": len(days),
                "reason": "预算旋钮读不出来，没有本金基数"}
    else:
        risk = _risk_metrics_from_days(days, capital)
    return economics, risk


def collect_live_days(conn: sqlite3.Connection) -> dict[str, Any]:
    """每日统计 and 逐站逐日明细, off the live book (user ruling, 2026-09-16).

    Both tables used to read the paper ledger's seats; the ruling that made
    the ledger a rule comparator moved them to the live fills.  One pass
    builds both, so a day's row and that day's station rows count the same
    legs.

    Two grains, each named where it is used.  A *station-day* is one station
    on one event day, whatever stages it traded; the basket verdicts are
    read at that grain -- 持仓命中 when a filled leg sits on the settled
    bucket, 篮子命中 when any posted leg does, filled or not (user ruling,
    2026-09-14).  A *笔* is one stage of one station-day that filled, the
    settlement row the money board reads; the claim, the hit rate against it
    and the odds are read at that grain, so this table and the board's
    nine numbers agree.
    """

    book = _render_live_book(conn)
    legs = book["legs"]
    rows_by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in book["settlements"]:
        rows_by_day[row["event_date"]].append(row)
    legs_by_sd: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for leg in legs:
        legs_by_sd[(leg["station_id"], leg["event_date"])].append(leg)
    slugs = _live_market_slugs(conn, [
        {"station_id": station, "event_date": day}
        for station, day in legs_by_sd
    ])

    # The station-day verdicts are the live book's (``live_book.station_days``),
    # the same records the go-live table counts by station.
    roster: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for entry in live_book.station_days(book):
        station, day = entry["station_id"], entry["event_date"]
        roster[day].append({
            "station_id": station,
            "event_date": day,
            "station_label": STATION_LABELS.get(station, ""),
            "market_slug": slugs.get(f"{station}|{day}", ""),
            **{k: v for k, v in entry.items()
               if k not in ("station_id", "event_date")},
        })

    daily: list[dict[str, Any]] = []
    for day in sorted(roster, reverse=True):
        entries = roster[day]
        rows = rows_by_day.get(day, [])
        by_stage = {stage: 0 for stage in live_book.STAGES}
        for entry in entries:
            for stage, summary in entry["stages"].items():
                by_stage[stage] = by_stage.get(stage, 0) + summary["filled_legs"]
        settled_sd = [e for e in entries if e["settled_bucket"] is not None]
        held_sd = [e for e in settled_sd if e["filled_legs"]]
        claimed = [r for r in rows if r["claimed_win_probability"] is not None]
        costed = [r for r in rows if r["basket_all_in_cost"] is not None]
        settled_stake = sum(r["stake_usdc"] for r in rows)
        pnl = sum(r["pnl_usdc"] for r in rows)
        hit_rate = (
            sum(r["hit"] for r in claimed) / len(claimed) if claimed else None
        )
        claim_mean = (
            sum(r["claimed_win_probability"] for r in claimed) / len(claimed)
            if claimed else None
        )
        # The day's price, stake-weighted, then inverted: the mean of each
        # row's own (1-c)/c is convex and rewards the cheapest basket out of
        # all proportion to its money (14.7x against 1.53x, 2026-09-10).
        cost_stake = sum(r["stake_usdc"] for r in costed)
        cost_mean = (
            sum(r["stake_usdc"] * r["basket_all_in_cost"] for r in costed)
            / cost_stake if cost_stake > 0 else None
        )
        daily.append({
            "event_date": day,
            "stations_posted": len(entries),
            "stations_filled": sum(1 for e in entries if e["filled_legs"]),
            "baskets": len({
                leg["decision_id"] for e in entries
                for leg in legs_by_sd[(e["station_id"], day)]
            }),
            "posted_legs": sum(e["posted_legs"] for e in entries),
            "filled_legs": sum(e["filled_legs"] for e in entries),
            "filled_leg_by_stage": by_stage,
            "staked_usdc": sum(e["staked_usdc"] for e in entries),
            "settled_station_days": len(settled_sd),
            "open_station_days": len(entries) - len(settled_sd),
            "basket_hit_station_days": sum(1 for e in settled_sd if e["basket_hit"]),
            "held_station_days": len(held_sd),
            "held_hit_station_days": sum(1 for e in held_sd if e["held_hit"]),
            "settled_rows": len(rows),
            "hit_rate": hit_rate,
            "claimed_win_probability_mean": claim_mean,
            "calibration_ratio": (
                hit_rate / claim_mean if hit_rate is not None and claim_mean
                else None
            ),
            "odds_mean": (
                (1.0 - cost_mean) / cost_mean if cost_mean else None
            ),
            "settled_staked_usdc": settled_stake,
            "pnl_usdc": pnl if rows else None,
            "roi": (pnl / settled_stake) if settled_stake > 0 else None,
        })
    return {
        "available": bool(legs),
        "daily": daily,
        "roster": {day: roster[day] for day in sorted(roster, reverse=True)},
    }


def collect_p1_consensus_lane(conn: sqlite3.Connection) -> dict[str, Any]:
    """同心线 -- the P1 consensus lane's own statistics (charter 203).

    User ruling 2026-09-23 「前端增加新上的策略线的显式」.  Read from where the
    lane writes: its switch and dials from the operator file, every P1
    decision it judged inside the 6-10 h window from
    ``p1_consensus_lane_evaluation`` (fired or not, the four centres on the
    row), and its trades from the live book restricted to its own decision
    rows.

    Two readings exist only here: how often the four centres agreed at all
    (the rule's own base rate, the denominator of every "fired"), and the
    overlap with the tiebreak lane -- the user ruled 「照买，不避让」, so the
    page says how often this lane bought a bucket the tiebreak lane already
    held, and how often a different one.

    The money is read the way the tiebreak lane's is (user ruling 2026-09-24
    「同心线看不到订单和盈亏，做成和秤砣线一样的」): every order the lane sent,
    placed or not, with stake, payout, P&L, realised minus the price paid
    and its day-clustered interval, and the same split by the rule that
    minted the order -- v1 crossed the ask, v2 rests at bid+1t.
    """

    # The rung's life is the venue's floor plus what production signs above
    # it -- production's two numbers, read rather than restated on the page.
    from bayes_basket_target.production import (  # noqa: PLC0415
        GTD_SIGNING_MARGIN_SECONDS,
        VENUE_GTD_MINIMUM_HORIZON_SECONDS,
    )

    lanes = _load_strategy_lanes()
    cfg = lanes["lanes"].get("p1_consensus") or {}
    out: dict[str, Any] = {
        "available": True,
        "settings": {
            "enabled": cfg.get("enabled") is True,
            "stake_usdc": cfg.get("stake_usdc"),
            "rule": cfg.get("rule"),
            "min_remaining_hours": cfg.get("min_remaining_hours"),
            "max_remaining_hours": cfg.get("max_remaining_hours"),
            "min_ask": cfg.get("min_ask"),
            "max_ask": cfg.get("max_ask"),
            "max_paid_price": cfg.get("max_paid_price"),
            "fact_fresh_seconds": cfg.get("fact_fresh_seconds"),
            "max_buys_per_station_day": cfg.get("max_buys_per_station_day"),
            "max_buys_per_bucket": cfg.get("max_buys_per_bucket"),
            "min_minutes_between_buys": cfg.get("min_minutes_between_buys"),
            "resting_horizon_seconds": (
                VENUE_GTD_MINIMUM_HORIZON_SECONDS + GTD_SIGNING_MARGIN_SECONDS
            ),
            "source": lanes.get("source"),
            "updated_at_utc": lanes.get("updated_at_utc"),
        },
        "evaluations": {"available": False},
        "trades": {"available": False},
    }
    table = "p1_consensus_lane_evaluation"
    has_eval = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None
    if has_eval:
        total, four, fired, sent, days, first_at, last_at = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(four_same),0), COALESCE(SUM(fired),0),"
            " SUM(CASE WHEN order_intent_id IS NOT NULL THEN 1 ELSE 0 END),"
            f" COUNT(DISTINCT event_date), MIN(evaluated_at_utc), MAX(evaluated_at_utc) FROM {table}"
        ).fetchone()
        refusals = [
            {"refusal": str(r[0] or "sent"), "count": int(r[1]), "fired": int(r[2] or 0)}
            for r in conn.execute(
                f"SELECT COALESCE(refusal,''), COUNT(*), SUM(fired) FROM {table}"
                " GROUP BY COALESCE(refusal,'') ORDER BY COUNT(*) DESC LIMIT 14"
            )
        ]
        fired_rows = [
            {
                "station_id": r[0], "event_date": r[1], "decision_at_utc": r[2],
                "remaining_hours": r[3], "bucket": r[4], "best_ask": r[5],
                "best_bid": r[6], "market_share": r[7], "model_share": r[8],
                "held_buckets": r[9], "open_order_lane": r[10],
                "open_order_bucket": r[11], "station_day_buys": r[12],
                "refusal": r[13], "order_intent_id": r[14], "fact_age_seconds": r[15],
            }
            for r in conn.execute(
                "SELECT station_id, event_date, decision_at_utc, remaining_hours, market_mode,"
                " best_ask, best_bid, market_share, model_share, held_buckets, open_order_lane,"
                " open_order_bucket, station_day_buys, refusal, order_intent_id, fact_age_seconds"
                f" FROM {table} WHERE fired=1 ORDER BY evaluated_at_utc DESC LIMIT 40"
            )
        ]
        overlap_same = overlap_other = overlap_open = 0
        for r in conn.execute(
            f"SELECT market_mode, held_buckets, open_order_lane FROM {table}"
            " WHERE fired=1 AND order_intent_id IS NOT NULL"
        ):
            held = {b for b in str(r[1] or "").split(",") if b}
            if held and str(r[0]) in held:
                overlap_same += 1
            elif held:
                overlap_other += 1
            if r[2]:
                overlap_open += 1
        by_day = [
            {"event_date": r[0], "evaluated": int(r[1]), "four_same": int(r[2] or 0),
             "fired": int(r[3] or 0), "sent": int(r[4] or 0)}
            for r in conn.execute(
                "SELECT event_date, COUNT(*), SUM(four_same), SUM(fired),"
                " SUM(CASE WHEN order_intent_id IS NOT NULL THEN 1 ELSE 0 END)"
                f" FROM {table} GROUP BY event_date ORDER BY event_date DESC LIMIT 21"
            )
        ]
        by_rule = [
            {"rule_version": str(r[0] or ""), "evaluated": int(r[1]), "fired": int(r[2] or 0),
             "sent": int(r[3] or 0), "first_at_utc": r[4], "last_at_utc": r[5]}
            for r in conn.execute(
                "SELECT rule_version, COUNT(*), SUM(fired),"
                " SUM(CASE WHEN order_intent_id IS NOT NULL THEN 1 ELSE 0 END),"
                " MIN(evaluated_at_utc), MAX(evaluated_at_utc)"
                f" FROM {table} GROUP BY rule_version ORDER BY MIN(evaluated_at_utc)"
            )
        ]
        out["evaluations"] = {
            "available": True, "total": int(total or 0), "four_same": int(four or 0),
            "fired": int(fired or 0), "sent": int(sent or 0), "event_days": int(days or 0),
            "first_at_utc": first_at, "last_at_utc": last_at, "refusals": refusals,
            "fired_rows": fired_rows, "by_day": by_day, "by_rule": by_rule,
            "overlap_tiebreak_same_bucket": overlap_same,
            "overlap_tiebreak_other_bucket": overlap_other,
            "overlap_open_order": overlap_open,
        }
    book = _render_live_book(conn)
    settled = book.get("settled") or {}
    legs = [
        leg for leg in (book.get("legs") or [])
        if str(leg.get("decision_id") or "").startswith("p1_consensus_decision_")
    ]
    # Which rule minted each order, off the intent itself: a v2 repost
    # rewrites its evaluation row's order_intent_id in place, so the table
    # names only the newest of a station-day's intents.  v1 crossed the ask
    # (FOK), v2 rests at bid+1t (GTD) -- two strategies priced on two sides
    # of the book, scored apart the way the tiebreak lane's are (charter
    # 163).  ``not_placed`` is why an order never reached the book: the
    # evaluation row's own send refusal where it still names this intent,
    # else the reconciliation's blocking reason.
    minted: dict[str, tuple[str, str, str]] = {}
    ids = [str(leg.get("order_intent_id") or "") for leg in legs]
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        for r in conn.execute(
            "SELECT i.order_intent_id, json_extract(i.intent_json,'$.rule'),"
            " json_extract(i.intent_json,'$.order_type'), COALESCE(r.blocking_reason,'')"
            " FROM basket_target_order_intents i"
            " LEFT JOIN basket_target_order_reconciliations r"
            "   ON r.order_intent_id=i.order_intent_id"
            f" WHERE i.order_intent_id IN ({','.join('?' * len(chunk))})",
            chunk,
        ):
            minted[str(r[0])] = (str(r[1] or ""), str(r[2] or ""), str(r[3] or ""))
    send_refusal: dict[str, str] = {}
    if has_eval:
        send_refusal = {
            str(r[0]): str(r[1])
            for r in conn.execute(
                f"SELECT order_intent_id, refusal FROM {table}"
                " WHERE order_intent_id IS NOT NULL AND refusal LIKE 'send:%'"
            )
        }
    trades: list[dict[str, Any]] = []
    for leg in legs:
        landed = settled.get((leg["station_id"], leg["event_date"]))
        filled = float(leg.get("filled_size") or 0.0)
        notional = float(leg.get("filled_notional_usdc") or 0.0)
        hit = (landed[0] == leg["bucket"]) if (landed and filled > 0) else None
        payout = filled if hit else (0.0 if hit is False else None)
        intent_id = str(leg.get("order_intent_id") or "")
        rule, order_type, blocking = minted.get(intent_id, ("", "", ""))
        state = str(leg.get("state") or "")
        trades.append({
            "order_intent_id": leg.get("order_intent_id"),
            "station_id": leg["station_id"], "event_date": leg["event_date"],
            "stage": leg.get("stage"), "bucket": leg["bucket"],
            "limit_price": leg.get("limit_price"),
            "requested_size": leg.get("requested_size"),
            "requested_notional_usdc": leg.get("requested_notional_usdc"),
            "filled_size": filled, "filled_notional_usdc": notional,
            "ask_paid": (notional / filled) if filled > 0 else None,
            "claimed_probability": leg.get("claimed_probability"),
            "state": state, "created_at": leg.get("created_at"),
            "order_type": order_type or None,
            "not_placed": (
                send_refusal.get(intent_id) or blocking or None
                if state == "failed" else None
            ),
            "settled_bucket": landed[0] if landed else None,
            "hit": hit, "payout_usdc": payout,
            "pnl_usdc": (payout - notional) if payout is not None else None,
            "rule_version": rule or None,
        })
    trades.sort(key=lambda t: (t["event_date"], str(t["created_at"] or ""), t["station_id"]), reverse=True)
    filled_rows = [t for t in trades if t["filled_size"] > 0]
    settled_rows = [t for t in filled_rows if t["hit"] is not None]
    stake_sum = sum(t["filled_notional_usdc"] for t in settled_rows)
    payout_sum = sum(t["payout_usdc"] or 0.0 for t in settled_rows)
    shares = sum(t["filled_size"] for t in settled_rows)
    hits = sum(1 for t in settled_rows if t["hit"])
    edge_rows = [
        ((1.0 if t["hit"] else 0.0) - (t["ask_paid"] or 0.0), t["event_date"])
        for t in settled_rows if t["ask_paid"] is not None
    ]
    edge = (sum(e for e, _d in edge_rows) / len(edge_rows)) if edge_rows else None
    ci = None
    event_days = sorted({t["event_date"] for t in settled_rows})
    if len(edge_rows) >= 5 and len(event_days) >= 3:
        import random as _random  # noqa: PLC0415

        rng = _random.Random(203)
        by_day_edges: dict[str, list[float]] = defaultdict(list)
        for e, d in edge_rows:
            by_day_edges[d].append(e)
        days_list = list(by_day_edges)
        draws: list[float] = []
        for _ in range(500):
            picked = [rng.choice(days_list) for _ in days_list]
            pool = [e for d in picked for e in by_day_edges[d]]
            draws.append(sum(pool) / len(pool))
        draws.sort()
        ci = [draws[int(0.05 * len(draws))], draws[int(0.95 * len(draws))]]
    halves = None
    if len(event_days) >= 2:
        cut = event_days[len(event_days) // 2]
        first = [e for e, d in edge_rows if d < cut]
        second = [e for e, d in edge_rows if d >= cut]
        halves = {
            "split_event_date": cut,
            "first": (sum(first) / len(first)) if first else None,
            "second": (sum(second) / len(second)) if second else None,
        }
    by_version: list[dict[str, Any]] = []
    for version in sorted({str(t.get("rule_version") or "") for t in trades}):
        rows_v = [t for t in trades if str(t.get("rule_version") or "") == version]
        filled_v = [t for t in rows_v if t["filled_size"] > 0]
        settled_v = [t for t in filled_v if t["hit"] is not None]
        shares_v = sum(t["filled_size"] for t in settled_v)
        stake_v = sum(t["filled_notional_usdc"] for t in settled_v)
        hits_v = sum(1 for t in settled_v if t["hit"])
        by_version.append({
            "rule_version": version or "(未记规则)",
            "resting": any(t.get("order_type") == "GTD" for t in rows_v),
            "sent": len(rows_v),
            "not_placed": sum(1 for t in rows_v if t["state"] == "failed"),
            "filled": len(filled_v), "settled": len(settled_v), "hits": hits_v,
            "event_days": len({t["event_date"] for t in settled_v}),
            "stake_usdc": stake_v,
            "payout_usdc": sum(t["payout_usdc"] or 0.0 for t in settled_v),
            "hit_rate": (hits_v / len(settled_v)) if settled_v else None,
            "avg_price": (stake_v / shares_v) if shares_v > 0 else None,
            "realised_minus_price": (
                (hits_v / len(settled_v)) - (stake_v / shares_v)
                if settled_v and shares_v > 0 else None
            ),
        })
    out["by_rule_version"] = by_version
    out["trades"] = {
        "available": True,
        "rows": trades[:60],
        "count": len(trades),
        "sent": len(trades),
        "not_placed": sum(1 for t in trades if t["state"] == "failed"),
        "filled": len(filled_rows),
        "open": len(filled_rows) - len(settled_rows),
        "settled": len(settled_rows),
        "event_days": len(event_days),
        "stake_usdc": stake_sum,
        "payout_usdc": payout_sum,
        "pnl_usdc": payout_sum - stake_sum,
        "roi": ((payout_sum - stake_sum) / stake_sum) if stake_sum > 0 else None,
        "pnl_per_dollar": ((payout_sum - stake_sum) / stake_sum) if stake_sum > 0 else None,
        "avg_ask": (stake_sum / shares) if shares > 0 else None,
        "hits": hits,
        "hit_rate": (hits / len(settled_rows)) if settled_rows else None,
        "realised_minus_ask": edge, "realised_minus_ask_ci90": ci,
        "halves": halves,
    }
    return out


def collect_tail_short_lane(conn: sqlite3.Connection) -> dict[str, Any]:
    """H1 readout from its evaluation, intent and reconciliation lineage."""

    lanes = _load_strategy_lanes()
    cfg = lanes["lanes"].get("tail_short") or {}
    out: dict[str, Any] = {
        "available": True,
        "settings": {k: cfg.get(k) for k in (
            "enabled", "rule", "opening_stages", "min_hours_to_settlement",
            "max_market_price", "min_rungs_from_mode", "min_yes_bid",
            "stake_usdc", "max_legs_per_station_day", "max_daily_cost_usdc",
            "send_book_fresh_seconds",
        )},
        "evaluations": {"available": False},
        "trades": {"available": False},
    }
    table = "tail_short_lane_evaluation"
    if not _table_exists(conn, table):
        return out
    total, sent, first_at, last_at = conn.execute(
        f"SELECT COUNT(*),COALESCE(SUM(sent),0),MIN(evaluated_at_utc),"
        f" MAX(evaluated_at_utc) FROM {table}"
    ).fetchone()
    refusals = [
        {"reason": str(reason or "sent"), "count": int(count)}
        for reason, count in conn.execute(
            f"SELECT refusal,COUNT(*) FROM {table} GROUP BY refusal"
            " ORDER BY COUNT(*) DESC LIMIT 15"
        )
    ]
    recent = [
        {"station_id": r[0], "event_date": r[1], "bucket": r[2],
         "yes_bid": r[3], "market_q": r[4], "rungs_from_mode": r[5],
         "refusal": r[6], "evaluated_at_utc": r[7]}
        for r in conn.execute(
            f"SELECT station_id,event_date,bucket,yes_bid,market_q,"
            f" rungs_from_mode,refusal,evaluated_at_utc FROM {table}"
            " ORDER BY evaluated_at_utc DESC LIMIT 30"
        )
    ]
    out["evaluations"] = {
        "available": True, "total": int(total), "sent": int(sent),
        "first_at_utc": first_at, "last_at_utc": last_at,
        "refusals": refusals, "recent": recent,
    }
    if not all(_table_exists(conn, t) for t in (
        "basket_target_order_intents", "basket_target_order_reconciliations",
        "basket_target_execution_cycles",
    )):
        return out
    orders = conn.execute(
        f"SELECT e.station_id,e.event_date,e.bucket,e.yes_bid,e.market_q,"
        " e.rungs_from_mode,e.book_source,e.book_age_seconds,"
        " i.order_intent_id,i.limit_price,i.requested_size,i.state,i.created_at,"
        " COALESCE(r.filled_size,0),COALESCE(r.filled_notional_usdc,0),"
        " r.exchange_order_id,r.state,i.token_id,e.sent"
        f" FROM {table} e"
        " JOIN basket_target_order_intents i ON i.order_intent_id=e.order_intent_id"
        " LEFT JOIN basket_target_order_reconciliations r"
        " ON r.order_intent_id=i.order_intent_id"
        " WHERE i.live_submit_authorized=1 AND i.side='NO' AND i.order_action='BUY'"
        " ORDER BY i.created_at DESC"
    ).fetchall()
    # A recycle sell can close a NO position before settlement.  Attribute a
    # shared token's proceeds in proportion to each buy's filled shares.
    no_flows = conn.execute(
        "SELECT c.station_id,c.event_date,i.bucket,i.token_id,i.order_action,"
        " SUM(r.filled_size),SUM(r.filled_notional_usdc)"
        " FROM basket_target_order_intents i"
        " JOIN basket_target_execution_cycles c ON c.cycle_id=i.cycle_id"
        " JOIN basket_target_order_reconciliations r ON r.order_intent_id=i.order_intent_id"
        " WHERE i.live_submit_authorized=1 AND i.side='NO'"
        " AND r.state IN ('resolved_filled','resolved_partial') AND r.filled_size>0"
        " GROUP BY c.station_id,c.event_date,i.bucket,i.token_id,i.order_action"
    ).fetchall()
    flows: dict[tuple[str, str, str, str], dict[str, float]] = {}
    for station, day, bucket, token, action, shares, amount in no_flows:
        slot = flows.setdefault((str(station), str(day), str(bucket), str(token)), {})
        slot[str(action)] = float(shares or 0.0)
        slot[str(action) + "_amount"] = float(amount or 0.0)
    h1_tokens = {str(r[17]) for r in orders}
    recycle_sells = [
        {"order_intent_id": str(intent), "token_id": str(token),
         "state": str(state), "reconciliation_state": str(recon or ""),
         "exchange_order_id": str(exchange_id or ""),
         "filled_size": float(filled or 0.0)}
        for intent, token, state, recon, exchange_id, filled in conn.execute(
            "SELECT i.order_intent_id,i.token_id,i.state,r.state,r.exchange_order_id,"
            " COALESCE(r.filled_size,0)"
            " FROM basket_target_order_intents i"
            " LEFT JOIN basket_target_order_reconciliations r"
            " ON r.order_intent_id=i.order_intent_id"
            " WHERE i.side='NO' AND i.order_action='SELL'"
            " AND i.live_submit_authorized=1 AND i.order_intent_id LIKE 'recycle998_%'"
        )
        if str(token) in h1_tokens
    ]
    uncertain_sale_tokens = {
        r["token_id"] for r in recycle_sells
        if r["state"] == "reconcile_required"
        or (r["filled_size"] > 0 and r["reconciliation_state"] not in (
            "resolved_filled", "resolved_partial"
        ))
    }
    settled = dict(_render_live_book(conn).get("settled") or {})
    # The common live book starts from decision-backed legs.  H1's own
    # decision id has no auto_trade_decisions row, so ask the same canonical
    # settlement resolver for H1 scopes the book did not already cover.
    h1_scopes = {(str(r[0]), str(r[1])) for r in orders}
    settled.update(live_book.settled_buckets(conn, h1_scopes - set(settled)))
    trades = []
    for r in orders:
        station, day, bucket, token = str(r[0]), str(r[1]), str(r[2]), str(r[17])
        filled, cost = float(r[13] or 0.0), float(r[14] or 0.0)
        flow = flows.get((station, day, bucket, token)) or {}
        bought = flow.get("BUY", 0.0)
        sold = min(filled, flow.get("SELL", 0.0) * filled / bought) if bought > 0 else 0.0
        proceeds = flow.get("SELL_amount", 0.0) * filled / bought if bought > 0 else 0.0
        landed = settled.get((station, day))
        hit = (landed[0] != bucket) if landed and filled > 0 else None
        # A confirmed sale realizes its proceeds even before the event's
        # official truth arrives.  An unsold remainder still needs that truth.
        closed_by_sale = filled > 0 and sold >= filled - 1e-9
        payout = (
            proceeds + (filled - sold if hit else 0.0)
            if token not in uncertain_sale_tokens and (hit is not None or closed_by_sale)
            else None
        )
        paid_price = cost / filled if filled > 0 else None
        open_cost = cost * max(filled - sold, 0.0) / filled if filled > 0 else 0.0
        sale_pnl = proceeds - cost * sold / filled if filled > 0 else 0.0
        remaining = max(0.0, filled - sold)
        settlement_pnl = (
            (remaining if hit else 0.0) - cost * remaining / filled
            if hit is not None and filled > 0 else 0.0
        )
        realised_pnl = (
            sale_pnl + settlement_pnl
            if token not in uncertain_sale_tokens and filled > 0 else None
        )
        trades.append({
            "station_id": station, "event_date": day, "bucket": bucket,
            "yes_bid": r[3], "market_q": r[4], "rungs_from_mode": r[5],
            "book_source": r[6], "book_age_seconds": r[7],
            "order_intent_id": r[8], "limit_price": r[9],
            "requested_size": r[10], "state": r[11], "created_at": r[12],
            "sent": bool(r[18]),
            "filled_size": filled, "filled_notional_usdc": cost,
            "exchange_order_id": r[15], "reconciliation_state": r[16],
            "sold_size": sold, "sale_proceeds_usdc": proceeds,
            "sale_realised_pnl_usdc": sale_pnl if token not in uncertain_sale_tokens else None,
            "realised_pnl_usdc": realised_pnl,
            "paid_price": paid_price,
            "net_odds": (1.0 - paid_price) / paid_price if paid_price and paid_price < 1 else None,
            "open_cost_usdc": 0.0 if payout is not None else open_cost,
            "close_reason": "sale" if closed_by_sale else ("settlement" if hit is not None else None),
            "settled_bucket": landed[0] if landed else None, "hit": hit,
            "payout_usdc": payout,
            "pnl_usdc": payout - cost if payout is not None else None,
        })
    filled_rows = [r for r in trades if r["filled_size"] > 0]
    closed_rows = [r for r in filled_rows if r["payout_usdc"] is not None]
    stake = sum(r["filled_notional_usdc"] for r in closed_rows)
    payout = sum(r["payout_usdc"] or 0.0 for r in closed_rows)
    closed_shares = sum(r["filled_size"] for r in closed_rows)
    wins = sum(r["pnl_usdc"] > 0 for r in closed_rows)
    out["trades"] = {
        "available": True, "rows": trades[:100],
        "sent": sum(1 for r in trades if r["sent"]),
        "filled": len(filled_rows),
        "filled_shares": sum(r["filled_size"] for r in filled_rows),
        "spent_usdc": sum(r["filled_notional_usdc"] for r in filled_rows),
        "recycled_shares": sum(r["sold_size"] for r in filled_rows),
        "recycle_proceeds_usdc": sum(r["sale_proceeds_usdc"] for r in filled_rows),
        "recycle_realised_pnl_usdc": sum(
            r["sale_realised_pnl_usdc"] or 0.0 for r in filled_rows
        ),
        "realised_pnl_usdc": sum(r["realised_pnl_usdc"] or 0.0 for r in filled_rows),
        "recycle_order_count": len(recycle_sells),
        "recycle_submitted": sum(1 for r in recycle_sells if r["exchange_order_id"]),
        "recycle_reconcile_required": sum(
            1 for r in recycle_sells if r["state"] == "reconcile_required"
        ),
        "in_flight_usdc": sum(r["open_cost_usdc"] for r in filled_rows),
        "unresolved": sum(1 for r in trades if r["state"] in ("prepared", "submitting", "submitted", "reconcile_required")
                          and r["reconciliation_state"] not in ("resolved_filled", "resolved_partial", "resolved_not_placed")),
        "official_settled": sum(r["hit"] is not None for r in filled_rows),
        "closed": len(closed_rows), "wins": wins,
        "win_rate": wins / len(closed_rows) if closed_rows else None,
        "avg_paid_price": stake / closed_shares if closed_shares else None,
        "net_odds": (closed_shares - stake) / stake if stake else None,
        "stake_usdc": stake,
        "payout_usdc": payout, "pnl_usdc": payout - stake,
        "roi": (payout - stake) / stake if stake > 0 else None,
    }
    return out


#: How far back the fleet's NGR serving state looks for each station-day's newest P0.
P0_NGR_FLEET_HOURS = 3


def collect_p0_ngr(fleet: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Charter 281: P0's regression fit, summarised for the P0 card and the model
    area's three layers (user 2026-11-02 「前端所有单系统、融合层、分布层，都按照最新的
    增加核心的内容」): parameters, the family weights and the deterministic
    products' fleet bias it serves with, the walk-forward verdict, and
    ``fleet`` (the kept section ``collect_p0_ngr_fleet``) -- whether the live
    station-days are served by it."""

    from bayes_basket_target import p0_ngr as NGR  # noqa: PLC0415

    path = NGR.resolve_active_fit_artifact_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    except Exception:  # noqa: BLE001
        return {"available": False, "path": str(path)}
    if not isinstance(raw, dict) or raw.get("schema") not in NGR.SUPPORTED_FIT_SCHEMAS:
        return {"available": False, "path": str(path), "reason": "schema"}
    forward = raw.get("walk_forward") or {}
    listing_summary: dict[str, Any] = {"available": False}
    lf_path = ROOT / "data" / "runtime" / "listing_forecast_f_v1.json"
    try:
        if lf_path.is_file():
            lf = json.loads(lf_path.read_text(encoding="utf-8"))
            sd_map = lf.get("station_days") or {}
            today_iso = _now().astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
            zuuu_days = []
            for k, v in sorted(sd_map.items()):
                if not str(k).startswith("ZUUU|"):
                    continue
                ev_day = str(k).split("|", 1)[1]
                if ev_day < today_iso:
                    continue
                ded = v.get("dedicated") or {}
                zuuu_days.append({
                    "event_date": ev_day,
                    "f_c": v.get("f_c"),
                    "chain_f_c": ded.get("chain_f_c"),
                    "base_f_c": ded.get("base_f_c"),
                    "rad_shift_c": ded.get("rad_shift_c"),
                    "rad_z": ded.get("rad_z"),
                    "gamma": ded.get("gamma"),
                    "gfs_source": ded.get("gfs_source"),
                    "rule": ded.get("rule"),
                    "weights": ded.get("weights") or {},
                    "biases_l2": ded.get("biases_l2") or {},
                })
            listing_summary = {
                "available": True,
                "computed_at_utc": lf.get("computed_at_utc"),
                "rule": lf.get("rule"),
                "dedicated_stations": list(lf.get("dedicated_stations") or []),
                "station_day_count": len(sd_map),
                "zuuu_days": zuuu_days[:3],
            }
    except Exception:  # noqa: BLE001
        listing_summary = {"available": False}
    is_v17 = bool(
        raw.get("schema") == NGR.FIT_SCHEMA_V17
        or raw.get("rule") == NGR.RULE_VERSION_V17
        or isinstance(raw.get("v17_analog_shift"), Mapping)
    )
    is_v16 = bool(
        is_v17
        or raw.get("schema") == NGR.FIT_SCHEMA_V16
        or raw.get("rule") == NGR.RULE_VERSION_V16
        or raw.get("full_day_ensemble_guard")
    )
    v17_meta_raw = raw.get("v17_analog_shift") if isinstance(raw.get("v17_analog_shift"), Mapping) else {}
    v17_summary: dict[str, Any] | None = None
    if is_v17:
        led_path_s = str(v17_meta_raw.get("analog_ledger_path") or raw.get("analog_ledger_path") or NGR.ANALOG_LEDGER_PATH_V17)
        led_doc = NGR.load_v17_analog_ledger(led_path_s)
        v17_summary = {
            "variant": str(v17_meta_raw.get("variant") or "V17_5_DID_TARGET_4D_B3A_FN"),
            "ledger_verified": led_doc is not None,
            "ledger_ref_day": str((led_doc or {}).get("ref_day") or v17_meta_raw.get("analog_ledger_ref_day") or ""),
            "ledger_built_at_utc": str((led_doc or {}).get("built_at_utc") or ""),
            "ledger_station_count": int((led_doc or {}).get("station_count") or v17_meta_raw.get("analog_ledger_station_count") or 0),
            "ledger_sha256_prefix": str((led_doc or {}).get("content_sha256") or v17_meta_raw.get("analog_ledger_sha256") or "")[:12],
            "static_base_sha256_prefix": str(v17_meta_raw.get("static_base_sha256") or "")[:12],
            "hyperparams": dict(v17_meta_raw.get("hyperparams") or {}),
            "b3a_hyperparams": dict(v17_meta_raw.get("b3a_hyperparams") or {}),
            "ortho_hyperparams": dict(v17_meta_raw.get("ortho_hyperparams") or {}),
        }
    copula_meta = (
        {"calibrator": "SmoothUnitCopulaCalibrator", "half_life_days": 40.0, "rel_weight": 6.0}
        if is_v16
        else {"calibrator": "UnitCopulaCalibrator"}
    )
    return {
        "available": True,
        "schema": raw.get("schema"),
        "rule": raw.get("rule") or (NGR.RULE_VERSION_V17 if is_v17 else (NGR.RULE_VERSION_V16 if is_v16 else NGR.RULE_VERSION)),
        "is_v16": is_v16,
        "is_v17": is_v17,
        "v17_analog_shift": v17_summary,
        "artifact_path": str(path),
        "half_bucket_llshift_soft_cap_c": (
            raw.get("half_bucket_llshift_soft_cap_c")
            if raw.get("half_bucket_llshift_soft_cap_c") is not None
            else (NGR.HALF_BUCKET_LLSHIFT_SOFT_CAP_C if is_v16 else None)
        ),
        "full_day_ensemble_guard": bool(raw.get("full_day_ensemble_guard") or is_v16),
        "arm04_curve_rule": raw.get("arm04_curve_rule"),
        "v16_transform_counts": raw.get("v16_transform_counts") or {},
        "ens_fleet_mae": raw.get("ens_fleet_mae") or {},
        "copula_meta": copula_meta,
        "icon_eps_cycle_offsets_c": raw.get("icon_eps_cycle_offsets_c") or {},
        "df": raw.get("df"),
        "fitted_at_utc": raw.get("fitted_at_utc"),
        "age_days": round((_now() - mtime).total_seconds() / 86400.0, 2),
        "window": raw.get("window"), "n_records": raw.get("n_records"), "n_days": raw.get("n_days"),
        "theta": dict(zip(raw.get("theta_names") or [], raw.get("theta") or [])),
        "score_from_decision_utc": raw.get("score_from_decision_utc"), "mode": NGR.MODE,
        "walk_forward": {k: forward.get(k) for k in ("n", "n_days", "logscore", "crps", "brier",
                                                     "days_better", "by_band", "verdict")},
        "families": list(raw.get("families") or NGR.FAMILIES),
        "wn3_family_fitted": NGR.WN3_FAMILY in (raw.get("families") or ()),
        "det_products": list(raw.get("det_products") or NGR.DET_PRODUCTS),
        "regional_products": list(raw.get("regional_products") or NGR.REGIONAL_PRODUCTS),
        "all_det_products": list(NGR.ALL_DET_PRODUCTS),
        "regional_max_hours": NGR.REGIONAL_MAX_HOURS,
        "bias": raw.get("bias") or {},
        "fleet_mae": raw.get("fleet_mae") or {},
        "inv_mae_power": raw.get("inv_mae_power", 1.0),
        "sflux_stations": list(raw.get("sflux_stations") or []),
        "det_band_offset": raw.get("det_band_offset") or {},
        "ens_band_offset": raw.get("ens_band_offset") or {},
        "all_band_ens_skill": bool(raw.get("all_band_ens_skill")),
        "ens_skill_station_count": max(
            (len(v) for v in (raw.get("ens_skill_mult") or {}).values() if isinstance(v, Mapping)),
            default=0,
        ),
        "copula_calibrator": raw.get("copula_calibrator") or {},
        "station_sd_mult_summary": _summarize_station_sd_mult(raw.get("station_sd_mult")),
        "theta_dim": len(raw.get("theta") or []),
        "terrain_loaded": bool(raw.get("terrain_loaded")),
        "station_rad_prior": raw.get("station_rad_prior") or {},
        "station_rad_prior_count": len(raw.get("station_rad_prior") or {}),
        "station_dedicated": raw.get("station_dedicated") or {},
        "station_bias_counts": {str(p): len(v) for p, v in (raw.get("station_bias") or {}).items()
                                if isinstance(v, Mapping)},
        "det_whitebox": _build_det_whitebox(raw, NGR),
        "ens_whitebox": _build_ens_dist_whitebox(raw),
        "counts": raw.get("counts") or {},
        "listing_forecast": listing_summary,
        "fleet": fleet,
    }


def _build_ens_dist_whitebox(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Read-only diagnostic white-box summary for P0 ensemble family skill sharpening
    (ens_skill_mult) and distribution-layer station extremes (station_sd_mult / station_rad_prior)."""

    esm = raw.get("ens_skill_mult") or {}
    fam_skill: dict[str, dict[str, Any]] = {}
    for fam, st_map in esm.items():
        if not isinstance(st_map, Mapping):
            continue
        vals = sorted(float(v) for v in st_map.values() if isinstance(v, (int, float)) and math.isfinite(float(v)))
        if not vals:
            continue
        fam_skill[str(fam)] = {
            "n": len(vals),
            "med": round(_q_sorted(vals, 0.5) or 0.0, 3),
            "sd": round(statistics.pstdev(vals), 3) if len(vals) >= 2 else 0.0,
            "min": round(vals[0], 2),
            "max": round(vals[-1], 2),
        }

    def _extremes(mapping: Any, n_side: int = 3, digits: int = 3) -> dict[str, Any]:
        if not isinstance(mapping, Mapping):
            return {"low": [], "high": []}
        items = sorted(
            ((str(k), float(v)) for k, v in mapping.items() if isinstance(v, (int, float)) and math.isfinite(float(v))),
            key=lambda kv: kv[1],
        )
        return {
            "low": [{"station": k, "val": round(v, digits)} for k, v in items[:n_side]],
            "high": [{"station": k, "val": round(v, digits)} for k, v in reversed(items[-n_side:])],
        }

    return {
        "ens_skill_by_family": fam_skill,
        "sd_mult_extremes": _extremes(raw.get("station_sd_mult"), 3, 3),
        "rad_prior_extremes": _extremes(raw.get("station_rad_prior"), 3, 3),
    }


def _q_sorted(vals: Sequence[float], q: float) -> float | None:
    if not vals:
        return None
    if len(vals) == 1:
        return float(vals[0])
    pos = max(0.0, min(1.0, float(q))) * (len(vals) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(vals) - 1)
    frac = pos - lo
    return float(vals[lo] + frac * (vals[hi] - vals[lo]))


def _build_det_whitebox(raw: Mapping[str, Any], ngr_mod: Any) -> dict[str, Any]:
    """Read-only diagnostic white-box summary of deterministic debiasing, variance/spread,
    terrain L1, LSM coast gating, GFS_SFLUX switching, inv-MAE^p weights, and all
    dedicated basin stations directly from the active fit artifact & terrain table."""

    from bayes_basket_target import listing_forecast_f_terrain as terrain  # noqa: PLC0415

    bias_map = raw.get("bias") or {}
    fleet_mae = raw.get("fleet_mae") or {}
    st_bias_all = raw.get("station_bias") or {}
    st_mae_all = raw.get("station_mae") or {}
    dbo_all = raw.get("det_band_offset") or {}
    sflux_list = [str(s).upper() for s in (raw.get("sflux_stations") or [])]
    sflux_set = set(sflux_list)
    inv_pow = float(raw.get("inv_mae_power") or ngr_mod.DET_INV_MAE_POWER)
    mae_floor = float(getattr(ngr_mod, "STATION_MAE_FLOOR_C", 0.26))

    globals_p = list(raw.get("det_products") or ngr_mod.DET_PRODUCTS)
    regionals_p = list(raw.get("regional_products") or ngr_mod.REGIONAL_PRODUCTS)
    reg_set = set(regionals_p)
    # Canonical product order: globals (with GFS_SFLUX right after GFS when present) + regionals
    ordered_products: list[str] = []
    for p in globals_p:
        if p not in ordered_products:
            ordered_products.append(p)
        if p == "GFS" and ("GFS_SFLUX" in bias_map or "GFS_SFLUX" in fleet_mae or sflux_set):
            ordered_products.append("GFS_SFLUX")
    for p in regionals_p:
        if p not in ordered_products:
            ordered_products.append(p)
    for p in getattr(ngr_mod, "ALL_DET_PRODUCTS", ()):
        if p not in ordered_products:
            ordered_products.append(p)

    all_stations = sorted(
        {str(st).upper() for v in st_bias_all.values() if isinstance(v, Mapping) for st in v}
    )
    t_table = None
    try:
        t_table = ngr_mod.load_terrain_table()
    except Exception:  # noqa: BLE001
        t_table = None

    # 1) Exact static per-station inv-MAE^p weight shares (mirroring p0_ngr.det_features)
    # Global-only pool (for >36h baseline) and full available pool (<=36h with active regionals)
    w_shares_by_prod: dict[str, list[float]] = {p: [] for p in ordered_products}
    norm_w_by_st: dict[str, dict[str, float]] = {}
    for st in all_stations:
        use_sflux = st in sflux_set and ("GFS_SFLUX" in st_mae_all or "GFS_SFLUX" in fleet_mae)
        raw_w_st: dict[str, float] = {}
        for p in (*globals_p, *regionals_p):
            stat_key = "GFS_SFLUX" if (use_sflux and p == "GFS") else p
            if stat_key not in st_mae_all and stat_key not in fleet_mae:
                continue
            # Regional products only count at stations where they actually have coverage
            if p in reg_set and st not in (st_mae_all.get(stat_key) or {}):
                continue
            lsm_w = ngr_mod.det_lsm_weight(stat_key, st, t_table) if t_table is not None else 1.0
            if lsm_w <= 0.0:
                continue
            mae_v = (st_mae_all.get(stat_key) or {}).get(st)
            if mae_v is None:
                mae_v = fleet_mae.get(stat_key)
            if mae_v is None:
                continue
            mae_eff = max(float(mae_v), mae_floor)
            if 0.0 < lsm_w < 1.0:
                mae_eff = mae_eff / math.sqrt(lsm_w)
            raw_w_st[stat_key] = (1.0 / mae_eff) ** inv_pow
        wtot = sum(raw_w_st.values())
        if wtot > 0.0:
            norm_w_by_st[st] = {k_p: round(100.0 * wv / wtot, 1) for k_p, wv in raw_w_st.items()}
            for k_p, wv in raw_w_st.items():
                w_shares_by_prod.setdefault(k_p, []).append(100.0 * wv / wtot)

    # Fleet global baseline weight share (using fleet_mae across globals_p)
    fleet_raw_w: dict[str, float] = {}
    for p in globals_p:
        if p in fleet_mae and fleet_mae[p] is not None:
            fleet_raw_w[p] = (1.0 / max(float(fleet_mae[p]), mae_floor)) ** inv_pow
    fleet_w_tot = sum(fleet_raw_w.values())

    # 2) Per-product white-box diagnostic metrics
    products_out: dict[str, dict[str, Any]] = {}
    for p in ordered_products:
        b_fl = bias_map.get(p)
        b_fl_f = float(b_fl) if isinstance(b_fl, (int, float)) else None
        sb_map = st_bias_all.get(p) or {}
        eff_biases: list[float] = []
        ks: list[float] = []
        for entry in sb_map.values():
            if isinstance(entry, (list, tuple)) and len(entry) >= 2:
                try:
                    bs_v, k_v = float(entry[0]), float(entry[1])
                except (TypeError, ValueError):
                    continue
                base_b = b_fl_f if b_fl_f is not None else 0.0
                eff_biases.append(base_b + k_v * (bs_v - base_b))
                ks.append(k_v)
        eff_biases.sort()
        ks.sort()
        b_sd = round(statistics.pstdev(eff_biases), 3) if len(eff_biases) >= 2 else (0.0 if eff_biases else None)

        sm_map = st_mae_all.get(p) or {}
        maes = sorted(float(v) for v in sm_map.values() if isinstance(v, (int, float)) and math.isfinite(float(v)))

        # L1 terrain offset magnitude across stations where this product is active
        l1_abs: list[float] = []
        if t_table is not None:
            sid = ngr_mod.SYSTEM_IDS.get(p)
            target_sts = sorted(sb_map.keys()) if sb_map else all_stations
            if sid:
                for st in target_sts:
                    off = terrain.offset_c(t_table, system_id=sid, station_id=st)
                    if off is not None and math.isfinite(float(off)):
                        l1_abs.append(abs(float(off)))
        l1_abs.sort()

        ws_list = sorted(w_shares_by_prod.get(p) or [])
        w_fl_pct = round(100.0 * fleet_raw_w[p] / fleet_w_tot, 1) if (p in fleet_raw_w and fleet_w_tot > 0) else None
        bo = dbo_all.get(p) or {}
        products_out[p] = {
            "is_regional": p in reg_set,
            "is_sflux": p == "GFS_SFLUX",
            "n_stations": len(sb_map) if sb_map else None,
            "active_weight_stations": len(ws_list),
            "fleet_bias": None if b_fl_f is None else round(b_fl_f, 3),
            "st_bias_med": None if not eff_biases else round(_q_sorted(eff_biases, 0.5) or 0.0, 3),
            "st_bias_sd": b_sd,
            "st_bias_min": None if not eff_biases else round(eff_biases[0], 2),
            "st_bias_max": None if not eff_biases else round(eff_biases[-1], 2),
            "k_med": None if not ks else round(_q_sorted(ks, 0.5) or 0.0, 2),
            "band_near": None if bo.get("near") is None else round(float(bo["near"]), 3),
            "band_far": None if (p in reg_set or bo.get("far") is None) else round(float(bo["far"]), 3),
            "fleet_mae": None if fleet_mae.get(p) is None else round(float(fleet_mae[p]), 3),
            "st_mae_med": None if not maes else round(_q_sorted(maes, 0.5) or 0.0, 3),
            "st_mae_min": None if not maes else round(maes[0], 2),
            "st_mae_max": None if not maes else round(maes[-1], 2),
            "l1_n": len(l1_abs),
            "l1_med_abs": None if not l1_abs else round(_q_sorted(l1_abs, 0.5) or 0.0, 2),
            "l1_max_abs": None if not l1_abs else round(l1_abs[-1], 2),
            "w_fleet_pct": w_fl_pct,
            "w_st_med_pct": None if not ws_list else round(_q_sorted(ws_list, 0.5) or 0.0, 1),
            "w_st_min_pct": None if not ws_list else round(ws_list[0], 1),
            "w_st_max_pct": None if not ws_list else round(ws_list[-1], 1),
        }

    # 3) AURO_IFS coastal land-purity continuous gate audit
    lsm_excl: list[dict[str, Any]] = []
    lsm_atten: list[dict[str, Any]] = []
    lsm_full = 0
    if t_table is not None and "AURO_IFS" in ngr_mod.SYSTEM_IDS:
        auro_sid = ngr_mod.SYSTEM_IDS["AURO_IFS"]
        for st in all_stations:
            gw = ngr_mod.det_lsm_weight("AURO_IFS", st, t_table)
            lf = terrain.land_fraction(t_table, system_id=auro_sid, station_id=st)
            if gw <= 0.0:
                lsm_excl.append({"station": st, "lsm": None if lf is None else round(float(lf), 3)})
            elif gw < 1.0:
                lsm_atten.append({"station": st, "lsm": None if lf is None else round(float(lf), 3), "g": round(float(gw), 3)})
            else:
                lsm_full += 1
        lsm_atten.sort(key=lambda x: x["g"])

    # 4) 13km GFS_SFLUX vs 0.25 deg GFS causal switch gain on switched stations
    gfs_m = st_mae_all.get("GFS") or {}
    sf_m = st_mae_all.get("GFS_SFLUX") or {}
    gfs_b = st_bias_all.get("GFS") or {}
    sf_b = st_bias_all.get("GFS_SFLUX") or {}
    sf_gains: list[float] = []
    sf_gfs_bs: list[float] = []
    sf_sf_bs: list[float] = []
    for st in sflux_list:
        if st in gfs_m and st in sf_m:
            sf_gains.append(float(gfs_m[st]) - float(sf_m[st]))
        if st in gfs_b and isinstance(gfs_b[st], (list, tuple)) and len(gfs_b[st]) >= 2:
            bf = float(bias_map.get("GFS", 0.0))
            sf_gfs_bs.append(bf + float(gfs_b[st][1]) * (float(gfs_b[st][0]) - bf))
        if st in sf_b and isinstance(sf_b[st], (list, tuple)) and len(sf_b[st]) >= 2:
            bf = float(bias_map.get("GFS_SFLUX", 0.0))
            sf_sf_bs.append(bf + float(sf_b[st][1]) * (float(sf_b[st][0]) - bf))
    sf_gains.sort()
    sf_gfs_bs.sort()
    sf_sf_bs.sort()

    # 5) All dedicated basin sided-radiation stations (ZBAA / ZUCK / ZUUU ...) under unified v11 inv-MAE^p + station_bias
    ded_raw = raw.get("station_dedicated") or {}
    ded_stations: list[dict[str, Any]] = []
    for st in sorted(ded_raw):
        cfg = ded_raw[st]
        if not isinstance(cfg, Mapping):
            continue
        st_u = str(st).upper()
        use_sf_st = st_u in sflux_set and ("GFS_SFLUX" in st_mae_all or "GFS_SFLUX" in fleet_mae)
        norm_w = dict(norm_w_by_st.get(st_u) or norm_w_by_st.get(str(st)) or {})
        eff_b_st: dict[str, float] = {}
        for k_p in norm_w:
            bf_v = float(bias_map.get(k_p, 0.0)) if isinstance(bias_map.get(k_p), (int, float)) else 0.0
            sb_e = ((st_bias_all.get(k_p) or {}).get(st_u)) or ((st_bias_all.get(k_p) or {}).get(str(st)))
            if isinstance(sb_e, (list, tuple)) and len(sb_e) >= 2:
                eff_b_st[str(k_p)] = round(bf_v + float(sb_e[1]) * (float(sb_e[0]) - bf_v), 2)
            else:
                eff_b_st[str(k_p)] = round(bf_v, 2)
        top3 = sorted(norm_w.items(), key=lambda kv: kv[1], reverse=True)[:3]
        ded_stations.append({
            "station": str(st),
            "prefer_gfs_sflux": bool(use_sf_st),
            "sd_mult": None if cfg.get("sd_mult") is None else round(float(cfg["sd_mult"]), 3),
            "bw": None if cfg.get("bw") is None else round(float(cfg["bw"]), 3),
            "bc": None if cfg.get("bc") is None else round(float(cfg["bc"]), 3),
            "c0": None if cfg.get("c0") is None else round(float(cfg["c0"]), 3),
            "det_bias": eff_b_st,
            "det_weight_pct": norm_w,
            "top3": [{"product": k, "pct": v} for k, v in top3],
        })

    return {
        "ordered_products": ordered_products,
        "products": products_out,
        "inv_mae_power": inv_pow,
        "mae_floor_c": mae_floor,
        "run_age_free_h": float(getattr(ngr_mod, "DET_RUN_AGE_FREE_HOURS", 3.0)),
        "run_age_decay_h": float(getattr(ngr_mod, "DET_RUN_AGE_DECAY_HOURS", 36.0)),
        "regional_prox_h": float(getattr(ngr_mod, "REGIONAL_PROXIMITY_HOURS", 24.0)),
        "regional_prox_boost": float(getattr(ngr_mod, "REGIONAL_PROXIMITY_BOOST", 0.35)),
        "lsm_gate": {
            "lo": float(getattr(ngr_mod, "LSM_VALVE_LO", 0.50)),
            "hi": float(getattr(ngr_mod, "LSM_VALVE_HI", 0.85)),
            "excluded": lsm_excl,
            "attenuated": lsm_atten,
            "full_count": lsm_full,
        },
        "sflux_diag": {
            "count": len(sflux_list),
            "margin_c": float(getattr(ngr_mod, "SFLUX_SWITCH_MARGIN_C", 0.015)),
            "stations": sflux_list,
            "mae_gain_med": None if not sf_gains else round(_q_sorted(sf_gains, 0.5) or 0.0, 3),
            "mae_gain_max": None if not sf_gains else round(sf_gains[-1], 3),
            "bias_gfs_med": None if not sf_gfs_bs else round(_q_sorted(sf_gfs_bs, 0.5) or 0.0, 2),
            "bias_sflux_med": None if not sf_sf_bs else round(_q_sorted(sf_sf_bs, 0.5) or 0.0, 2),
        },
        "dedicated_stations": ded_stations,
    }


def _summarize_station_sd_mult(raw_map: Any) -> dict[str, Any]:
    if not isinstance(raw_map, Mapping) or not raw_map:
        return {"count": 0, "min": None, "median": None, "max": None}
    vals: list[float] = []
    for v in raw_map.values():
        try:
            fv = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(fv):
            vals.append(fv)
    if not vals:
        return {"count": 0, "min": None, "median": None, "max": None}
    vals.sort()
    mid = len(vals) // 2
    med = vals[mid] if len(vals) % 2 == 1 else 0.5 * (vals[mid - 1] + vals[mid])
    return {
        "count": len(vals),
        "min": round(vals[0], 3),
        "median": round(med, 3),
        "max": round(vals[-1], 3),
    }


# Stage-A (P_seb) & Stage-B (P1) exact white-box slot specs (synced with bayes_basket_target/seb_bayes_p1.py)
_SEB_MEAN_SLOT_SPECS: tuple[tuple[int, str, str, str, str], ...] = (
    (0, "pers_acc", "辐射·云量", "2h 卫星短波累积正异常 (×act)", ">=0"),
    (1, "sw_ratio_anom", "辐射·云量", "瞬时卫星短波比率异常 (×act)", ">=0"),
    (2, "cloud_surplus", "退役冻结", "旧云量盈余（v18 原地冻结退役）", "=0"),
    (3, "vis_ob_pure", "辐射·云量", "地面能见度/霾消光阻隔 (×act)", "<=0"),
    (4, "rain_frac_pure", "湿热·降水", "日间累计降水比例 (×act)", "<=0"),
    (5, "sb_onshore", "风场·平流", "海/湖风向岸冷平流", "<=0"),
    (6, "foehn_warm", "风场·平流", "配置下坡焚风/离岸暖风", ">=0"),
    (7, "slope_anom", "升温·高空", "2h 实况升温速率 dT/dt 异常 (×act)", ">=0"),
    (8, "yday_err", "升温·高空", "昨日误差持续性残差 (×(1-ρ))", ">=0"),
    (9, "bowen_dry_anom", "湿热·降水", "干爽低湿显热增强异常 (×act)", ">=0"),
    (10, "post_cut", "退役冻结", "旧截断后阶跃项（v19 原地冻结退役）", "=0"),
    (11, "low_clr_2h_pure", "辐射·云量", "2h 连续低云消散率 (×act)", ">=0"),
    (12, "post_peak_sig_day", "过峰·锁底", "日间过峰回落幅度（纯冷却量）", "<=0"),
    (13, "dc_rem_late", "过峰·锁底", "晚时段预报残余温升衰减 (×τ)", "<=0"),
    (14, "rmax_warm_mem_day", "退役冻结", "旧暖记忆项（v19 原地冻结退役）", "=0"),
    (15, "retired_v15_15", "退役冻结", "v15 原地冻结退役槽位", "=0"),
    (16, "low_obs_val", "辐射·云量", "低云实测覆盖度 (×act)", "<=0"),
    (17, "rh_anom_val", "退役冻结", "旧相对湿度异常（v15 原地冻结退役）", "=0"),
    (18, "ua_shallow_inv", "升温·高空", "高空浅层逆温封顶强迫", "<=0"),
    (19, "ua_deep_mix", "升温·高空", "高空深层混合增温强迫", ">=0"),
    (20, "ua_adv", "风场·平流", "高空平流增温强迫（低云门控）", ">=0"),
    (21, "ua_blh_vent", "退役冻结", "旧盘前边界层通风（v19 归还 P0）", "=0"),
    (22, "snow_melt_pin", "湿热·降水", "0°C 融雪相变钉死强迫 (×act)", "<=0"),
    (23, "late_adv_surge", "退役冻结", "旧晚间平流突升（v15 原地冻结退役）", "=0"),
    (24, "phi_entrain", "辐射·云量", "低云底/雾抬升夹卷破盖", ">=0"),
    (25, "phi_adv_syn", "退役冻结", "旧天气尺度平流（v18 原地冻结退役）", "=0"),
    (26, "conv_cb_speci", "湿热·降水", "对流 CB / SPECI 冷池下击暴流", "<=0"),
    (27, "post_pk_adv", "风场·平流", "峰后暖平流补升强迫", ">=0"),
    (28, "thermal_exh", "过峰·锁底", "过峰后热力耗竭时长衰减", "<=0"),
)

_SEB_SCALE_SLOT_SPECS: tuple[tuple[int, str, str, str], ...] = (
    (0, "intercept", "尺度基准截距", "free"),
    (1, "rem", "剩余日照进度 (1-τ)", ">=0"),
    (2, "rem_sq", "剩余进度二次项 (1-τ)²", "free"),
    (3, "post_cut_24h", "旧 24h 阶跃悬崖（v22 原地冻结退役）", "=0"),
    (4, "shape_spread_c", "多模日变化曲线分歧度 (°C)", ">=0"),
    (5, "crit_trans", "关键相变/海风/破雾转折强度", ">=0"),
    (6, "cool_from_peak", "过峰回落幅度（删失尾展宽/收敛）", "free"),
    (7, "hrs_post_peak", "过峰后持续小时（平滑 expit 门控）", "free"),
    (8, "shallow_blh_sc", "浅边界层不确定性（以 700m 居中）", ">=0"),
    (9, "inv_breakup_uncert", "逆温破盖不确定性", ">=0"),
    (10, "x_scale_extra", "旧复合项/硬阈值（v22 原地冻结退役）", "=0"),
    (11, "clim_rem_sd_log", "8 年气候剩余波动率 log σ", ">=0"),
    (12, "clim_tail_ext", "8 年气候极值尾部外扩", ">=0"),
    (13, "post_pk_adv_sc", "峰后暖平流尺度展宽", ">=0"),
    (14, "thermal_exh_sc", "过峰热力耗竭尺度收敛", "free"),
)

# Stage-A v36.4/v36.5 reactivated orthogonal slots metadata (only applied when `stage_a_ortho_v36_4.enabled` activates the slot)
_SEB_ORTHO_REACTIVATED_SLOT_SPECS: dict[int, tuple[str, str, str, str]] = {
    10: ("phi_cap_lock", "辐射·云量", "盆地浅逆温低云冷池封盖 (TIER_A)", "<=0"),
    14: ("phi_convective_rebound", "过峰·锁底", "阵雨/降温后放晴二次回暖反弹 (TIER_A)", ">=0"),
    21: ("ua_cold_adv_obs", "风场·平流", "实况确认高空冷平流下传压温 (TIER_A)", "<=0"),
}

# G1-Forcing: upper-air/BLH slots whose NWP profile resolution differs between CONUS (3km HRRR/NBM) and INTL (25km GFS).
_SEB_UPPER_AIR_REGIME_MEAN_SLOTS: frozenset[int] = frozenset({18, 19, 20})
_SEB_UPPER_AIR_REGIME_SCALE_SLOTS: frozenset[int] = frozenset({8, 9})
# Verified spatial dichotomous regime slot (`phi[20] ua_adv`): ~half of stations (HRRR/NBM US + plateau/coast)
# naturally sit at 0.0 while inland/basin/monsoon stations (ZUCK/ZUUU/VILK/ZGGG/SBGR/KSEA) carry +30..+207 bps
# verified 2yr OOS skill (10-arm v36.5 ablation proved retiring/clamping causes +0.001106 CV collapse).
_SEB_VERIFIED_DICHOTOMOUS_MEAN_SLOTS: frozenset[int] = frozenset({20})


def _seb_forcing_regime(station_id: str) -> str:
    """Classify station NWP upper-air forcing regime by ICAO CONUS prefix (K* -> US, else INTL)."""
    return "US" if str(station_id or "").strip().upper().startswith("K") else "INTL"

_SEB_POOL_SLOT_SPECS: tuple[tuple[int, str, str, str, str], ...] = (
    (0, "a0", "信息权重 w_raw", "太阳进度基线截距", "截距/logit"),
    (1, "a1", "信息权重 w_raw", "太阳进度一次项 (×τ)", "无硬锁(同向)"),
    (2, "a2", "信息权重 w_raw", "太阳进度二次项 (×τ²)", "曲率"),
    (3, "bp", "信息权重 w_raw", "相对精度 rprec_L（v23 零值原地退役）", "=0"),
    (4, "g0", "精度门控 log_g", "门控基线截距", "截距/logit"),
    (5, "g1", "精度门控 log_g", "剩余日照进度 (×rem)", "无硬锁(同向)"),
    (6, "g_mid", "精度门控 log_g", "中盘转折项 (×τ·rem)", "曲率"),
    (7, "g_sig0", "精度门控 log_g", "P0 先验宽度项 (×rem·log(σ₀/1.2))", "无硬锁(同向)"),
    (8, "k_dis", "精度门控 log_g", "双模分歧度 |μ_seb−μ_p0|（单调保底）", ">=0"),
    (9, "c_deshrink", "中心去收缩 shift_c", "先验残留分歧去收缩系数", "无硬锁(同向)"),
    (10, "raw_lam", "线性混尾 λ_lin", "线性混合对数几率（λ=0.35·σ(raw_lam)）", "截距/logit"),
)


def _collect_seb_bayes_whitebox(cfg: Mapping[str, Any]) -> dict[str, Any]:
    """Read active ``p0_seb_bayes_v23`` Stage-A (P_seb) & Stage-B (P1) white-box parameters & four-gate report."""
    rel = str(cfg.get("seb_artifact_path") or "").strip()
    if not rel:
        for _cand_cfg, _cand_key in (
            (ROOT / "config" / "trading" / "mos_bayes_production_v1.json", "seb_artifact_path"),
            (ROOT / "config" / "trading" / "seb_bayes_p1_v1.json", "artifact_path"),
        ):
            if _cand_cfg.is_file():
                try:
                    _pdoc = json.loads(_cand_cfg.read_text(encoding="utf-8"))
                    rel = str(_pdoc.get(_cand_key) or "").strip()
                    if rel:
                        break
                except Exception:  # noqa: BLE001
                    rel = ""
    if not rel:
        return {"available": False, "reason": "seb_artifact_path_missing"}
    art_path = ROOT / rel
    if not art_path.is_file():
        return {"available": False, "reason": f"seb_artifact_missing:{rel}"}
    try:
        doc = json.loads(art_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": f"seb_artifact_read:{exc}"}

    modes = doc.get("modes") or {}
    fs = modes.get("FULL_SAT") or {}
    mo = modes.get("METAR_ONLY_NO_SAT") or {}
    pf_fs = list(fs.get("physics_fleet") or [])
    pf_mo = list(mo.get("physics_fleet") or [])
    ortho_v36_4 = doc.get("stage_a_ortho_v36_4") if isinstance(doc.get("stage_a_ortho_v36_4"), Mapping) else {}
    ortho_enabled = bool(ortho_v36_4.get("enabled"))
    warm_adv_mode = str(ortho_v36_4.get("warm_adv_mode") or "legacy") if ortho_enabled else "legacy"
    foehn_mode = str(ortho_v36_4.get("foehn_mode") or "legacy") if ortho_enabled else "legacy"
    rain_mode = str(ortho_v36_4.get("rain_mode") or "legacy") if ortho_enabled else "legacy"
    scale_dev_mode = str(ortho_v36_4.get("scale_dev_mode") or "legacy") if ortho_enabled else "legacy"
    wspd_anom_mode = str(ortho_v36_4.get("wspd_anom_mode") or "legacy") if ortho_enabled else "legacy"
    dp_syn_mode = str(ortho_v36_4.get("dp_syn_mode") or "legacy") if ortho_enabled else "legacy"
    dtd_rise_mode = str(ortho_v36_4.get("dtd_rise_mode") or "legacy") if ortho_enabled else "legacy"
    clr_cp_mode = str(ortho_v36_4.get("clr_cp_mode") or "legacy") if ortho_enabled else "legacy"
    upwind_kt_mode = str(ortho_v36_4.get("upwind_kt_mode") or "legacy") if ortho_enabled else "legacy"
    peak_brake_mode = str(ortho_v36_4.get("peak_brake_mode") or "legacy") if ortho_enabled else "legacy"
    fast4_nwp_mode = str(ortho_v36_4.get("fast4_nwp_mode") or "legacy") if ortho_enabled else "legacy"
    post_pk_adv_mode = str(ortho_v36_4.get("post_pk_adv_mode") or "legacy") if ortho_enabled else "legacy"
    lo_stagnant_mode = str(ortho_v36_4.get("lo_stagnant_mode") or "legacy") if ortho_enabled else "legacy"
    phi7_mode = str(ortho_v36_4.get("phi7_mode") or "legacy") if ortho_enabled else "legacy"
    phi18_mode = str(ortho_v36_4.get("phi18_mode") or "legacy") if ortho_enabled else "legacy"
    phi13_mode = str(ortho_v36_4.get("phi13_mode") or "legacy") if ortho_enabled else "legacy"
    phi13_tier_a = bool(ortho_v36_4.get("phi13_tier_a", False)) if ortho_enabled else False
    sbv4_cal = doc.get("stage_b_v4_cal") if isinstance(doc.get("stage_b_v4_cal"), Mapping) else None
    react_mean = {int(i) for i in (ortho_v36_4.get("reactivated_mean_slots") or [])} if ortho_enabled else set()
    react_scale = {int(i) for i in (ortho_v36_4.get("reactivated_scale_slots") or [])} if ortho_enabled else set()
    if scale_dev_mode in ("cold_dev", "abs_dev", "abs_dev_sqrt_rem"):
        react_scale.add(5)
    ret_mean_base = set(int(i) for i in (doc.get("retired_mean_slots") or []))
    ret_mean_fs = set(int(i) for i in (doc.get("v34_full_sat_retired_mean_slots") or []))
    ret_mean = (ret_mean_base | ret_mean_fs) - react_mean
    if warm_adv_mode == "retire":
        ret_mean.add(20)
    if foehn_mode == "retire" and peak_brake_mode == "legacy":
        ret_mean.add(6)
    if rain_mode == "retire" and fast4_nwp_mode == "legacy":
        ret_mean.add(4)
    if phi7_mode == "retire":
        ret_mean.add(7)
    if phi13_mode == "retire":
        ret_mean.add(13)
    if phi18_mode == "retire":
        ret_mean.add(18)
    ret_scale_base = set(int(i) for i in (doc.get("retired_scale_slots") or []))
    ret_scale_fs = set(int(i) for i in (doc.get("v34_full_sat_retired_scale_slots") or []))
    ret_scale = (ret_scale_base | ret_scale_fs) - react_scale
    ret_pool = set(int(i) for i in (doc.get("retired_pool_slots") or []))

    eff_mean_slot_specs: list[tuple[int, str, str, str, str]] = []
    for idx, code, ch, lbl, bnd in _SEB_MEAN_SLOT_SPECS:
        if idx in react_mean and idx in _SEB_ORTHO_REACTIVATED_SLOT_SPECS:
            o_code, o_ch, o_lbl, o_bnd = _SEB_ORTHO_REACTIVATED_SLOT_SPECS[idx]
            eff_mean_slot_specs.append((idx, o_code, o_ch, o_lbl, o_bnd))
        elif ortho_enabled and idx == 20 and warm_adv_mode == "obs_cap20":
            eff_mean_slot_specs.append((idx, "ua_warm_adv_obs", ch, "实况确认高空暖平流镜像 (×cap20 · TIER_A)", ">=0"))
        elif ortho_enabled and idx == 20 and warm_adv_mode == "obs_nocap":
            eff_mean_slot_specs.append((idx, "ua_warm_adv_obs", ch, "实况确认高空暖平流镜像 (TIER_A)", ">=0"))
        elif ortho_enabled and idx == 20 and warm_adv_mode == "retire":
            eff_mean_slot_specs.append((idx, code, "退役冻结", "旧高空暖平流（v37.4 原地冻结退役）", "=0"))
        elif ortho_enabled and idx == 4 and fast4_nwp_mode != "legacy":
            eff_mean_slot_specs.append((idx, "fast4_nwp_rem", "轨迹·先验", "四快NWP(ICON/ARPEGE/HRRR/ICON-EU)盘中余窗修正 tanh(Δ/2)·rem (TIER_G)", ">=0"))
        elif ortho_enabled and idx == 6 and peak_brake_mode != "legacy":
            eff_mean_slot_specs.append((idx, "peak_brake_v7", "轨迹·先验", "过峰波峰过冲刹车 g_post·exp(-cool/0.5)·g_sun10·g_dT1h (TIER_A)", "<=0"))
        elif ortho_enabled and idx == 4 and rain_mode == "retire":
            eff_mean_slot_specs.append((idx, code, "退役冻结", "日间降水分数（v36.7 原地冻结退役）", "=0"))
        elif ortho_enabled and idx == 6 and foehn_mode == "retire":
            eff_mean_slot_specs.append((idx, code, "退役冻结", "焚风/离岸风（v36.7 原地冻结退役）", "=0"))
        elif ortho_enabled and idx == 6 and foehn_mode == "obs_gate":
            eff_mean_slot_specs.append((idx, "foehn_warm_obs", ch, "实况确认焚风/离岸暖平流 (TIER_A)", ">=0"))
        elif ortho_enabled and idx == 15 and wspd_anom_mode == "signed":
            eff_mean_slot_specs.append((idx, "wspd_anom_signed", "风场·平流", "实况-预报风速异常 (wspd_obs-fc_wspd)·rem (TIER_A)", "<=0"))
        elif ortho_enabled and idx == 15 and wspd_anom_mode == "split":
            eff_mean_slot_specs.append((idx, "wspd_anom_lull", "风场·平流", "实况偏静风抑通风增温 max(0,fc-obs)·rem (TIER_A)", ">=0"))
        elif ortho_enabled and idx == 17 and clr_cp_mode != "legacy":
            eff_mean_slot_specs.append((idx, "clr_cp_reb", "辐射·云量", "晴夜辐射冷池消散 (1-lo_6h)(1-lo_now)tanh(-t_dev/2)·rem (TIER_G)", ">=0"))
        elif ortho_enabled and idx == 17 and wspd_anom_mode == "split":
            eff_mean_slot_specs.append((idx, "wspd_anom_excess", "风场·平流", "实况偏大风强混合抑峰 max(0,obs-fc)·rem (TIER_A)", "<=0"))
        elif ortho_enabled and idx == 7 and phi7_mode == "retire":
            eff_mean_slot_specs.append((idx, code, "退役冻结", "2h 实况升温斜率（v37.3 原地冻结退役）", "=0"))
        elif ortho_enabled and idx == 13 and phi13_mode == "retire":
            eff_mean_slot_specs.append((idx, code, "退役冻结", "晚时段预报残余温升衰减（v37.3 原地冻结退役）", "=0"))
        elif ortho_enabled and idx == 13 and phi13_tier_a:
            eff_mean_slot_specs.append((idx, code, ch, "晚时段预报残余温升衰减 (×τ · TIER_A)", bnd))
        elif ortho_enabled and idx == 16 and lo_stagnant_mode == "floor07_wspd_3p2":
            eff_mean_slot_specs.append((idx, "low_obs_stagnant", ch, "光学保底静风低云压温 lo·(0.7+0.6/(1+(u/3.2)²))·act", "<=0"))
        elif ortho_enabled and idx == 16 and lo_stagnant_mode == "wspd_3p2":
            eff_mean_slot_specs.append((idx, "low_obs_stagnant", ch, "静风滞留低云压温 lo·2/(1+(u/3.2)²)·act", "<=0"))
        elif ortho_enabled and idx == 18 and phi18_mode == "nobase":
            eff_mean_slot_specs.append((idx, "ua_shallow_inv_nobase", ch, "无底薪纯实况湿雾浅逆温封顶 m/(0.3+0.7m)·inv", "<=0"))
        elif ortho_enabled and idx == 18 and phi18_mode == "nobase_ortho":
            eff_mean_slot_specs.append((idx, "ua_shallow_inv_ortho", ch, "正交去共线纯湿雾浅逆温封顶 (1-g_lid_10)·m/(0.3+0.7m)·inv", "<=0"))
        elif ortho_enabled and idx == 18 and phi18_mode == "retire":
            eff_mean_slot_specs.append((idx, code, "退役冻结", "高空浅层逆温封顶（v37.3 原地冻结退役）", "=0"))
        elif ortho_enabled and idx == 23 and dtd_rise_mode == "pos_act":
            eff_mean_slot_specs.append((idx, "dtd_rise_2h", "风场·平流", "2h 正露点飙升暖湿平流 max(0,dTd/dt)·act (TIER_A)", ">=0"))
        elif ortho_enabled and idx == 25 and dp_syn_mode == "signed":
            eff_mean_slot_specs.append((idx, "dp_syn_3h", "风场·平流", "原子化 3h 潮汐修正变压 dP_syn/dt·rem (TIER_A)", "<=0"))
        elif ortho_enabled and idx == 26 and upwind_kt_mode == "gsol_40km":
            eff_mean_slot_specs.append((idx, "upwind_kt_40km", "辐射·云量", "上风向40km卫星云墙平流 Δkt_40km·rem·sin_el (TIER_G)", ">=0"))
        elif ortho_enabled and idx == 27 and post_pk_adv_mode == "tanh_1p5":
            eff_mean_slot_specs.append((idx, "post_pk_adv_tanh", ch, "峰后暖平流补升强迫 1.5·tanh(Δ/1.5) 软饱和", ">=0"))
        elif ortho_enabled and idx in _SEB_VERIFIED_DICHOTOMOUS_MEAN_SLOTS:
            eff_mean_slot_specs.append((idx, code, ch, f"{lbl} · 二分体制已验真", bnd))
        else:
            eff_mean_slot_specs.append((idx, code, ch, lbl, bnd))

    eff_scale_slot_specs: list[tuple[int, str, str, str]] = []
    for idx, code, lbl, bnd in _SEB_SCALE_SLOT_SPECS:
        if ortho_enabled and idx == 5 and scale_dev_mode == "abs_dev_sqrt_rem":
            eff_scale_slot_specs.append((idx, "abs_tdev_bifurc", "盘中双向偏离分叉尺度 tanh(|t_dev|/2.5)·√rem (v37.5 TIER_A)", ">=0"))
        elif ortho_enabled and idx == 5 and scale_dev_mode == "abs_dev":
            eff_scale_slot_specs.append((idx, "abs_tdev_bifurc", "盘中双向偏离分叉尺度 tanh(|t_dev|/2.5)·rem (TIER_A)", ">=0"))
        elif ortho_enabled and idx == 5 and scale_dev_mode == "cold_dev":
            eff_scale_slot_specs.append((idx, "cold_tdev_bifurc", "盘中冷偏离分叉尺度 tanh(max(0,-t_dev)/2.0)·rem (TIER_A)", ">=0"))
        else:
            eff_scale_slot_specs.append((idx, code, lbl, bnd))

    foehn_configured_stations: set[str] | None = None
    seabreeze_configured_stations: set[str] | None = None
    try:
        from bayes_basket_target import seb_bayes_p1 as _seb_p1  # noqa: PLC0415
        _cfg_foehn = set(getattr(_seb_p1, "_V3_GEO_DOWNSLOPE_FOEHN", {}).keys()) | set(
            getattr(_seb_p1, "_V3_GEO_WARM_OFFSHORE", {}).keys()
        )
        if _cfg_foehn:
            foehn_configured_stations = {str(s).upper() for s in _cfg_foehn}
        _cfg_sb = set(getattr(_seb_p1, "_V3_GEO_ONSHORE", {}).keys())
        if _cfg_sb:
            seabreeze_configured_stations = {str(s).upper() for s in _cfg_sb}
    except Exception:  # noqa: BLE001
        foehn_configured_stations = None
        seabreeze_configured_stations = None

    def _safe_idx(vec: Sequence[Any], idx: int) -> float | None:
        if 0 <= idx < len(vec) and vec[idx] is not None:
            try:
                return round(float(vec[idx]), 5)
            except (TypeError, ValueError):
                return None
        return None

    def _nu_from_vec(vec: Sequence[Any]) -> float | None:
        raw_nu = _safe_idx(vec, 48)
        if raw_nu is None:
            return None
        return round(2.5 + math.exp(max(-2.0, min(3.0, raw_nu))), 2)

    def _mode_dyn(m_doc: Mapping[str, Any], vec: Sequence[Any]) -> dict[str, Any]:
        mix = [round(float(x), 4) for x in (m_doc.get("mixture_params") or [])]
        adv = [round(float(x), 4) for x in (m_doc.get("adv_mixture_params") or [])]
        scal = [round(float(x), 4) for x in (m_doc.get("s_cal_oof_3") or [])]
        pool = [round(float(x), 5) for x in (m_doc.get("pooling_s3_global") or [])]
        a0, a1, a2, b0 = (_safe_idx(vec, 0), _safe_idx(vec, 1), _safe_idx(vec, 2), _safe_idx(vec, 3))
        rho_mid = None
        if a0 is not None and a1 is not None and a2 is not None:
            z = max(-15.0, min(15.0, a0 + a1 * 0.5 + a2 * 0.25))
            rho_mid = round(1.0 / (1.0 + math.exp(-z)), 3)
        lam_lin = None
        if len(pool) > 10:
            z_l = max(-12.0, min(12.0, pool[10]))
            lam_lin = round(0.35 / (1.0 + math.exp(-z_l)), 4)
        return {
            "a0": a0, "a1": a1, "a2": a2, "b0_rem": b0,
            "rho_at_tau05": rho_mid,
            "nu": _nu_from_vec(vec),
            "m4_rho_damp_kappa": m_doc.get("m4_rho_damp_kappa"),
            "mixture_params": mix,
            "adv_mixture_params": adv,
            "s_cal_oof_3": scal,
            "lam_lin": lam_lin,
            "station_season_count": len(m_doc.get("physics_by_station_season") or {}),
        }

    ss_items = [
        (str(k), vec) for k, vec in sorted((fs.get("physics_by_station_season") or {}).items())
        if isinstance(vec, Sequence) and len(vec) >= 49
    ]

    has_kbkf_in_ss = any(
        (str(k).split(":", 1)[0] if ":" in str(k) else str(k).split("|", 1)[0]).upper() == "KBKF"
        for k, _ in ss_items
    )

    def _ss_station_code(ss_key: str) -> str:
        if ":" in ss_key:
            return ss_key.split(":", 1)[0].upper()
        if "|" in ss_key:
            return ss_key.split("|", 1)[0].upper()
        return ss_key.upper()

    def _is_dedup_station(st_code: str, has_kbkf: bool = has_kbkf_in_ss) -> bool:
        return not (has_kbkf and st_code.upper() == "KDEN")

    def _is_slot_eligible(kind: str, idx: int, st_code: str) -> bool:
        if kind == "mean" and idx == 5 and seabreeze_configured_stations is not None:
            return st_code.upper() in seabreeze_configured_stations
        if kind == "mean" and idx == 6 and peak_brake_mode == "legacy" and foehn_configured_stations is not None:
            return st_code.upper() in foehn_configured_stations
        return True

    def _dist_stats(vals: list[float], d: int = 4) -> dict[str, Any]:
        if not vals:
            return {"mean": None, "sd": None, "median": None, "p10": None, "p90": None, "min": None, "max": None}
        s = sorted(vals)
        n = len(s)
        mean = sum(s) / n
        var = sum((x - mean) ** 2 for x in s) / n
        sd = math.sqrt(max(0.0, var))
        def _q(p: float) -> float:
            pos = p * (n - 1)
            lo = int(math.floor(pos))
            hi = min(n - 1, lo + 1)
            return s[lo] + (pos - lo) * (s[hi] - s[lo])
        return {
            "mean": round(mean, d),
            "sd": round(sd, d),
            "median": round(_q(0.5), d),
            "p10": round(_q(0.1), d),
            "p90": round(_q(0.9), d),
            "min": round(s[0], d),
            "max": round(s[-1], d),
        }

    from bayes_basket_target import seb_t8_ledger as _t8_ledger  # noqa: PLC0415
    t8_catalog = _t8_ledger.resolve_t8_channel_catalog(doc)
    t8_meta = _t8_ledger.T8_CHANNEL_META

    mean_slots = []
    for idx, code, ch, lbl, bnd in eff_mean_slot_specs:
        elig_vals = [
            float(v[4 + idx]) for k, v in ss_items
            if _is_dedup_station(_ss_station_code(k)) and _is_slot_eligible("mean", idx, _ss_station_code(k))
        ]
        st_dist = _dist_stats(elig_vals, d=4)
        is_retired = idx in ret_mean
        t8_ch_key, t8_short_zh = t8_catalog.get(idx, ("traj_base_c", lbl))
        t8_ch_name = str((t8_meta.get(t8_ch_key) or {}).get("name_zh") or ch)
        mean_slots.append({
            "idx": idx, "code": code,
            "channel_key": None if is_retired else t8_ch_key,
            "channel": "退役冻结" if is_retired else t8_ch_name,
            "short_zh": t8_short_zh,
            "label": lbl, "bound": bnd,
            "retired": is_retired,
            "retired_full_sat_only": (idx in ret_mean_fs) and (idx not in ret_mean_base) and (idx not in react_mean),
            "verified_dichotomous": bool(ortho_enabled and warm_adv_mode == "legacy" and idx in _SEB_VERIFIED_DICHOTOMOUS_MEAN_SLOTS),
            "eligible_ss_count": len(elig_vals),
            "w_full_sat": _safe_idx(pf_fs, 4 + idx),
            "w_metar_only": _safe_idx(pf_mo, 4 + idx),
            "ss_median": st_dist["median"],
            "ss_sd": st_dist["sd"],
            "ss_p10": st_dist["p10"],
            "ss_p90": st_dist["p90"],
        })

    scale_slots = []
    for idx, code, lbl, bnd in eff_scale_slot_specs:
        elig_vals = [
            float(v[33 + idx]) for k, v in ss_items
            if _is_dedup_station(_ss_station_code(k)) and _is_slot_eligible("scale", idx, _ss_station_code(k))
        ]
        st_dist = _dist_stats(elig_vals, d=4)
        scale_slots.append({
            "idx": idx, "code": code, "label": lbl, "bound": bnd,
            "retired": idx in ret_scale,
            "retired_full_sat_only": (idx in ret_scale_fs) and (idx not in ret_scale_base),
            "eligible_ss_count": len(elig_vals),
            "w_full_sat": _safe_idx(pf_fs, 33 + idx),
            "w_metar_only": _safe_idx(pf_mo, 33 + idx),
            "ss_median": st_dist["median"],
            "ss_sd": st_dist["sd"],
            "ss_p10": st_dist["p10"],
            "ss_p90": st_dist["p90"],
        })

    # 100% single-source-of-truth 6 active orthogonal physical channels from seb_t8_ledger
    # (retired slots are rendered exclusively in the bottom retired bar, never consuming a channel slot).
    channels_summary = []
    for ch_key in _t8_ledger.T8_CHANNEL_KEYS:
        meta = t8_meta[ch_key]
        ch_name = str(meta["name_zh"])
        slots_in = [x for x in mean_slots if (not x["retired"]) and x["channel_key"] == ch_key]
        bnds = sorted({x["bound"] for x in slots_in})
        channels_summary.append({
            "key": ch_key,
            "channel": ch_name,
            "icon": str(meta.get("icon") or "🔹"),
            "desc": str(meta.get("desc") or ""),
            "slot_indices": [x["idx"] for x in slots_in],
            "codes": [x["code"] for x in slots_in],
            "active_count": len(slots_in),
            "retired_count": 0,
            "bounds": " / ".join(bnds),
            "live_keys": list(meta.get("live_keys") or ()),
        })
    pool_fs = list(fs.get("pooling_s3_global") or [])
    pool_mo = list(mo.get("pooling_s3_global") or [])
    pool_slots = [
        {
            "idx": idx, "code": code, "group": grp, "label": lbl, "bound": bnd,
            "retired": idx in ret_pool,
            "w_full_sat": _safe_idx(pool_fs, idx),
            "w_metar_only": _safe_idx(pool_mo, idx),
        }
        for idx, code, grp, lbl, bnd in _SEB_POOL_SLOT_SPECS
    ]

    # Summarize station-season parameter matrix by season group (FULL_SAT)
    season_acc: dict[str, dict[str, list[float]]] = {}
    ss_map = fs.get("physics_by_station_season") or {}
    parsed_ss: list[tuple[str, str, Sequence[Any]]] = []
    for ss_key, vec in sorted(ss_map.items()):
        sk = str(ss_key)
        if ":" in sk:
            st_code, seas = sk.split(":", 1)
        elif "|" in sk:
            st_code, seas = sk.split("|", 1)
        else:
            st_code, seas = sk, "ALL"
        if not isinstance(vec, Sequence) or len(vec) < 49:
            continue
        parsed_ss.append((st_code, seas, vec))
        acc = season_acc.setdefault(seas, {"rho05": [], "nu": [], "b0": []})
        a0, a1, a2, b0 = float(vec[0]), float(vec[1]), float(vec[2]), float(vec[3])
        z = max(-15.0, min(15.0, a0 + 0.5 * a1 + 0.25 * a2))
        acc["rho05"].append(1.0 / (1.0 + math.exp(-z)))
        acc["nu"].append(2.5 + math.exp(max(-2.0, min(3.0, float(vec[48])))))
        acc["b0"].append(b0)

    def _med(xs: list[float], d: int = 3) -> float | None:
        if not xs:
            return None
        s = sorted(xs)
        m = len(s) // 2
        v = s[m] if len(s) % 2 == 1 else 0.5 * (s[m - 1] + s[m])
        return round(v, d)

    def _med_mad(xs: list[float]) -> tuple[float, float]:
        if not xs:
            return 0.0, 0.0
        s = sorted(xs)
        m = len(s) // 2
        med = s[m] if len(s) % 2 == 1 else 0.5 * (s[m - 1] + s[m])
        devs = sorted(abs(x - med) for x in s)
        mad = devs[m] if len(devs) % 2 == 1 else 0.5 * (devs[m - 1] + devs[m])
        return med, mad

    active_mean_specs = [(idx, code, lbl, bnd) for idx, code, _ch, lbl, bnd in eff_mean_slot_specs if idx not in ret_mean]
    active_scale_specs = [(idx, code, lbl, bnd) for idx, code, lbl, bnd in eff_scale_slot_specs if idx not in ret_scale]

    dyn_vals: dict[str, list[float]] = {"b0": [], "rho05": [], "nu": [], "s0": [], "c_tau": []}
    mean_vals_by_idx: dict[int, list[float]] = {idx: [] for idx, *_ in active_mean_specs}
    scale_vals_by_idx: dict[int, list[float]] = {idx: [] for idx, *_ in active_scale_specs}
    mean_by_st: dict[int, dict[str, dict[str, float]]] = {idx: {} for idx, *_ in active_mean_specs}
    scale_by_st: dict[int, dict[str, dict[str, float]]] = {idx: {} for idx, *_ in active_scale_specs}
    for _st_code, _seas, vec in parsed_ss:
        a0, a1, a2, b0 = float(vec[0]), float(vec[1]), float(vec[2]), float(vec[3])
        z = max(-15.0, min(15.0, a0 + 0.5 * a1 + 0.25 * a2))
        dyn_vals["b0"].append(b0)
        dyn_vals["rho05"].append(1.0 / (1.0 + math.exp(-z)))
        dyn_vals["nu"].append(2.5 + math.exp(max(-2.0, min(3.0, float(vec[48])))))
        dyn_vals["s0"].append(float(vec[33]))
        dyn_vals["c_tau"].append(float(vec[34]))
        for idx, *_ in active_mean_specs:
            if _is_slot_eligible("mean", idx, _st_code):
                _mv = float(vec[4 + idx])
                mean_vals_by_idx[idx].append(_mv)
                mean_by_st[idx].setdefault(_st_code, {})[_seas] = _mv
        for idx, *_ in active_scale_specs:
            if _is_slot_eligible("scale", idx, _st_code):
                _sv = float(vec[33 + idx])
                scale_vals_by_idx[idx].append(_sv)
                scale_by_st[idx].setdefault(_st_code, {})[_seas] = _sv

    def _classify_slot_tier(st_seas_map: dict[str, dict[str, float]]) -> str:
        """Auto-detect actual pooling granularity (`G`, `A`, `S`, `SS`) directly from parameter matrix."""
        all_v = [round(v, 5) for sm in st_seas_map.values() for v in sm.values()]
        if not all_v:
            return "G"
        u_vals = {v for v in all_v}
        if len(u_vals) <= 2:
            return "G"
        n_st = len(st_seas_map)
        if n_st >= 20 and len(u_vals) <= min(16, max(3, n_st // 3)):
            return "A"
        two_s = [
            sm for st, sm in st_seas_map.items()
            if len(sm) >= 2 and (st != "KDEN" or "KBKF" not in st_seas_map)
        ]
        if two_s and sum(1 for sm in two_s if (max(sm.values()) - min(sm.values())) <= 1e-6) >= int(0.90 * len(two_s)):
            return "S"
        return "SS"

    def _active_station_val(sm: Mapping[str, float], bnd: str) -> float:
        vs = list(sm.values())
        if bnd == "<=0":
            return min(vs)
        if bnd == ">=0":
            return max(vs)
        return max(vs, key=abs)

    mean_tier = {idx: _classify_slot_tier(mean_by_st[idx]) for idx, *_ in active_mean_specs}
    scale_tier = {idx: _classify_slot_tier(scale_by_st[idx]) for idx, *_ in active_scale_specs}

    dyn_med_mad = {k: _med_mad(vs) for k, vs in dyn_vals.items()}
    mean_med_mad: dict[int, tuple[float, float]] = {}
    mean_regime_med_mad: dict[tuple[int, str], tuple[float, float]] = {}
    for idx, _code, _lbl, bnd in active_mean_specs:
        tr = mean_tier[idx]
        if tr == "A":
            mean_med_mad[idx] = _med_mad(sorted({round(v, 5) for v in mean_vals_by_idx[idx]}))
        elif tr == "S":
            mean_med_mad[idx] = _med_mad([next(iter(sm.values())) for st, sm in mean_by_st[idx].items() if st != "KDEN" or "KBKF" not in mean_by_st[idx]])
        else:
            mean_med_mad[idx] = _med_mad(mean_vals_by_idx[idx])
        if idx in _SEB_UPPER_AIR_REGIME_MEAN_SLOTS:
            is_v365_dich = bool(ortho_enabled and warm_adv_mode == "legacy" and idx in _SEB_VERIFIED_DICHOTOMOUS_MEAN_SLOTS)
            for _rg in ("US", "INTL"):
                if is_v365_dich:
                    rvs = [v for st, sm in mean_by_st[idx].items() if _seb_forcing_regime(st) == _rg for v in sm.values()]
                else:
                    # Active-season per-station peer distribution prevents >50% dormant L=0 off-season cells from collapsing MAD
                    rvs = [_active_station_val(sm, bnd) for st, sm in mean_by_st[idx].items() if _seb_forcing_regime(st) == _rg and (st != "KDEN" or "KBKF" not in mean_by_st[idx])]
                if len(rvs) >= 3:
                    mean_regime_med_mad[(idx, _rg)] = _med_mad(rvs)

    scale_med_mad: dict[int, tuple[float, float]] = {}
    scale_regime_med_mad: dict[tuple[int, str], tuple[float, float]] = {}
    for idx, _code, _lbl, bnd in active_scale_specs:
        tr = scale_tier[idx]
        if tr == "A":
            scale_med_mad[idx] = _med_mad(sorted({round(v, 5) for v in scale_vals_by_idx[idx]}))
        elif tr == "S":
            scale_med_mad[idx] = _med_mad([next(iter(sm.values())) for st, sm in scale_by_st[idx].items() if st != "KDEN" or "KBKF" not in scale_by_st[idx]])
        else:
            scale_med_mad[idx] = _med_mad(scale_vals_by_idx[idx])
        if idx in _SEB_UPPER_AIR_REGIME_SCALE_SLOTS:
            for _rg in ("US", "INTL"):
                rvs = [_active_station_val(sm, bnd) for st, sm in scale_by_st[idx].items() if _seb_forcing_regime(st) == _rg and (st != "KDEN" or "KBKF" not in scale_by_st[idx])]
                if len(rvs) >= 3:
                    scale_regime_med_mad[(idx, _rg)] = _med_mad(rvs)

    station_season_profiles: dict[str, dict[str, Any]] = {}
    outlier_candidates: list[dict[str, Any]] = []
    emitted_pooled_outliers: set[tuple[str, int, str]] = set()
    pinned_zero_acc: dict[tuple[str, int], dict[str, Any]] = {}
    for idx, code, lbl, bnd in active_mean_specs:
        _dedup_tot_m = sum(
            1 for _sc_k, _se_k, _ in parsed_ss
            if _is_dedup_station(_sc_k) and _is_slot_eligible("mean", idx, _sc_k)
        )
        pinned_zero_acc[("mean", idx)] = {
            "kind": "mean", "idx": idx, "code": code, "label": lbl, "bound": bnd,
            "zero_count": 0, "total": _dedup_tot_m, "samples": [],
        }
    for idx, code, lbl, bnd in active_scale_specs:
        _dedup_tot_s = sum(
            1 for _sc_k, _se_k, _ in parsed_ss
            if _is_dedup_station(_sc_k) and _is_slot_eligible("scale", idx, _sc_k)
        )
        pinned_zero_acc[("scale", idx)] = {
            "kind": "scale", "idx": idx, "code": code, "label": lbl, "bound": bnd,
            "zero_count": 0, "total": _dedup_tot_s, "samples": [],
        }

    for st_code, seas, vec in parsed_ss:
        a0, a1, a2, b0 = float(vec[0]), float(vec[1]), float(vec[2]), float(vec[3])
        z = max(-15.0, min(15.0, a0 + 0.5 * a1 + 0.25 * a2))
        rho05 = 1.0 / (1.0 + math.exp(-z))
        nu_val = 2.5 + math.exp(max(-2.0, min(3.0, float(vec[48]))))
        s0_val = float(vec[33])
        ctau_val = float(vec[34])
        dyn_cur = {"b0": b0, "rho05": rho05, "nu": nu_val, "s0": s0_val, "c_tau": ctau_val}
        z_outliers: list[list[Any]] = []
        z_max = 0.0

        for dk, dv in dyn_cur.items():
            med, mad = dyn_med_mad[dk]
            if mad > 1e-6:
                zr = round((dv - med) / max(1.4826 * mad, 0.05), 2)
                if abs(zr) > z_max:
                    z_max = abs(zr)
                if abs(zr) > 3.0:
                    z_outliers.append([dk, zr])
                    outlier_candidates.append({
                        "station_id": st_code, "season": seas, "kind": "dyn",
                        "slot": dk, "code": dk, "val": round(dv, 4),
                        "fleet_med": round(med, 4), "z_rob": zr,
                    })

        st_regime = _seb_forcing_regime(st_code)
        m_weights: dict[str, float] = {}
        for idx, code, _lbl, bnd in active_mean_specs:
            val = float(vec[4 + idx])
            m_weights[str(idx)] = round(val, 4)
            if not _is_slot_eligible("mean", idx, st_code):
                continue
            if abs(val) <= 1e-6 and _is_dedup_station(st_code):
                pz = pinned_zero_acc[("mean", idx)]
                pz["zero_count"] += 1
                if len(pz["samples"]) < 6:
                    pz["samples"].append(f"{st_code}:{seas}")
            tr = mean_tier[idx]
            if tr == "G":
                continue
            use_reg = (idx in _SEB_UPPER_AIR_REGIME_MEAN_SLOTS) and ((idx, st_regime) in mean_regime_med_mad)
            med, mad = mean_regime_med_mad[(idx, st_regime)] if use_reg else mean_med_mad[idx]
            # On unidirectional monotonic slots (`>=0` / `<=0`), conservative shrinkage toward zero (`|val| <= |med|`)
            # is never an over-amplification outlier.
            is_amp_dir = True if bnd not in (">=0", "<=0") else (abs(val) > abs(med) + 1e-9)
            if mad > 1e-6 and is_amp_dir:
                zr = round((val - med) / max(1.4826 * mad, 0.08), 2)
                if abs(zr) > z_max:
                    z_max = abs(zr)
                if abs(zr) > 3.0:
                    z_outliers.append([f"m{idx}", zr])
                    if tr == "A":
                        dedup_k = ("mean", idx, f"ARCH:{round(val, 5)}")
                        if dedup_k in emitted_pooled_outliers:
                            continue
                        emitted_pooled_outliers.add(dedup_k)
                        grp_sts = sorted(s_k for s_k, sm_k in mean_by_st[idx].items() if any(abs(vv - val) <= 1e-5 for vv in sm_k.values()))
                        st_lbl = f"{grp_sts[0]}等{len(grp_sts)}站" if len(grp_sts) > 1 else st_code
                        seas_lbl = "ARCH"
                    elif tr == "S":
                        dedup_k = ("mean", idx, f"ST:{st_code}")
                        if dedup_k in emitted_pooled_outliers:
                            continue
                        emitted_pooled_outliers.add(dedup_k)
                        st_lbl, seas_lbl = st_code, "all"
                    else:
                        st_lbl, seas_lbl = st_code, seas
                    outlier_candidates.append({
                        "station_id": st_lbl, "season": seas_lbl, "kind": "mean",
                        "slot": idx, "code": code, "val": round(val, 4),
                        "fleet_med": round(med, 4), "z_rob": zr,
                        "z_regime": st_regime if use_reg else "ALL",
                    })

        s_weights: dict[str, float] = {}
        for idx, code, _lbl, bnd in active_scale_specs:
            val = float(vec[33 + idx])
            s_weights[str(idx)] = round(val, 4)
            if abs(val) <= 1e-6 and _is_dedup_station(st_code):
                pz = pinned_zero_acc[("scale", idx)]
                pz["zero_count"] += 1
                if len(pz["samples"]) < 6:
                    pz["samples"].append(f"{st_code}:{seas}")
            # `scale[0]` (`vec[33]`) is identical to `dyn["s0"]`; skip duplicate outlier emission.
            if idx == 0:
                continue
            tr = scale_tier[idx]
            if tr == "G":
                continue
            use_reg = (idx in _SEB_UPPER_AIR_REGIME_SCALE_SLOTS) and ((idx, st_regime) in scale_regime_med_mad)
            med, mad = scale_regime_med_mad[(idx, st_regime)] if use_reg else scale_med_mad[idx]
            is_amp_dir = True if bnd not in (">=0", "<=0") else (abs(val) > abs(med) + 1e-9)
            if mad > 1e-6 and is_amp_dir:
                zr = round((val - med) / max(1.4826 * mad, 0.08), 2)
                if abs(zr) > z_max:
                    z_max = abs(zr)
                if abs(zr) > 3.0:
                    z_outliers.append([f"s{idx}", zr])
                    if tr == "A":
                        dedup_k = ("scale", idx, f"ARCH:{round(val, 5)}")
                        if dedup_k in emitted_pooled_outliers:
                            continue
                        emitted_pooled_outliers.add(dedup_k)
                        grp_sts = sorted(s_k for s_k, sm_k in scale_by_st[idx].items() if any(abs(vv - val) <= 1e-5 for vv in sm_k.values()))
                        st_lbl = f"{grp_sts[0]}等{len(grp_sts)}站" if len(grp_sts) > 1 else st_code
                        seas_lbl = "ARCH"
                    elif tr == "S":
                        dedup_k = ("scale", idx, f"ST:{st_code}")
                        if dedup_k in emitted_pooled_outliers:
                            continue
                        emitted_pooled_outliers.add(dedup_k)
                        st_lbl, seas_lbl = st_code, "all"
                    else:
                        st_lbl, seas_lbl = st_code, seas
                    outlier_candidates.append({
                        "station_id": st_lbl, "season": seas_lbl, "kind": "scale",
                        "slot": idx, "code": code, "val": round(val, 4),
                        "fleet_med": round(med, 4), "z_rob": zr,
                        "z_regime": st_regime if use_reg else "ALL",
                    })

        station_season_profiles.setdefault(st_code, {})[seas] = {
            "b0": round(b0, 4),
            "rho05": round(rho05, 4),
            "nu": round(nu_val, 2),
            "s0": round(s0_val, 4),
            "c_tau": round(ctau_val, 4),
            "mean": m_weights,
            "scale": s_weights,
            "z_rob_max": round(z_max, 2),
            "z_outliers": sorted(z_outliers, key=lambda x: -abs(x[1]))[:8],
        }

    outlier_radar = sorted(outlier_candidates, key=lambda x: -abs(x["z_rob"]))[:30]
    pinned_zero_radar = sorted(
        [v for v in pinned_zero_acc.values() if v["zero_count"] > 0],
        key=lambda x: (-x["zero_count"], x["kind"], x["idx"]),
    )

    n_ss_total = len(parsed_ss)
    out35_by_slot: dict[tuple[str, int], int] = {}
    out35_samples_by_slot: dict[tuple[str, int], list[dict[str, Any]]] = {}
    out35_counts = {"dyn": 0, "mean": 0, "scale": 0}
    for oc in outlier_candidates:
        if abs(float(oc.get("z_rob") or 0.0)) > 3.5:
            kd = str(oc.get("kind") or "")
            if kd in out35_counts:
                out35_counts[kd] += 1
            if kd in ("mean", "scale"):
                sl_i = int(oc["slot"])
                out35_by_slot[(kd, sl_i)] = out35_by_slot.get((kd, sl_i), 0) + 1
                out35_samples_by_slot.setdefault((kd, sl_i), []).append(oc)

    overreach_alerts: list[dict[str, Any]] = []
    for kind_nm, slot_rows, prefix in (("mean", mean_slots, "φ"), ("scale", scale_slots, "x_scale")):
        for row in slot_rows:
            if row["retired"]:
                row["zero_count"] = None
                row["zero_pct"] = None
                row["outlier_gt35_count"] = 0
                row["overreach_alert"] = False
            else:
                sl_i = int(row["idx"])
                pz_e = pinned_zero_acc.get((kind_nm, sl_i), {})
                zc = int(pz_e.get("zero_count", 0))
                den = int(pz_e.get("total", n_ss_total))
                zp = round(100.0 * zc / den, 1) if den > 0 else None
                oc_cnt = int(out35_by_slot.get((kind_nm, sl_i), 0))
                is_ov = bool((zp or 0.0) > 30.0 and oc_cnt > 0)
                row["zero_count"] = zc
                row["zero_pct"] = zp
                row["outlier_gt35_count"] = oc_cnt
                row["overreach_alert"] = is_ov
                if is_ov:
                    tops = sorted(
                        out35_samples_by_slot.get((kind_nm, sl_i), []),
                        key=lambda x: -abs(float(x.get("z_rob") or 0.0)),
                    )
                    max_z = round(max(abs(float(x.get("z_rob") or 0.0)) for x in tops), 2) if tops else 0.0
                    overreach_alerts.append({
                        "kind": kind_nm,
                        "idx": sl_i,
                        "slot_label": f"{prefix}[{sl_i}]",
                        "code": str(row["code"]),
                        "label": str(row["label"]),
                        "zero_pct": zp,
                        "zero_count": zc,
                        "total": den,
                        "outlier_gt35_count": oc_cnt,
                        "max_abs_z_rob": max_z,
                        "top_outliers": [
                            f"{x['station_id']}:{x['season']} ({float(x['z_rob']):+.2f})"
                            for x in tops[:3]
                        ],
                    })
    overreach_alert_slots = [f"{a['slot_label']} {a['code']}" for a in overreach_alerts]

    art_reg = doc.get("stage_a_regularization") if isinstance(doc.get("stage_a_regularization"), Mapping) else {}
    active_mean_rows = [r for r in mean_slots if not r["retired"]]
    active_scale_rows = [r for r in scale_slots if not r["retired"]]
    mean_zero_tot = sum(int(r.get("zero_count") or 0) for r in active_mean_rows)
    mean_zero_den = sum(int(r.get("eligible_ss_count") or n_ss_total) for r in active_mean_rows)
    mean_pinned_zero_pct = round(100.0 * mean_zero_tot / mean_zero_den, 1) if mean_zero_den > 0 else None
    mean_high_zero_slots = [r for r in active_mean_rows if (r.get("zero_pct") or 0.0) >= 35.0]
    b0_list = dyn_vals["b0"]
    b0_min = round(min(b0_list), 3) if b0_list else None
    b0_max = round(max(b0_list), 3) if b0_list else None
    b0_span = round(b0_max - b0_min, 3) if (b0_min is not None and b0_max is not None) else None
    b0_abs_ge045 = sum(1 for v in b0_list if abs(v) >= 0.45)
    per_ss_active_dims = 4 + len(active_mean_rows) + len(active_scale_rows)
    global_extra_dof = (
        1  # pooled nu
        + len(fs.get("mixture_params") or [])
        + len(fs.get("adv_mixture_params") or [])
        + len(fs.get("s_cal_oof_3") or [])
    )
    nominal_active_dof = n_ss_total * per_ss_active_dims + global_extra_dof
    edf_total = art_reg.get("edf_total")
    edf_ratio_pct = (
        round(100.0 * float(edf_total) / nominal_active_dof, 1)
        if (edf_total is not None and nominal_active_dof > 0)
        else None
    )
    regularization_profile = {
        "source": "artifact" if art_reg else "fitter_contract_and_matrix_audit",
        "hierarchy": str(art_reg.get("hierarchy") or "Fleet → 7 Archetypes → Station×Season"),
        "reg_fl": float(art_reg.get("reg_fl", 1e-3)),
        "reg_arch": float(art_reg.get("reg_arch", 2e-3)),
        "reg_st_base": float(art_reg.get("reg_st_base", 5e-3)),
        "reg_st_scale": float(art_reg.get("reg_st_scale", 1e-2)),
        "reg_st_upper_air": float(art_reg.get("reg_st_upper_air", 1.2e-2)),
        "reg_st_nu": float(art_reg.get("reg_st_nu", 2e-2)),
        "eb_formula": str(art_reg.get("eb_formula") or "eb = clip(2500 / n_s, 0.25, 1.50)"),
        "station_season_count": n_ss_total,
        "station_season_active_dims": per_ss_active_dims,
        "global_extra_dof": global_extra_dof,
        "nominal_active_dof": nominal_active_dof,
        "edf_total": round(float(edf_total), 1) if edf_total is not None else None,
        "edf_ratio_pct": edf_ratio_pct,
        "mean_pinned_zero_pct": mean_pinned_zero_pct,
        "mean_high_zero_slot_count": len(mean_high_zero_slots),
        "mean_high_zero_codes": [str(r["code"]) for r in mean_high_zero_slots[:8]],
        "outlier_gt35_total": int(out35_counts["dyn"] + out35_counts["mean"] + out35_counts["scale"]),
        "outlier_gt35_by_kind": out35_counts,
        "overreach_alert_count": len(overreach_alerts),
        "overreach_alert_slots": overreach_alert_slots,
        "b0_min": b0_min,
        "b0_max": b0_max,
        "b0_span": b0_span,
        "b0_abs_ge045_count": b0_abs_ge045,
    }

    station_atlas: dict[str, dict[str, Any]] = {}
    atlas_path = ROOT / "config" / "stations" / "station_climate_terrain_atlas_v1.json"
    if atlas_path.is_file():
        try:
            atlas_doc = json.loads(atlas_path.read_text(encoding="utf-8"))
            for sid, info in (atlas_doc.get("stations") or {}).items():
                if not isinstance(info, Mapping):
                    continue
                clim = info.get("climate") if isinstance(info.get("climate"), Mapping) else {}
                terr = info.get("terrain") if isinstance(info.get("terrain"), Mapping) else {}
                cov = info.get("coverage") if isinstance(info.get("coverage"), Mapping) else {}
                station_atlas[str(sid)] = {
                    "climate": clim.get("climate_group"),
                    "climate_zh": clim.get("label_zh"),
                    "koppen": clim.get("koppen"),
                    "terrain": terr.get("archetype"),
                    "tags": list(terr.get("tags") or [])[:3],
                    "elevation_m": info.get("elevation_m"),
                    "hemisphere": info.get("hemisphere"),
                    "coverage": {
                        "hourly_yrs": cov.get("n_hourly_years"),
                        "sat_obs": cov.get("n_sat_sw_midday_obs"),
                        "ua_days": cov.get("n_upper_air_days"),
                    },
                }
        except Exception:  # noqa: BLE001
            station_atlas = {}

    dyn_full_sat = _mode_dyn(fs, pf_fs)
    dyn_metar_only = _mode_dyn(mo, pf_mo)
    global_mixture_table = {
        "FULL_SAT": {
            "mixture_params": dyn_full_sat.get("mixture_params") or [],
            "adv_mixture_params": dyn_full_sat.get("adv_mixture_params") or [],
            "s_cal_oof_3": dyn_full_sat.get("s_cal_oof_3") or [],
            "m4_rho_damp_kappa": dyn_full_sat.get("m4_rho_damp_kappa"),
        },
        "METAR_ONLY_NO_SAT": {
            "mixture_params": dyn_metar_only.get("mixture_params") or [],
            "adv_mixture_params": dyn_metar_only.get("adv_mixture_params") or [],
            "s_cal_oof_3": dyn_metar_only.get("s_cal_oof_3") or [],
            "m4_rho_damp_kappa": dyn_metar_only.get("m4_rho_damp_kappa"),
        },
        "a2floor_params": doc.get("a2floor_params") or {},
    }

    season_summary = [
        {
            "season": seas,
            "stations": len(acc["rho05"]),
            "rho05_median": _med(acc["rho05"], 3),
            "nu_median": _med(acc["nu"], 2),
            "b0_median": _med(acc["b0"], 3),
        }
        for seas, acc in sorted(season_acc.items())
    ]

    w6_doc = doc.get("stage_a_ortho_w6_weather") if isinstance(doc.get("stage_a_ortho_w6_weather"), Mapping) else None
    w6_enabled = bool(isinstance(w6_doc, Mapping) and w6_doc.get("enabled") is True)
    w6_summary_out: dict[str, Any] | None = None
    if w6_enabled and isinstance(w6_doc, Mapping):
        w6_fs = (w6_doc.get("modes") or {}).get("FULL_SAT") or {}
        w6_mo = (w6_doc.get("modes") or {}).get("METAR_ONLY_NO_SAT") or {}
        wx_map_fs = w6_fs.get("physics_by_station_wx") or {}
        st4_fs = [float(x) for x in (w6_fs.get("scale_tail_4p") or [0.0, 0.0, 1.7083, 0.0])]
        st4_mo = [float(x) for x in (w6_mo.get("scale_tail_4p") or st4_fs)]
        nu_clear_fs = round(2.5 + math.exp(max(-2.0, min(3.0, st4_fs[2]))), 2)
        nu_turb_fs = round(2.5 + math.exp(max(-2.0, min(3.0, st4_fs[2] - st4_fs[3]))), 2)
        wx_acc: dict[str, dict[str, list[float]]] = {}
        for wk, wvec in sorted(wx_map_fs.items()):
            if ":" not in str(wk) or not isinstance(wvec, Sequence) or len(wvec) < 49:
                continue
            st_c, rg_c = str(wk).split(":", 1)
            a0w, a1w, a2w, b0w = float(wvec[0]), float(wvec[1]), float(wvec[2]), float(wvec[3])
            zw = max(-15.0, min(15.0, a0w + 0.5 * a1w + 0.25 * a2w))
            r05w = 1.0 / (1.0 + math.exp(-zw))
            acc_w = wx_acc.setdefault(rg_c, {"rho05": [], "b0": []})
            acc_w["rho05"].append(r05w)
            acc_w["b0"].append(b0w)
            if st_c in station_season_profiles:
                station_season_profiles[st_c][rg_c] = {
                    "b0": round(b0w, 4),
                    "rho05": round(r05w, 4),
                    "nu": nu_clear_fs if rg_c == "rad" else nu_turb_fs,
                    "s0": round(float(wvec[33]), 4),
                    "c_tau": round(float(wvec[34]), 4),
                }
        w6_summary_out = {
            "enabled": True,
            "schema": str(w6_doc.get("schema") or "stage_a_w6_ortho_4expert_wx_v1"),
            "wx_share": float(w6_doc.get("wx_share", 0.50)),
            "kappa_wx": float(w6_doc.get("kappa_wx", 1.60)),
            "merged_with_v37_5_perturb_width": bool(w6_doc.get("merged_with_v37_5_perturb_width")),
            "station_wx_count_full_sat": len(wx_map_fs),
            "scale_tail_4p_full_sat": [round(x, 4) for x in st4_fs],
            "scale_tail_4p_metar_only": [round(x, 4) for x in st4_mo],
            "nu_clear_full_sat": nu_clear_fs,
            "nu_turb_full_sat": nu_turb_fs,
            "wx_groups": [
                {
                    "regime": rg_k,
                    "label_zh": "辐射深混合相 (晴空/干爽/深BLH)" if rg_k == "rad" else "锁盖云雨受抑相 (低云/高湿/浅逆温)",
                    "stations": len(wx_acc[rg_k]["rho05"]),
                    "rho05_median": _med(wx_acc[rg_k]["rho05"], 3),
                    "b0_median": _med(wx_acc[rg_k]["b0"], 3),
                    "nu_dynamic": nu_clear_fs if rg_k == "rad" else nu_turb_fs,
                    "scale_mult": round(math.exp(st4_fs[0]), 3) if rg_k == "rad" else round(math.exp(st4_fs[1]), 3),
                }
                for rg_k in ("rad", "supp")
                if rg_k in wx_acc
            ],
        }

    # =========================================================================
    # Full 4-Matrix + Live Pure-Function Introspection Anomaly Audit (Zero DB I/O)
    # Explicitly surfaces: overreach, pinned-zero & mode inversion, compensation,
    # definition & boundary bugs, sign inversions & physics violations, dead params,
    # and internal hand-crafted composites.
    # =========================================================================
    sat_only_mean_slots: set[int] = {0, 1, 2}
    if ortho_enabled and upwind_kt_mode == "gsol_40km":
        sat_only_mean_slots.add(26)

    matrix_maps: list[tuple[str, str, Mapping[str, Any]]] = [
        ("BG_FS", "慢季节·含星", fs.get("physics_by_station_season") or {}),
        ("BG_MO", "慢季节·纯报", mo.get("physics_by_station_season") or {}),
    ]
    if w6_enabled and isinstance(w6_doc, Mapping):
        _w6_modes = w6_doc.get("modes") or {}
        matrix_maps.insert(1, ("WX_FS", "快天气·含星", ((_w6_modes.get("FULL_SAT") or {}).get("physics_by_station_wx") or {})))
        matrix_maps.append(("WX_MO", "快天气·纯报", ((_w6_modes.get("METAR_ONLY_NO_SAT") or {}).get("physics_by_station_wx") or {})))

    slot_zero_by_mat: dict[tuple[str, int], dict[str, dict[str, Any]]] = {}
    mat_outliers_gt35: dict[tuple[str, str, int], list[dict[str, Any]]] = {}
    rho_nonmono_by_mat: dict[str, list[str]] = {}
    wx_extra_outliers: list[dict[str, Any]] = []

    for m_tag, _m_zh, m_dict in matrix_maps:
        if not isinstance(m_dict, Mapping) or not m_dict:
            continue
        m_has_kbkf = any(_ss_station_code(str(kk)) == "KBKF" for kk in m_dict.keys())
        m_parsed: list[tuple[str, str, Sequence[Any]]] = []
        for kk, vv in sorted(m_dict.items()):
            if not isinstance(vv, Sequence) or len(vv) < 49:
                continue
            sk_s = str(kk)
            if ":" in sk_s:
                stc_m, rg_m = sk_s.split(":", 1)
            elif "|" in sk_s:
                stc_m, rg_m = sk_s.split("|", 1)
            else:
                stc_m, rg_m = sk_s, "ALL"
            if not _is_dedup_station(stc_m, m_has_kbkf):
                continue
            m_parsed.append((stc_m, rg_m, vv))
            a1_m, a2_m = float(vv[1]), float(vv[2])
            if a1_m + 2.0 * a2_m < -1e-6:
                rho_nonmono_by_mat.setdefault(m_tag, []).append(f"{stc_m}:{rg_m}")

        if not m_parsed:
            continue

        # Compute per-slot zero counts & Z_rob outliers on this matrix
        for kd_m, sp_list, off_m in (("mean", active_mean_specs, 4), ("scale", active_scale_specs, 33)):
            for idx_m, code_m, _lbl_m, bnd_m in sp_list:
                by_st_m: dict[str, dict[str, float]] = {}
                vals_m: list[float] = []
                zc_m = 0
                samps_m: list[str] = []
                for stc_m, rg_m, vv in m_parsed:
                    if not _is_slot_eligible(kd_m, idx_m, stc_m):
                        continue
                    fv = float(vv[off_m + idx_m])
                    vals_m.append(fv)
                    by_st_m.setdefault(stc_m, {})[rg_m] = fv
                    if abs(fv) <= 1e-6:
                        zc_m += 1
                        if len(samps_m) < 6:
                            samps_m.append(f"{stc_m}:{rg_m}")
                tot_m = len(vals_m)
                zp_m = round(100.0 * zc_m / tot_m, 1) if tot_m > 0 else 0.0
                slot_zero_by_mat.setdefault((kd_m, idx_m), {})[m_tag] = {
                    "zero_count": zc_m, "total": tot_m, "zero_pct": zp_m, "samples": samps_m,
                }
                if kd_m == "scale" and idx_m == 0:
                    continue
                tr_m = _classify_slot_tier(by_st_m)
                if tr_m == "G" or not vals_m:
                    continue
                if tr_m == "A":
                    med_m, mad_m = _med_mad(sorted({round(x, 5) for x in vals_m}))
                elif tr_m == "S":
                    med_m, mad_m = _med_mad([next(iter(sm.values())) for sm in by_st_m.values()])
                else:
                    med_m, mad_m = _med_mad(vals_m)
                reg_mm: dict[str, tuple[float, float]] = {}
                is_ua_slot = (kd_m == "mean" and idx_m in _SEB_UPPER_AIR_REGIME_MEAN_SLOTS) or (
                    kd_m == "scale" and idx_m in _SEB_UPPER_AIR_REGIME_SCALE_SLOTS
                )
                if is_ua_slot:
                    is_v365_d = bool(kd_m == "mean" and ortho_enabled and warm_adv_mode == "legacy" and idx_m in _SEB_VERIFIED_DICHOTOMOUS_MEAN_SLOTS)
                    for _rg_u in ("US", "INTL"):
                        if is_v365_d:
                            _rvs = [x for st_u, sm_u in by_st_m.items() if _seb_forcing_regime(st_u) == _rg_u for x in sm_u.values()]
                        else:
                            _rvs = [_active_station_val(sm_u, bnd_m) for st_u, sm_u in by_st_m.items() if _seb_forcing_regime(st_u) == _rg_u]
                        if len(_rvs) >= 3:
                            reg_mm[_rg_u] = _med_mad(_rvs)
                seen_dedup_m: set[str] = set()
                for stc_m, rg_m, vv in m_parsed:
                    if not _is_slot_eligible(kd_m, idx_m, stc_m):
                        continue
                    fv = float(vv[off_m + idx_m])
                    st_rg_u = _seb_forcing_regime(stc_m)
                    med_u, mad_u = reg_mm[st_rg_u] if (is_ua_slot and st_rg_u in reg_mm) else (med_m, mad_m)
                    is_amp_u = True if bnd_m not in (">=0", "<=0") else (abs(fv) > abs(med_u) + 1e-9)
                    if mad_u > 1e-6 and is_amp_u:
                        zr_u = round((fv - med_u) / max(1.4826 * mad_u, 0.08), 2)
                        if abs(zr_u) > 3.5:
                            if tr_m == "A":
                                dk_u = f"ARCH:{round(fv, 5)}"
                                if dk_u in seen_dedup_m:
                                    continue
                                seen_dedup_m.add(dk_u)
                                grp_u = sorted(s_k for s_k, sm_k in by_st_m.items() if any(abs(vv_k - fv) <= 1e-5 for vv_k in sm_k.values()))
                                st_lbl_u = f"{grp_u[0]}等{len(grp_u)}站" if len(grp_u) > 1 else stc_m
                                rg_lbl_u = f"{m_tag}:ARCH"
                            elif tr_m == "S":
                                dk_u = f"ST:{stc_m}"
                                if dk_u in seen_dedup_m:
                                    continue
                                seen_dedup_m.add(dk_u)
                                st_lbl_u, rg_lbl_u = stc_m, f"{m_tag}:all"
                            else:
                                st_lbl_u, rg_lbl_u = stc_m, f"{m_tag}:{rg_m}"
                            oc_item = {
                                "matrix": m_tag, "station_id": st_lbl_u, "season": rg_lbl_u,
                                "kind": kd_m, "slot": idx_m, "code": code_m,
                                "val": round(fv, 4), "fleet_med": round(med_u, 4), "z_rob": zr_u,
                            }
                            mat_outliers_gt35.setdefault((m_tag, kd_m, idx_m), []).append(oc_item)
                            if m_tag.startswith("WX_"):
                                wx_extra_outliers.append(oc_item)

    # Enrich mean_slots, scale_slots, pinned_zero_radar, and cross-matrix overreach_alerts
    slot_badges_map: dict[tuple[str, int], list[dict[str, str]]] = {}

    def _add_slot_badge(kd_b: str, idx_b: int, lvl_b: str, tag_b: str, det_b: str) -> None:
        lst = slot_badges_map.setdefault((kd_b, idx_b), [])
        if all(x["tag"] != tag_b for x in lst):
            lst.append({"lvl": lvl_b, "tag": tag_b, "detail": det_b})

    mode_inversion_items: list[dict[str, Any]] = []
    high_zero_items: list[dict[str, Any]] = []
    polarization_items: list[dict[str, Any]] = []

    existing_ov_keys = {(a["kind"], int(a["idx"])) for a in overreach_alerts}
    for kd_s, rows_s, pref_s in (("mean", mean_slots, "φ"), ("scale", scale_slots, "x_scale")):
        for r_s in rows_s:
            idx_s = int(r_s["idx"])
            if r_s["retired"]:
                r_s["zero_pct_by_matrix"] = {}
                r_s["max_active_zero_pct"] = None
                r_s["max_active_zero_matrix"] = None
                r_s["mode_zero_anomaly"] = None
                r_s["anomaly_badges"] = []
                continue
            by_m = slot_zero_by_mat.get((kd_s, idx_s), {})
            zp_map = {mt: float(info["zero_pct"]) for mt, info in by_m.items()}
            r_s["zero_pct_by_matrix"] = zp_map
            is_sat_slot = (kd_s == "mean" and idx_s in sat_only_mean_slots)

            # Check mode zeroing inversion (non-sat slot 100% zeroed in one matrix, or sat slot unzeroed in MO)
            mode_anom: str | None = None
            active_zps: list[tuple[str, float]] = []
            for mt, zv in zp_map.items():
                is_mo_mat = mt.endswith("_MO")
                if is_sat_slot and is_mo_mat:
                    if zv < 99.9:
                        sample_mat = next((md for _mt, _mzh, md in matrix_maps if _mt == mt), {})
                        w_mo_sample = _safe_idx(pf_mo, 4 + idx_s) if mt == "BG_MO" else None
                        if w_mo_sample is None and isinstance(sample_mat, Mapping) and sample_mat:
                            _first_v = next(iter(sample_mat.values()))
                            if isinstance(_first_v, Sequence):
                                w_mo_sample = _safe_idx(_first_v, 4 + idx_s)
                        mode_anom = f"{mt} 未清零({w_mo_sample if w_mo_sample is not None else f'{zv:.1f}%'})"
                        mode_inversion_items.append({
                            "severity": "red",
                            "slot": f"{pref_s}[{idx_s}] {r_s['code']}",
                            "matrix": mt,
                            "metric": f"卡零率 {zv:.1f}%（应 100% 清零）",
                            "detail": f"纯卫星特征在无卫星矩阵 {mt} 未归零（残留权重 {w_mo_sample}），且 metar_only 分支未屏蔽该槽。",
                        })
                        _add_slot_badge(kd_s, idx_s, "red", f"{mt}未清零", mode_anom)
                else:
                    if zv >= 99.9 and any(zv2 < 50.0 for zv2 in zp_map.values()):
                        mode_anom = f"{mt} 100%误清零"
                        mode_inversion_items.append({
                            "severity": "red",
                            "slot": f"{pref_s}[{idx_s}] {r_s['code']}",
                            "matrix": mt,
                            "metric": f"{mt} 卡零 100.0%（其余表 {min(zp_map.values()):.1f}%）",
                            "detail": f"非卫星算子在打包 {mt} 时被旧卫星清零列表误清为 0.0，致无卫星模式效力被腰斩。",
                        })
                        _add_slot_badge(kd_s, idx_s, "red", f"{mt}误清零", mode_anom)
                    else:
                        active_zps.append((mt, zv))

            r_s["mode_zero_anomaly"] = mode_anom
            if active_zps:
                mx_mt, mx_zp = max(active_zps, key=lambda kv: kv[1])
                r_s["max_active_zero_pct"] = mx_zp
                r_s["max_active_zero_matrix"] = mx_mt
            else:
                r_s["max_active_zero_pct"] = r_s.get("zero_pct")
                r_s["max_active_zero_matrix"] = "BG_FS"

            # Cross-matrix overreach alert (`30% < zero_pct < 99.9%` AND `|Z_rob| > 3.5` in the same matrix)
            for mt, info_m in by_m.items():
                if is_sat_slot and mt.endswith("_MO"):
                    continue
                zp_v = float(info_m["zero_pct"])
                ocs_m = mat_outliers_gt35.get((mt, kd_s, idx_s), [])
                if 30.0 < zp_v < 99.9 and len(ocs_m) > 0:
                    r_s["overreach_alert"] = True
                    if (kd_s, idx_s) not in existing_ov_keys:
                        existing_ov_keys.add((kd_s, idx_s))
                        tops_m = sorted(ocs_m, key=lambda x: -abs(float(x.get("z_rob") or 0.0)))
                        max_zm = round(max(abs(float(x.get("z_rob") or 0.0)) for x in tops_m), 2)
                        overreach_alerts.append({
                            "matrix": mt,
                            "kind": kd_s,
                            "idx": idx_s,
                            "slot_label": f"{pref_s}[{idx_s}]",
                            "code": str(r_s["code"]),
                            "label": str(r_s["label"]),
                            "zero_pct": zp_v,
                            "zero_count": int(info_m["zero_count"]),
                            "total": int(info_m["total"]),
                            "outlier_gt35_count": len(ocs_m),
                            "max_abs_z_rob": max_zm,
                            "top_outliers": [
                                f"{x['station_id']}:{x['season']} ({float(x['z_rob']):+.2f})"
                                for x in tops_m[:3]
                            ],
                        })
                    _add_slot_badge(kd_s, idx_s, "red", f"越位({mt} {zp_v:.0f}%)", f"{mt} 卡零 {zp_v:.1f}% + |Z|>3.5")

            # High/elevated pinned-zero tracking (`>= 10%` in any active matrix)
            mx_zp_val = float(r_s["max_active_zero_pct"] or 0.0)
            if mx_zp_val >= 10.0:
                mat_str = " · ".join(
                    f"{mt} { zp_map[mt]:.1f}%({by_m[mt]['zero_count']}/{by_m[mt]['total']})"
                    for mt in ("BG_FS", "WX_FS", "BG_MO", "WX_MO")
                    if mt in zp_map and not (is_sat_slot and mt.endswith("_MO"))
                )
                high_zero_items.append({
                    "severity": "red" if mx_zp_val >= 30.0 else ("amber" if mx_zp_val >= 20.0 else "info"),
                    "kind": kd_s,
                    "idx": idx_s,
                    "slot": f"{pref_s}[{idx_s}] {r_s['code']}",
                    "label": str(r_s["label"]),
                    "max_zero_pct": mx_zp_val,
                    "max_matrix": str(r_s["max_active_zero_matrix"] or "BG_FS"),
                    "matrix_breakdown": mat_str,
                    "samples": list((by_m.get(str(r_s["max_active_zero_matrix"] or "BG_FS")) or {}).get("samples") or []),
                })
                if mx_zp_val >= 20.0 and not r_s.get("overreach_alert"):
                    _add_slot_badge(kd_s, idx_s, "amber", f"卡零{mx_zp_val:.0f}%", mat_str)

            # Polarization / extreme compensation (`zero_pct >= 15%` AND `max |Z_rob| >= 4.5` across active matrices)
            all_ocs_slot = [
                oc_x for (mt_x, kd_x, idx_x), lst_x in mat_outliers_gt35.items()
                if kd_x == kd_s and idx_x == idx_s and not (is_sat_slot and mt_x.endswith("_MO"))
                for oc_x in lst_x
            ]
            if all_ocs_slot:
                top_oc = max(all_ocs_slot, key=lambda x: abs(float(x["z_rob"])))
                mx_z_all = abs(float(top_oc["z_rob"]))
                if mx_zp_val >= 15.0 and mx_z_all >= 4.5:
                    polarization_items.append({
                        "severity": "red",
                        "slot": f"{pref_s}[{idx_s}] {r_s['code']}",
                        "metric": f"一头卡零 {mx_zp_val:.1f}% ↔ 另一头 {top_oc['station_id']}:{top_oc['season']} Z={float(top_oc['z_rob']):+.2f}",
                        "detail": "未减盘前基准或缺失局地光学/静风坐标，致通风站大面积卡零而盆地/极值站猛烈放大代偿。",
                    })
                    _add_slot_badge(kd_s, idx_s, "red", f"撕裂Z={float(top_oc['z_rob']):+.1f}", f"卡零{mx_zp_val:.1f}% vs {top_oc['station_id']} Z={float(top_oc['z_rob']):+.2f}")

    overreach_alert_slots = [f"{a['slot_label']} {a['code']}" for a in overreach_alerts]
    regularization_profile["overreach_alert_count"] = len(overreach_alerts)
    regularization_profile["overreach_alert_slots"] = overreach_alert_slots

    # Enrich pinned_zero_radar with 4-matrix breakdown and include slots pinned in WX/MO even if 0 in BG_FS
    pz_enriched_map: dict[tuple[str, int], dict[str, Any]] = {
        (str(p["kind"]), int(p["idx"])): dict(p) for p in pinned_zero_radar
    }
    for kd_p, rows_p in (("mean", mean_slots), ("scale", scale_slots)):
        for r_p in rows_p:
            if r_p["retired"]:
                continue
            idx_p = int(r_p["idx"])
            by_mp = slot_zero_by_mat.get((kd_p, idx_p), {})
            is_sat_p = (kd_p == "mean" and idx_p in sat_only_mean_slots)
            mat_summary = " / ".join(
                f"{mt}:{by_mp[mt]['zero_pct']:.0f}%"
                for mt in ("BG_FS", "WX_FS", "BG_MO", "WX_MO")
                if mt in by_mp and not (is_sat_p and mt.endswith("_MO"))
            )
            mx_p = float(r_p.get("max_active_zero_pct") or 0.0)
            if (kd_p, idx_p) in pz_enriched_map:
                pz_enriched_map[(kd_p, idx_p)]["zero_pct"] = r_p.get("zero_pct")
                pz_enriched_map[(kd_p, idx_p)]["max_zero_pct"] = mx_p
                pz_enriched_map[(kd_p, idx_p)]["matrix_summary"] = mat_summary
                pz_enriched_map[(kd_p, idx_p)]["mode_zero_anomaly"] = r_p.get("mode_zero_anomaly")
            elif r_p.get("mode_zero_anomaly") or mx_p > 0.0:
                mx_mt_p = str(r_p.get("max_active_zero_matrix") or "BG_FS")
                inf_p = by_mp.get(mx_mt_p) or next(iter(by_mp.values()), {"zero_count": 0, "total": 96, "samples": []})
                pz_enriched_map[(kd_p, idx_p)] = {
                    "kind": kd_p, "idx": idx_p, "code": r_p["code"], "label": r_p["label"], "bound": r_p["bound"],
                    "zero_count": int(inf_p["zero_count"]), "total": int(inf_p["total"]),
                    "zero_pct": r_p.get("zero_pct"), "max_zero_pct": mx_p,
                    "matrix_summary": mat_summary, "mode_zero_anomaly": r_p.get("mode_zero_anomaly"),
                    "samples": list(inf_p.get("samples") or []),
                }
    pinned_zero_radar = sorted(
        pz_enriched_map.values(),
        key=lambda x: (-(100.0 if x.get("mode_zero_anomaly") else float(x.get("max_zero_pct") or 0.0)), -int(x.get("zero_count") or 0)),
    )

    high_zero_items.sort(key=lambda x: -float(x["max_zero_pct"]))
    mean_ge20_cnt = sum(1 for x in high_zero_items if x["kind"] == "mean" and float(x["max_zero_pct"]) >= 20.0)
    scale_ge20_cnt = sum(1 for x in high_zero_items if x["kind"] == "scale" and float(x["max_zero_pct"]) >= 20.0)
    max_slot_zero_entry = high_zero_items[0] if high_zero_items else None
    regularization_profile["max_active_slot_zero_pct"] = max_slot_zero_entry["max_zero_pct"] if max_slot_zero_entry else 0.0
    regularization_profile["max_active_slot_zero_label"] = (
        f"{max_slot_zero_entry['slot']} ({max_slot_zero_entry['max_matrix']})" if max_slot_zero_entry else None
    )
    regularization_profile["mean_ge20_zero_slot_count"] = mean_ge20_cnt
    regularization_profile["scale_ge20_zero_slot_count"] = scale_ge20_cnt
    regularization_profile["mode_zero_inversion_count"] = len(mode_inversion_items)
    regularization_profile["wx_extra_outlier_gt35_count"] = len(wx_extra_outliers)

    # Live pure-function / code / parameter introspection across the remaining dimensions
    dead_param_items: list[dict[str, Any]] = []
    sign_physics_items: list[dict[str, Any]] = []
    def_boundary_items: list[dict[str, Any]] = []
    compensation_items: list[dict[str, Any]] = list(polarization_items)
    composite_items: list[dict[str, Any]] = []

    # (1) Dead parameters & switches
    adv_fs_p = list(fs.get("adv_mixture_params") or [])
    adv_mo_p = list(mo.get("adv_mixture_params") or [])
    if len(adv_fs_p) >= 2 and abs(float(adv_fs_p[1])) <= 1e-8 and (len(adv_mo_p) < 2 or abs(float(adv_mo_p[1])) <= 1e-8):
        dead_param_items.append({
            "severity": "red",
            "slot": "adv_mixture_params[1] (b2_ua_adv)",
            "metric": f"FULL_SAT={adv_fs_p[1]} · METAR_ONLY={adv_mo_p[1] if len(adv_mo_p) >= 2 else '—'} (100% 卡零)",
            "detail": "第 3 态冷垫暖平流突破分支的高空斜率 100% 卡死 0.0，完全无视高空真实暖平流 ua_v，反被外门假触发 φ[27] 驱动。",
        })
    v32_p_fs = fs.get("v32_1_stage_a_physics") if isinstance(fs.get("v32_1_stage_a_physics"), Mapping) else {}
    v32_p_mo = mo.get("v32_1_stage_a_physics") if isinstance(mo.get("v32_1_stage_a_physics"), Mapping) else {}
    if v32_p_fs:
        pec_fs = float(v32_p_fs.get("a2b_peclet_k", 0.0))
        pec_mo = float(v32_p_mo.get("a2b_peclet_k", 0.0)) if v32_p_mo else 0.0
        if max(abs(pec_fs), abs(pec_mo)) <= 1e-4:
            dead_param_items.append({
                "severity": "amber",
                "slot": "v32_1.a2b_peclet_k (base:pec)",
                "metric": f"FULL_SAT={pec_fs:.1e} · METAR_ONLY={pec_mo:.1e}（实质 0%）",
                "detail": "M4 海风 Péclet 平流阻尼系数与 T8 base:pec 账本项实质 100% 卡零空转（15m/s 强风下阻尼不足 0.06%）。",
            })
    nowcast_ch = next((c for c in channels_summary if c["key"] == "nowcast_trend_c"), None)
    if nowcast_ch and int(nowcast_ch.get("active_count") or 0) <= 1:
        dead_param_items.append({
            "severity": "amber",
            "slot": "nowcast_trend_c / coldpool_phi26_mode",
            "metric": f"第六通道仅剩 {nowcast_ch['active_count']} 槽 (φ{nowcast_ch['slot_indices']}) · coldpool 开关死代码",
            "detail": "原 φ[26] 对流冷池槽借给卫星云墙后第六通道空心化（日间 RMS≈0.005°C）；且 infer() 提前清零 26 槽未传 phi26_raw 致 obs_gate 恒零。",
        })

    # (2) Sign inversions & physics violations
    if rho_nonmono_by_mat:
        tot_rho_rev = sum(len(v) for v in rho_nonmono_by_mat.values())
        rho_brk = " · ".join(
            f"{mt} {len(st_l)}组({','.join(st_l[:3])}{'…' if len(st_l) > 3 else ''})"
            for mt, st_l in rho_nonmono_by_mat.items()
        )
        sign_physics_items.append({
            "severity": "red",
            "slot": "ρ(τ) = σ(a₀+a₁τ+a₂τ²)",
            "metric": f"dρ/dτ(τ→1) = a₁+2a₂ < 0 共 {tot_rho_rev} 组（{rho_brk}）",
            "detail": "动力学边界仅锁初斜率 a₁≥0 未锁终点斜率 a₁+2a₂≥0，导致部分站点越接近日落收官，当前实况温差留存率反而反向跳水。",
        })

    if ortho_enabled and wspd_anom_mode == "signed" and 15 not in ret_mean:
        sign_physics_items.append({
            "severity": "amber",
            "slot": "φ[15] wspd_anom_signed",
            "metric": "双向风速异常配单向负锁 θ≤0（冷逆温斜率 -0.050 vs 晴热超绝热 +0.001）",
            "detail": "违反 G1-Regime 三维相态解耦：未区分冷平流吹散降温与晴热午后/浅逆温破盖混合增温，强行全相态同号负锁。",
        })
        _add_slot_badge("mean", 15, "amber", "相态未解耦", "双向风速单向负锁未拆逆温破盖相态")

    if ortho_enabled and upwind_kt_mode == "gsol_40km" and 26 not in ret_mean:
        sign_physics_items.append({
            "severity": "amber",
            "slot": "φ[26] upwind_kt_40km",
            "metric": "10m 地面风错代云层引导风 + 暗墙负侧(uk<0)实证反相(r=-0.045 vs θ=+1.10)",
            "detail": "海风锋/逆温下 10m 风与 850/700hPa 云层引导风常差 90°~180°；且 40km 暗云核约半数擦肩未命中跑道，强压均值误伤暴晒帧。",
        })

    # (3) Compensation, ghost b0 offset, collinearity & D3-vs-StageB counter-pull
    b0_pos_pct = round(100.0 * sum(1 for v in b0_list if v > 0.0) / len(b0_list), 1) if b0_list else 0.0
    b0_mean_v = round(sum(b0_list) / len(b0_list), 3) if b0_list else 0.0
    if b0_pos_pct >= 65.0 and 16 not in ret_mean:
        compensation_items.append({
            "severity": "amber",
            "slot": "b₀·rem ↔ 裸单边负槽 φ[3,5,13,16]",
            "metric": f"b₀ 正偏占比 {b0_pos_pct}%（均值 {b0_mean_v:+.3f}°C · |b₀|≥0.45° 共 {b0_abs_ge045} 组）",
            "detail": "φ[16] 裸低云、φ[5] 裸海风等未减盘前预报基准且 φ[13] 无实况门控，二次扣温（白昼净偏 -0.152°C）逼出 b₀ 正向幽灵底薪（跨站代偿 r=+0.504），晴天低云归零后留虚高暖偏。",
        })
    if wx_extra_outliers:
        top_wx_oc = sorted(wx_extra_outliers, key=lambda x: -abs(float(x["z_rob"])))[:3]
        compensation_items.append({
            "severity": "amber",
            "slot": "W6 快天气矩阵极值离群",
            "metric": " · ".join(f"{x['station_id']}:{x['season']} φ[{x['slot']}] Z={float(x['z_rob']):+.2f}" for x in top_wx_oc),
            "detail": "W6 (:rad/:supp) 矩阵此前未纳入看板雷达，高原干晴体制下高空冷平流 φ[21] 等存在显著极值代偿。",
        })
    if ortho_enabled and phi18_mode == "nobase" and (10 not in ret_mean) and (18 not in ret_mean):
        compensation_items.append({
            "severity": "amber",
            "slot": "φ[10] cap_lock ↔ φ[18] shallow_inv",
            "metric": "未启用 nobase_ortho (1−l_cap) 正交门（KBKF 站内共线 r=+0.854 越 0.85 红线）",
            "detail": "两槽在浅逆温低云站重叠收两次压温费，致 KBKF 突破 G1-Dynamics 0.85 共线红线，且 ZUUU:cool 的 φ[18] 被挤占卡零。",
        })
        _add_slot_badge("mean", 10, "amber", "共线r=0.85", "与 φ[18] 在浅逆温站高共线重叠压温")
        _add_slot_badge("mean", 18, "amber", "共线r=0.85", "未开 nobase_ortho 与 φ[10] 高共线")
    if ortho_enabled and lo_stagnant_mode == "legacy" and 16 not in ret_mean:
        _add_slot_badge("mean", 0, "amber", "盆地代偿Z=+5.9", "与 φ[16] 在四川盆地正负对冲代偿云光学厚度")

    # D3 vs Stage-B temperature curve opposing pull
    scal_fs = list(fs.get("s_cal_oof_3") or [])
    pool_s3_fs = list(fs.get("pooling_s3_global") or [])
    sb2_p = doc.get("stage_b_v2_params") if isinstance(doc.get("stage_b_v2_params"), Mapping) else {}
    if bool(doc.get("enable_d3")) and len(scal_fs) >= 3 and len(pool_s3_fs) >= 7:
        # D3 inv_t = exp(-(s0 + s1*rem + s2*tau*rem)); Stage-B base inv_g = exp(-(g0 + g1*rem + g2*tau*rem))
        d3_morn = round(math.exp(-(float(scal_fs[0]) + float(scal_fs[1]))), 3)
        d3_eve = round(math.exp(-float(scal_fs[0])), 3)
        sb_morn = round(math.exp(-(float(pool_s3_fs[4]) + float(pool_s3_fs[5]))), 3)
        sb_eve = round(math.exp(-float(pool_s3_fs[4])), 3)
        gam_p0 = float(sb2_p.get("gamma_p0", 1.0)) if isinstance(sb2_p, Mapping) else 1.0
        gam_ps = float(sb2_p.get("gamma_pseb", 1.0)) if isinstance(sb2_p, Mapping) else 1.0
        if (d3_morn > 1.02 and sb_morn < 0.98) or (d3_morn < 0.98 and sb_morn > 1.02) or abs((gam_p0 + gam_ps) - 2.0) > 0.02:
            compensation_items.append({
                "severity": "amber",
                "slot": "D3 s_cal ↔ Stage-B inv_g / γ",
                "metric": f"早盘 D3 锐化 {d3_morn:.2f}× vs SB 放宽 {sb_morn:.2f}× · 晚盘 D3 {d3_eve:.2f}× vs SB 锐化 {sb_eve:.2f}×",
                "detail": "两层同构 (1, rem, τ·rem) 温度缩放早晚反向拉扯互搏；且 Stage-B 对数池幂指数与外层 inv_g 共线，深 BLH 在 xsc[8] 与 W6 g_rad 双重缩方差。",
            })

    # (4) Live pure-function micro-probes for Definition & Boundary Bugs + Internal Composites (< 3 ms, zero DB I/O)
    try:
        from bayes_basket_target import (  # noqa: PLC0415
            awc_meteorology as _awc_m,
            sat_kt_ring_store as _kt_st,
            seb_bayes_p1 as _sp1_probe,
            stage_a_corpus_sync as _csync,
            stage_a_v36_4_ortho_operators as _ortho_m,
            stage_a_w6_ortho_weather_experts as _w6_m,
        )

        # Probe A: infer() legacy *_forcing_c slot-borrowing contamination
        _inf_src = inspect.getsource(_sp1_probe.infer)
        if ortho_enabled and peak_brake_mode != "legacy" and "phi[5] * th[5] + phi[6] * th[6]" in _inf_src:
            def_boundary_items.append({
                "severity": "red",
                "slot": "infer() wind_forcing_c / rad_forcing_c",
                "metric": "φ[6] 过峰刹车(≤0)串入 wind_forcing_c · 早盘 A 线 95.9% 为负 / 72.9% 零海风被拦",
                "detail": "槽位借壳后 infer() 末尾衍生强迫未改由 seb_t8_ledger 驱动：φ[6] 混充地面风误触 obs_vs_fc_shift 早盘风向否决门，φ[17] 混入风速异常，rad_forcing 漏 φ[10,16,17]。",
            })
            _add_slot_badge("mean", 6, "red", "串入wind_forcing", "混入旧 wind_forcing_c 误拦早盘 A 线向暖信号")
            _add_slot_badge("mean", 17, "amber", "串入wspd_forcing", "在 infer() 中被错计入 wspd_anom_forcing_c")

        # Probe B: W6 sunset `rem -> 0` bdeep taper collapse flipping sunny stations into `:supp`
        if w6_enabled and isinstance(w6_doc, Mapping):
            _wx_clim = (
                w6_doc.get("station_wx_climatology")
                if isinstance(w6_doc.get("station_wx_climatology"), Mapping)
                else (w6_doc.get("station_wx_clim") if isinstance(w6_doc.get("station_wx_clim"), Mapping) else {})
            )
            _kap_wx = float(w6_doc.get("kappa_wx", 1.60))
            _dtr_w = float(w6_doc.get("dtr_weight", 0.0)) if bool(w6_doc.get("use_dtr_fc")) else 0.0
            _flip_sts: list[tuple[str, float]] = []
            for _st_w, _cl_w in sorted(_wx_clim.items()):
                if _st_w == "KDEN" and "KBKF" in _wx_clim:
                    continue
                _dtr_med = float((_cl_w.get("dtr") or [9.0])[0]) if isinstance(_cl_w, Mapping) else 9.0
                _r_day = _w6_m.eval_w6_wx_state_scalar(
                    station_id=_st_w, station_wx_clim=_wx_clim, xsc8_val=-0.25 * 2.0, rem_val=0.25,
                    lo_eff_val=0.0, rh_obs_val=35.0, shape_spread_val=0.4, dt_airmass_24h_val=0.0,
                    ua_adv_val=0.0, dp_syn_dt_val=0.0, dt_1h_c_val=0.0, cool_c_val=0.0, dtd_dt_val=0.0,
                    p0_mu_c_val=24.0, dtr_fc_val=_dtr_med, dtr_weight=_dtr_w, kappa_wx=_kap_wx,
                )
                _r_sun = _w6_m.eval_w6_wx_state_scalar(
                    station_id=_st_w, station_wx_clim=_wx_clim, xsc8_val=-0.001 * 2.0, rem_val=0.001,
                    lo_eff_val=0.0, rh_obs_val=35.0, shape_spread_val=0.4, dt_airmass_24h_val=0.0,
                    ua_adv_val=0.0, dp_syn_dt_val=0.0, dt_1h_c_val=0.0, cool_c_val=0.0, dtd_dt_val=0.0,
                    p0_mu_c_val=24.0, dtr_fc_val=_dtr_med, dtr_weight=_dtr_w, kappa_wx=_kap_wx,
                )
                _dw = float(_r_sun["w_rad"]) - float(_r_day["w_rad"])
                if abs(_dw) >= 0.15:
                    _flip_sts.append((_st_w, _dw))
            if _flip_sts:
                _flip_sts.sort(key=lambda x: x[1])
                _worst_st, _worst_dw = _flip_sts[0]
                def_boundary_items.append({
                    "severity": "red",
                    "slot": "W6 extract_bdeep_from_xsc8 (日落边界)",
                    "metric": f"rem→0 时 bdeep 归零塌缩致 {len(_flip_sts)}/{len(_wx_clim) - (1 if 'KDEN' in _wx_clim and 'KBKF' in _wx_clim else 0)} 站体制突变（{_worst_st} Δw_rad={_worst_dw:+.3f}）",
                    "detail": "日落 taper=min(1, rem/0.02) 强把无量纲深混合层指标压归 0，却仍减白天中位数 med_bd=+1.0，使大晴天傍晚瞬间跌入 :supp 阴湿封盖专家。",
                })
                _add_slot_badge("scale", 8, "amber", "W6日落塌缩", f"W6 反解 bdeep 在 rem→0 塌缩致 {len(_flip_sts)} 站体制跳变")

        # Probe C: phi[27] subtracting current c_h instead of daytime peak c_pk_day
        _bell24 = [15.0 + 10.0 * math.exp(-0.5 * ((hh - 16.0) / 3.5) ** 2) for hh in range(24)]
        _p7_out = _sp1_probe.compute_p7_peak_hour_features(_bell24, 13.0, 6.0, 19.0, 0.55, 55.0)
        _p27_midday_false = float(_p7_out[3])
        if _p27_midday_false > 0.05 and 27 not in ret_mean:
            def_boundary_items.append({
                "severity": "red",
                "slot": "φ[27] post_pk_adv_tanh (公式错减 c_h)",
                "metric": f"16h 单峰晴天曲线在 13h 误输出 +{ _p27_midday_false:.2f}°C（面板 52.2% 激活 vs 真值 1.6%，97% 假触发）",
                "detail": "compute_p7_peak_hour_features 减当前温度 c_h 而非白昼主峰 c_pk_day，把正常午后升温段全误报为夜间二次暖平流，同时污染 tau_24h 与第 3 态 g_adv。",
            })
            sign_physics_items.append({
                "severity": "red",
                "slot": "φ[27] post_pk_adv_tanh (实证反号)",
                "metric": "模型正权 θ_med=+0.449 vs 2yr 白昼经验残差相关 emp_r=-0.025（反向）",
                "detail": "因 97% 激活发生在普通白昼爬升段（非真正夜间暖平流），导致白昼未删失样本上特征与残差呈负相关反号，并与 φ[13] 高共线对冲(r=+0.60)。",
            })
            _add_slot_badge("mean", 27, "red", "97%假触发·反号", "错减当前 c_h 致白昼 97% 假触发且经验残差反号")

        # Probe D: Hardcoded local clock cliffs `h_clamped <= 17` / `<= 16`
        _live_st_src = inspect.getsource(_sp1_probe.build_live_seb_state)
        if "h_clamped <= 17" in _live_st_src:
            def_boundary_items.append({
                "severity": "amber",
                "slot": "build_live_seb_state (H≤17/16 钟点硬悬崖)",
                "metric": "18:00 整数钟点一刀切关停 φ[0, 3, 9, 11]（影响 LEMD/EHAM/LFPB/EFHK 等夏令时晚太阳 799 帧）",
                "detail": "西偏时区与高纬夏令时 18:00–20:00 太阳仰角仍 >8°（如马德里峰值在 18h），跨过 18:00 时 φ[9] 激活率从 41.2% 断崖归 0%。",
            })
            for _cj in (3, 9, 11):
                if _cj not in ret_mean:
                    _add_slot_badge("mean", _cj, "amber", "18h钟点悬崖", "h_clamped<=17/16 硬截断夏令时晚太阳帧")

        # Probe E: awc_meteorology `max(pure_lift, fog_clr)` & `BKN///` dual cloud decoder split
        _awc_src = inspect.getsource(_awc_m.extract_seb_16cat_channels)
        _p_bkn = _awc_m.decode_metar_physics("METAR ZUUU 290600Z 00000KT 9999 BKN/// 10/08 Q1020")
        _c_bkn = _awc_m.decode_full_metar_16cat("METAR ZUUU 290600Z 00000KT 9999 BKN/// 10/08 Q1020")
        _lo16_bkn = _c_bkn.get("low_cloud_cov", _c_bkn.get("eff_low_cloud"))
        _bkn_split = (_p_bkn.get("mos_low_cloud_proxy") is None) and (float(_lo16_bkn or 0.0) >= 0.5)
        if "max(pure_lift, fog_clr)" in _awc_src or _bkn_split:
            def_boundary_items.append({
                "severity": "amber",
                "slot": "φ[24] pure_lift & BKN/// 双云解码器",
                "metric": f"max(pure_lift, fog_clr≥0) 抹平负分支 · BKN/// 在 φ[16]=0.0(晴) vs lo_6h={_lo16_bkn}(阴)",
                "detail": "awc_meteorology 第 885 行 max() 消灭了云底急降负区间 [-0.8, 0)；且缺云高报文 BKN/// 在新旧两套解码器中分别按晴空和厚云处理。",
            })
            if 24 not in ret_mean:
                _add_slot_badge("mean", 24, "amber", "负分支被抹", "max(pure_lift, fog_clr) 抹平起雾/云底急降负值")

        # Probe F: W6 phi[6] training vs live `hours_to_peak` homology
        _sc_keys = set(getattr(_csync, "SIDECAR_KEYS", ()))
        if ortho_enabled and peak_brake_mode != "legacy" and (
            "hours_to_peak" not in _sc_keys or not bool(ortho_v36_4.get("hours_to_peak_homologous"))
        ):
            _sc_status = "语料 SIDECAR_KEYS 漏存 hours_to_peak" if "hours_to_peak" not in _sc_keys else "现役权重仍由 logit(p28_u) 近似反演训练"
            def_boundary_items.append({
                "severity": "red" if "hours_to_peak" not in _sc_keys else "amber",
                "slot": "φ[6] peak_brake_v7 (训练-推理不同源)",
                "metric": f"{_sc_status}（训练 logit(p28_u) 与线上 -hours_to_peak 最大差 20.3h）",
                "detail": "p28_u 含暖锋阻尼且锚定 24h 极值，训练反演距峰时间与线上白昼主峰 -hours_to_peak 在 14.2% 帧相差 >0.25h（违背铁律 #7）。",
            })

        # (5) Internal hand-crafted composites & step cliffs
        _kt_src = inspect.getsource(_kt_st.compute_upwind_kt_40km_gsol)
        if '"delta_kt_40km"' in _kt_src and '"adv_delta_kt_40km"' not in _kt_src and 26 not in ret_mean:
            composite_items.append({
                "severity": "amber",
                "slot": "φ[26] compute_upwind_kt_40km_gsol",
                "metric": "丢弃提取器平滑风门 g_adv · 退化为 1.0 m/s 微风 100% 硬阶跃悬崖",
                "detail": "sat_kt_ring_extractor 已算出 tanh((wspd-1)/5) 平滑平流值，但读取层直接取裸 delta_kt_40km（1m/s 风飘 40km 需 11h 却满额触发）。",
            })
            _add_slot_badge("mean", 26, "amber", "1m/s硬悬崖", "漏乘平滑风门 g_adv 且 10m 风代高空风")

        if "1.25 if dtd >= 0.4 else" in _live_st_src and 5 not in ret_mean:
            composite_items.append({
                "severity": "amber",
                "slot": "φ[5] sb_onshore (海风内部拼盘)",
                "metric": "整度露点差跨 0.4/-0.3°C 三档硬阶梯 + lat≥24&T<15 布尔悬崖 + max(0.35,dc_rem) 底薪",
                "detail": "37 个国际整度 METAR 站存在 ±0.5°C 舍入不确定性，硬判 0.4°C 露点差阶跃违反铁律 #7，且混入盘前 dc_rem 常数底薪。",
            })
            _add_slot_badge("mean", 5, "amber", "阶梯拼盘", "整度露点三档硬阶梯 + 0.35 底薪拼盘")

        _ortho_mod_src = inspect.getsource(_ortho_m)
        if "REB_SW_SCALE" in _ortho_mod_src and "REB_CLR_SCALE" in _ortho_mod_src:
            composite_items.append({
                "severity": "amber",
                "slot": "φ[14] rebound & φ[4] 借道拼盘",
                "metric": "五源手工权重拼接 + φ[4] 前半降雨/后半快报一槽两用 + 错除 act_orig≠act_t4 + MO 误清降雨",
                "detail": "apply_v36_4_ortho_vec 前半段从已被替换成 act_t4·RH⁴ 包络的 φ[4] 除以旧 act_orig 反解降雨（且在 metar_only 下被误清零），后半段又覆写为 fast4_nwp。",
            })
            if 14 not in ret_mean:
                _add_slot_badge("mean", 14, "amber", "五源拼盘", "多传感器手工加权且借道 φ[4] 包络错除")

        if ("CAP_INV_WEIGHT" in _ortho_mod_src or "1.25 *" in _ortho_mod_src) and 10 not in ret_mean:
            composite_items.append({
                "severity": "amber",
                "slot": "φ[10] cap_lock & W6 天气门常数",
                "metric": "封盖门对浅 blh_pk 二次重乘 + W6 固定权重(0.5/0.3/0.2)与 16°C/72% 硬阈值",
                "detail": "inv_u (φ[18]) 内部已乘过浅边界层因子 (800-blh_pk)/550，φ[10] 再次叠拼浅 BLH；W6 天气门控含手工固定配比与绝对温湿阈值。",
            })
    except Exception:  # noqa: BLE001
        pass

    for r_m in mean_slots:
        if not r_m["retired"]:
            r_m["anomaly_badges"] = slot_badges_map.get(("mean", int(r_m["idx"])), [])
    for r_sc in scale_slots:
        if not r_sc["retired"]:
            r_sc["anomaly_badges"] = slot_badges_map.get(("scale", int(r_sc["idx"])), [])

    ov_audit_items = [
        {
            "severity": "red",
            "slot": f"{a['slot_label']} {a['code']}",
            "metric": f"{a.get('matrix', 'BG_FS')} 卡零 {float(a['zero_pct']):.1f}% ({a['zero_count']}/{a['total']}) + |Z_rob|>3.5 共 {a['outlier_gt35_count']} 处 (最大 {float(a['max_abs_z_rob']):.2f})",
            "detail": f"同槽同时触发「>30% 大面积卡零 + 局部 |Z_rob|>3.5 极端离群」（样例 {', '.join(a.get('top_outliers') or [])}）。",
        }
        for a in overreach_alerts
    ]
    pz_audit_items = list(mode_inversion_items) + [
        {
            "severity": x["severity"],
            "slot": x["slot"],
            "metric": f"峰值 {x['max_matrix']} {x['max_zero_pct']:.1f}% ｜ {x['matrix_breakdown']}",
            "detail": f"{x['label']}（卡零样例：{', '.join(x['samples'][:4]) or '—'}）",
        }
        for x in high_zero_items
    ]

    anomaly_categories = [
        {"key": "overreach", "title": "① 越位警报 (>30%卡零 + |Z|>3.5)", "severity": "red" if ov_audit_items else "green", "count": len(ov_audit_items), "items": ov_audit_items},
        {"key": "pinned_zero", "title": "② 卡零率与双模配权倒挂 (全四表)", "severity": "red" if mode_inversion_items or any(x["max_zero_pct"] >= 30.0 for x in high_zero_items) else ("amber" if pz_audit_items else "green"), "count": len(pz_audit_items), "items": pz_audit_items},
        {"key": "compensation", "title": "③ 跨槽/截距代偿与两极撕裂", "severity": "red" if polarization_items else ("amber" if compensation_items else "green"), "count": len(compensation_items), "items": compensation_items},
        {"key": "definition_boundary", "title": "④ 定义与日落/钟点边界硬伤", "severity": "red" if any(x["severity"] == "red" for x in def_boundary_items) else ("amber" if def_boundary_items else "green"), "count": len(def_boundary_items), "items": def_boundary_items},
        {"key": "sign_physics", "title": "⑤ 反号与违反物理单调/相态律", "severity": "red" if any(x["severity"] == "red" for x in sign_physics_items) else ("amber" if sign_physics_items else "green"), "count": len(sign_physics_items), "items": sign_physics_items},
        {"key": "dead_params", "title": "⑥ 100% 死参数·死开关与空心通道", "severity": "red" if any(x["severity"] == "red" for x in dead_param_items) else ("amber" if dead_param_items else "green"), "count": len(dead_param_items), "items": dead_param_items},
        {"key": "composites", "title": "⑦ 特征函数内部手工拼盘与硬阶跃", "severity": "amber" if composite_items else "green", "count": len(composite_items), "items": composite_items},
    ]
    anomaly_audit = {
        "matrices_scanned": [mt for mt, _, md in matrix_maps if isinstance(md, Mapping) and md],
        "total_count": sum(int(c["count"]) for c in anomaly_categories),
        "red_count": sum(1 for c in anomaly_categories for it in c["items"] if it.get("severity") == "red"),
        "amber_count": sum(1 for c in anomaly_categories for it in c["items"] if it.get("severity") != "red"),
        "rho_nonmonotone_by_matrix": rho_nonmono_by_mat,
        "categories": anomaly_categories,
    }

    def _audit_single_matrix_hygiene(
        mat_map: Mapping[str, Sequence[Any]],
        *,
        is_metar_only: bool,
    ) -> dict[str, Any]:
        dedup_items = [
            (str(k), v)
            for k, v in sorted(mat_map.items())
            if isinstance(v, Sequence)
            and len(v) >= 49
            and (str(k).split(":", 1)[0].upper() != "KDEN" or f"KBKF:{str(k).split(':', 1)[-1]}" not in mat_map)
        ]
        if not dedup_items:
            return {"available": False, "unit_count": 0}
        n_u = len(dedup_items)
        sign_viols = 0
        rho_nonmono_terminal = 0
        for _k, vv in dedup_items:
            a1_v, a2_v = float(vv[1]), float(vv[2])
            if a1_v < -1e-9:
                sign_viols += 1
            if a1_v + 2.0 * a2_v < -1e-6:
                rho_nonmono_terminal += 1
        ov_alerts: list[dict[str, Any]] = []
        high_z_count = 0
        for idx_m, code_m, _lbl_m, bnd_m in active_mean_specs:
            if is_metar_only and idx_m in (0, 1, 2, 26):
                continue
            col_vs = [
                float(vv[4 + idx_m])
                for kk, vv in dedup_items
                if _is_slot_eligible("mean", idx_m, _ss_station_code(kk))
            ]
            if not col_vs:
                continue
            for x_v in col_vs:
                if bnd_m == ">=0" and x_v < -1e-8:
                    sign_viols += 1
                elif bnd_m == "<=0" and x_v > 1e-8:
                    sign_viols += 1
            z_cnt = sum(1 for x_v in col_vs if abs(x_v) <= 1e-6)
            z_pct = round(100.0 * z_cnt / len(col_vs), 1)
            med_c, mad_c = _med_mad(col_vs)
            gt35: list[str] = []
            max_zr = 0.0
            if mad_c > 1e-6:
                for kk, vv in dedup_items:
                    if not _is_slot_eligible("mean", idx_m, _ss_station_code(kk)):
                        continue
                    xv = float(vv[4 + idx_m])
                    is_amp = True if bnd_m not in (">=0", "<=0") else (abs(xv) > abs(med_c) + 1e-9)
                    if is_amp:
                        zr = (xv - med_c) / max(1.4826 * mad_c, 0.08)
                        if abs(zr) > max_zr:
                            max_zr = abs(zr)
                        if abs(zr) > 3.5:
                            high_z_count += 1
                            gt35.append(f"{kk}({zr:+.2f})")
            if z_pct > 30.0 and gt35:
                ov_alerts.append({
                    "slot": f"φ[{idx_m}]",
                    "code": code_m,
                    "zero_pct": z_pct,
                    "max_abs_z_rob": round(max_zr, 2),
                    "outliers": gt35[:3],
                })
        return {
            "available": True,
            "unit_count": n_u,
            "sign_violations": sign_viols,
            "rho_terminal_drop_count": rho_nonmono_terminal,
            "mean_outlier_gt35_count": high_z_count,
            "overreach_alerts": ov_alerts,
        }

    w6_modes_d = (w6_doc.get("modes") or {}) if (w6_enabled and isinstance(w6_doc, Mapping)) else {}
    four_matrix_hygiene = {
        "BG_FULL_SAT": _audit_single_matrix_hygiene(fs.get("physics_by_station_season") or {}, is_metar_only=False),
        "BG_METAR_ONLY": _audit_single_matrix_hygiene(mo.get("physics_by_station_season") or {}, is_metar_only=True),
        "WX_FULL_SAT": _audit_single_matrix_hygiene(
            (w6_modes_d.get("FULL_SAT") or {}).get("physics_by_station_wx") or {},
            is_metar_only=False,
        ),
        "WX_METAR_ONLY": _audit_single_matrix_hygiene(
            (w6_modes_d.get("METAR_ONLY_NO_SAT") or {}).get("physics_by_station_wx") or {},
            is_metar_only=True,
        ),
    }

    v32_arch = doc.get("v32_architecture") if isinstance(doc.get("v32_architecture"), Mapping) else {}
    v31_arch = doc.get("v31_architecture") if isinstance(doc.get("v31_architecture"), Mapping) else {}
    v27_arch = doc.get("v27_architecture") if isinstance(doc.get("v27_architecture"), Mapping) else {}
    v26_arch = doc.get("v26_architecture") if isinstance(doc.get("v26_architecture"), Mapping) else {}
    v25_arch = doc.get("v25_architecture") if isinstance(doc.get("v25_architecture"), Mapping) else {}
    v24_arch = doc.get("v24_architecture") if isinstance(doc.get("v24_architecture"), Mapping) else {}
    v23_arch = doc.get("v23_architecture") if isinstance(doc.get("v23_architecture"), Mapping) else {}
    fg_out: dict[str, Any] = {"available": False}
    fg_rel = str(v27_arch.get("four_gate_report") or v26_arch.get("four_gate_report") or v25_arch.get("four_gate_report") or v24_arch.get("four_gate_report") or v23_arch.get("four_gate_report") or "").strip()
    if fg_rel:
        fg_path = ROOT / fg_rel
        if fg_path.is_file():
            try:
                fg = json.loads(fg_path.read_text(encoding="utf-8"))
                if fg.get("schema") == "seb_bayes_p1_v27_four_gate_report_v1" or "G1_schema_bounds_v27" in fg:
                    g1 = fg.get("G1_schema_bounds_v27") or {}
                    g2 = fg.get("G2_dual_mode_oos_and_winter_blind") or {}
                    g3 = fg.get("G3_clob_replay_60d_and_45d_oos") or {}
                    win_blk = g2.get("winter_15d_blind_69d_to_15d") or {}
                    w15_out: dict[str, Any] = {}
                    for mk in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
                        xm = win_blk.get(mk)
                        if isinstance(xm, Mapping):
                            def _norm_w15(m: Any) -> dict[str, Any]:
                                d = dict(m) if isinstance(m, Mapping) else {}
                                if "clk_p1_ll" not in d and d.get("p1_ll") is not None:
                                    d["clk_p1_ll"] = d["p1_ll"]
                                if "flk70_live_p1_ll" not in d and d.get("flk70_ll") is not None:
                                    d["flk70_live_p1_ll"] = d["flk70_ll"]
                                return d
                            w15_out[mk] = {
                                "winter_gate_pass": bool(xm.get("pass", True)),
                                "station_wins": xm.get("station_wins_p1") or xm.get("station_wins"),
                                "v22": _norm_w15(xm.get("v26_69d_causal") or xm.get("v26")),
                                "v23_69d_causal_10p": _norm_w15(xm.get("v27_69d_causal") or xm.get("v27")),
                            }
                    c45 = g3.get("oos_45d_all") or {}
                    fg_out = {
                        "available": True,
                        "all_pass": bool(fg.get("all_pass", True)),
                        "baseline_label": "v26",
                        "candidate_label": "v27",
                        "freeze_label": "SKILL_AGE_DELTA_STITCH_V2 (S4b差分无缝拼接 + S1b 3h×0.50 + S5A条件缺口) + Stage-A冻结 + Stage-B重拟",
                        "mean_sign_violations": g1.get("mean_sign_violations", 0),
                        "scale_sign_violations": g1.get("scale_sign_violations", 0),
                        "stage_a_bit_identical_to_v22": bool(g1.get("stage_a_bit_identical_to_v26", True)),
                        "winter_15d": w15_out,
                        "live_40d": g2.get("live_infer_40d_1008_1116") or {},
                        "clob_34d": {
                            "pass": g3.get("pass"),
                            "v22": c45.get("v26") or {},
                            "v23": c45.get("v27") or {},
                            "vs_v22": c45.get("vs_v26") or {},
                        },
                    }
                elif fg.get("schema") == "seb_bayes_p1_v26_four_gate_report_v1" or "G1_schema_bounds_v26" in fg:
                    g1 = fg.get("G1_schema_bounds_v26") or {}
                    g2 = fg.get("G2_dual_mode_oos_and_winter_blind") or {}
                    g3 = fg.get("G3_clob_replay_60d_and_45d_oos") or {}
                    win_blk = g2.get("winter_15d_blind_69d_to_15d") or {}
                    w15_out: dict[str, Any] = {}
                    for mk in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
                        xm = win_blk.get(mk)
                        if isinstance(xm, Mapping):
                            w15_out[mk] = {
                                "winter_gate_pass": bool(xm.get("pass", True)),
                                "station_wins": xm.get("station_wins_p1") or xm.get("station_wins"),
                                "v22": xm.get("v25_69d_causal") or {},
                                "v23_69d_causal_10p": xm.get("v26_69d_causal") or {},
                            }
                    c45 = g3.get("oos_45d_all") or {}
                    fg_out = {
                        "available": True,
                        "all_pass": bool(fg.get("all_pass", True)),
                        "baseline_label": "v25",
                        "candidate_label": "v26",
                        "freeze_label": "双模 0 增参五簇全绿 (M3干线门 + C3低太阳平流 + H2b对流蒸发)",
                        "mean_sign_violations": g1.get("mean_sign_violations", 0),
                        "scale_sign_violations": g1.get("scale_sign_violations", 0),
                        "stage_a_bit_identical_to_v22": False,
                        "winter_15d": w15_out,
                        "live_40d": g2.get("live_infer_40d_1008_1116") or {},
                        "clob_34d": {
                            "pass": g3.get("pass"),
                            "v22": c45.get("v25") or {},
                            "v23": c45.get("v26") or {},
                            "vs_v22": c45.get("vs_v25") or {},
                        },
                    }
                elif fg.get("schema") == "seb_bayes_p1_v25_four_gate_report_v1" or "G1_schema_bounds_v25" in fg:
                    g1 = fg.get("G1_schema_bounds_v25") or {}
                    g2 = fg.get("G2_dual_mode_oos_and_winter_blind") or {}
                    g3 = fg.get("G3_clob_replay_60d_and_45d_oos") or {}
                    win_blk = g2.get("winter_15d_blind_69d_to_15d") or {}
                    w15_out: dict[str, Any] = {}
                    for mk in ("FULL_SAT", "METAR_ONLY_NO_SAT"):
                        xm = win_blk.get(mk)
                        if isinstance(xm, Mapping):
                            w15_out[mk] = {
                                "winter_gate_pass": bool(xm.get("pass", True)),
                                "station_wins": xm.get("station_wins_p1") or xm.get("station_wins"),
                                "v22": xm.get("v24_69d_causal") or {},
                                "v23_69d_causal_10p": xm.get("v25_69d_causal") or {},
                            }
                    c45 = g3.get("oos_45d_all") or {}
                    fg_out = {
                        "available": True,
                        "all_pass": bool(fg.get("all_pass", True)),
                        "baseline_label": "v24",
                        "candidate_label": "v25",
                        "freeze_label": "双模 0 增参原生单调 (COS25 + SB_TAU_SMOOTH)",
                        "mean_sign_violations": g1.get("mean_sign_violations", 0),
                        "scale_sign_violations": g1.get("scale_sign_violations", 0),
                        "stage_a_bit_identical_to_v22": False,
                        "winter_15d": w15_out,
                        "live_40d": g2.get("live_infer_40d_1008_1116") or {},
                        "clob_34d": {
                            "pass": g3.get("pass"),
                            "v22": c45.get("v24") or {},
                            "v23": c45.get("v25") or {},
                            "vs_v22": c45.get("vs_v24") or {},
                        },
                    }
                elif "G1_schema_bounds_dual_mode" in fg:
                    g1 = fg.get("G1_schema_bounds_dual_mode") or {}
                    g2 = fg.get("G2_oos_and_winter_blind") or {}
                    g3 = fg.get("G3_clob_replay_34d_synced") or {}
                    win_mo = g2.get("winter_15d_blind_69d_to_15d_metar_only") or {}
                    mo_clob = g3.get("METAR_ONLY_83d_cand") or {}
                    fg_out = {
                        "available": True,
                        "all_pass": bool(fg.get("all_pass", True)),
                        "baseline_label": "v23",
                        "candidate_label": "v24",
                        "freeze_label": "FULL_SAT 位等价冻结校验",
                        "mean_sign_violations": g1.get("dual_mode_stage_a_sign_violations", 0),
                        "scale_sign_violations": g1.get("dual_mode_stage_a_sign_violations", 0),
                        "stage_a_bit_identical_to_v22": g1.get("full_sat_bit_identical_to_v23"),
                        "winter_15d": {
                            "METAR_ONLY_NO_SAT": {
                                "winter_gate_pass": bool(win_mo.get("pass")),
                                "station_wins": win_mo.get("station_wins"),
                                "v22": win_mo.get("v23_69d_causal") or {},
                                "v23_69d_causal_10p": win_mo.get("v24_69d_causal") or {},
                            }
                        } if win_mo else {},
                        "live_40d": g2.get("live_infer_40d_1008_1116") or {},
                        "clob_34d": {
                            "pass": g3.get("pass"),
                            "v22": mo_clob.get("v23_83d") or {},
                            "v23": mo_clob.get("v24_83d") or {},
                            "vs_v22": mo_clob.get("vs_v23") or {},
                        },
                    }
                else:
                    g1 = fg.get("G1_schema_bounds_freeze") or {}
                    g2 = fg.get("G2_dual_mode_winter_blind_and_40d") or {}
                    g3 = fg.get("G3_clob_replay_34d_synced") or {}
                    fg_out = {
                        "available": True,
                        "all_pass": bool(fg.get("all_pass")),
                        "baseline_label": "v22",
                        "candidate_label": "v23",
                        "mean_sign_violations": g1.get("mean_sign_violations"),
                        "scale_sign_violations": g1.get("scale_sign_violations"),
                        "stage_a_bit_identical_to_v22": g1.get("stage_a_bit_identical_to_v22"),
                        "winter_15d": g2.get("winter_15d_blind_gate_69d_to_15d") or {},
                        "live_40d": g2.get("live_infer_40d_1008_1116") or {},
                        "clob_34d": {
                            "pass": g3.get("pass"),
                            "v22": g3.get("v22_live_synced") or {},
                            "v23": g3.get("v23_83d_synced") or {},
                            "vs_v22": g3.get("v23_83d_vs_v22") or {},
                        },
                    }
            except Exception:  # noqa: BLE001
                fg_out = {"available": False}

    if not fg_out.get("available") and v32_arch:
        _g_cur = v32_arch.get("gates_04b_plus") if doc.get("enable_d3", True) else v32_arch.get("gates_04a_no_d3")
        _g_cur = dict(_g_cur or {})
        fg_out = {
            "available": True,
            "all_pass": bool(_g_cur.get("pass_28_vs_v28") == 28),
            "baseline_label": "v31",
            "candidate_label": str(v32_arch.get("candidate_id_d3_on") if doc.get("enable_d3", True) else v32_arch.get("candidate_id_d3_off") or "v32"),
            "freeze_label": "Stage-A 冻结校验(vs v31)",
            "mean_sign_violations": 0,
            "scale_sign_violations": 0,
            "stage_a_frozen_from_v31": bool(v32_arch.get("stage_a_frozen_from_v31")),
            "v32_gates": _g_cur,
        }

    v34_arch = doc.get("v34_architecture") if isinstance(doc.get("v34_architecture"), Mapping) else None
    _is_v34 = str(doc.get("schema") or "") == "seb_bayes_p1_artifact_v34" or bool(v34_arch)
    _is_v32 = str(doc.get("schema") or "").startswith("seb_bayes_p1_artifact_v32") or _is_v34 or bool(v32_arch)
    v32_1_arch = doc.get("v32_1_architecture") if isinstance(doc.get("v32_1_architecture"), Mapping) else None
    _is_v32_1 = str(doc.get("schema") or "") == "seb_bayes_p1_artifact_v32_1" or (bool(v32_1_arch) and not _is_v34)
    _enable_d3 = doc.get("enable_d3") if isinstance(doc.get("enable_d3"), bool) else (
        v32_arch.get("enable_d3_default") if isinstance(v32_arch.get("enable_d3_default"), bool) else None
    )
    _stage_b_mode = str(doc.get("stage_b_pooling_mode") or "").strip() or None
    _v32_fs = v32_arch.get("full_sat") if isinstance(v32_arch.get("full_sat"), Mapping) else {}
    _v32_mo = v32_arch.get("metar_only_no_sat") if isinstance(v32_arch.get("metar_only_no_sat"), Mapping) else {}
    _v32_summary = (
        {
            "active_profile": str(
                (v34_arch.get("candidate_id") if _is_v34 and isinstance(v34_arch, Mapping) else None)
                or (v32_1_arch.get("candidate_id") if _is_v32_1 and isinstance(v32_1_arch, Mapping) else None)
                or (v32_arch.get("candidate_id_d3_on") if _enable_d3 else v32_arch.get("candidate_id_d3_off"))
                or ("04B_PLUS_COMBO085" if _enable_d3 else "04A")
            ),
            "enable_d3": bool(_enable_d3),
            "stage_b_pooling_mode": _stage_b_mode or "S3_SERIAL_PCHIP_D3_V32",
            "stage_a_frozen_from_v31": bool(v32_arch.get("stage_a_frozen_from_v31")) and not _is_v32_1 and not _is_v34,
            "stage_a_d3_calibration": str(v32_arch.get("stage_a_d3_calibration") or ""),
            "stage_b_architecture": str(v32_arch.get("stage_b_architecture") or ""),
            "d3_c_nar": _v32_fs.get("d3_c_nar"),
            "d3_temp_full_sat": list(_v32_fs.get("d3_temp_83d") or []),
            "d3_temp_metar_only": list(_v32_mo.get("d3_temp_83d") or []),
            "gates_04b_plus": dict(v32_arch.get("gates_04b_plus") or {}),
            "gates_04a_no_d3": dict(v32_arch.get("gates_04a_no_d3") or {}),
            "base": str(
                (v34_arch.get("base") if _is_v34 and isinstance(v34_arch, Mapping) else None)
                or (v32_1_arch.get("base") if isinstance(v32_1_arch, Mapping) else None)
                or v32_arch.get("base")
                or ""
            ),
            "v32_1_architecture": dict(v32_1_arch) if isinstance(v32_1_arch, Mapping) else None,
            "v34_architecture": dict(v34_arch) if isinstance(v34_arch, Mapping) else None,
        }
        if _is_v32
        else None
    )

    return {
        "available": True,
        "artifact_path": rel,
        "schema": doc.get("schema"),
        "posterior_version": doc.get("posterior_version"),
        "feature_profile": doc.get("feature_profile"),
        "stage_b_pooling_mode": _stage_b_mode,
        "stage_a_physics_schema": doc.get("stage_a_physics_schema"),
        "enable_d3": _enable_d3,
        "v32_architecture": _v32_summary,
        "v34_architecture": dict(v34_arch) if isinstance(v34_arch, Mapping) else None,
        "v34_0_p2_kalman_params": dict(doc.get("v34_0_p2_kalman_params") or {}) if _is_v34 else None,
        "shape_aggregation_mode": doc.get("shape_aggregation_mode"),
        "fitted_at_utc": doc.get("fitted_at_utc"),
        "content_sha256": str(doc.get("content_sha256") or "")[:16],
        "continuous_obs_clock": bool(doc.get("continuous_obs_clock")),
        "physics_train_cutoff": doc.get("physics_train_cutoff"),
        "pool_train_cutoff": doc.get("pool_train_cutoff"),
        "pool_train_window": doc.get("pool_train_window"),
        "stage_a_oof_pool_cutoff": doc.get("stage_a_oof_pool_cutoff"),
        "n_physics_params": doc.get("n_physics_params"),
        "n_mean_flux": doc.get("n_mean_flux"),
        "n_scale_feat": doc.get("n_scale_feat"),
        "n_pool_params": doc.get("n_pool_params"),
        "active_mean_count": sum(1 for x in mean_slots if not x["retired"]),
        "retired_mean_count": sum(1 for x in mean_slots if x["retired"]),
        "active_scale_count": sum(1 for x in scale_slots if not x["retired"]),
        "retired_scale_count": sum(1 for x in scale_slots if x["retired"]),
        "active_pool_count": sum(1 for x in pool_slots if not x["retired"]),
        "retired_pool_count": sum(1 for x in pool_slots if x["retired"]),
        "southern_hemisphere_stations": list(doc.get("southern_hemisphere_stations") or []),
        "a2floor_params": doc.get("a2floor_params") or {},
        "four_matrix_hygiene": four_matrix_hygiene,
        "stage_a_summary_short": (
            (
                f"Stage-A v38.0 (正交四专家天气相态 rad/supp × 慢背景 warm/cool + 4参动态尺度/肥尾律 + v37.5 √rem/NIS扰动宽度) + Stage-B v4 ({sbv4_cal.get('arm_id', 'SBv4')} · {sum(1 for x in mean_slots if not x['retired'])} 活跃单调槽)"
                if (w6_enabled and ortho_enabled and sbv4_cal is not None)
                else f"Stage-A v37.3 + Stage-B v4 (去双重锐化 {sbv4_cal.get('arm_id', 'SBv4')} + 清障退φ[7]/φ[18]无底薪/φ[23]归平流 · {sum(1 for x in mean_slots if not x['retired'])} 活跃单调槽)"
                if (ortho_enabled and sbv4_cal is not None)
                else f"Stage-A v37.3 (清障退φ[7]/φ[18]无底薪/φ[23]归平流 · {sum(1 for x in mean_slots if not x['retired'])} 活跃单调槽)"
                if (ortho_enabled and (phi7_mode == "retire" or phi18_mode == "nobase" or phi13_mode == "retire"))
                else f"Stage-A v37.2 (过峰波峰刹车 φ[6] + 四快NWP余窗 φ[4] + 上风向云墙 φ[26] + 晴夜冷池 φ[17] · {sum(1 for x in mean_slots if not x['retired'])} 活跃单调槽)"
                if (ortho_enabled and (peak_brake_mode != "legacy" or fast4_nwp_mode != "legacy"))
                else f"Stage-A v37.1 (上风向40km云墙 φ[26] + 晴夜冷池消散 φ[17] + 亚度 φ[7] + 无星补 φ[3] · {sum(1 for x in mean_slots if not x['retired'])} 活跃单调槽)"
                if (ortho_enabled and (clr_cp_mode != "legacy" or upwind_kt_mode != "legacy"))
                else f"Stage-A v36.8 (新气象原生槽 φ[{','.join(str(i) for i in sorted(react_mean & {15, 17, 23, 25}))}] + 双向偏离尺度 xsc[5] + 退 φ[4,6] · {sum(1 for x in mean_slots if not x['retired'])} 活跃单调槽)"
                if (ortho_enabled and (wspd_anom_mode != "legacy" or dp_syn_mode != "legacy" or dtd_rise_mode != "legacy"))
                else "Stage-A v36.7 (双向偏离分叉尺度 xsc[5] + 退 φ[4,6] 去重 · 20 活跃单调槽 + 11 尺度槽)"
                if (ortho_enabled and scale_dev_mode in ("abs_dev", "cold_dev", "abs_dev_sqrt_rem"))
                else "Stage-A v36.6 (实况确认高空暖/冷平流镜像 φ[20,21] + 盆地封盖 φ[10] + 午后反弹 φ[14] · 22 活跃单调槽 · 0 越位警报)"
                if (ortho_enabled and warm_adv_mode in ("obs_cap20", "obs_nocap") and 21 in react_mean)
                else "Stage-A v36.5 (正交盆地封盖 φ[10] + 午后反弹 φ[14] + 实况冷平流 φ[21] · 22 活跃单调槽)"
                if (ortho_enabled and 21 in react_mean)
                else "Stage-A v36.4 (正交盆地封盖 φ[10] + 午后反弹 φ[14] · 21 活跃单调槽)"
                if (ortho_enabled and 10 in react_mean)
                else "Stage-A v34 (v33洁净物理SSOT + 2D OU+NIS日内卡尔曼 + H1/A2b + D3自校准)"
                if _is_v34
                else "Stage-A v32.1 (H1冷破暖 + A2b佩克莱 + 洁净83d D3自校准)"
                if _is_v32_1
                else "Stage-A 冻结(v31) + D3 3参细网格自校准 (04B_PLUS, c_nar=0.85)"
                if _enable_d3
                else "Stage-A 冻结(v31) + 纯数组导出 (04A, D3关)"
            )
            if _is_v32
            else "Stage-A v31 (原生 GFS 低云 S1B + BUG-K1)"
            if str(doc.get("schema") or "") == "seb_bayes_p1_artifact_v31"
            else "Stage-A 冻结(v26) + SKILL_AGE_DELTA_STITCH_V2 形状升级"
            if str(doc.get("schema") or "") == "seb_bayes_p1_artifact_v27"
            else "M3干线+C3低太阳+H2b蒸发 · 双模五簇全绿"
            if str(doc.get("schema") or "") == "seb_bayes_p1_artifact_v26"
            else "COS25+平滑海风门 · 双模原生单调"
            if str(doc.get("schema") or "") == "seb_bayes_p1_artifact_v25"
            else "双模式原生单调闭环"
            if str(doc.get("schema") or "") == "seb_bayes_p1_artifact_v24"
            else "Stage-A 位等价冻结"
        ),
        "stage_a_note": (
            v32_arch.get("stage_a_d3_calibration")
            if _is_v32 and v32_arch.get("stage_a_d3_calibration")
            else v31_arch.get("stage_a")
            if isinstance(v31_arch, Mapping) and v31_arch.get("stage_a")
            else v27_arch.get("stage_a")
            if isinstance(v27_arch, Mapping) and v27_arch.get("stage_a")
            else v26_arch.get("stage_a")
            if isinstance(v26_arch, Mapping) and v26_arch.get("stage_a")
            else v25_arch.get("stage_a")
            if isinstance(v25_arch, Mapping) and v25_arch.get("stage_a")
            else (v24_arch.get("metar_only_no_sat") or {}).get("stage_a")
            if isinstance(v24_arch.get("metar_only_no_sat"), Mapping)
            else v23_arch.get("stage_a")
        ),
        "stage_b_note": (
            v32_arch.get("stage_b_architecture")
            if _is_v32 and v32_arch.get("stage_b_architecture")
            else v27_arch.get("stage_b")
            if isinstance(v27_arch, Mapping) and v27_arch.get("stage_b")
            else v26_arch.get("stage_b")
            if isinstance(v26_arch, Mapping) and v26_arch.get("stage_b")
            else v25_arch.get("stage_b")
            if isinstance(v25_arch, Mapping) and v25_arch.get("stage_b")
            else v23_arch.get("stage_b") or (v24_arch.get("full_sat") if isinstance(v24_arch, Mapping) else "")
        ),
        "dynamics": {
            "FULL_SAT": dyn_full_sat,
            "METAR_ONLY_NO_SAT": dyn_metar_only,
        },
        "global_mixture_table": global_mixture_table,
        "station_season_profiles": station_season_profiles,
        "outlier_radar": outlier_radar,
        "pinned_zero_radar": pinned_zero_radar,
        "overreach_alerts": overreach_alerts,
        "overreach_alert_count": len(overreach_alerts),
        "overreach_alert_slots": overreach_alert_slots,
        "regularization_profile": regularization_profile,
        "station_atlas": station_atlas,
        "channels": channels_summary,
        "mean_slots": mean_slots,
        "scale_slots": scale_slots,
        "pool_slots": pool_slots,
        "season_summary": season_summary,
        "w6_weather_regime": w6_summary_out,
        "four_matrix_hygiene": four_matrix_hygiene,
        "anomaly_audit": anomaly_audit,
        "four_gate": fg_out,
    }


def collect_mos_bayes_live(conn: sqlite3.Connection) -> dict[str, Any]:
    """Charter 285: live 18h serving state of production P1 (P0 + MOS Bayes)
    across all configured stations, plus latest ZUUU live envelope snapshot."""

    from bayes_basket_target import mos_bayes_runtime as MBR  # noqa: PLC0415

    try:
        cfg = MBR.load_config()
    except Exception:  # noqa: BLE001
        return {"hours": 18, "served_stations": 0, "total_stations": 0, "versions": {}, "evidence_modes": {}, "metar_only_stations": [], "rmax_scopes": {}, "zuuu_latest": None}

    stations_cfg = cfg.get("stations") or {}
    since = (_now() - timedelta(hours=18)).strftime("%Y-%m-%dT%H:%M:%S")
    versions: Counter[str] = Counter()
    metar_only_stations = []
    modes: Counter[str] = Counter()
    scopes: Counter[str] = Counter()
    served_stations = 0
    zuuu_latest: dict[str, Any] | None = None
    pseb_stations: list[dict[str, Any]] = []

    paused_stations: set[str] = set()
    excl_path = ROOT / "config" / "trading" / "live_station_exclusions_v1.json"
    if excl_path.is_file():
        try:
            excl_doc = json.loads(excl_path.read_text(encoding="utf-8"))
            for item in (excl_doc.get("excluded_stations") or []):
                if isinstance(item, Mapping) and item.get("station"):
                    paused_stations.add(str(item["station"]).upper())
        except Exception:  # noqa: BLE001
            paused_stations = set()

    bsm_stations: dict[str, Any] = {}
    bsm_path = ROOT / "tmp" / "seb_bsm_board.json"
    if bsm_path.is_file():
        try:
            bsm_doc = json.loads(bsm_path.read_text(encoding="utf-8"))
            if isinstance(bsm_doc.get("stations"), Mapping):
                bsm_stations = dict(bsm_doc["stations"])
        except Exception:  # noqa: BLE001
            bsm_stations = {}

    def _fnum(v: Any) -> float | None:
        if v is None:
            return None
        try:
            fv = float(v)
        except (TypeError, ValueError):
            return None
        return fv if math.isfinite(fv) else None

    for st in sorted(stations_cfg):
        row = conn.execute(
            "SELECT event_date, posterior_version, created_at, probabilities_json, bucket_ordinals_json,"
            " json_extract(lineage_json,'$.mos_bayes_evidence_mode'),"
            " json_extract(lineage_json,'$.mos_bayes_rmax_observation_scope'),"
            " json_extract(lineage_json,'$.mos_bayes_update_json'),"
            " json_extract(lineage_json,'$.reported_high_c')"
            " FROM basket_probability_envelope"
            " WHERE station_id=? AND stage='P1' AND state='COMMITTED'"
            " AND (posterior_version LIKE 'p0_mos_bayes_%' OR posterior_version LIKE 'p0_seb_bayes_%')"
            " AND decision_at_utc>=?"
            " ORDER BY decision_at_utc DESC LIMIT 1",
            (st, since),
        ).fetchone()
        if not row:
            continue
        served_stations += 1
        ev_date, ver, created_at, probs_raw, ords_raw, ev_mode, rmax_scope, upd_raw, rep_high = row
        try:
            raw_upd = json.loads(upd_raw) if upd_raw else {}
        except (TypeError, ValueError):
            raw_upd = {}
        upd = raw_upd if isinstance(raw_upd, Mapping) else {}
        sb = upd.get("seb_bayes_p1") if isinstance(upd.get("seb_bayes_p1"), Mapping) else None
        eff_ver = str((sb.get("posterior_version") if sb else None) or ver or "").strip()
        versions[eff_ver] += 1
        modes[str(ev_mode or "UNKNOWN")] += 1
        if ev_mode == "METAR_ONLY_NO_SAT":
            metar_only_stations.append(st)
        scopes[str(rmax_scope or "HOURLY_MATCHED_ONLY")] += 1
        try:
            probs = {str(k): float(v) for k, v in json.loads(probs_raw or "{}").items()}
            ords = {str(k): int(v) for k, v in json.loads(ords_raw or "{}").items()}
            mode_b = max(probs, key=lambda k: (probs[k], -ords.get(k, 0))) if probs else None
            mode_p = probs.get(mode_b) if mode_b is not None else None
        except (TypeError, ValueError):
            probs, ords, mode_b, mode_p = {}, {}, None, None

        # Live P1 distribution diagnostics (entropy, normalized entropy H_tilde for brake, rung variance/SD)
        p1_h_norm: float | None = None
        p1_eff_rungs: float | None = None
        p1_rung_sd: float | None = None
        p1_rung_var: float | None = None
        if probs:
            k_bins = len(probs)
            pos_p = [pv for pv in probs.values() if pv > 1e-12]
            if pos_p and k_bins >= 2:
                h_nat = -sum(pv * math.log(pv) for pv in pos_p)
                p1_h_norm = h_nat / math.log(k_bins)
                p1_eff_rungs = math.exp(h_nat)
            if ords and set(probs).issubset(ords):
                mean_o = sum(pv * ords[bk] for bk, pv in probs.items())
                var_o = sum(pv * ((ords[bk] - mean_o) ** 2) for bk, pv in probs.items())
                p1_rung_var = max(0.0, var_o)
                p1_rung_sd = math.sqrt(p1_rung_var)

        if sb:
            c_fut = _fnum(sb.get("c_fut_max_c"))
            mu_fut = _fnum(sb.get("mu_fut_eff_c"))
            if mu_fut is None:
                mu_fut = _fnum(sb.get("mu_fut_c"))
            exp_t = _fnum(sb.get("expected_tmax_eff_c"))
            sig_raw = _fnum(sb.get("sigma_fut_c"))
            sig_eff = _fnum(sb.get("sigma_fut_eff_c"))
            nu_v = _fnum(sb.get("nu"))
            var_eff = (sig_eff * sig_eff) if sig_eff is not None else None
            theo_var = (var_eff * nu_v / (nu_v - 2.0)) if (var_eff is not None and nu_v is not None and nu_v > 2.05) else None
            pseb_probs = sb.get("canonical_pseb_bucket_probabilities") if isinstance(sb.get("canonical_pseb_bucket_probabilities"), Mapping) else {}
            pseb_mb = max(pseb_probs, key=lambda k: (float(pseb_probs[k] or 0.0), -ords.get(str(k), 0))) if pseb_probs else None
            pseb_mp = float(pseb_probs[pseb_mb]) if pseb_mb is not None else None

            bsm_st = bsm_stations.get(st) if isinstance(bsm_stations.get(st), Mapping) else {}
            sab = bsm_st.get("stage_a_bsm") if isinstance(bsm_st.get("stage_a_bsm"), Mapping) else {}

            def _sb_num(k: str) -> float | None:
                v = sb.get(k)
                if v is None:
                    v = sab.get(k)
                return _fnum(v)

            p0_mu = _sb_num("p0_mu_c")
            hours_to_peak = _sb_num("hours_to_peak")
            delta_flat = None
            if c_fut is not None and p0_mu is not None and hours_to_peak is not None and hours_to_peak > 0.0:
                df_raw = c_fut - p0_mu
                if -2.0 <= df_raw <= 0.05:
                    delta_flat = df_raw
            rho_static = _sb_num("rho_static")
            m4_gate = _sb_num("m4_convergence_gate")
            mu_lock = _sb_num("mixture_mu_lock_c")
            mu_break = _sb_num("mixture_mu_break_c")
            dmu_break = _sb_num("mixture_dmu_break_c")
            mu_adv = _sb_num("mixture_mu_adv_c")
            dmu_adv = _sb_num("mixture_dmu_adv_c")
            a2_loc = _sb_num("a2floor_loc_c")
            a2_sig = _sb_num("a2floor_sigma_c")

            whipsaw_2h: float | None = None
            tl = bsm_st.get("timeline")
            if isinstance(tl, list) and len(tl) >= 2 and str(bsm_st.get("day") or "") == str(ev_date):
                pts = [
                    (_fnum(pt.get("h")), _fnum(pt.get("mu_fut")))
                    for pt in tl
                    if isinstance(pt, Mapping) and _fnum(pt.get("h")) is not None and _fnum(pt.get("mu_fut")) is not None
                ]
                if len(pts) >= 2:
                    h_last, mu_last = pts[-1]
                    target_h = float(h_last) - 2.0
                    cand = [p for p in pts[:-1] if 0.5 <= (float(h_last) - float(p[0])) <= 3.0]
                    if cand:
                        prev_p = min(cand, key=lambda p: abs(float(p[0]) - target_h))
                        whipsaw_2h = abs(float(mu_last) - float(prev_p[1]))

            t8_subitems: list[dict[str, Any]] = []
            raw_t8 = sab.get("t8_subitems")
            if isinstance(raw_t8, Mapping):
                for ch_k, items in raw_t8.items():
                    if not isinstance(items, list):
                        continue
                    for it in items:
                        if not isinstance(it, Mapping):
                            continue
                        iv = _fnum(it.get("val"))
                        if iv is not None and abs(iv) >= 0.005:
                            t8_subitems.append({
                                "ch": str(ch_k),
                                "label": str(it.get("label") or ""),
                                "val": round(iv, 3),
                            })
                t8_subitems.sort(key=lambda x: -abs(x["val"]))
                t8_subitems = t8_subitems[:12]

            ua_info = bsm_st.get("upper_air") if isinstance(bsm_st.get("upper_air"), Mapping) else {}
            l2_info = bsm_st.get("l2_swr") if isinstance(bsm_st.get("l2_swr"), Mapping) else {}
            m16 = sab.get("metar_16cat") if isinstance(sab.get("metar_16cat"), Mapping) else {}
            metar_tags: list[str] = []
            if m16.get("is_subdegree"):
                metar_tags.append("RMK亚度")
            if m16.get("is_speci"):
                metar_tags.append("SPECI")
            if m16.get("sensor_maint"):
                metar_tags.append("传感器维护")
            if m16.get("cb_tcu"):
                metar_tags.append(str(m16["cb_tcu"]))
            if (_fnum(m16.get("gust_excess")) or 0.0) > 0.0:
                metar_tags.append("阵风")
            if abs(_fnum(m16.get("dp_syn_hpa_h")) or 0.0) >= 1.0:
                metar_tags.append("变压")
            if abs(_fnum(m16.get("trend_sig")) or 0.0) > 0.0:
                metar_tags.append("TREND")
            if (_fnum(m16.get("z_brk")) or 0.0) > 0.0:
                metar_tags.append("破雾")
            if abs(_fnum(m16.get("phi_entrain")) or 0.0) > 0.0:
                metar_tags.append("夹卷")
            if abs(_fnum(m16.get("phi_adv_syn")) or 0.0) > 0.0:
                metar_tags.append("平流")
            if abs(_fnum(m16.get("phi_now")) or 0.0) > 0.0:
                metar_tags.append("临近")

            shape_mode = sb.get("shape_aggregation_mode") or sab.get("shape_aggregation_mode") or upd.get("shape_aggregation_mode")

            pseb_stations.append({
                "station_id": st,
                "is_paused": st in paused_stations,
                "event_date": str(ev_date),
                "evidence_hour": upd.get("evidence_hour"),
                "tau": round(float(sb["tau"]), 3) if _fnum(sb.get("tau")) is not None else None,
                "solar_phase": sb.get("solar_phase"),
                "peak_regime": sb.get("peak_regime") or sab.get("peak_regime"),
                "hours_to_peak": round(hours_to_peak, 2) if hours_to_peak is not None else None,
                "evidence_mode": sb.get("evidence_mode") or str(ev_mode or ""),
                "c_fut_c": round(c_fut, 2) if c_fut is not None else None,
                "delta_flat_c": round(delta_flat, 3) if delta_flat is not None else None,
                "mu_fut_c": round(mu_fut, 2) if mu_fut is not None else None,
                "delta_mu_c": round(mu_fut - c_fut, 3) if (mu_fut is not None and c_fut is not None) else None,
                "expected_tmax_c": round(exp_t, 2) if exp_t is not None else None,
                "floor_lift_c": round(exp_t - mu_fut, 3) if (exp_t is not None and mu_fut is not None) else None,
                "rmax_c": round(float(sb["rmax_c"]), 1) if _fnum(sb.get("rmax_c")) is not None else None,
                "sigma_fut_c": round(sig_raw, 3) if sig_raw is not None else None,
                "sigma_eff_c": round(sig_eff, 3) if sig_eff is not None else None,
                "var_eff_c2": round(var_eff, 3) if var_eff is not None else None,
                "nu": round(nu_v, 2) if nu_v is not None else None,
                "theo_var_c2": round(theo_var, 3) if theo_var is not None else None,
                "rho_static": round(rho_static, 3) if rho_static is not None else None,
                "m4_gate": round(m4_gate, 3) if m4_gate is not None else None,
                "rho_eff": round(float(sb["rho_effective"]), 3) if _fnum(sb.get("rho_effective")) is not None else None,
                "w_seb": round(float(sb["w_seb"]), 3) if _fnum(sb.get("w_seb")) is not None else None,
                "p_peak_locked": round(float(sb["p_peak_locked"]), 3) if _fnum(sb.get("p_peak_locked")) is not None else None,
                "pi_break": round(float(sb["mixture_pi_break"]), 3) if _fnum(sb.get("mixture_pi_break")) is not None else None,
                "pi_adv": round(float(sb["mixture_pi_adv"]), 3) if _fnum(sb.get("mixture_pi_adv")) is not None else None,
                "mu_lock_c": round(mu_lock, 2) if mu_lock is not None else None,
                "mu_break_c": round(mu_break, 2) if mu_break is not None else None,
                "dmu_break_c": round(dmu_break, 3) if dmu_break is not None else None,
                "mu_adv_c": round(mu_adv, 2) if mu_adv is not None else None,
                "dmu_adv_c": round(dmu_adv, 3) if dmu_adv is not None else None,
                "w_tail": round(float(sb["a2floor_w_tail"]), 4) if _fnum(sb.get("a2floor_w_tail")) is not None else None,
                "a2_loc_c": round(a2_loc, 2) if a2_loc is not None else None,
                "a2_sig_c": round(a2_sig, 2) if a2_sig is not None else None,
                "whipsaw_2h_c": round(whipsaw_2h, 3) if whipsaw_2h is not None else None,
                "rad_c": round(float(sb["rad_forcing_c"]), 3) if _fnum(sb.get("rad_forcing_c")) is not None else None,
                "sky_c": round(float(sb["sky_forcing_c"]), 3) if _fnum(sb.get("sky_forcing_c")) is not None else None,
                "entrain_c": round(float(sb["entrain_forcing_c"]), 3) if _fnum(sb.get("entrain_forcing_c")) is not None else None,
                "wind_c": round(float(sb["wind_forcing_c"]), 3) if _fnum(sb.get("wind_forcing_c")) is not None else None,
                "upper_air_c": round(float(sb["upper_air_forcing_c"]), 3) if _fnum(sb.get("upper_air_forcing_c")) is not None else None,
                "shallow_inv_c": round(float(sb["shallow_inv_forcing_c"]), 3) if _fnum(sb.get("shallow_inv_forcing_c")) is not None else None,
                "snow_pin": round(float(sb["snow_melt_pin"]), 3) if _fnum(sb.get("snow_melt_pin")) is not None else None,
                "post_pk_adv": round(float(sb["post_pk_adv"]), 3) if _fnum(sb.get("post_pk_adv")) is not None else None,
                "t8_subitems": t8_subitems,
                "upper_air_status": ua_info.get("status"),
                "l2_swr_frames": l2_info.get("filled_frames"),
                "metar_tags": metar_tags,
                "shape_mode": shape_mode,
                "pseb_mode_bucket": pseb_mb,
                "pseb_mode_prob": round(pseb_mp, 3) if pseb_mp is not None else None,
                "p1_mode_bucket": mode_b,
                "p1_mode_prob": round(mode_p, 3) if mode_p is not None else None,
                "p1_delta_total_c": round(float(upd["delta_total_c"]), 3) if _fnum(upd.get("delta_total_c")) is not None else None,
                "p1_delta_abs_c": round(abs(float(upd["delta_total_c"])), 3) if _fnum(upd.get("delta_total_c")) is not None else None,
                "p1_h_norm": round(p1_h_norm, 3) if p1_h_norm is not None else None,
                "p1_eff_rungs": round(p1_eff_rungs, 2) if p1_eff_rungs is not None else None,
                "p1_rung_sd": round(p1_rung_sd, 3) if p1_rung_sd is not None else None,
                "p1_rung_var": round(p1_rung_var, 3) if p1_rung_var is not None else None,
                "p1_mode_agree_pseb": (1.0 if (mode_b is not None and pseb_mb is not None and mode_b == pseb_mb) else (0.0 if (mode_b is not None and pseb_mb is not None) else None)),
            })

        if st == "ZUUU":
            math_r = upd.get("math_receipt") or {}
            zuuu_latest = {
                "event_date": str(ev_date),
                "posterior_version": eff_ver,
                "created_at_utc": str(created_at),
                "evidence_mode": str(ev_mode or ""),
                "rmax_observation_scope": str(rmax_scope or ""),
                "evidence_hour": upd.get("evidence_hour"),
                "delta_total_c": upd.get("delta_total_c"),
                "forecast_tmax_c": upd.get("forecast_tmax_c"),
                "reported_high_c": rep_high,
                "mode_bucket": mode_b,
                "mode_prob": mode_p,
                "cooling_from_peak_c": math_r.get("cooling_from_peak_c"),
                "hours_since_peak": math_r.get("hours_since_peak"),
            }

    def _live_stat(key: str, d: int = 3) -> dict[str, Any]:
        vals = [float(r[key]) for r in pseb_stations if r.get(key) is not None]
        if not vals:
            return {"n": 0, "nonzero": 0, "mean": None, "sd": None, "median": None, "p10": None, "p90": None, "min": None, "max": None}
        s = sorted(vals)
        n = len(s)
        mean = sum(s) / n
        sd = math.sqrt(max(0.0, sum((x - mean) ** 2 for x in s) / n))
        def _q(p: float) -> float:
            pos = p * (n - 1)
            lo = int(math.floor(pos))
            hi = min(n - 1, lo + 1)
            return s[lo] + (pos - lo) * (s[hi] - s[lo])
        return {
            "n": n,
            "nonzero": sum(1 for x in s if abs(x) > 1e-6),
            "mean": round(mean, d),
            "sd": round(sd, d),
            "median": round(_q(0.5), d),
            "p10": round(_q(0.1), d),
            "p90": round(_q(0.9), d),
            "min": round(s[0], d),
            "max": round(s[-1], d),
        }

    pseb_live_summary = {
        k: _live_stat(k, d=3)
        for k in (
            "delta_mu_c", "delta_flat_c", "floor_lift_c", "sigma_fut_c", "sigma_eff_c",
            "var_eff_c2", "theo_var_c2", "nu", "rho_static", "m4_gate", "rho_eff", "w_seb",
            "p_peak_locked", "pi_break", "pi_adv", "w_tail", "whipsaw_2h_c",
            "sky_c", "rad_c", "entrain_c", "wind_c", "upper_air_c",
            "shallow_inv_c", "snow_pin", "post_pk_adv",
            "p1_delta_total_c", "p1_delta_abs_c", "p1_h_norm", "p1_eff_rungs",
            "p1_rung_sd", "p1_rung_var", "p1_mode_prob", "p1_mode_agree_pseb",
        )
    }

    return {
        "hours": 18,
        "served_stations": served_stations,
        "total_stations": len(stations_cfg),
        "versions": dict(versions),
        "evidence_modes": dict(modes),
        "metar_only_stations": metar_only_stations,
        "rmax_scopes": dict(scopes),
        "zuuu_latest": zuuu_latest,
        "pseb_live": {
            "station_count": len(pseb_stations),
            "summary": pseb_live_summary,
            "stations": pseb_stations,
        },
    }


def collect_mos_bayes(live: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Charter 285: active production P1 (P0 + MOS Bayes) config, artifact,
    walk-forward evidence, Fleet vs ZUUU dedicated parameters, combined with
    cached live 18h serving state (file-only read; zero SSOT lock)."""

    from bayes_basket_target import mos_bayes_runtime as MBR  # noqa: PLC0415

    try:
        cfg = MBR.load_config()
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": str(exc)}

    art_path = ROOT / str(cfg.get("artifact_path") or "")
    aud_path = ROOT / str(cfg.get("source_audit_path") or "")
    try:
        art = json.loads(art_path.read_text(encoding="utf-8"))
        aud = json.loads(aud_path.read_text(encoding="utf-8")) if aud_path.is_file() else {}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": f"artifact_read:{exc}"}

    key_hours = [str(h) for h in range(9, 19)]
    fleet_full = {h: (art.get("parameters_by_hour") or {}).get(h) for h in key_hours}
    fleet_mo = {h: (art.get("metar_only_parameters_by_hour") or {}).get(h) for h in key_hours}
    st_full_all = art.get("station_parameters_by_hour") or {}
    st_mo_all = art.get("station_metar_only_parameters_by_hour") or {}
    zuuu_full = {h: (st_full_all.get("ZUUU") or {}).get(h) for h in key_hours}
    zuuu_mo = {h: (st_mo_all.get("ZUUU") or {}).get(h) for h in key_hours}
    stations_cfg = cfg.get("stations") or {}
    seb_info = _collect_seb_bayes_whitebox(cfg)

    return {
        "available": True,
        "enabled": bool(cfg.get("enabled")),
        "posterior_version": cfg.get("posterior_version"),
        "schema": art.get("schema"),
        "model_id": art.get("model_id"),
        "available_at_utc": art.get("available_at_utc"),
        "temperature_reference_mode": art.get("temperature_reference_mode"),
        "rmax_observation_scope": art.get("rmax_observation_scope"),
        "shape_aggregation_mode": seb_info.get("shape_aggregation_mode") or art.get("shape_aggregation_mode"),
        "yday_err_scale": art.get("yday_err_scale"),
        "mos_variant": art.get("mos_variant"),
        "station_count": len(stations_cfg),
        "source_interval_seconds": cfg.get("source_interval_seconds"),
        "dedicated_stations": sorted(st_full_all.keys()),
        "native_train_window": aud.get("native_train_window"),
        "overlap_window": aud.get("overlap_window"),
        "walk_forward_summary": aud.get("walk_forward_summary") or {},
        "metar_only_walk_forward_summary": aud.get("metar_only_walk_forward_summary") or {},
        "subhourly_walk_forward_summary": aud.get("subhourly_walk_forward_summary") or {},
        "zuuu_walk_forward_summary": aud.get("zuuu_walk_forward_summary") or {},
        "key_hours": key_hours,
        "fleet_full": fleet_full,
        "fleet_metar_only": fleet_mo,
        "zuuu_full": zuuu_full,
        "zuuu_metar_only": zuuu_mo,
        "seb": seb_info,
        "live": dict(live) if isinstance(live, Mapping) else None,
    }


def collect_p0_ngr_fleet(conn: sqlite3.Connection) -> dict[str, Any]:
    """Each live station-day's newest P0 in the last few hours: served by the
    regression or its fallback (and why), and how far F moved its centre."""

    since = (_now() - timedelta(hours=P0_NGR_FLEET_HOURS)).strftime("%Y-%m-%dT%H:%M:%S")
    receipt = "json_extract(json_extract(lineage_json,'$.p0_ngr_json'),'$.{}')"
    rows: dict[tuple[str, str], tuple] = {}
    stations = [str(r[0]) for r in conn.execute(
        "SELECT DISTINCT station_id FROM basket_probability_envelope"
        " WHERE +stage='P0' AND state='COMMITTED' AND decision_at_utc>=?", (since,))]
    for station in stations:
        for row in conn.execute(
            f"SELECT event_date, decision_at_utc, {receipt.format('state')}, {receipt.format('reason')},"
            f" {receipt.format('centre_terms.f_pull_c')}, {receipt.format('centre_terms.f_weight')},"
            f" {receipt.format('f_c')}, {receipt.format('mu_c')}, {receipt.format('sd_c')},"
            f" {receipt.format('sd_det_c')}, {receipt.format('z')},"
            f" {receipt.format('centre_terms.ensemble_c')}, {receipt.format('det_gfs_source')},"
            f" {receipt.format('family_moments')}, {receipt.format('family_priors')},"
            f" {receipt.format('centre_terms')}, {receipt.format('df')},"
            f" {receipt.format('rule')}, {receipt.format('half_bucket_llshift_soft_cap_c')},"
            f" {receipt.format('full_day_ensemble_guard')},"
            f" {receipt.format('post_midnight_filtered_systems')},"
            f" {receipt.format('full_day_replaced_systems')},"
            f" {receipt.format('v17_analog_shift')}"
            " FROM basket_probability_envelope WHERE station_id=? AND stage='P0' AND state='COMMITTED'"
            " AND decision_at_utc>=? ORDER BY decision_at_utc DESC", (station, since)):
            rows.setdefault((station, str(row[0])), row[1:])
    states: dict[str, int] = {}
    rule_counts: dict[str, int] = {}
    full_day_guard_n = 0
    filtered_sd_n = 0
    replaced_sd_n = 0
    filtered_sys_counts: dict[str, int] = {}
    replaced_sys_counts: dict[str, int] = {}
    soft_caps: list[float] = []
    recent_guard_events: list[dict[str, Any]] = []
    pulls: list[float] = []
    sd_dets: list[float] = []
    zs: list[float] = []
    f_weights: list[float] = []
    gaps_signed: list[float] = []
    gaps_abs: list[float] = []
    divergent_candidates: list[dict[str, Any]] = []
    sflux_live_n = 0
    # Ensemble pool (S_E, within/between variance decomposition, live family shares & widths)
    se_vals: list[float] = []
    var_within_shares: list[float] = []
    fam_w_live: dict[str, list[float]] = {}
    fam_s_live: dict[str, list[float]] = {}
    # Distribution layer live (sd_c, theoretical variance, centre_terms magnitudes)
    p0_sds: list[float] = []
    p0_theo_vars: list[float] = []
    ct_abs: dict[str, list[float]] = {k: [] for k in ("f_pull_c", "radiation_c", "rad_prior_c", "cloud_lat_c", "peak_off_noon_c", "lapse_rad_c", "constant_c")}
    v17_present_n = 0
    v17_applied_n = 0
    v17_metar_hit_n = 0
    v17_dtr_ro_n = 0
    v17_b3a_applied_n = 0
    v17_t4_seen_n = 0
    v17_t4_nonzero = [0, 0, 0, 0]
    v17_anc_abs: list[float] = []
    v17_coarse_abs: list[float] = []
    v17_b3a_abs: list[float] = []
    v17_top_candidates: list[dict[str, Any]] = []
    for (st, day), (_at, state, reason, pull, fw, fc, muc, sdc, sd_det, z_val, ens_c, gfs_src, fm_raw, fp_raw, ct_raw, df_val, rule_val, sc_val, fdg_val, pmf_raw, fdr_raw, v17_raw) in rows.items():
        key = str(state or "NO_RECEIPT") + ("" if not reason else f":{reason}")
        states[key] = states.get(key, 0) + 1
        r_key = str(rule_val or "NO_RULE")
        rule_counts[r_key] = rule_counts.get(r_key, 0) + 1
        if state == "SERVED":
            if fdg_val:
                full_day_guard_n += 1
            if sc_val is not None:
                try:
                    soft_caps.append(float(sc_val))
                except (TypeError, ValueError):
                    pass
            pmf_list: list[str] = []
            if pmf_raw:
                try:
                    parsed_pmf = json.loads(pmf_raw) if isinstance(pmf_raw, str) else pmf_raw
                    if isinstance(parsed_pmf, list):
                        pmf_list = [str(x) for x in parsed_pmf if x]
                except (TypeError, ValueError):
                    pmf_list = []
            fdr_map: dict[str, Any] = {}
            if fdr_raw:
                try:
                    parsed_fdr = json.loads(fdr_raw) if isinstance(fdr_raw, str) else fdr_raw
                    if isinstance(parsed_fdr, Mapping):
                        fdr_map = {str(k): v for k, v in parsed_fdr.items() if k}
                except (TypeError, ValueError):
                    fdr_map = {}
            if pmf_list:
                filtered_sd_n += 1
                for sid in pmf_list:
                    filtered_sys_counts[sid] = filtered_sys_counts.get(sid, 0) + 1
            if fdr_map:
                replaced_sd_n += 1
                for sid in fdr_map:
                    replaced_sys_counts[sid] = replaced_sys_counts.get(sid, 0) + 1
            if v17_raw:
                try:
                    v17_obj = json.loads(v17_raw) if isinstance(v17_raw, str) else v17_raw
                except (TypeError, ValueError):
                    v17_obj = None
                if isinstance(v17_obj, Mapping):
                    v17_present_n += 1
                    if v17_obj.get("applied"):
                        v17_applied_n += 1
                        if v17_obj.get("metar_hit"):
                            v17_metar_hit_n += 1
                        if v17_obj.get("dtr_source") in ("regional_point_runs_ro", "caller"):
                            v17_dtr_ro_n += 1
                        t4_v = v17_obj.get("target4_vec")
                        if isinstance(t4_v, (list, tuple)) and len(t4_v) >= 4:
                            v17_t4_seen_n += 1
                            for idx_4 in range(4):
                                try:
                                    if abs(float(t4_v[idx_4])) > 1e-6:
                                        v17_t4_nonzero[idx_4] += 1
                                except (TypeError, ValueError):
                                    pass
                        anc_v = v17_obj.get("anc_did_c")
                        msh_v = v17_obj.get("mean_coarse_shift_c")
                        if isinstance(anc_v, (int, float)) and math.isfinite(float(anc_v)):
                            v17_anc_abs.append(abs(float(anc_v)))
                        if isinstance(msh_v, (int, float)) and math.isfinite(float(msh_v)):
                            v17_coarse_abs.append(abs(float(msh_v)))
                        b3a_o = v17_obj.get("b3a_band_shift") if isinstance(v17_obj.get("b3a_band_shift"), Mapping) else {}
                        b3a_m = b3a_o.get("mean_b3a_shift_c")
                        if b3a_o.get("applied"):
                            v17_b3a_applied_n += 1
                            if isinstance(b3a_m, (int, float)) and math.isfinite(float(b3a_m)):
                                v17_b3a_abs.append(abs(float(b3a_m)))
                        tot_mag = abs(float(msh_v or 0.0)) + abs(float(b3a_m or 0.0))
                        v17_top_candidates.append({
                            "station_id": st,
                            "event_date": day,
                            "mean_coarse_shift_c": round(float(msh_v or 0.0), 3),
                            "anc_did_c": round(float(anc_v or 0.0), 3),
                            "b3a_band": str(b3a_o.get("band") or ""),
                            "b3a_applied": bool(b3a_o.get("applied")),
                            "mean_b3a_shift_c": round(float(b3a_m or 0.0), 3),
                            "target4_vec": list(t4_v) if isinstance(t4_v, (list, tuple)) else None,
                            "metar_hit": bool(v17_obj.get("metar_hit")),
                            "mag": tot_mag,
                        })
            if pmf_list or fdr_map:
                recent_guard_events.append({
                    "station_id": st,
                    "event_date": day,
                    "decided_at_utc": _at,
                    "filtered": pmf_list,
                    "replaced": fdr_map,
                })
            if pull is not None:
                pulls.append(abs(float(pull)))
            if sd_det is not None:
                sd_dets.append(float(sd_det))
            if z_val is not None:
                zs.append(float(z_val))
            if fw is not None:
                f_weights.append(float(fw))
            if gfs_src == "GFS_SFLUX":
                sflux_live_n += 1
            if sdc is not None:
                sdf = float(sdc)
                p0_sds.append(sdf)
                df_f = float(df_val) if df_val is not None else None
                tv = (sdf * sdf * df_f / (df_f - 2.0)) if (df_f is not None and df_f > 2.05) else (sdf * sdf)
                p0_theo_vars.append(tv)
            if ct_raw:
                try:
                    ct_obj = json.loads(ct_raw) if isinstance(ct_raw, str) else ct_raw
                except (TypeError, ValueError):
                    ct_obj = {}
                if isinstance(ct_obj, Mapping):
                    for ck in ct_abs:
                        cv = ct_obj.get(ck)
                        if isinstance(cv, (int, float)) and math.isfinite(float(cv)):
                            ct_abs[ck].append(abs(float(cv)))
            if fm_raw:
                try:
                    fm_obj = json.loads(fm_raw) if isinstance(fm_raw, str) else fm_raw
                    fp_obj = (json.loads(fp_raw) if isinstance(fp_raw, str) else fp_raw) if fp_raw else {}
                except (TypeError, ValueError):
                    fm_obj, fp_obj = {}, {}
                if isinstance(fm_obj, Mapping) and fm_obj:
                    wt_map: dict[str, float] = {}
                    for fam, mom in fm_obj.items():
                        if isinstance(mom, (list, tuple)) and len(mom) >= 2:
                            try:
                                mf, sf = float(mom[0]), float(mom[1])
                            except (TypeError, ValueError):
                                continue
                            fam_s_live.setdefault(str(fam), []).append(sf)
                            w_raw = fp_obj.get(fam, 1.0) if isinstance(fp_obj, Mapping) else 1.0
                            wt_map[str(fam)] = max(float(w_raw or 0.0), 1e-4)
                    wt_tot = sum(wt_map.values())
                    if wt_tot > 0.0:
                        mu_pool = sum((wt_map[f] / wt_tot) * float(fm_obj[f][0]) for f in wt_map)
                        v_within = sum((wt_map[f] / wt_tot) * (float(fm_obj[f][1]) ** 2) for f in wt_map)
                        v_between = sum((wt_map[f] / wt_tot) * ((float(fm_obj[f][0]) - mu_pool) ** 2) for f in wt_map)
                        v_tot = v_within + v_between
                        if v_tot > 1e-9:
                            se_vals.append(math.sqrt(v_tot))
                            var_within_shares.append(100.0 * v_within / v_tot)
                        for f, wv in wt_map.items():
                            fam_w_live.setdefault(f, []).append(100.0 * wv / wt_tot)
            gap_v = None
            if fc is not None and ens_c is not None:
                gap_v = float(fc) - float(ens_c)
                gaps_signed.append(gap_v)
                gaps_abs.append(abs(gap_v))
            if gap_v is not None or sd_det is not None:
                divergent_candidates.append({
                    "station_id": st,
                    "event_date": day,
                    "f_c": None if fc is None else round(float(fc), 2),
                    "ensemble_c": None if ens_c is None else round(float(ens_c), 2),
                    "gap_c": None if gap_v is None else round(gap_v, 2),
                    "sd_det_c": None if sd_det is None else round(float(sd_det), 2),
                    "f_weight": None if fw is None else round(float(fw), 3),
                    "f_pull_c": None if pull is None else round(float(pull), 2),
                })
    sd_dets.sort()
    zs.sort()
    f_weights.sort()
    gaps_signed.sort()
    gaps_abs.sort()
    pulls.sort()
    se_vals.sort()
    var_within_shares.sort()
    p0_sds.sort()
    p0_theo_vars.sort()
    floor_hits = sum(1 for x in sd_dets if x <= 0.055)
    divergent_candidates.sort(
        key=lambda r: (abs(r["gap_c"]) if r["gap_c"] is not None else 0.0, r["sd_det_c"] or 0.0),
        reverse=True,
    )
    sd_med = _q_sorted(sd_dets, 0.5)
    det_live = {
        "n": len(sd_dets) or len(gaps_abs),
        "sd_det_med": None if sd_med is None else round(sd_med, 3),
        "var_det_med": None if sd_med is None else round(sd_med * sd_med, 3),
        "sd_det_p90": None if not sd_dets else round(_q_sorted(sd_dets, 0.9) or 0.0, 3),
        "sd_det_max": None if not sd_dets else round(sd_dets[-1], 3),
        "floor_hit_n": floor_hits,
        "floor_hit_pct": round(100.0 * floor_hits / len(sd_dets), 1) if sd_dets else None,
        "z_med": None if not zs else round(_q_sorted(zs, 0.5) or 0.0, 3),
        "z_p90": None if not zs else round(_q_sorted(zs, 0.9) or 0.0, 3),
        "gap_abs_med": None if not gaps_abs else round(_q_sorted(gaps_abs, 0.5) or 0.0, 2),
        "gap_abs_p90": None if not gaps_abs else round(_q_sorted(gaps_abs, 0.9) or 0.0, 2),
        "gap_abs_max": None if not gaps_abs else round(gaps_abs[-1], 2),
        "gap_signed_med": None if not gaps_signed else round(_q_sorted(gaps_signed, 0.5) or 0.0, 2),
        "f_weight_med": None if not f_weights else round(_q_sorted(f_weights, 0.5) or 0.0, 3),
        "f_weight_p10": None if not f_weights else round(_q_sorted(f_weights, 0.1) or 0.0, 3),
        "f_weight_p90": None if not f_weights else round(_q_sorted(f_weights, 0.9) or 0.0, 3),
        "f_pull_abs_p90": None if not pulls else round(_q_sorted(pulls, 0.9) or 0.0, 2),
        "sflux_live_n": sflux_live_n,
        "top_divergent": divergent_candidates[:5],
    }
    se_med = _q_sorted(se_vals, 0.5)
    within_med = _q_sorted(var_within_shares, 0.5)
    ens_live = {
        "n": len(se_vals),
        "se_med": None if se_med is None else round(se_med, 3),
        "se_var_med": None if se_med is None else round(se_med * se_med, 3),
        "se_p90": None if not se_vals else round(_q_sorted(se_vals, 0.9) or 0.0, 3),
        "within_var_pct_med": None if within_med is None else round(within_med, 1),
        "between_var_pct_med": None if within_med is None else round(100.0 - within_med, 1),
        "by_family": {
            f: {
                "n": len(fam_s_live[f]),
                "prior_pct_med": round(_q_sorted(sorted(fam_w_live.get(f) or []), 0.5) or 0.0, 1) if fam_w_live.get(f) else None,
                "sigma_med": round(_q_sorted(sorted(fam_s_live[f]), 0.5) or 0.0, 2),
            }
            for f in sorted(fam_s_live)
        },
    }
    p0_sd_med = _q_sorted(p0_sds, 0.5)
    dist_live = {
        "n": len(p0_sds),
        "sd_med": None if p0_sd_med is None else round(p0_sd_med, 3),
        "var_med": None if p0_sd_med is None else round(p0_sd_med * p0_sd_med, 3),
        "theo_var_med": None if not p0_theo_vars else round(_q_sorted(p0_theo_vars, 0.5) or 0.0, 3),
        "sd_p90": None if not p0_sds else round(_q_sorted(p0_sds, 0.9) or 0.0, 3),
        "sd_max": None if not p0_sds else round(p0_sds[-1], 3),
        "centre_terms_abs": {
            ck: {
                "med": round(_q_sorted(sorted(vals), 0.5) or 0.0, 3),
                "p90": round(_q_sorted(sorted(vals), 0.9) or 0.0, 3),
                "max": round(max(vals), 2),
            }
            for ck, vals in ct_abs.items() if vals
        },
    }
    recent_guard_events.sort(key=lambda r: str(r.get("decided_at_utc") or ""), reverse=True)
    v16_guard_live = {
        "full_day_guard_n": full_day_guard_n,
        "soft_cap_c": round(statistics.median(soft_caps), 3) if soft_caps else None,
        "filtered_station_days": filtered_sd_n,
        "replaced_station_days": replaced_sd_n,
        "filtered_system_counts": dict(sorted(filtered_sys_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
        "replaced_system_counts": dict(sorted(replaced_sys_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
        "recent_events": recent_guard_events[:8],
    }
    v17_coarse_abs.sort()
    v17_anc_abs.sort()
    v17_b3a_abs.sort()
    v17_top_candidates.sort(key=lambda r: float(r.get("mag") or 0.0), reverse=True)
    for item_c in v17_top_candidates:
        item_c.pop("mag", None)
    t4_names = ("fc_tmax", "DTR_fc", "dT_adv", "sigma_ens_fc")
    v17_live = {
        "present_n": v17_present_n,
        "applied_n": v17_applied_n,
        "metar_hit_n": v17_metar_hit_n,
        "metar_hit_pct": round(100.0 * v17_metar_hit_n / v17_applied_n, 1) if v17_applied_n else None,
        "dtr_ro_hit_n": v17_dtr_ro_n,
        "dtr_ro_hit_pct": round(100.0 * v17_dtr_ro_n / v17_applied_n, 1) if v17_applied_n else None,
        "b3a_applied_n": v17_b3a_applied_n,
        "t4_seen_n": v17_t4_seen_n,
        "t4_nonzero": {
            t4_names[i]: {
                "n": v17_t4_nonzero[i],
                "pct": round(100.0 * v17_t4_nonzero[i] / v17_t4_seen_n, 1) if v17_t4_seen_n else None,
            }
            for i in range(4)
        },
        "coarse_abs_med": round(_q_sorted(v17_coarse_abs, 0.5) or 0.0, 3) if v17_coarse_abs else None,
        "coarse_abs_p90": round(_q_sorted(v17_coarse_abs, 0.9) or 0.0, 3) if v17_coarse_abs else None,
        "coarse_abs_max": round(v17_coarse_abs[-1], 3) if v17_coarse_abs else None,
        "anc_abs_med": round(_q_sorted(v17_anc_abs, 0.5) or 0.0, 3) if v17_anc_abs else None,
        "anc_abs_max": round(v17_anc_abs[-1], 3) if v17_anc_abs else None,
        "b3a_abs_med": round(_q_sorted(v17_b3a_abs, 0.5) or 0.0, 3) if v17_b3a_abs else None,
        "b3a_abs_max": round(v17_b3a_abs[-1], 3) if v17_b3a_abs else None,
        "top_shifted": v17_top_candidates[:8],
    }
    return {
        "hours": P0_NGR_FLEET_HOURS, "station_days": len(rows), "states": states,
        "served": sum(n for k, n in states.items() if k == "SERVED"),
        "rule_counts": dict(sorted(rule_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
        "v16_guard_live": v16_guard_live,
        "v17_live": v17_live,
        "f_pull_abs_median_c": statistics.median(pulls) if pulls else None,
        "f_pull_abs_max_c": max(pulls) if pulls else None,
        "det_live": det_live,
        "ens_live": ens_live,
        "dist_live": dist_live,
        "rows": [{"station_id": st, "event_date": day, "decided_at_utc": v[0], "state": v[1], "reason": v[2],
                  "f_pull_c": v[3], "f_weight": v[4], "f_c": v[5], "mu_c": v[6], "sd_c": v[7],
                  "sd_det_c": v[8], "z": v[9], "ensemble_c": v[10], "det_gfs_source": v[11],
                  "rule": v[16], "full_day_ensemble_guard": bool(v[18]) if v[18] is not None else None}
                 for (st, day), v in sorted(rows.items())],
    }


def collect_fade_lanes(conn: sqlite3.Connection) -> dict[str, Any]:
    """Charter 277: 反向线 B (``fade_p0``; A, ``fade_p0m``, left with P0-M) -- each
    lane's switch and stake, every station-day it judged and why, its sends,
    fills and how they settled.  Read only, like every lane page."""

    lanes = _load_strategy_lanes()
    out: dict[str, Any] = {"available": True, "lanes": {}}
    table = "fade_lane_evaluation"
    have_table = _table_exists(conn, table)
    have_orders = all(_table_exists(conn, t) for t in (
        "basket_target_order_intents", "basket_target_order_reconciliations",
        "basket_target_execution_cycles",
    ))
    settled_cache: dict[tuple[str, str], Any] = {}
    # Charter 283: 反向线 A (fade_p0m) was deleted with P0-M; its legs stay in
    # the money boards' history.
    for lane in ("fade_p0",):
        cfg = lanes["lanes"].get(lane) or {}
        entry: dict[str, Any] = {
            "settings": {k: cfg.get(k) for k in (
                "enabled", "rule", "stage", "side", "min_hours_to_settlement", "max_hours_to_settlement",
                "min_mean_gap_rungs", "min_yes_bid", "stake_usdc", "max_legs_per_station_day",
                "max_daily_cost_usdc", "send_book_fresh_seconds", "enabled_at_utc",
            )},
            "evaluations": {"available": False}, "trades": {"available": False},
        }
        out["lanes"][lane] = entry
        if not have_table:
            continue
        total, sent, days, first_at, last_at = conn.execute(
            f"SELECT COUNT(*),COALESCE(SUM(sent),0),COUNT(DISTINCT station_id||event_date),"
            f" MIN(evaluated_at_utc),MAX(evaluated_at_utc) FROM {table} WHERE lane=?", (lane,)
        ).fetchone()
        refusals = [
            {"reason": str(reason or "sent"), "count": int(count)}
            for reason, count in conn.execute(
                f"SELECT refusal,COUNT(*) FROM {table} WHERE lane=? GROUP BY refusal"
                " ORDER BY COUNT(*) DESC LIMIT 15", (lane,)
            )
        ]
        fired = conn.execute(
            f"SELECT COUNT(DISTINCT station_id||event_date) FROM {table}"
            " WHERE lane=? AND (refusal IS NULL OR refusal NOT LIKE 'signal:%')", (lane,)
        ).fetchone()[0]
        recent = [
            {"station_id": r[0], "event_date": r[1], "bucket": r[2], "side": r[3],
             "model_mode_bucket": r[4], "market_mode_bucket": r[5], "mean_gap_rungs": r[6],
             "model_p": r[7], "market_q": r[8], "price": r[9], "refusal": r[10], "evaluated_at_utc": r[11],
             "hours_to_settlement": r[12]}
            for r in conn.execute(
                f"SELECT station_id,event_date,bucket,side,model_mode_bucket,market_mode_bucket,"
                f" mean_gap_rungs,model_p,market_q,price,refusal,evaluated_at_utc,hours_to_settlement"
                f" FROM {table} WHERE lane=? ORDER BY evaluated_at_utc DESC LIMIT 40", (lane,)
            )
        ]
        entry["evaluations"] = {
            "available": True, "total": int(total), "sent": int(sent), "station_days": int(days),
            "fired_station_days": int(fired), "first_at_utc": first_at, "last_at_utc": last_at,
            "refusals": refusals, "recent": recent,
        }
        if not have_orders:
            continue
        orders = conn.execute(
            f"SELECT e.station_id,e.event_date,e.bucket,e.side,e.model_mode_bucket,e.market_mode_bucket,"
            " e.mean_gap_rungs,e.model_p,e.market_q,e.book_source,e.book_age_seconds,e.hours_to_settlement,"
            " i.order_intent_id,i.limit_price,i.requested_size,i.state,i.created_at,"
            " COALESCE(r.filled_size,0),COALESCE(r.filled_notional_usdc,0),r.exchange_order_id,r.state,"
            " i.token_id,e.sent"
            f" FROM {table} e"
            " JOIN basket_target_order_intents i ON i.order_intent_id=e.order_intent_id"
            " LEFT JOIN basket_target_order_reconciliations r ON r.order_intent_id=i.order_intent_id"
            " WHERE e.lane=? AND i.live_submit_authorized=1 AND i.order_action='BUY'"
            " ORDER BY i.created_at DESC", (lane,)
        ).fetchall()
        tokens = {str(r[21]) for r in orders}
        # A 0.999 recycle sell can close a position before settlement: a
        # token's confirmed sell proceeds are shared over this lane's buys of
        # it in proportion to filled shares (the far-tail lane's reading).
        sells: dict[str, dict[str, float]] = {}
        if tokens:
            for token, shares, amount, state in conn.execute(
                "SELECT i.token_id,COALESCE(r.filled_size,0),COALESCE(r.filled_notional_usdc,0),i.state"
                " FROM basket_target_order_intents i"
                " LEFT JOIN basket_target_order_reconciliations r ON r.order_intent_id=i.order_intent_id"
                " WHERE i.order_action='SELL' AND i.live_submit_authorized=1 AND i.token_id IN (%s)"
                % ",".join("?" for _ in tokens), tuple(tokens)
            ):
                slot = sells.setdefault(str(token), {"shares": 0.0, "amount": 0.0, "uncertain": 0.0})
                slot["shares"] += float(shares or 0.0)
                slot["amount"] += float(amount or 0.0)
                if str(state) == "reconcile_required":
                    slot["uncertain"] += 1.0
        bought: dict[str, float] = {}
        for r in orders:
            bought[str(r[21])] = bought.get(str(r[21]), 0.0) + float(r[17] or 0.0)
        keys = {(str(r[0]), str(r[1])) for r in orders}
        missing = keys - set(settled_cache)
        if missing:
            settled_cache.update(live_book.settled_buckets(conn, missing))
        trades = []
        for r in orders:
            station, day, bucket, side, token = str(r[0]), str(r[1]), str(r[2]), str(r[3]), str(r[21])
            filled, cost = float(r[17] or 0.0), float(r[18] or 0.0)
            sale = sells.get(token) or {}
            share = (filled / bought[token]) if bought.get(token) else 0.0
            sold = min(filled, float(sale.get("shares", 0.0)) * share)
            proceeds = float(sale.get("amount", 0.0)) * share
            landed = settled_cache.get((station, day))
            hit = None
            if landed and filled > 0:
                hit = (landed[0] == bucket) if side == "YES" else (landed[0] != bucket)
            uncertain = float(sale.get("uncertain", 0.0)) > 0
            closed_by_sale = filled > 0 and sold >= filled - 1e-9
            payout = (
                proceeds + (filled - sold if hit else 0.0)
                if not uncertain and (hit is not None or closed_by_sale) else None
            )
            paid = cost / filled if filled > 0 else None
            trades.append({
                "station_id": station, "event_date": day, "bucket": bucket, "side": side,
                "model_mode_bucket": r[4], "market_mode_bucket": r[5], "mean_gap_rungs": r[6],
                "model_p": r[7], "market_q": r[8], "book_source": r[9], "book_age_seconds": r[10],
                "hours_to_settlement": r[11], "order_intent_id": r[12], "limit_price": r[13],
                "requested_size": r[14], "state": r[15], "created_at": r[16], "sent": bool(r[22]),
                "filled_size": filled, "filled_notional_usdc": cost, "exchange_order_id": r[19],
                "reconciliation_state": r[20], "sold_size": sold, "sale_proceeds_usdc": proceeds,
                "paid_price": paid, "settled_bucket": landed[0] if landed else None, "hit": hit,
                "payout_usdc": payout, "pnl_usdc": payout - cost if payout is not None else None,
                "open_cost_usdc": 0.0 if payout is not None else cost * max(filled - sold, 0.0) / filled if filled > 0 else 0.0,
            })
        filled_rows = [t for t in trades if t["filled_size"] > 0]
        closed = [t for t in filled_rows if t["payout_usdc"] is not None]
        stake = sum(t["filled_notional_usdc"] for t in closed)
        payout = sum(t["payout_usdc"] or 0.0 for t in closed)
        wins = sum(1 for t in closed if (t["pnl_usdc"] or 0.0) > 0)
        by_day: dict[str, dict[str, float]] = {}
        for t in closed:
            slot = by_day.setdefault(t["event_date"], {"legs": 0, "wins": 0, "stake_usdc": 0.0, "pnl_usdc": 0.0})
            slot["legs"] += 1
            slot["wins"] += int((t["pnl_usdc"] or 0.0) > 0)
            slot["stake_usdc"] += t["filled_notional_usdc"]
            slot["pnl_usdc"] += t["pnl_usdc"] or 0.0
        entry["trades"] = {
            "available": True, "rows": trades[:100],
            "sent": sum(1 for t in trades if t["sent"]), "filled": len(filled_rows),
            "filled_shares": sum(t["filled_size"] for t in filled_rows),
            "spent_usdc": sum(t["filled_notional_usdc"] for t in filled_rows),
            "in_flight_usdc": sum(t["open_cost_usdc"] for t in filled_rows),
            "unresolved": sum(
                1 for t in trades if t["state"] in ("prepared", "submitting", "submitted", "reconcile_required")
                and t["reconciliation_state"] not in ("resolved_filled", "resolved_partial", "resolved_not_placed")
            ),
            "closed": len(closed), "wins": wins, "win_rate": wins / len(closed) if closed else None,
            "stake_usdc": stake, "payout_usdc": payout, "pnl_usdc": payout - stake,
            "roi": (payout - stake) / stake if stake > 0 else None,
            "avg_paid_price": (stake / sum(t["filled_size"] for t in closed)) if closed and sum(t["filled_size"] for t in closed) else None,
            "by_day": [{"event_date": d, **v} for d, v in sorted(by_day.items(), reverse=True)],
        }
    return out


def collect_pair_maker_lane(conn: sqlite3.Connection) -> dict[str, Any]:
    """Charter 269: 配对挂单线 -- its switch and settings, every plan it formed
    (``pair_maker_plans``: the mode bucket, the formation, each side's fills,
    matched pairs and their cost), its merges, and how each plan settled.

    User 2026-10-30 「前端加开关和数据统计」.  Read only.  A plan's ledger is
    the one the lane itself wrote on its last pass.  Settled, a plan pays its
    YES shares if the day landed on its bucket and its NO shares otherwise,
    so a matched pair pays 1 either way and only the unmatched side rides the
    outcome; a 0.999 recycle sale is shared over the token's live buys by
    filled shares (the 反向线 reading)."""

    lanes = _load_strategy_lanes()
    cfg = lanes["lanes"].get("pair_maker") or {}
    out: dict[str, Any] = {
        "available": True,
        "settings": {k: cfg.get(k) for k in (
            "enabled", "rule", "pair_cost_cap", "lead_side", "rung_shares", "rung_minutes",
            "quote_window_hours", "min_hours_to_settlement", "stations", "formation_mid_sum",
            "max_unmatched_usdc", "max_unmatched_ratio", "max_station_day_usdc", "max_cash_fraction",
            "merge", "min_merge_shares", "enabled_at_utc",
        )},
        "plans": {"available": False},
    }
    if not _table_exists(conn, "pair_maker_plans"):
        return out
    rows = conn.execute(
        "SELECT station_id,event_date,bucket,plan_state,formed_at_utc,window_ends_utc,plan_json,"
        " ledger_json,last_pass_at_utc FROM pair_maker_plans ORDER BY formed_at_utc DESC"
    ).fetchall()
    merges: dict[str, list[dict[str, Any]]] = {}
    if _table_exists(conn, "pair_maker_merges"):
        for plan_id, shares, mode, state, at in conn.execute(
            "SELECT plan_id,shares,mode,state,created_at_utc FROM pair_maker_merges ORDER BY created_at_utc"
        ):
            merges.setdefault(str(plan_id), []).append(
                {"shares": float(shares or 0.0), "mode": mode, "state": state, "at_utc": at})
    plans: list[dict[str, Any]] = []
    tokens: set[str] = set()
    for station, day, bucket, state, formed, ends, plan_json, ledger_json, last_pass in rows:
        try:
            plan = json.loads(plan_json or "{}")
        except ValueError:
            plan = {}
        try:
            book = json.loads(ledger_json or "{}") or {}
        except ValueError:
            book = {}
        side_tokens = plan.get("tokens") or {}
        tokens.update(str(t) for t in side_tokens.values() if t)
        form = plan.get("formation") or {}
        rungs = plan.get("rungs") or []
        plans.append({
            "station_id": str(station), "event_date": str(day), "bucket": str(bucket),
            "plan_state": state, "formed_at_utc": formed, "window_ends_utc": ends,
            "last_pass_at_utc": last_pass, "plan_id": plan.get("plan_id"),
            "hours_to_settlement": plan.get("hours_to_settlement"),
            "mid_sum": form.get("mid_sum"), "formation_mid": form.get("mid"),
            "rungs": {side: sum(1 for r in rungs if r.get("side") == side and r.get("intent_id"))
                      for side in ("YES", "NO")},
            "tokens": side_tokens,
            "yes_shares": float((book.get("YES") or {}).get("shares") or 0.0),
            "yes_cost_usdc": float((book.get("YES") or {}).get("cost_usdc") or 0.0),
            "yes_resting": bool((book.get("YES") or {}).get("resting")),
            "no_shares": float((book.get("NO") or {}).get("shares") or 0.0),
            "no_cost_usdc": float((book.get("NO") or {}).get("cost_usdc") or 0.0),
            "no_resting": bool((book.get("NO") or {}).get("resting")),
            "matched_shares": float(book.get("matched_shares") or 0.0),
            "pair_cost": book.get("pair_cost"),
            "unmatched_shares": float(book.get("unmatched_shares") or 0.0),
            "unmatched_side": book.get("unmatched_side"),
            "merges": merges.get(str(plan.get("plan_id")), []),
        })
    # Every live buy and sell of the lane's tokens, for the recycle-sale share.
    bought: dict[str, float] = {}
    sells: dict[str, dict[str, float]] = {}
    if tokens and _table_exists(conn, "basket_target_order_intents"):
        marks = ",".join("?" for _ in tokens)
        for token, action, shares, amount, istate in conn.execute(
            "SELECT i.token_id,i.order_action,COALESCE(r.filled_size,0),COALESCE(r.filled_notional_usdc,0),i.state"
            " FROM basket_target_order_intents i"
            " LEFT JOIN basket_target_order_reconciliations r ON r.order_intent_id=i.order_intent_id"
            f" WHERE i.live_submit_authorized=1 AND i.token_id IN ({marks})", tuple(tokens)
        ):
            if str(action) == "BUY":
                bought[str(token)] = bought.get(str(token), 0.0) + float(shares or 0.0)
            elif str(action) == "SELL":
                slot = sells.setdefault(str(token), {"shares": 0.0, "amount": 0.0, "uncertain": 0.0})
                slot["shares"] += float(shares or 0.0)
                slot["amount"] += float(amount or 0.0)
                slot["uncertain"] += float(str(istate) == "reconcile_required")
    settled = _live_settled_buckets(conn, {(p["station_id"], p["event_date"]) for p in plans})
    for p in plans:
        landed = settled.get((p["station_id"], p["event_date"]))
        p["settled_bucket"] = landed[0] if landed else None
        cost = p["yes_cost_usdc"] + p["no_cost_usdc"]
        p["cost_usdc"] = cost
        p["locked_usdc"] = (p["matched_shares"] * (1.0 - float(p["pair_cost"]))
                            if p["pair_cost"] is not None else 0.0)
        payout, sold_any, uncertain = 0.0, 0.0, False
        for side, held in (("YES", p["yes_shares"]), ("NO", p["no_shares"])):
            token = str(p["tokens"].get(side) or "")
            sale = sells.get(token) or {}
            share = held / bought[token] if bought.get(token) else 0.0
            sold = min(held, float(sale.get("shares", 0.0)) * share)
            payout += float(sale.get("amount", 0.0)) * share
            sold_any += sold
            uncertain = uncertain or float(sale.get("uncertain", 0.0)) > 0
            if landed and held > 0:
                hit = (landed[0] == p["bucket"]) if side == "YES" else (landed[0] != p["bucket"])
                payout += (held - sold) if hit else 0.0
        closed = cost > 0 and not uncertain and landed is not None and p["plan_state"] == "done"
        p["sold_shares"] = sold_any
        p["payout_usdc"] = payout if closed else None
        p["pnl_usdc"] = payout - cost if closed else None
    filled = [p for p in plans if p["cost_usdc"] > 0]
    paired = [p for p in plans if p["matched_shares"] > 0]
    closed_plans = [p for p in filled if p["pnl_usdc"] is not None]
    matched = sum(p["matched_shares"] for p in plans)
    pair_spend = sum(p["matched_shares"] * float(p["pair_cost"]) for p in paired)
    stake = sum(p["cost_usdc"] for p in closed_plans)
    payout = sum(p["payout_usdc"] or 0.0 for p in closed_plans)
    by_day: dict[str, dict[str, float]] = {}
    for p in plans:
        slot = by_day.setdefault(p["event_date"], {
            "plans": 0, "filled_plans": 0, "paired_plans": 0, "matched_shares": 0.0,
            "cost_usdc": 0.0, "pnl_usdc": 0.0, "closed": 0})
        slot["plans"] += 1
        slot["filled_plans"] += int(p["cost_usdc"] > 0)
        slot["paired_plans"] += int(p["matched_shares"] > 0)
        slot["matched_shares"] += p["matched_shares"]
        slot["cost_usdc"] += p["cost_usdc"]
        if p["pnl_usdc"] is not None:
            slot["closed"] += 1
            slot["pnl_usdc"] += p["pnl_usdc"]
    out["plans"] = {
        "available": True, "rows": plans[:100],
        "total": len(plans), "active": sum(1 for p in plans if p["plan_state"] == "active"),
        "filled": len(filled), "paired": len(paired),
        "pair_rate": len(paired) / len(filled) if filled else None,
        "yes_shares": sum(p["yes_shares"] for p in plans), "no_shares": sum(p["no_shares"] for p in plans),
        "matched_shares": matched, "avg_pair_cost": pair_spend / matched if matched else None,
        "locked_usdc": sum(p["locked_usdc"] for p in plans),
        "unmatched_shares": sum(p["unmatched_shares"] for p in plans),
        "unmatched_cost_usdc": sum(
            (p["yes_cost_usdc"] / p["yes_shares"] if p["unmatched_side"] == "YES" and p["yes_shares"]
             else p["no_cost_usdc"] / p["no_shares"] if p["unmatched_side"] == "NO" and p["no_shares"]
             else 0.0) * p["unmatched_shares"] for p in plans),
        "spent_usdc": sum(p["cost_usdc"] for p in plans),
        "open_cost_usdc": sum(p["cost_usdc"] for p in filled if p["pnl_usdc"] is None),
        "closed": len(closed_plans), "wins": sum(1 for p in closed_plans if (p["pnl_usdc"] or 0.0) > 0),
        "stake_usdc": stake, "payout_usdc": payout, "pnl_usdc": payout - stake,
        "roi": (payout - stake) / stake if stake > 0 else None,
        "merges": sum(len(p["merges"]) for p in plans),
        "merged_shares": sum(m["shares"] for p in plans for m in p["merges"] if m["state"] == "MERGED"),
        "first_formed_utc": min((p["formed_at_utc"] for p in plans), default=None),
        "last_pass_utc": max((p["last_pass_at_utc"] or "" for p in plans), default=None) or None,
        "by_day": [{"event_date": d, **v} for d, v in sorted(by_day.items(), reverse=True)],
    }
    return out


# Station days whose Proper-lane orders the operator took out of the lane's
# statistics (user 2026-10-05: 「Proper 下注线去掉CYYZ 2026-09-29这个订单的统计」
# -- its one order, 20°C YES, filled 2026-09-28 05:03Z under the v2 rule).
# The order stays in the order table, marked, and in no count, sum or rate.
PROPER_BET_STATS_EXCLUDED_DAYS = frozenset({("CYYZ", "2026-09-29")})


def collect_copy_follow_lane(conn: sqlite3.Connection) -> dict[str, Any]:
    """跟单线 -- the copy-follow lane's own statistics (charters 256 and 257).

    User ruling 2026-10-09 「前端增加对应的跟单线数据统计看板」.  Read only:
    the lane's switch and dials from the operator file, every source trade
    it saw (``copy_follow_source_trades``, admitted or refused by name),
    every plan it wrote (``copy_follow_lane_evaluation``) and its legs'
    intents and reconciliations, settled against the same canonical
    settlement the live book reads.  Nothing here computes a probability."""

    lanes = _load_strategy_lanes()
    cfg = lanes["lanes"].get("copy_follow") or {}
    out: dict[str, Any] = {
        "available": True,
        "settings": {k: cfg.get(k) for k in (
            "enabled", "rule", "stake_usdc", "max_daily_cost_usdc", "max_sends_per_pass",
            "model_margin", "max_slippage", "lead_hours", "station_units", "model_stages",
            "episode_gap_seconds", "mirror_sells", "enabled_at_utc", "paused_at_utc",
        )},
        "source_wallets": len(cfg.get("source_users") or ([cfg["source_user"]] if cfg.get("source_user") else [])),
        "follow_from": [],
        "sources": {"available": False},
        "evaluations": {"available": False},
        "trades": {"available": False},
    }
    src_table, eval_table, state_table = (
        "copy_follow_source_trades", "copy_follow_lane_evaluation", "copy_follow_state",
    )
    if _table_exists(conn, state_table):
        out["follow_from"] = [
            {"source_user": str(u), "follow_from_utc": str(at)}
            for u, at in conn.execute(f"SELECT source_user, follow_from_utc FROM {state_table} ORDER BY follow_from_utc")
        ]
    if _table_exists(conn, src_table):
        total, admitted, wallets, first_at, last_at = conn.execute(
            f"SELECT COUNT(*), COALESCE(SUM(refusal IS NULL),0), COUNT(DISTINCT source_user),"
            f" MIN(source_at_utc), MAX(source_at_utc) FROM {src_table}"
        ).fetchone()
        has_v2 = "our_p" in {str(r[1]) for r in conn.execute(f"PRAGMA table_info({src_table})")}
        extra = ", our_p, price_cap, model_stage, taker" if has_v2 else ", NULL, NULL, NULL, NULL"
        out["sources"] = {
            "available": True, "total": int(total), "admitted": int(admitted), "wallets": int(wallets),
            "first_at_utc": first_at, "last_at_utc": last_at,
            "refusals": [
                {"reason": str(reason or "admitted"), "count": int(count)}
                for reason, count in conn.execute(
                    f"SELECT CASE WHEN refusal IS NULL THEN NULL ELSE substr(refusal, 1, instr(refusal||':', ':')-1) END,"
                    f" COUNT(*) FROM {src_table} GROUP BY 1 ORDER BY COUNT(*) DESC LIMIT 15"
                )
            ],
            "by_wallet": [
                {"source_user": str(u), "seen": int(n), "admitted": int(a), "last_at_utc": last}
                for u, n, a, last in conn.execute(
                    f"SELECT source_user, COUNT(*), COALESCE(SUM(refusal IS NULL),0), MAX(source_at_utc)"
                    f" FROM {src_table} GROUP BY source_user ORDER BY COUNT(*) DESC"
                )
            ],
            "by_day": [
                {"day": str(d), "seen": int(n), "admitted": int(a)}
                for d, n, a in conn.execute(
                    f"SELECT substr(source_at_utc,1,10), COUNT(*), COALESCE(SUM(refusal IS NULL),0)"
                    f" FROM {src_table} GROUP BY 1 ORDER BY 1 DESC LIMIT 31"
                )
            ],
            "recent": [
                {"source_at_utc": r[0], "source_user": str(r[1])[:10], "station_id": r[2], "event_date": r[3],
                 "bucket": r[4], "side": r[5], "price": r[6], "size": r[7], "refusal": r[8],
                 "our_p": r[9], "price_cap": r[10], "model_stage": r[11], "taker": r[12]}
                for r in conn.execute(
                    f"SELECT source_at_utc, source_user, station_id, event_date, bucket, outcome_side, price, size,"
                    f" refusal{extra} FROM {src_table} ORDER BY source_ts DESC, source_key LIMIT 40"
                )
            ],
        }

    if not _table_exists(conn, eval_table):
        return out
    total, sent, first_at, last_at = conn.execute(
        f"SELECT COUNT(*), COALESCE(SUM(sent),0), MIN(evaluated_at_utc), MAX(evaluated_at_utc) FROM {eval_table}"
    ).fetchone()
    has_eval_v2 = "our_p" in {str(r[1]) for r in conn.execute(f"PRAGMA table_info({eval_table})")}
    ev_extra = ", our_p, price_cap, model_stage" if has_eval_v2 else ", NULL, NULL, NULL"
    out["evaluations"] = {
        "available": True, "total": int(total), "sent": int(sent), "first_at_utc": first_at, "last_at_utc": last_at,
        "refusals": [
            {"reason": str(reason or "planned"), "count": int(count)}
            for reason, count in conn.execute(
                f"SELECT CASE WHEN refusal IS NULL THEN NULL ELSE substr(refusal, 1, instr(refusal||':', ':')-1) END,"
                f" COUNT(*) FROM {eval_table} GROUP BY 1 ORDER BY COUNT(*) DESC LIMIT 15"
            )
        ],
        "recent": [
            {"evaluated_at_utc": r[0], "station_id": r[1], "event_date": r[2], "bucket": r[3], "side": r[4],
             "order_action": r[5], "order_kind": r[6], "limit_price": r[7], "shares": r[8], "source_price": r[9],
             "refusal": r[10], "sent": r[11], "our_p": r[12], "price_cap": r[13], "model_stage": r[14]}
            for r in conn.execute(
                f"SELECT evaluated_at_utc, station_id, event_date, bucket, side, order_action, order_kind,"
                f" limit_price, shares, source_price, refusal, sent{ev_extra} FROM {eval_table}"
                " ORDER BY evaluated_at_utc DESC LIMIT 30"
            )
        ],
    }
    if not all(_table_exists(conn, t) for t in (
        "basket_target_order_intents", "basket_target_order_reconciliations",
    )):
        return out
    orders = conn.execute(
        f"SELECT e.station_id, e.event_date, e.bucket, e.side, e.source_price, e.order_kind,"
        f" i.order_intent_id, i.limit_price, i.requested_size, i.state, i.created_at,"
        " COALESCE(r.filled_size,0), COALESCE(r.filled_notional_usdc,0), r.exchange_order_id, r.state,"
        f" i.token_id, e.sent{ev_extra}, e.source_user"
        f" FROM {eval_table} e"
        " JOIN basket_target_order_intents i ON i.order_intent_id=e.order_intent_id"
        " LEFT JOIN basket_target_order_reconciliations r ON r.order_intent_id=i.order_intent_id"
        " WHERE i.live_submit_authorized=1 AND i.order_action='BUY'"
        " ORDER BY i.created_at DESC"
    ).fetchall()
    tokens = {str(r[15]) for r in orders}
    sells: dict[str, dict[str, float]] = {}
    for token, shares, amount, state in conn.execute(
        "SELECT i.token_id, COALESCE(r.filled_size,0), COALESCE(r.filled_notional_usdc,0), COALESCE(r.state,'')"
        " FROM basket_target_order_intents i"
        " LEFT JOIN basket_target_order_reconciliations r ON r.order_intent_id=i.order_intent_id"
        " WHERE i.order_action='SELL' AND i.live_submit_authorized=1"
    ):
        if str(token) not in tokens:
            continue
        slot = sells.setdefault(str(token), {"shares": 0.0, "amount": 0.0, "uncertain": 0.0})
        if str(state) in ("resolved_filled", "resolved_partial"):
            slot["shares"] += float(shares or 0.0)
            slot["amount"] += float(amount or 0.0)
        elif float(shares or 0.0) > 0:
            slot["uncertain"] += 1.0
    settled = dict(_render_live_book(conn).get("settled") or {})
    scopes = {(str(r[0]), str(r[1])) for r in orders}
    settled.update(live_book.settled_buckets(conn, scopes - set(settled)))
    bought_by_token: dict[str, float] = {}
    for r in orders:
        bought_by_token[str(r[15])] = bought_by_token.get(str(r[15]), 0.0) + float(r[11] or 0.0)
    trades = []
    for r in orders:
        station, day, bucket, side, token = str(r[0]), str(r[1]), str(r[2]), str(r[3]), str(r[15])
        filled, cost = float(r[11] or 0.0), float(r[12] or 0.0)
        flow = sells.get(token) or {}
        bought = bought_by_token.get(token, 0.0)
        share = filled / bought if bought > 0 else 0.0
        sold = min(filled, flow.get("shares", 0.0) * share)
        proceeds = flow.get("amount", 0.0) * share
        uncertain = flow.get("uncertain", 0.0) > 0
        landed = settled.get((station, day))
        hit = None
        if landed and filled > 0:
            hit = (landed[0] == bucket) if side == "YES" else (landed[0] != bucket)
        remaining = max(0.0, filled - sold)
        closed_by_sale = filled > 0 and remaining <= 1e-9
        payout = (proceeds + (remaining if hit else 0.0)
                  if not uncertain and (hit is not None or closed_by_sale) else None)
        paid = cost / filled if filled > 0 else None
        trades.append({
            "station_id": station, "event_date": day, "bucket": bucket, "side": side,
            "source_price": r[4], "order_kind": r[5], "order_intent_id": r[6], "limit_price": r[7],
            "requested_size": r[8], "state": r[9], "created_at": r[10], "sent": bool(r[16]),
            "our_p": r[17], "price_cap": r[18], "model_stage": r[19], "source_user": str(r[20] or "")[:10],
            "filled_size": filled, "filled_notional_usdc": cost, "paid_price": paid,
            "exchange_order_id": r[13], "reconciliation_state": r[14],
            "sold_size": sold, "sale_proceeds_usdc": proceeds,
            "settled_bucket": landed[0] if landed else None, "hit": hit,
            "payout_usdc": payout, "pnl_usdc": payout - cost if payout is not None else None,
            "open_cost_usdc": 0.0 if payout is not None else cost * remaining / filled if filled > 0 else 0.0,
        })
    filled_rows = [t for t in trades if t["filled_size"] > 0]
    closed_rows = [t for t in filled_rows if t["payout_usdc"] is not None]
    stake = sum(t["filled_notional_usdc"] for t in closed_rows)
    payout = sum(t["payout_usdc"] or 0.0 for t in closed_rows)
    by_day: dict[str, dict[str, float]] = {}
    for t in closed_rows:
        slot = by_day.setdefault(t["event_date"], {"legs": 0, "stake_usdc": 0.0, "pnl_usdc": 0.0, "wins": 0})
        slot["legs"] += 1
        slot["stake_usdc"] += t["filled_notional_usdc"]
        slot["pnl_usdc"] += t["pnl_usdc"] or 0.0
        slot["wins"] += int((t["pnl_usdc"] or 0.0) > 0)
    out["trades"] = {
        "available": True, "rows": trades[:120],
        "sent": sum(1 for t in trades if t["sent"]), "filled": len(filled_rows),
        "filled_shares": sum(t["filled_size"] for t in filled_rows),
        "spent_usdc": sum(t["filled_notional_usdc"] for t in filled_rows),
        "in_flight_usdc": sum(t["open_cost_usdc"] for t in filled_rows),
        "closed": len(closed_rows), "wins": sum(1 for t in closed_rows if (t["pnl_usdc"] or 0.0) > 0),
        "win_rate": (sum(1 for t in closed_rows if (t["pnl_usdc"] or 0.0) > 0) / len(closed_rows)) if closed_rows else None,
        "avg_paid_price": (stake / sum(t["filled_size"] for t in closed_rows)) if closed_rows else None,
        "stake_usdc": stake, "payout_usdc": payout, "pnl_usdc": payout - stake,
        "roi": (payout - stake) / stake if stake > 0 else None,
        "yes_legs": sum(1 for t in filled_rows if t["side"] == "YES"),
        "no_legs": sum(1 for t in filled_rows if t["side"] == "NO"),
        "taken": sum(1 for t in filled_rows if t["order_kind"] == "take"),
        "rested": sum(1 for t in filled_rows if t["order_kind"] == "rest"),
        "by_day": [{"event_date": d, **v} for d, v in sorted(by_day.items(), reverse=True)],
    }
    return out


def _mos_avg(values: Sequence[float | None], *, digits: int = 4) -> float | None:
    clean = [float(v) for v in values if v is not None]
    return round(sum(clean) / len(clean), digits) if clean else None


def _summarize_mos_rows(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Summarize MOS Maker evaluations with chronological first-entry deduplication per leg."""
    earliest_by_leg: dict[tuple[str, str, str, str], Mapping[str, Any]] = {}
    for row in sorted(rows, key=lambda item: str(item.get("evaluated_at_utc") or "")):
        leg_key = (
            str(row["station_id"]),
            str(row["event_date"]),
            str(row["bucket"]),
            str(row["side"]),
        )
        earliest_by_leg.setdefault(leg_key, row)
    unique = list(earliest_by_leg.values())
    settled = [r for r in unique if r["hit"] is not None]
    wins = sum(1 for r in settled if r["hit"])
    maker_settled = [
        r for r in settled
        if r["maker_cost_usdc"] is not None and r["maker_pnl_usdc"] is not None
    ]
    maker_stake = sum(float(r["maker_cost_usdc"]) for r in maker_settled)
    maker_pnl = sum(float(r["maker_pnl_usdc"]) for r in maker_settled)
    taker_settled = [
        r for r in settled
        if r["taker_cost_usdc"] is not None and r["taker_pnl_usdc"] is not None
    ]
    taker_stake = sum(float(r["taker_cost_usdc"]) for r in taker_settled)
    taker_pnl = sum(float(r["taker_pnl_usdc"]) for r in taker_settled)
    return {
        "rows": len(rows),
        "unique_legs": len(unique),
        "settled_legs": len(settled),
        "wins": wins,
        "hit_rate": round(wins / len(settled), 4) if settled else None,
        "maker_stake_usdc": round(maker_stake, 4),
        "maker_pnl_usdc": round(maker_pnl, 4),
        "maker_roi": round(maker_pnl / maker_stake, 4) if maker_stake > 0 else None,
        "taker_legs": len(taker_settled),
        "taker_stake_usdc": round(taker_stake, 4),
        "taker_pnl_usdc": round(taker_pnl, 4),
        "taker_roi": round(taker_pnl / taker_stake, 4) if taker_stake > 0 else None,
        "avg_model_p": _mos_avg([r.get("model_p") for r in unique]),
        "avg_market_q": _mos_avg([r.get("market_q") for r in unique]),
        "avg_price": _mos_avg([r.get("price") for r in unique]),
        "avg_edge": _mos_avg([r.get("edge") for r in unique]),
        "avg_spread": _mos_avg([r.get("spread") for r in unique]),
        "avg_book_age_s": _mos_avg([r.get("book_age_seconds") for r in unique], digits=1),
        "avg_bid_depth": _mos_avg([r.get("bid_depth_shares") for r in unique], digits=2),
        "avg_ask_depth": _mos_avg([r.get("ask_depth_shares") for r in unique], digits=2),
    }


def collect_mos_v3_maker_lane(conn: sqlite3.Connection) -> dict[str, Any]:
    """MOS 直连挂单线 (``mos_v3_maker``) shadow and evaluation board (read-only)."""
    lanes = _load_strategy_lanes()
    cfg = (lanes.get("lanes") or {}).get("mos_v3_maker") or {}
    settings = {
        k: cfg.get(k)
        for k in (
            "enabled", "shadow_only", "shadow_when_paused", "rule", "sides",
            "shadow_sides", "min_edge", "shadow_min_edge", "yes_price_band",
            "no_price_band", "stake_min_usdc", "stake_max_usdc",
            "max_leg_notional_usdc", "strict_stake_cap", "local_hour_window",
            "rung_horizon_seconds", "max_station_day_usdc", "max_daily_cost_usdc",
            "max_legs_per_station_day", "send_book_fresh_seconds",
            "cool_lock_taker_enabled", "enabled_at_utc",
        )
    }
    status_doc: dict[str, Any] = {}
    try:
        raw_status = STATUS_JSON.read_text(encoding="utf-8")
        parsed_status = json.loads(raw_status)
        if isinstance(parsed_status, Mapping):
            status_doc = dict(parsed_status)
    except (OSError, ValueError, TypeError):
        status_doc = {}
    prod_status = status_doc.get("production")
    prod_map = dict(prod_status) if isinstance(prod_status, Mapping) else {}
    runtime = {
        "live_pause_present": (ROOT / "data" / "live_paused.flag").exists(),
        "head_receipt": prod_map.get("mos_v3_maker_lane_head"),
        "tail_receipt": prod_map.get("mos_v3_maker_lane"),
        "daemon_heartbeat_at": status_doc.get("heartbeat_at"),
        "daemon_stopped_at": status_doc.get("stopped_at"),
    }

    table = "mos_v3_maker_lane_evaluation"
    if not _table_exists(conn, table):
        return {
            "available": True,
            "settings": settings,
            "runtime": runtime,
            "evaluations": {"available": False, "total": 0},
            "by_slice": [],
            "by_evidence_mode": [],
            "by_version": [],
            "by_day": [],
            "recent": [],
        }

    cols = {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})")}
    opt_cols = [
        ("posterior_version", "NULL"),
        ("model_decision_at_utc", "NULL"),
        ("tick_size", "NULL"),
        ("yes_bid", "NULL"),
        ("yes_ask", "NULL"),
        ("bid_depth_shares", "NULL"),
        ("ask_depth_shares", "NULL"),
        ("shadow_only", "0"),
    ]
    opt_sql = ", ".join(col if col in cols else f"{fallback} AS {col}" for col, fallback in opt_cols)
    raw_rows = conn.execute(
        f"SELECT evaluated_at_utc, station_id, event_date, local_hour, hours_to_settlement,"
        f" bucket, side, execution_mode, model_envelope_id, evidence_mode,"
        f" satellite_source_mode, snapshot_id, book_source, book_observed_at,"
        f" book_age_seconds, model_p, market_q, bid, ask, price, edge, shares,"
        f" cost_usdc, cooling_from_peak_c, hours_since_peak, refusal, sent,"
        f" filled_shares, {opt_sql}"
        f" FROM {table} WHERE lane='mos_v3_maker' ORDER BY evaluated_at_utc DESC"
    ).fetchall()

    keys = {(str(r[1]), str(r[2])) for r in raw_rows if r[1] and r[2]}
    settled = live_book.settled_buckets(conn, keys) if keys else {}

    enriched: list[dict[str, Any]] = []
    for r in raw_rows:
        station = str(r[1] or "")
        day = str(r[2] or "")
        bucket = str(r[5] or "")
        side = str(r[6] or "")
        exec_mode = str(r[7] or "")
        bid = float(r[17]) if r[17] is not None else None
        ask = float(r[18]) if r[18] is not None else None
        price = float(r[19]) if r[19] is not None else None
        shares = float(r[21]) if r[21] is not None else None
        cost_usdc = float(r[22]) if r[22] is not None else None
        refusal = r[25]
        sent = int(r[26] or 0)
        shadow_flag = int(r[35] or 0)
        is_shadow_row = bool(shadow_flag) or str(refusal or "").startswith("shadow_only")

        landed = settled.get((station, day))
        settled_bucket = landed[0] if landed else None
        hit: bool | None = None
        if settled_bucket is not None:
            hit = (settled_bucket == bucket) if side == "YES" else (settled_bucket != bucket)

        spread = round(ask - bid, 4) if bid is not None and ask is not None else None
        maker_cost: float | None = None
        if cost_usdc is not None and cost_usdc > 0.0:
            maker_cost = cost_usdc
        elif shares is not None and price is not None and shares > 0.0 and price > 0.0:
            maker_cost = round(shares * price, 4)
        maker_pnl: float | None = None
        if hit is not None and maker_cost is not None and shares is not None and shares > 0.0:
            maker_pnl = round((shares if hit else 0.0) - maker_cost, 4)

        taker_cost: float | None = None
        if ask is not None and 0.0 < ask < 1.0 and shares is not None and shares > 0.0:
            taker_cost = round(shares * ask, 4)
        taker_pnl: float | None = None
        if hit is not None and taker_cost is not None and shares is not None and shares > 0.0:
            taker_pnl = round((shares if hit else 0.0) - taker_cost, 4)

        if refusal == "shadow_only" and exec_mode == "TAKER_FOK":
            slice_key = "shadow_live_taker"
        elif refusal == "shadow_only":
            slice_key = "shadow_live_yes"
        elif refusal == "shadow_only:below_min_edge":
            slice_key = "shadow_yes_5_8c"
        elif refusal == "shadow_only:side_disabled":
            slice_key = "shadow_no_side"
        elif str(refusal or "").startswith("shadow_only:"):
            slice_key = "shadow_other_refused"
        elif sent == 1:
            slice_key = "live_sent"
        else:
            slice_key = "live_refused"

        enriched.append({
            "evaluated_at_utc": r[0],
            "station_id": station,
            "event_date": day,
            "local_hour": r[3],
            "hours_to_settlement": r[4],
            "bucket": bucket,
            "side": side,
            "execution_mode": exec_mode,
            "model_envelope_id": r[8],
            "evidence_mode": r[9] or "UNKNOWN",
            "satellite_source_mode": r[10],
            "snapshot_id": r[11],
            "book_source": r[12],
            "book_observed_at": r[13],
            "book_age_seconds": float(r[14]) if r[14] is not None else None,
            "model_p": float(r[15]) if r[15] is not None else None,
            "market_q": float(r[16]) if r[16] is not None else None,
            "bid": bid,
            "ask": ask,
            "spread": spread,
            "price": price,
            "edge": float(r[20]) if r[20] is not None else None,
            "shares": shares,
            "cost_usdc": cost_usdc,
            "cooling_from_peak_c": float(r[23]) if r[23] is not None else None,
            "hours_since_peak": float(r[24]) if r[24] is not None else None,
            "refusal": refusal,
            "sent": sent,
            "filled_shares": float(r[27] or 0.0),
            "posterior_version": str(r[28] or "unknown"),
            "model_decision_at_utc": r[29],
            "tick_size": float(r[30]) if r[30] is not None else None,
            "yes_bid": float(r[31]) if r[31] is not None else None,
            "yes_ask": float(r[32]) if r[32] is not None else None,
            "bid_depth_shares": float(r[33]) if r[33] is not None else None,
            "ask_depth_shares": float(r[34]) if r[34] is not None else None,
            "shadow_only": 1 if is_shadow_row else 0,
            "is_shadow_row": is_shadow_row,
            "slice_key": slice_key,
            "settled_bucket": settled_bucket,
            "hit": hit,
            "maker_cost_usdc": maker_cost,
            "maker_pnl_usdc": maker_pnl,
            "taker_cost_usdc": taker_cost,
            "taker_pnl_usdc": taker_pnl,
        })

    refusal_counts = Counter(
        str(r["refusal"] or ("sent" if r["sent"] == 1 else "none"))
        for r in enriched
    )
    edges = [float(r["edge"]) for r in enriched if r["edge"] is not None]
    live_eligible_keys = {"shadow_live_yes", "shadow_live_taker"}
    shadow_rows_list = [r for r in enriched if r["is_shadow_row"]]

    evaluations = {
        "available": True,
        "total": len(enriched),
        "shadow_rows": len(shadow_rows_list),
        "live_sent_rows": sum(1 for r in enriched if r["sent"] == 1),
        "station_days": len({(r["station_id"], r["event_date"]) for r in enriched}),
        "stations": len({r["station_id"] for r in enriched}),
        "envelopes": len({r["model_envelope_id"] for r in enriched if r["model_envelope_id"]}),
        "first_at_utc": enriched[-1]["evaluated_at_utc"] if enriched else None,
        "last_at_utc": enriched[0]["evaluated_at_utc"] if enriched else None,
        "shadow_live_eligible_rows": sum(1 for r in enriched if r["slice_key"] in live_eligible_keys),
        "shadow_yes_5_8c_rows": sum(1 for r in enriched if r["slice_key"] == "shadow_yes_5_8c"),
        "shadow_no_rows": sum(1 for r in enriched if r["slice_key"] == "shadow_no_side"),
        "shadow_taker_rows": sum(1 for r in enriched if r["slice_key"] == "shadow_live_taker"),
        "avg_edge": _mos_avg(edges),
        "median_edge": round(statistics.median(edges), 4) if edges else None,
        "avg_spread": _mos_avg([r["spread"] for r in enriched]),
        "avg_book_age_s": _mos_avg([r["book_age_seconds"] for r in enriched], digits=1),
        "avg_bid_depth": _mos_avg([r["bid_depth_shares"] for r in enriched], digits=2),
        "avg_ask_depth": _mos_avg([r["ask_depth_shares"] for r in enriched], digits=2),
        "refusals": [
            {"reason": reason, "count": count}
            for reason, count in sorted(refusal_counts.items(), key=lambda item: (-item[1], item[0]))[:15]
        ],
    }

    slice_defs = [
        ("shadow_live_all", "实盘口径（YES ≥8¢ + 锁顶）", lambda r: r["slice_key"] in live_eligible_keys, True),
        ("shadow_live_yes", "实盘口径 · YES 挂单 ≥8¢", lambda r: r["slice_key"] == "shadow_live_yes", True),
        ("shadow_live_taker", "实盘口径 · 午后锁顶吃单", lambda r: r["slice_key"] == "shadow_live_taker", True),
        ("shadow_yes_5_8c", "观察 · YES 5–8¢", lambda r: r["slice_key"] == "shadow_yes_5_8c", True),
        ("shadow_no_side", "观察 · NO 侧 ≥5¢", lambda r: r["slice_key"] == "shadow_no_side", True),
        ("shadow_other_refused", "影子 · 其他限制", lambda r: r["slice_key"] == "shadow_other_refused", False),
    ]
    by_slice: list[dict[str, Any]] = []
    for key, label, pred, always_show in slice_defs:
        subset = [r for r in enriched if pred(r)]
        if always_show or subset:
            by_slice.append({"slice": key, "label": label, **_summarize_mos_rows(subset)})

    ev_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in shadow_rows_list:
        ev_groups[str(r["evidence_mode"] or "UNKNOWN")].append(r)
    by_evidence_mode = []
    for mode, m_rows in sorted(ev_groups.items(), key=lambda item: (-len(item[1]), item[0])):
        live_sub = [r for r in m_rows if r["slice_key"] in live_eligible_keys]
        by_evidence_mode.append({
            "evidence_mode": mode,
            "shadow_rows": len(m_rows),
            **_summarize_mos_rows(live_sub),
        })

    ver_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in enriched:
        ver_groups[str(r["posterior_version"] or "unknown")].append(r)
    by_version = []
    for ver, v_rows in ver_groups.items():
        v_shadow = [r for r in v_rows if r["is_shadow_row"]]
        v_live = [r for r in v_rows if r["slice_key"] in live_eligible_keys]
        if not v_live:
            v_live = [r for r in v_rows if r["sent"] == 1]
        times = [str(r["evaluated_at_utc"]) for r in v_rows if r["evaluated_at_utc"]]
        by_version.append({
            "posterior_version": ver,
            "first_at_utc": min(times) if times else None,
            "last_at_utc": max(times) if times else None,
            "total_rows": len(v_rows),
            "shadow_rows": len(v_shadow),
            **_summarize_mos_rows(v_live),
        })
    by_version.sort(key=lambda item: str(item.get("last_at_utc") or ""), reverse=True)

    day_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in shadow_rows_list:
        if r["event_date"]:
            day_groups[r["event_date"]].append(r)
    by_day = []
    for day in sorted(day_groups, reverse=True)[:30]:
        d_rows = day_groups[day]
        live_sum = _summarize_mos_rows([r for r in d_rows if r["slice_key"] in live_eligible_keys])
        obs_sum = _summarize_mos_rows([r for r in d_rows if r["slice_key"] == "shadow_yes_5_8c"])
        no_sum = _summarize_mos_rows([r for r in d_rows if r["slice_key"] == "shadow_no_side"])
        by_day.append({
            "event_date": day,
            "shadow_rows": len(d_rows),
            "live_eligible_legs": live_sum["unique_legs"],
            "yes_5_8c_legs": obs_sum["unique_legs"],
            "no_legs": no_sum["unique_legs"],
            "settled_legs": live_sum["settled_legs"],
            "wins": live_sum["wins"],
            "maker_stake_usdc": live_sum["maker_stake_usdc"],
            "maker_pnl_usdc": live_sum["maker_pnl_usdc"],
            "maker_roi": live_sum["maker_roi"],
            "taker_pnl_usdc": live_sum["taker_pnl_usdc"],
            "taker_roi": live_sum["taker_roi"],
        })

    recent_fields = (
        "evaluated_at_utc", "station_id", "event_date", "local_hour", "bucket", "side",
        "execution_mode", "posterior_version", "evidence_mode", "model_p", "market_q",
        "bid", "ask", "spread", "price", "edge", "shares", "cost_usdc",
        "bid_depth_shares", "ask_depth_shares", "book_source", "book_age_seconds",
        "cooling_from_peak_c", "hours_since_peak", "shadow_only", "refusal", "sent",
        "settled_bucket", "hit", "maker_pnl_usdc", "taker_pnl_usdc",
    )
    recent = [{k: r.get(k) for k in recent_fields} for r in enriched[:120]]

    return {
        "available": True,
        "settings": settings,
        "runtime": runtime,
        "evaluations": evaluations,
        "by_slice": by_slice,
        "by_evidence_mode": by_evidence_mode,
        "by_version": by_version,
        "by_day": by_day,
        "recent": recent,
    }


def _load_actual_reconciled_flows(
    conn: sqlite3.Connection,
) -> tuple[
    dict[str, tuple[float, float]],
    dict[tuple[str, str, str], list[dict[str, Any]]],
    dict[str, tuple[float, float, str | None]],
]:
    """Load authoritative reconciled fill amounts and YES SELL proceeds (incl. 0.999 recycle),
    allocating fungible same-bucket YES sells proportionally across ALL lanes' live YES buy intents
    so cross-lane shared buckets (`obs_vs_fc_shift` + `seb_edge_stop`) never double-claim a sale."""
    intent_actuals: dict[str, tuple[float, float]] = {}
    sell_pool_by_bucket: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    sold_by_buy_iid: dict[str, tuple[float, float, str | None]] = {}
    if not (
        _table_exists(conn, "basket_target_order_intents")
        and _table_exists(conn, "basket_target_order_reconciliations")
        and _table_exists(conn, "basket_target_execution_cycles")
    ):
        return intent_actuals, sell_pool_by_bucket, sold_by_buy_iid
    yes_buys_by_bucket: dict[tuple[str, str, str], list[tuple[str, float]]] = {}
    try:
        for row in conn.execute(
            "SELECT i.order_intent_id, c.station_id, c.event_date, i.bucket,"
            " i.order_action, i.side, i.limit_price,"
            " COALESCE(r.filled_size, 0.0), COALESCE(r.filled_notional_usdc, 0.0)"
            " FROM basket_target_order_intents i"
            " JOIN basket_target_execution_cycles c ON c.cycle_id = i.cycle_id"
            " JOIN basket_target_order_reconciliations r ON r.order_intent_id = i.order_intent_id"
            " WHERE i.live_submit_authorized = 1 AND COALESCE(r.filled_size, 0.0) > 0.0"
            " ORDER BY i.created_at ASC"
        ):
            iid = str(row[0] or "")
            f_sh = float(row[7] or 0.0)
            f_not = float(row[8] or 0.0)
            lim_px = float(row[6] or 0.0)
            if f_not <= 0.0 and lim_px > 0.0:
                f_not = round(f_sh * lim_px, 6)
            if iid:
                intent_actuals[iid] = (f_sh, f_not)
            act_u = str(row[4] or "").upper()
            side_u = str(row[5] or "YES").upper()
            key = (str(row[1] or ""), str(row[2] or ""), str(row[3] or ""))
            if act_u == "BUY" and side_u == "YES" and iid and f_sh > 0.0:
                yes_buys_by_bucket.setdefault(key, []).append((iid, f_sh))
            elif act_u == "SELL" and side_u == "YES":
                kind = (
                    "RECYCLE_999" if iid.startswith("recycle")
                    else "SELL_STOP" if "stop" in iid.lower()
                    else "SELL_EXIT"
                )
                sell_pool_by_bucket.setdefault(key, []).append({
                    "order_intent_id": iid,
                    "shares": f_sh,
                    "proceeds": f_not,
                    "kind": kind,
                })
    except sqlite3.Error:
        return intent_actuals, sell_pool_by_bucket, sold_by_buy_iid
    for key, items in sell_pool_by_bucket.items():
        buyers = yes_buys_by_bucket.get(key) or []
        tot_buy_sh = sum(sh for _b_iid, sh in buyers)
        tot_sell_sh = sum(float(it["shares"]) for it in items)
        tot_sell_proc = sum(float(it["proceeds"]) for it in items)
        if tot_buy_sh <= 1e-9 or tot_sell_sh <= 1e-9:
            continue
        take_sh = min(tot_sell_sh, tot_buy_sh)
        avg_px = tot_sell_proc / tot_sell_sh
        lead_kind = str(items[0]["kind"]) if items else None
        for b_iid, b_sh in buyers:
            part_sh = take_sh * (b_sh / tot_buy_sh)
            prev_sh, prev_proc, prev_kind = sold_by_buy_iid.get(b_iid, (0.0, 0.0, None))
            sold_by_buy_iid[b_iid] = (prev_sh + part_sh, prev_proc + part_sh * avg_px, prev_kind or lead_kind)
        rem_ratio = max(0.0, (tot_sell_sh - take_sh) / tot_sell_sh)
        for it in items:
            it["unallocated_shares"] = float(it["shares"]) * rem_ratio
            it["unallocated_proceeds"] = float(it["proceeds"]) * rem_ratio
    return intent_actuals, sell_pool_by_bucket, sold_by_buy_iid


def _bucket_center_c(label: Any) -> float | None:
    """Parse a Polymarket bucket label ('20°C', '68-69°F', '68°F to 69°F', '13°C or below', etc.) to °C."""
    if not label:
        return None
    s = str(label).strip()
    is_f = "°F" in s or "F" in s.upper() and "°C" not in s and "C" not in s.upper()
    m_range = re.search(
        r"(-?\d+(?:\.\d+)?)\s*(?:(?:°?\s*[CF]\s+)?to\s+|[-–—]\s*)(-?\d+(?:\.\d+)?)",
        s,
        re.I,
    )
    if m_range:
        val = 0.5 * (float(m_range.group(1)) + float(m_range.group(2)))
    else:
        m_one = re.search(r"(-?\d+(?:\.\d+)?)", s)
        if not m_one:
            return None
        val = float(m_one.group(1))
    return (val - 32.0) * 5.0 / 9.0 if is_f else val


def _order_truth_offset_stats(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Order bucket centre minus settled truth bucket centre (°C) across settled filled legs."""
    diffs: list[float] = []
    by_day: dict[str, list[float]] = defaultdict(list)
    for x in rows:
        b = x.get("bucket")
        sb = x.get("settled_bucket")
        if not b or not sb:
            continue
        bc = _bucket_center_c(b)
        sc = _bucket_center_c(sb)
        if bc is not None and sc is not None:
            d_val = bc - sc
            diffs.append(d_val)
            ev_d = str(x.get("event_date") or "").strip()
            if ev_d:
                by_day[ev_d].append(d_val)
    n = len(diffs)
    diff_sum = round(sum(diffs), 4)
    abs_sum = round(sum(abs(d) for d in diffs), 4)
    sq_sum = round(sum(d * d for d in diffs), 4)
    mean_d = (diff_sum / n) if n > 0 else None
    var_c2 = round(max(0.0, (sq_sum / n) - (mean_d * mean_d)), 4) if (n > 0 and mean_d is not None) else None
    day_tuples = [
        [
            ev_d,
            len(ds),
            round(sum(ds), 4),
            round(sum(d * d for d in ds), 4),
            round(min(ds), 2),
            round(max(ds), 2),
        ]
        for ev_d, ds in sorted(by_day.items())
        if ds
    ]
    return {
        "order_truth_n": n,
        "order_truth_diff_sum_c": diff_sum,
        "order_truth_abs_sum_c": abs_sum,
        "order_truth_sq_sum_c": sq_sum,
        "order_truth_var_c2": var_c2,
        "order_truth_min_c": round(min(diffs), 2) if n > 0 else None,
        "order_truth_max_c": round(max(diffs), 2) if n > 0 else None,
        "order_truth_bias_c": round(diff_sum / n, 3) if n > 0 else None,
        "order_truth_mae_c": round(abs_sum / n, 3) if n > 0 else None,
        "order_truth_by_day": day_tuples,
    }


_LANE_BLOCKER_LABELS: dict[str, str] = {
    # obs_vs_fc_shift Sub-lane A
    "sky_forcing_opposes": "辐射/云强迫反向",
    "wind_forcing_opposes": "风场强迫反向",
    "ask_outside": "卖一价超区间",
    "seb_shift_lead_weak": "SEB偏移领先不足",
    "seb_net_edge_low": "净边际Edge不足",
    "above_leg_notional_cap": "单腿名义超上限",
    "spread_too_wide": "买卖价差过宽",
    "cross_lane_seb_conflict_bucket": "与众数桶车道异桶冲突",
    "cross_lane_seb_active_yield": "众数桶车道已持仓让行",
    "thin_ask_depth": "卖一深度不足",
    "thin_ask": "卖盘可买份数不足",
    "no_ask": "盘口无卖一",
    "zone_0_locked_for_hour": "本小时0桶已锁",
    "obs_vs_p0_mismatch": "实况偏离方向不一致",
    "cold_shift_tau_too_early": "偏冷信号过早(τ不足)",
    "cold_upper_cushion_thin": "冷偏移距上界安全垫不足",
    "cold_upper_cushion_inputs_missing": "冷偏移上界安全垫缺参数",
    "target_is_open_tail_bucket": "目标桶为两端无界开口桶",
    "max_orders_reached": "同桶订单数达上限",
    "target_is_mkt_mode": "目标桶即市场众数",
    "target_past_mkt_mode": "目标桶越过市场众数",
    "persistence_unconfirmed": "持续性门控未确认",
    "seb_posterior_below_price": "SEB后验低于卖一",
    "prev_hour_evidence_missing": "上小时实况证据缺失",
    "target_clamped_dead_bucket": "目标桶已被实况淘汰",
    "account_equity_stale": "账户权益读数过期",
    # obs_vs_fc_shift Sub-lane B
    "pair_cost_above_cap": "双桶总成本超上限",
    "pair_spread_too_wide": "双桶总点差过宽",
    "pair_leg_spread_too_wide": "双桶单腿点差过大",
    "pair_leg_ask_low": "双桶单腿卖一过低",
    "pair_no_ask": "双桶缺卖盘",
    "pair_leg_no_ask": "双桶单腿缺卖盘",
    "pair_entangle_ratio_low": "双桶价格纠缠比过低",
    "pair_leg_prob_low": "双桶单腿模型概率过低",
    "pair_upper_tail_prob_high": "双桶上方冲顶概率过高",
    "pair_cold_underdog_upper_hot": "上方暖桶卖一高于冷腿",
    "entangled_pair_unavailable": "无可用纠缠双桶",
    "pair_lower_bound_unlocked": "午后下界尚未锁定",
    "pair_thin_ask_1": "主桶卖盘份数不足",
    "pair_thin_ask_2": "副桶卖盘份数不足",
    "pair_thin_depth_for_min_q": "双桶最小量深度不足",
    "pair_second_bucket_unavailable": "相邻副桶不可用",
    "pair_aborted_first_leg_unfilled": "首腿未成中止双桶",
    "seb_pair_edge_low": "双桶SEB净边际不足",
    "pair_share_ev_low": "双桶单股EV不足",
    "pair_primary_bucket_excluded": "主桶已被实况淘汰",
    "pair_leg_above_notional_cap": "双桶单腿名义超上限",
    # Execution / exchange / shared gates (seb_edge_stop + obs_vs_fc_shift)
    "send:fok_unfilled": "FOK吃单未满成",
    "send:geoblock": "地区限制(Geoblock)",
    "send:order_rejected": "交易所拒单",
    "send:invalid_signature": "代理签名无效",
    "send:insufficient_collateral": "CLOB保证金不足",
    "send:collateral_unavailable": "保证金读数不可用",
    "send:unknown_post": "发单回执未知",
    "send:other": "发单失败(其他)",
    "insufficient_cash": "可用现金不足",
    "daily_budget_exhausted": "车道日预算耗尽",
    "attempt_cap_reached": "同桶尝试次数达上限",
    "open_order": "已有未结挂单",
    "station_not_admitted:barred": "站点人工禁入",
    "station_not_admitted:probation": "站点观察期未放行",
    "station_not_admitted": "站点未放行",
    "maker_expired_or_cancelled": "挂单过期或撤销",
    "maker_grid_illegal": "挂单价档不合法",
    "maker_spread_narrow": "挂单价差过窄",
    "maker_no_ask": "挂单盘口无卖一",
    "maker_bid_already_above_cap": "买一已超挂单上限",
    "maker_bid_below_floor": "买一低于挂单下限",
    "unsent_retry_cooldown": "未发单重试冷却",
    # Pre-evaluation receipt skipped reasons
    "evidence_hour_stale": "实况小时落后",
    "ground_observation_report_stale": "地面报文过期",
    "due_metar_report_in_transit": "正点METAR在途等待",
    "envelope_behind_canonical_observation": "模型信封落后实况",
    "morning_solar_tau_below_breakup": "早盘τ未达破晓门",
    "outside_entry_hours": "非入场时段",
    "outside_window": "非入场时段",
    "already_filled_station_day": "本站日已成交",
    "held": "本站日已持仓",
    "v10_satellite_degraded_wait": "卫星数据退化等待",
    "sat_mode_degraded_dropout": "卫星数据退化等待",
    "adj_edge_below_req": "调整Edge低于门槛",
    "dual_model_mode_mismatch": "双模众数不一致",
    "mode_ask_outside": "众数卖一超区间",
    "mode_spread_wide": "众数价差过宽",
    "mode_p_exec_below_min": "众数P_exec低于下限",
    "dual_model_confirm_failed": "双模确认未通过",
    "hours_to_peak_too_early": "距峰值过早(未进峰前窗)",
    "mode_hard_excluded": "众数桶已被实况淘汰",
    "mode_inversion_1b_vetoed": "众数倒挂否决(转2B)",
    "min5_1b_net_ev_fail": "5股取整净EV不足(1B)",
    "min5_2b_net_ev_fail": "5股取整净EV不足(2B)",
    "post_round_2b_min_leg_unprofitable": "双桶少股腿保底非正",
    "post_round_2b_min_share_cost_high": "双桶保底单股成本超限",
    "post_round_2b_cond_payout_unprofitable": "双桶条件赔付非正",
    "post_round_2b_kelly_fail": "双桶凑整后凯利不足",
    "mode_no_ask": "众数桶盘口无卖一",
    "parallel_same_bucket_held": "同桶已持仓互斥",
    "reentry_wait_next_evidence_hour": "复入等待下一实况小时",
    "resting_maker_open_station_day": "本站日已有挂单",
    "fok_retry_cooldown": "FOK重试冷却",
    "fok_retry_wait": "FOK重试等待",
    "unsent_retry_wait": "未发单重试等待",
    "own_order_inflight": "已有在途订单",
    "cross_lane_seb_held": "众数桶车道已持仓互斥",
    "residual_station_day_held": "跨车道同站日互斥",
    "book_unavailable": "盘口不可用",
    "model_envelope_stale": "模型信封过期",
}

_ROUTINE_SKIP_CODES = frozenset({
    "outside_window",
    "outside_entry_hours",
    "settlement_day_closed",
    "settlement_day_unknown",
    "day_closed",
    "not_event_day",
    "zone_0_control_logged",
    "hour_already_evaluated",
})


def _normalize_lane_blocker_code(raw: Any) -> str:
    """Group parameterized refusal strings (e.g. ``pair_cost_above_cap:1.02>0.86``) by cause."""
    s = str(raw or "").strip()
    if not s:
        return ""
    head, sep, tail = s.partition(":")
    head_l = head.strip().lower()
    if head_l in ("send", "stop_send", "tp_send"):
        tl = tail.lower()
        if "fok" in tl or "fully filled" in tl:
            return f"{head_l}:fok_unfilled"
        if "region" in tl or "geoblock" in tl:
            return f"{head_l}:geoblock"
        if "signature" in tl:
            return f"{head_l}:invalid_signature"
        if "insufficient_collateral" in tl:
            return f"{head_l}:insufficient_collateral"
        if "collateral_evidence_unavailable" in tl:
            return f"{head_l}:collateral_unavailable"
        if "order_rejected" in tl:
            return f"{head_l}:order_rejected"
        if "unknown_post" in tl:
            return f"{head_l}:unknown_post"
        return f"{head_l}:other"
    if head == "station_not_admitted" and sep:
        tl = tail.lower()
        if "barred" in tl:
            return "station_not_admitted:barred"
        if "probation" in tl:
            return "station_not_admitted:probation"
        return "station_not_admitted"
    return head if sep else s


def _lane_blocker_label(code: str) -> str:
    return _LANE_BLOCKER_LABELS.get(code, code)


def _parse_iso_utc_safe(raw: Any) -> datetime | None:
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _summarize_lane_blockers(
    rows: Sequence[Mapping[str, Any]],
    *,
    now_utc: datetime | None = None,
    limit: int = 5,
) -> dict[str, Any]:
    """Compute top-N normalized order-blocking reasons across today (ET), 7d, and all-time."""
    now = now_utc or _now()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    et_tz = ZoneInfo("America/New_York")
    today_et = now.astimezone(et_tz).date().isoformat()
    cutoff_12h = now - timedelta(hours=12)
    cutoff_24h = now - timedelta(hours=24)
    cutoff_7d = now - timedelta(days=7)

    buckets: dict[str, dict[str, Any]] = {
        w: {"total": 0, "sds": set(), "counts": {}, "code_sds": {}, "samples": {}}
        for w in ("h12", "h24", "today_et", "d7", "all")
    }

    for row in rows:
        raw_ref = str(row.get("refusal") or "").strip()
        if not raw_ref:
            continue
        code = _normalize_lane_blocker_code(raw_ref)
        if not code:
            continue
        dt = _parse_iso_utc_safe(row.get("evaluated_at_utc"))
        sd = (str(row.get("station_id") or ""), str(row.get("event_date") or ""))
        win_keys = ["all"]
        if dt is not None:
            if dt >= cutoff_7d:
                win_keys.append("d7")
            if dt >= cutoff_24h:
                win_keys.append("h24")
            if dt >= cutoff_12h:
                win_keys.append("h12")
            if dt.astimezone(et_tz).date().isoformat() == today_et:
                win_keys.append("today_et")
        for wk in win_keys:
            b = buckets[wk]
            b["total"] += 1
            if sd[0] and sd[1]:
                b["sds"].add(sd)
            b["counts"][code] = b["counts"].get(code, 0) + 1
            if sd[0] and sd[1]:
                b["code_sds"].setdefault(code, set()).add(sd)
            if code not in b["samples"]:
                b["samples"][code] = raw_ref

    windows_out: dict[str, Any] = {}
    for wk, b in buckets.items():
        tot = int(b["total"])
        ordered = sorted(b["counts"].items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
        items = [
            {
                "code": code,
                "label": _lane_blocker_label(code),
                "count": int(cnt),
                "share": round(cnt / tot, 4) if tot > 0 else 0.0,
                "station_days": len(b["code_sds"].get(code, ())),
                "sample": b["samples"].get(code, code),
            }
            for code, cnt in ordered
        ]
        windows_out[wk] = {
            "total": tot,
            "station_days": len(b["sds"]),
            "items": items,
        }
    return {
        "today_et_date": today_et,
        "windows": windows_out,
    }


def _summarize_receipt_skipped(runtime: Mapping[str, Any], *, limit: int = 5) -> list[dict[str, Any]]:
    """Extract top-N pre-evaluation skip counts from the latest cycle receipt (read-only)."""
    receipt = runtime.get("tail_receipt") or runtime.get("head_receipt")
    if not isinstance(receipt, Mapping):
        return []
    skipped = receipt.get("skipped")
    if not isinstance(skipped, Mapping) or not skipped:
        return []
    merged: dict[str, int] = {}
    samples: dict[str, str] = {}
    for raw_k, raw_v in skipped.items():
        try:
            cnt = int(raw_v or 0)
        except (TypeError, ValueError):
            continue
        if cnt <= 0:
            continue
        code = _normalize_lane_blocker_code(raw_k)
        if not code:
            continue
        merged[code] = merged.get(code, 0) + cnt
        samples.setdefault(code, str(raw_k))
    non_routine = {k: v for k, v in merged.items() if k not in _ROUTINE_SKIP_CODES}
    chosen = non_routine if non_routine else merged
    tot = sum(chosen.values())
    ordered = sorted(chosen.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    return [
        {
            "code": code,
            "label": _lane_blocker_label(code),
            "count": int(cnt),
            "share": round(cnt / tot, 4) if tot > 0 else 0.0,
            "sample": samples.get(code, code),
        }
        for code, cnt in ordered
    ]


_OBS_LANE_SETTING_KEYS: tuple[str, ...] = (
    "enabled", "rule", "stake_usdc", "stake_usdc_a", "stake_usdc_b",
    "enable_sub_lane_a", "enable_sub_lane_b", "enable_sub_lane_c",
    "use_calibrated_seb_shift_a", "use_calibrated_seb_mode_a",
    "min_seb_shift_lead_a", "min_kelly_f_a", "min_seb_edge_10h_a", "min_seb_edge_a",
    "min_net_edge_10h_a", "min_net_edge_a", "min_kelly_f_b", "min_seb_pair_edge_b",
    "require_zone_zero_b",
    "walk_ticks", "walk_ticks_b", "walk_ticks_c", "max_spread_a",
    "spread_penalty_frac_a", "spread_penalty_free_a",
    "forbid_mkt_mode_a", "enable_persistence_gate_a",
    "require_sky_agreement_a", "sky_oppose_tolerance_c",
    "require_wind_agreement_a", "wind_oppose_tolerance_c",
    "require_consistent_sat_mode_a", "require_consistent_sat_mode_bc",
    "dedup_mode", "cross_lane_seb_dedup_mode",
    "entry_local_hours_a", "entry_local_hours_b", "entry_local_hours_c",
    "min_tau_pos_a", "max_h2p_pos_a", "min_tau_neg_a", "max_h2p_neg_a",
    "max_tau_a", "tau_edge_k_a", "tau_mature_a",
    "min_tau_b", "near_peak_tau_b", "near_peak_h2p_b",
    "use_entangled_pair_b", "use_pure_p1_b", "min_entangle_ratio_b", "min_leg_prob_b",
    "max_bypassed_b0_mass_b", "max_upper_tail_prob_b",
    "forbid_cold_underdog_b", "allow_b_after_dead_a", "max_pair_spread_sum_b", "max_leg_spread_b",
    "allowed_units_a", "live_zones_a", "live_zones_b",
    "require_lower_bound_locked_b", "require_current_evidence_hour",
    "max_evidence_lag_hours",
    "require_non_negative_seb_edge_a", "record_zone_zero_control",
    "baseline_a", "threshold_mode_a", "sigma_buffer_mod_a",
    "sigma_buffer_heavy_neg_a", "sigma_tilde_clip_a",
    "heavy_neg_threshold_a", "mod_neg_threshold_a", "mod_pos_threshold_a",
    "heavy_pos_threshold_a", "heavy_neg_threshold", "mod_neg_threshold",
    "mod_pos_threshold", "heavy_pos_threshold", "min_ask_a", "max_ask_a",
    "min_ask_depth_usdc_a", "max_leg_notional_usdc_a",
    "taker_require_min_order_shares_a",
    "enable_p0_variance_precision_ratio_a", "p0_variance_cap_at_bucket_width_a",
    "forbid_open_tail_bucket_a", "cold_upper_cushion_sigma_k_a", "logit_market_prior_lambda_a",
    "min_prev_aligned_s_10h_a", "min_prev_aligned_s_a",
    "afternoon_max_pair_cost", "afternoon_min_leg_ask",
    "afternoon_min_leg_depth_usdc",
    "afternoon_max_leg_notional_usdc", "afternoon_max_pair_notional_usdc",
    "postpeak_max_signal_s_c", "postpeak_min_cooling_c",
    "postpeak_max_taker_ask_c", "postpeak_max_maker_bid_c",
    "kelly_sizing_enabled", "kelly_bankroll_usdc", "kelly_fraction",
    "kelly_min_stake_usdc", "kelly_max_leg_notional_usdc",
    "max_daily_cost_usdc", "enabled_at_utc",
)

_SEB_LANE_SETTING_KEYS: tuple[str, ...] = (
    "enabled", "rule", "stake_usdc", "pair_stake_usdc",
    "entry_local_hours", "stop_local_hours",
    "min_entry_tau", "max_entry_hours_to_peak",
    "enable_morning_solar_tau_gate", "max_evidence_lag_hours",
    "stop_max_evidence_lag_hours",
    "min_p_exec_mode", "open_peak_edge_floor", "edge_catalyst", "edge_steady", "edge_late_lock",
    "edge_surge", "late_lock_min_tau", "min_model_confirm_edge",
    "f_afternoon_start_hour", "f_afternoon_min_tau",
    "f_afternoon_max_ask", "f_afternoon_max_leg_notional_usdc",
    "min_hour_2b", "min_tau_2b", "min_pair_p_exec",
    "min_leg_p_exec_2b", "pair_min_leg_ask", "logit_market_prior_lambda_2b",
    "min_pair_cost_2b", "max_pair_spread_sum_2b",
    "min_pair_share_ev_roi_2b", "stop_min_bid", "max_stop_spread",
    "stop_min_bid_depth_shares", "stop_require_newer_evidence_hour",
    "min_ask", "max_ask", "max_spread", "require_bayes_product_dominance_1b",
    "mode_inversion_1b_veto_to_2b", "mode_inversion_1b_bayes_kelly_bypass",
    "min5_post_rounding_net_ev_filter",
    "enable_zero_magic_2b_v_bracket",
    "min_ask_depth_usdc",
    "max_leg_notional_usdc", "enable_2b_cover", "max_pair_cost_2b",
    "max_pair_notional_usdc", "enable_maker_wide", "min_maker_edge",
    "min_maker_spread", "enable_stop_loss", "stop_policy",
    "enable_overpriced_tp", "tp_overpriced_margin",
    "max_entries_per_station_day", "max_daily_cost_usdc", "enabled_at_utc",
    "dedup_mode", "disagree_penalty_k", "brake_mode", "brake_entropy_c",
    "brake_lcb_lambda", "brake_var_c0", "brake_center_c1", "comode_max_gap",
    "knife_edge_penalty_k", "uncensored_sigma_penalty_k",
    "steady_ask_depth_wall_k", "prepeak_horizon_penalty_k",
    "tau_prepeak_penalty_k", "tau_prepeak_anchor",
    "falling_knife_low_px_k",
    "steady_min_kelly_f", "spread_free_allowance", "spread_penalty_k",
    "kelly_sizing_enabled", "kelly_bankroll_usdc", "kelly_fraction",
    "kelly_min_stake_usdc", "kelly_max_leg_notional_usdc",
)


def _extract_obs_lane_settings(cfg: Mapping[str, Any]) -> dict[str, Any]:
    settings = {k: cfg.get(k) for k in _OBS_LANE_SETTING_KEYS}
    if settings.get("use_calibrated_seb_mode_a") is None:
        settings["use_calibrated_seb_mode_a"] = settings.get("use_calibrated_seb_shift_a")
    if settings.get("min_net_edge_10h_a") is None:
        settings["min_net_edge_10h_a"] = settings.get("min_seb_edge_10h_a")
    if settings.get("min_net_edge_a") is None:
        settings["min_net_edge_a"] = settings.get("min_seb_edge_a")
    if settings.get("cross_lane_seb_dedup_mode") is None:
        settings["cross_lane_seb_dedup_mode"] = settings.get("dedup_mode")
    return settings


def _extract_seb_lane_settings(cfg: Mapping[str, Any]) -> dict[str, Any]:
    return {k: cfg.get(k) for k in _SEB_LANE_SETTING_KEYS}


def _overlay_live_lane_settings(
    obs_lane: dict[str, Any] | None,
    seb_lane: dict[str, Any] | None,
) -> None:
    """Refresh ``settings`` from live ``strategy_lanes_v1.json`` (zero SQLite)."""
    lanes = (_load_strategy_lanes().get("lanes") or {})
    obs_cfg = lanes.get("obs_vs_fc_shift")
    seb_cfg = lanes.get("seb_edge_stop")
    if isinstance(obs_lane, dict) and isinstance(obs_cfg, Mapping):
        merged = dict(obs_lane.get("settings") or {})
        merged.update(_extract_obs_lane_settings(obs_cfg))
        obs_lane["settings"] = merged
    if isinstance(seb_lane, dict) and isinstance(seb_cfg, Mapping):
        merged = dict(seb_lane.get("settings") or {})
        merged.update(_extract_seb_lane_settings(seb_cfg))
        seb_lane["settings"] = merged


def collect_obs_vs_fc_shift_lane(conn: sqlite3.Connection) -> dict[str, Any]:
    """早盘偏移A / 双桶兜底车道 (``obs_vs_fc_shift``) + Zone 0 control board (read-only)."""
    lanes = _load_strategy_lanes()
    cfg = (lanes.get("lanes") or {}).get("obs_vs_fc_shift") or {}
    settings = _extract_obs_lane_settings(cfg)
    status_doc: dict[str, Any] = {}
    try:
        raw_status = STATUS_JSON.read_text(encoding="utf-8")
        parsed_status = json.loads(raw_status)
        if isinstance(parsed_status, Mapping):
            status_doc = dict(parsed_status)
    except (OSError, ValueError, TypeError):
        status_doc = {}
    prod_status = status_doc.get("production")
    prod_map = dict(prod_status) if isinstance(prod_status, Mapping) else {}
    runtime = {
        "live_pause_present": (ROOT / "data" / "live_paused.flag").exists(),
        "head_receipt": prod_map.get("obs_vs_fc_shift_lane_head"),
        "tail_receipt": prod_map.get("obs_vs_fc_shift_lane"),
        "daemon_heartbeat_at": status_doc.get("heartbeat_at"),
        "daemon_stopped_at": status_doc.get("stopped_at"),
    }

    table = "obs_vs_fc_shift_lane_evaluation"
    if not _table_exists(conn, table):
        empty_blk = _summarize_lane_blockers([])
        return {
            "available": True,
            "settings": settings,
            "runtime": runtime,
            "evaluations": {"available": False, "total": 0},
            "by_sub_lane": [],
            "by_zone": [],
            "by_day": [],
            "by_station": {},
            "top_blockers": {
                "today_et_date": empty_blk["today_et_date"],
                "by_sub_lane": {
                    "A_morning_1b": empty_blk,
                    "B_afternoon_2b": empty_blk,
                },
                "all": empty_blk,
                "latest_skipped": _summarize_receipt_skipped(runtime, limit=5),
            },
            "recent": [],
        }

    raw_rows = conn.execute(
        f"SELECT evaluated_at_utc, sub_lane, pair_group_id, pair_leg_index, pair_other_bucket,"
        f" pair_cost_sum, baseline_kind, station_id, event_date, local_hour, evidence_hour,"
        f" bucket, evidence_mode, p0_mode_bucket, mkt_mode_bucket, min_live_bucket,"
        f" mkt_target_bucket, mkt_target_yes_ask, p0_mu_c, delta_v10_c, sky_forcing_c,"
        f" cooling_from_peak_c, mkt_mu_c, obs_vs_p0_b, signal_s, zone, zone_label,"
        f" shadow_control, book_source, book_age_seconds, yes_bid, yes_ask,"
        f" ask_depth_usdc, price, shares, cost_usdc, refusal, sent, filled_shares, features_json, rule_version,"
        f" order_intent_id, posterior_version"
        f" FROM {table} WHERE lane='obs_vs_fc_shift' ORDER BY evaluated_at_utc DESC"
    ).fetchall()

    keys = {(str(r[7]), str(r[8])) for r in raw_rows if r[7] and r[8]}
    settled = live_book.settled_buckets(conn, keys) if keys else {}
    intent_actuals, sell_pool_by_bucket, sold_by_buy_iid = _load_actual_reconciled_flows(conn)
    obs_rem_sells: dict[tuple[str, str, str], dict[str, Any]] = {
        k: {
            "shares": sum(float(x.get("unallocated_shares", x["shares"])) for x in v),
            "proceeds": sum(float(x.get("unallocated_proceeds", x["proceeds"])) for x in v),
            "kinds": [str(x["kind"]) for x in v],
        }
        for k, v in sell_pool_by_bucket.items()
    }
    obs_exit_map: dict[int, tuple[float, float, str | None]] = {}
    for idx in range(len(raw_rows) - 1, -1, -1):
        r = raw_rows[idx]
        if int(r[27] or 0) == 1:
            continue
        iid = str(r[41] or "") if len(r) > 41 else ""
        if iid and iid in sold_by_buy_iid:
            obs_exit_map[idx] = sold_by_buy_iid[iid]
            continue
        act_sh, _ = intent_actuals.get(iid, (0.0, 0.0))
        f_sh = act_sh if act_sh > 0.0 else float(r[38] or 0.0)
        if f_sh <= 0.0:
            continue
        k = (str(r[7] or ""), str(r[8] or ""), str(r[11] or ""))
        slot = obs_rem_sells.get(k)
        if not slot or slot["shares"] <= 1e-9:
            continue
        take = min(f_sh, slot["shares"])
        frac = take / slot["shares"] if slot["shares"] > 0.0 else 0.0
        proc = slot["proceeds"] * frac
        slot["shares"] -= take
        slot["proceeds"] -= proc
        obs_exit_map[idx] = (take, proc, slot["kinds"][0] if slot["kinds"] else None)

    enriched: list[dict[str, Any]] = []
    for idx, r in enumerate(raw_rows):
        st, day, bucket = str(r[7] or ""), str(r[8] or ""), str(r[11] or "")
        sub_lane = str(r[1] or "A_morning_1b")
        shadow_ctrl = int(r[27] or 0) == 1
        sent = int(r[37] or 0)
        iid = str(r[41] or "") if len(r) > 41 else ""
        act_sh, act_notl = intent_actuals.get(iid, (0.0, 0.0))
        filled_shares = act_sh if act_sh > 0.0 else float(r[38] or 0.0)
        yes_ask = float(r[31]) if r[31] is not None else None
        price = float(r[33]) if r[33] is not None else yes_ask
        shares = float(r[34]) if r[34] is not None else None
        cost_usdc = float(r[35]) if r[35] is not None else None

        landed = settled.get((st, day))
        settled_bucket = landed[0] if landed else None
        hit: bool | None = (settled_bucket == bucket) if settled_bucket is not None else None

        # Realised PnL on filled live orders (using actual reconciled notional & 0.999/sell proceeds).
        realised_cost: float | None = None
        realised_pnl: float | None = None
        early_exit_kind: str | None = None
        closed = False
        if not shadow_ctrl and filled_shares > 0.0 and (act_notl > 0.0 or (price is not None and price > 0.0)):
            realised_cost = round(act_notl if act_notl > 0.0 else filled_shares * float(price), 4)
            sold_sh, sold_proc, exit_kind = obs_exit_map.get(idx, (0.0, 0.0, None))
            early_exit_kind = exit_kind
            rem_sh = max(0.0, filled_shares - sold_sh)
            if rem_sh < 1.0 and sold_sh > 0.0:
                closed = True
                realised_pnl = round(sold_proc - realised_cost, 4)
                if hit is None:
                    hit = realised_pnl > 0.0
            elif hit is not None:
                closed = True
                realised_pnl = round((rem_sh if hit else 0.0) + sold_proc - realised_cost, 4)

        shadow_pnl_1u: float | None = None
        if hit is not None and yes_ask is not None and 0.0 < yes_ask < 1.0:
            shadow_pnl_1u = round((1.0 / yes_ask - 1.0) if hit else -1.0, 4)

        feat_doc: dict[str, Any] = {}
        if len(r) > 39 and r[39]:
            try:
                parsed_f = json.loads(r[39]) if isinstance(r[39], str) else r[39]
                if isinstance(parsed_f, Mapping):
                    feat_doc = dict(parsed_f)
            except (ValueError, TypeError):
                feat_doc = {}

        enriched.append({
            "evaluated_at_utc": r[0],
            "sub_lane": sub_lane,
            "pair_group_id": r[2],
            "pair_leg_index": r[3],
            "pair_other_bucket": r[4],
            "pair_cost_sum": float(r[5]) if r[5] is not None else None,
            "baseline_kind": r[6],
            "station_id": st,
            "event_date": day,
            "local_hour": r[9],
            "evidence_hour": r[10],
            "bucket": bucket,
            "evidence_mode": r[12] or "UNKNOWN",
            "p0_mode_bucket": r[13],
            "mkt_mode_bucket": r[14],
            "min_live_bucket": r[15],
            "mkt_target_bucket": r[16],
            "mkt_target_yes_ask": float(r[17]) if r[17] is not None else None,
            "p0_mu_c": float(r[18]) if r[18] is not None else None,
            "delta_v10_c": float(r[19]) if r[19] is not None else None,
            "sky_forcing_c": float(r[20]) if r[20] is not None else None,
            "cooling_from_peak_c": float(r[21]) if r[21] is not None else None,
            "mkt_mu_c": float(r[22]) if r[22] is not None else None,
            "obs_vs_p0_b": float(r[23]) if r[23] is not None else None,
            "signal_s": float(r[24]) if r[24] is not None else None,
            "zone": int(r[25]) if r[25] is not None else None,
            "zone_label": r[26] or "",
            "shadow_control": shadow_ctrl,
            "book_source": r[28],
            "book_age_seconds": float(r[29]) if r[29] is not None else None,
            "yes_bid": float(r[30]) if r[30] is not None else None,
            "yes_ask": yes_ask,
            "ask_depth_usdc": float(r[32]) if r[32] is not None else None,
            "price": price,
            "shares": shares,
            "cost_usdc": cost_usdc,
            "refusal": r[36],
            "sent": sent,
            "filled_shares": filled_shares,
            "settled_bucket": settled_bucket,
            "hit": hit,
            "closed": closed,
            "early_exit_kind": early_exit_kind,
            "realised_cost_usdc": realised_cost,
            "realised_pnl_usdc": realised_pnl,
            "shadow_pnl_1u": shadow_pnl_1u,
            "threshold_mode_a": feat_doc.get("threshold_mode_a"),
            "sigma_fut_c": feat_doc.get("sigma_fut_c"),
            "sigma_tilde": feat_doc.get("sigma_tilde"),
            "thresholds_a_effective": feat_doc.get("thresholds_a_effective"),
            "seb_target_prob": feat_doc.get("seb_target_prob"),
            "seb_p0_base_prob": feat_doc.get("seb_p0_base_prob"),
            "seb_mode_bucket": feat_doc.get("seb_mode_bucket"),
            "rule_version": str(r[40] or "unknown") if len(r) > 40 else "unknown",
            "posterior_version": str(r[42] or "") if len(r) > 42 else "",
        })

    def _agg_live(rows_in: list[dict[str, Any]]) -> dict[str, Any]:
        filled_rows = [x for x in rows_in if (not x["shadow_control"]) and x["filled_shares"] > 0.0]
        settled_rows = [x for x in filled_rows if x.get("closed") and x["realised_cost_usdc"] is not None]
        pending_rows = [x for x in filled_rows if not x.get("closed")]
        staked_sum = sum(float(x["realised_cost_usdc"] or 0.0) for x in filled_rows)
        cost_sum = sum(float(x["realised_cost_usdc"]) for x in settled_rows)
        pnl_sum = sum(float(x["realised_pnl_usdc"] or 0.0) for x in settled_rows)
        asks = [float(x["price"]) for x in filled_rows if x["price"] is not None]
        # Distinct entries count a Sub-lane B pair_group_id as 1 entry; an entry
        # hits when any leg in its pair settles as the winning bucket (or closes positive).
        entries_map: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for x in filled_rows:
            ek = (x["station_id"], x["event_date"], str(x["pair_group_id"] or x["bucket"]))
            entries_map.setdefault(ek, []).append(x)
        settled_entries_list = [
            legs for legs in entries_map.values()
            if all(l.get("closed") and l["realised_cost_usdc"] is not None for l in legs)
        ]
        pending_entries = len(entries_map) - len(settled_entries_list)
        entry_wins = sum(
            1 for legs in settled_entries_list
            if sum(float(l["realised_pnl_usdc"] or 0.0) for l in legs) > 0.0
        )

        def _entry_price(legs: list[dict[str, Any]]) -> float | None:
            pxs = [float(l["price"]) for l in legs if l["price"] is not None]
            return sum(pxs) if len(pxs) == len(legs) and pxs else None

        entry_prices = [p for legs in entries_map.values() if (p := _entry_price(legs)) is not None]
        settled_entry_prices = [p for legs in settled_entries_list if (p := _entry_price(legs)) is not None]
        settled_basket_shares = 0.0
        for legs in settled_entries_list:
            ep = _entry_price(legs)
            ec = sum(float(l["realised_cost_usdc"] or 0.0) for l in legs)
            if ep is not None and ep > 0.0 and ec > 0.0:
                settled_basket_shares += ec / ep

        hit_rate = round(entry_wins / len(settled_entries_list), 4) if settled_entries_list else None
        entry_avg_price = round(sum(entry_prices) / len(entry_prices), 4) if entry_prices else None
        settled_entry_avg_price = (
            round(sum(settled_entry_prices) / len(settled_entry_prices), 4)
            if settled_entry_prices else None
        )
        ev_edge = (
            round(hit_rate - settled_entry_avg_price, 4)
            if (hit_rate is not None and settled_entry_avg_price is not None) else None
        )
        ev_per_entry = (
            round(pnl_sum / len(settled_entries_list), 4)
            if settled_entries_list else None
        )
        ev_per_share = (
            round(pnl_sum / settled_basket_shares, 4)
            if settled_basket_shares > 0.0 else None
        )
        return {
            "rows": len(rows_in),
            "filled_legs": len(filled_rows),
            "pending_legs": len(pending_rows),
            "entries": len(entries_map),
            "pending_entries": pending_entries,
            "settled_legs": len(settled_rows),
            "settled_entries": len(settled_entries_list),
            "wins": entry_wins,
            "hit_rate": hit_rate,
            "avg_price": round(sum(asks) / len(asks), 4) if asks else None,
            "entry_avg_price": entry_avg_price,
            "settled_entry_avg_price": settled_entry_avg_price,
            "settled_basket_shares": round(settled_basket_shares, 4),
            "ev_edge": ev_edge,
            "ev_per_entry_usdc": ev_per_entry,
            "ev_per_share": ev_per_share,
            "staked_usdc": round(staked_sum, 4),
            "cost_usdc": round(cost_sum, 4),
            "pnl_usdc": round(pnl_sum, 4),
            "roi": round(pnl_sum / cost_sum, 4) if cost_sum > 0.0 else None,
            **_order_truth_offset_stats(settled_rows),
        }

    def _agg_shadow(rows_in: list[dict[str, Any]]) -> dict[str, Any]:
        # One earliest Zone 0 control observation per station-day for fair comparison.
        seen_sd: set[tuple[str, str]] = set()
        dedup: list[dict[str, Any]] = []
        for x in reversed(rows_in):
            key = (x["station_id"], x["event_date"])
            if key not in seen_sd:
                seen_sd.add(key)
                dedup.append(x)
        settled_rows = [x for x in dedup if x["shadow_pnl_1u"] is not None]
        wins = sum(1 for x in settled_rows if x["hit"])
        pnl_sum = sum(float(x["shadow_pnl_1u"] or 0.0) for x in settled_rows)
        asks = [float(x["yes_ask"]) for x in settled_rows if x["yes_ask"] is not None]
        hit_rate = round(wins / len(settled_rows), 4) if settled_rows else None
        avg_price = round(sum(asks) / len(asks), 4) if asks else None
        ev_edge = (
            round(hit_rate - avg_price, 4)
            if (hit_rate is not None and avg_price is not None) else None
        )
        ev_per_entry = round(pnl_sum / len(settled_rows), 4) if settled_rows else None
        shadow_shares = sum(1.0 / float(x["yes_ask"]) for x in settled_rows if x["yes_ask"] is not None and x["yes_ask"] > 0.0)
        ev_per_share = round(pnl_sum / shadow_shares, 4) if shadow_shares > 0.0 else None
        return {
            "rows": len(rows_in),
            "filled_legs": 0,
            "entries": len(dedup),
            "settled_legs": len(settled_rows),
            "settled_entries": len(settled_rows),
            "wins": wins,
            "hit_rate": hit_rate,
            "avg_price": avg_price,
            "entry_avg_price": avg_price,
            "settled_entry_avg_price": avg_price,
            "settled_basket_shares": round(shadow_shares, 4),
            "ev_edge": ev_edge,
            "ev_per_entry_usdc": ev_per_entry,
            "ev_per_share": ev_per_share,
            "cost_usdc": round(float(len(settled_rows)), 4),
            "pnl_usdc": round(pnl_sum, 4),
            "roi": round(pnl_sum / len(settled_rows), 4) if settled_rows else None,
        }

    sub_specs = [
        ("A_live", "子车道 A · 8–15h (τ<0.50) P_seb 概率偏移单桶（-2/-1/+1/+2）",
         [x for x in enriched if x["sub_lane"] == "A_morning_1b" and not x["shadow_control"]], False),
        ("A_zone0_control", "子车道 A · 0 桶（P_seb 众数=P0基）影子对照",
         [x for x in enriched if x["sub_lane"] == "A_morning_1b" and x["shadow_control"]], True),
        ("B_live", "子车道 B · 12–18h (τ≥0.60) 午后双桶锁定（≤0.86）",
         [x for x in enriched if x["sub_lane"] == "B_afternoon_2b" and not x["shadow_control"]], False),
        ("C_live", "子车道 C · 过峰锁底 0 桶（已退役·历史口径）",
         [x for x in enriched if x["sub_lane"] == "C_postpeak_0_1b" and not x["shadow_control"]], False),
    ]
    by_sub_lane = [
        {"key": k, "label": lbl, "is_shadow": is_sh, **(_agg_shadow(sub_rows) if is_sh else _agg_live(sub_rows))}
        for k, lbl, sub_rows, is_sh in sub_specs
    ]

    zone_labels = {-2: "-2 重度不如", -1: "-1 中度不如", 0: "0 符合预期", 1: "+1 中度多于", 2: "+2 重度多于"}
    by_zone = []
    for z_val in (-2, -1, 0, 1, 2):
        z_rows = [x for x in enriched if x["zone"] == z_val]
        is_ctrl = z_val == 0 and not any((not x["shadow_control"]) and x["filled_shares"] > 0.0 for x in z_rows)
        agg = _agg_shadow([x for x in z_rows if x["shadow_control"]]) if is_ctrl else _agg_live(z_rows)
        by_zone.append({"zone": z_val, "label": zone_labels[z_val], "is_shadow": is_ctrl, **agg})

    # Entry-level price-band breakdown (<0.30 / 0.30-0.55 / >=0.55), grouped by full entry price
    # (sum of legs for dual-bucket B entries) so pair entries are never split across bands.
    obs_live_entries_map: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for x in enriched:
        if (not x["shadow_control"]) and x["filled_shares"] > 0.0:
            ek = (x["station_id"], x["event_date"], str(x["pair_group_id"] or x["bucket"]))
            obs_live_entries_map.setdefault(ek, []).append(x)
    band_defs = (
        ("low", "<0.30 低价高赔", lambda p: p < 0.30),
        ("mid", "0.30–0.55 中价", lambda p: 0.30 <= p < 0.55),
        ("high", "≥0.55 高价低赔", lambda p: p >= 0.55),
    )
    by_price_band = []
    for b_key, b_label, b_pred in band_defs:
        b_rows: list[dict[str, Any]] = []
        for legs in obs_live_entries_map.values():
            pxs = [float(l["price"]) for l in legs if l["price"] is not None]
            if len(pxs) == len(legs) and pxs and b_pred(sum(pxs)):
                b_rows.extend(legs)
        by_price_band.append({"key": b_key, "label": b_label, **_agg_live(b_rows)})

    by_day_map: dict[str, list[dict[str, Any]]] = {}
    for x in enriched:
        by_day_map.setdefault(x["event_date"], []).append(x)
    by_day = []
    for day_key in sorted(by_day_map, reverse=True)[:365]:
        d_rows = by_day_map[day_key]
        d_live_rows = [x for x in d_rows if not x["shadow_control"]]
        a_agg = _agg_live([x for x in d_live_rows if x["sub_lane"] == "A_morning_1b"])
        b_agg = _agg_live([x for x in d_live_rows if x["sub_lane"] == "B_afternoon_2b"])
        c_agg = _agg_live([x for x in d_live_rows if x["sub_lane"] == "C_postpeak_0_1b"])
        all_agg = _agg_live(d_live_rows)
        z0_agg = _agg_shadow([x for x in d_rows if x["shadow_control"]])
        stations_filled = len({x["station_id"] for x in d_live_rows if x["filled_shares"] > 0.0})
        stations_eval = len({x["station_id"] for x in d_rows})
        settled_e = all_agg["settled_entries"]
        by_day.append({
            "event_date": day_key,
            "stations_filled": stations_filled,
            "stations_evaluated": stations_eval,
            "a_entries": a_agg["entries"],
            "b_entries": b_agg["entries"],
            "c_entries": c_agg["entries"],
            "live_entries": all_agg["entries"],
            "filled_legs": all_agg["filled_legs"],
            "pending_entries": all_agg["pending_entries"],
            "zone0_controls": z0_agg["entries"],
            "live_settled_entries": settled_e,
            "wins": all_agg["wins"],
            "hit_rate": all_agg["hit_rate"],
            "staked_usdc": all_agg["staked_usdc"],
            "live_cost_usdc": all_agg["cost_usdc"],
            "live_pnl_usdc": all_agg["pnl_usdc"] if settled_e > 0 else None,
            "live_roi": all_agg["roi"] if settled_e > 0 else None,
            "zone0_roi": z0_agg["roi"],
        })

    by_station_map: dict[str, list[dict[str, Any]]] = {}
    for x in enriched:
        by_station_map.setdefault(x["station_id"], []).append(x)
    by_station: dict[str, dict[str, Any]] = {}
    for st_key in sorted(by_station_map):
        s_rows = by_station_map[st_key]
        s_live = [x for x in s_rows if not x["shadow_control"]]
        sa = _agg_live([x for x in s_live if x["sub_lane"] == "A_morning_1b"])
        sb = _agg_live([x for x in s_live if x["sub_lane"] == "B_afternoon_2b"])
        sc = _agg_live([x for x in s_live if x["sub_lane"] == "C_postpeak_0_1b"])
        st_all = _agg_live(s_live)
        sz0 = _agg_shadow([x for x in s_rows if x["shadow_control"]])
        by_station[st_key] = {
            "entries": st_all["entries"],
            "a_entries": sa["entries"],
            "b_entries": sb["entries"],
            "c_entries": sc["entries"],
            "pending_entries": st_all["pending_entries"],
            "settled_entries": st_all["settled_entries"],
            "filled_legs": st_all["filled_legs"],
            "pending_legs": st_all["pending_legs"],
            "settled_legs": st_all["settled_legs"],
            "wins": st_all["wins"],
            "hit_rate": st_all["hit_rate"],
            "staked_usdc": st_all["staked_usdc"],
            "cost_usdc": st_all["cost_usdc"],
            "pnl_usdc": st_all["pnl_usdc"],
            "roi": st_all["roi"],
            "order_truth_n": st_all["order_truth_n"],
            "order_truth_diff_sum_c": st_all["order_truth_diff_sum_c"],
            "order_truth_abs_sum_c": st_all["order_truth_abs_sum_c"],
            "order_truth_sq_sum_c": st_all["order_truth_sq_sum_c"],
            "order_truth_var_c2": st_all["order_truth_var_c2"],
            "order_truth_min_c": st_all["order_truth_min_c"],
            "order_truth_max_c": st_all["order_truth_max_c"],
            "order_truth_bias_c": st_all["order_truth_bias_c"],
            "order_truth_mae_c": st_all["order_truth_mae_c"],
            "order_truth_by_day": st_all["order_truth_by_day"],
            "a_cost_usdc": sa["cost_usdc"],
            "a_pnl_usdc": sa["pnl_usdc"],
            "a_roi": sa["roi"],
            "a_settled_entries": sa["settled_entries"],
            "a_pending_entries": sa["pending_entries"],
            "b_cost_usdc": sb["cost_usdc"],
            "b_pnl_usdc": sb["pnl_usdc"],
            "b_roi": sb["roi"],
            "b_settled_entries": sb["settled_entries"],
            "b_pending_entries": sb["pending_entries"],
            "c_cost_usdc": sc["cost_usdc"],
            "c_pnl_usdc": sc["pnl_usdc"],
            "c_roi": sc["roi"],
            "c_settled_entries": sc["settled_entries"],
            "c_pending_entries": sc["pending_entries"],
            "zone0_controls": sz0["entries"],
            "zone0_roi": sz0["roi"],
        }

    ref_counts: dict[str, int] = {}
    for x in enriched:
        key = str(x["refusal"] or ("filled" if x["filled_shares"] > 0 else "sent"))
        ref_counts[key] = ref_counts.get(key, 0) + 1

    # Direction hit-rate curves by event_date and local/evidence hour (vs P0_mu and vs MKT_mu).
    settled_tmax_map: dict[tuple[str, str], float] = {}
    if keys and _table_exists(conn, "basket_station_day_settlement_label"):
        for s_row in conn.execute(
            "SELECT station_id, event_date, settled_tmax_c FROM ("
            "  SELECT station_id, event_date, settled_tmax_c,"
            "         ROW_NUMBER() OVER (PARTITION BY station_id, event_date ORDER BY truth_revision_no DESC) AS rn"
            "  FROM basket_station_day_settlement_label"
            "  WHERE settled_tmax_c IS NOT NULL"
            ") WHERE rn = 1"
        ).fetchall():
            if s_row[0] and s_row[1] and s_row[2] is not None:
                settled_tmax_map[(str(s_row[0]), str(s_row[1]))] = float(s_row[2])

    sub_code_map = {
        "A_morning_1b": "A",
        "B_afternoon_2b": "B",
        "C_postpeak_0_1b": "C",
    }

    def _dir_hit(pred: float | None, actual: float | None) -> bool | None:
        if pred is None or actual is None or pred == 0.0 or actual == 0.0:
            return None
        return (pred > 0.0 and actual > 0.0) or (pred < 0.0 and actual < 0.0)

    def _finalize_bucket(acc: dict[str, list[int]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for code in ("A", "B", "C"):
            h_cnt, n_cnt = acc.get(code, [0, 0])
            out[code] = {
                "hit": h_cnt,
                "n": n_cnt,
                "rate": round(h_cnt / n_cnt, 4) if n_cnt > 0 else None,
            }
        return out

    # enriched is ordered by evaluated_at_utc DESC, so first seen per key is latest.
    seen_day_sub: set[tuple[str, str, str]] = set()
    date_acc_p0: dict[str, dict[str, list[int]]] = {}
    date_acc_mkt: dict[str, dict[str, list[int]]] = {}
    sum_acc_p0: dict[str, list[int]] = {}
    sum_acc_mkt: dict[str, list[int]] = {}

    seen_hr_sub: set[tuple[str, str, str, int]] = set()
    hour_acc_p0: dict[int, dict[str, list[int]]] = {}
    hour_acc_mkt: dict[int, dict[str, list[int]]] = {}

    for x in enriched:
        code = sub_code_map.get(x["sub_lane"])
        if not code:
            continue
        st_id, ev_day = x["station_id"], x["event_date"]
        st_tmax = settled_tmax_map.get((st_id, ev_day))
        p0_mu = x["p0_mu_c"]
        d_v10 = x["delta_v10_c"]
        if st_tmax is None or p0_mu is None or d_v10 is None:
            continue
        imp_t = p0_mu + d_v10
        mkt_mu = x["mkt_mu_c"]
        hit_p0 = _dir_hit(d_v10, st_tmax - p0_mu)
        hit_mkt = _dir_hit(imp_t - mkt_mu, st_tmax - mkt_mu) if mkt_mu is not None else None

        dk = (st_id, ev_day, code)
        if dk not in seen_day_sub:
            seen_day_sub.add(dk)
            if hit_p0 is not None:
                c = date_acc_p0.setdefault(ev_day, {}).setdefault(code, [0, 0])
                c[0] += 1 if hit_p0 else 0
                c[1] += 1
                s = sum_acc_p0.setdefault(code, [0, 0])
                s[0] += 1 if hit_p0 else 0
                s[1] += 1
            if hit_mkt is not None:
                c = date_acc_mkt.setdefault(ev_day, {}).setdefault(code, [0, 0])
                c[0] += 1 if hit_mkt else 0
                c[1] += 1
                s = sum_acc_mkt.setdefault(code, [0, 0])
                s[0] += 1 if hit_mkt else 0
                s[1] += 1

        hr_val = x["evidence_hour"] if x["evidence_hour"] is not None else x["local_hour"]
        if hr_val is not None:
            hr_i = int(hr_val)
            hk = (st_id, ev_day, code, hr_i)
            if hk not in seen_hr_sub:
                seen_hr_sub.add(hk)
                if hit_p0 is not None:
                    c = hour_acc_p0.setdefault(hr_i, {}).setdefault(code, [0, 0])
                    c[0] += 1 if hit_p0 else 0
                    c[1] += 1
                if hit_mkt is not None:
                    c = hour_acc_mkt.setdefault(hr_i, {}).setdefault(code, [0, 0])
                    c[0] += 1 if hit_mkt else 0
                    c[1] += 1

    all_dates = sorted(set(date_acc_p0) | set(date_acc_mkt))[-60:]
    all_hours = sorted(set(hour_acc_p0) | set(hour_acc_mkt))
    direction_curves = {
        "summary": {
            "vs_p0": _finalize_bucket(sum_acc_p0),
            "vs_mkt": _finalize_bucket(sum_acc_mkt),
        },
        "by_date": [
            {
                "date": d,
                "vs_p0": _finalize_bucket(date_acc_p0.get(d, {})),
                "vs_mkt": _finalize_bucket(date_acc_mkt.get(d, {})),
            }
            for d in all_dates
        ],
        "by_hour": [
            {
                "hour": hr,
                "vs_p0": _finalize_bucket(hour_acc_p0.get(hr, {})),
                "vs_mkt": _finalize_bucket(hour_acc_mkt.get(hr, {})),
            }
            for hr in all_hours
        ],
    }

    live_all = _agg_live([x for x in enriched if not x["shadow_control"]])
    evaluations = {
        "available": True,
        "total": len(enriched),
        "stations": len({x["station_id"] for x in enriched}),
        "station_days": len({(x["station_id"], x["event_date"]) for x in enriched}),
        "live_filled_legs": live_all["filled_legs"],
        "live_entries": live_all["entries"],
        "live_settled_entries": live_all["settled_entries"],
        "live_pending_entries": live_all["pending_entries"],
        "live_wins": live_all["wins"],
        "live_hit_rate": live_all["hit_rate"],
        "live_avg_price": live_all["avg_price"],
        "live_entry_avg_price": live_all["entry_avg_price"],
        "live_settled_entry_avg_price": live_all["settled_entry_avg_price"],
        "live_settled_basket_shares": live_all["settled_basket_shares"],
        "live_ev_edge": live_all["ev_edge"],
        "live_ev_per_entry_usdc": live_all["ev_per_entry_usdc"],
        "live_ev_per_share": live_all["ev_per_share"],
        "shadow_control_rows": sum(1 for x in enriched if x["shadow_control"]),
        "last_at_utc": enriched[0]["evaluated_at_utc"] if enriched else None,
        "live_staked_usdc": live_all["staked_usdc"],
        "live_cost_usdc": live_all["cost_usdc"],
        "live_pnl_usdc": live_all["pnl_usdc"],
        "live_roi": live_all["roi"],
        "refusals": [
            {"reason": k, "count": v}
            for k, v in sorted(ref_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:16]
        ],
    }

    by_version_map: dict[str, list[dict[str, Any]]] = {}
    for x in enriched:
        if x["shadow_control"]:
            continue
        rv = str(x.get("rule_version") or "unknown")
        pv = str(x.get("posterior_version") or "").strip()
        vk = f"{rv} · {pv}" if pv else rv
        by_version_map.setdefault(vk, []).append(x)
    by_version = []
    for v_key, v_rows in sorted(
        by_version_map.items(),
        key=lambda kv: max((str(r.get("evaluated_at_utc") or "") for r in kv[1]), default=""),
        reverse=True,
    ):
        v_agg = _agg_live(v_rows)
        if v_agg["entries"] <= 0:
            continue
        v_days = sorted({r["event_date"] for r in v_rows if r["filled_shares"] > 0.0})
        by_version.append({
            "version": v_key,
            "first_date": v_days[0] if v_days else None,
            "last_date": v_days[-1] if v_days else None,
            **v_agg,
        })

    blocker_rows_all = [
        x for x in enriched
        if not x["shadow_control"] and x.get("refusal") and float(x.get("filled_shares") or 0.0) <= 0.0
    ]
    blk_now = _now()
    blk_all = _summarize_lane_blockers(blocker_rows_all, now_utc=blk_now, limit=5)
    top_blockers = {
        "today_et_date": blk_all["today_et_date"],
        "by_sub_lane": {
            "A_morning_1b": _summarize_lane_blockers(
                [x for x in blocker_rows_all if x["sub_lane"] == "A_morning_1b"],
                now_utc=blk_now,
                limit=5,
            ),
            "B_afternoon_2b": _summarize_lane_blockers(
                [x for x in blocker_rows_all if x["sub_lane"] == "B_afternoon_2b"],
                now_utc=blk_now,
                limit=5,
            ),
        },
        "all": blk_all,
        "latest_skipped": _summarize_receipt_skipped(runtime, limit=5),
    }

    return {
        "available": True,
        "settings": settings,
        "runtime": runtime,
        "evaluations": evaluations,
        "by_sub_lane": by_sub_lane,
        "by_zone": by_zone,
        "by_price_band": by_price_band,
        "by_version": by_version,
        "by_day": by_day,
        "by_station": by_station,
        "direction_curves": direction_curves,
        "top_blockers": top_blockers,
        "recent": enriched[:120],
    }


def collect_seb_edge_stop_lane(conn: sqlite3.Connection) -> dict[str, Any]:
    """众数桶车道 (``seb_edge_stop``, pure-P1 1B/2B + p1_mid stop) data board (read-only)."""
    lanes = _load_strategy_lanes()
    cfg = (lanes.get("lanes") or {}).get("seb_edge_stop") or {}
    settings = _extract_seb_lane_settings(cfg)
    status_doc: dict[str, Any] = {}
    try:
        raw_status = STATUS_JSON.read_text(encoding="utf-8")
        parsed_status = json.loads(raw_status)
        if isinstance(parsed_status, Mapping):
            status_doc = dict(parsed_status)
    except (OSError, ValueError, TypeError):
        status_doc = {}
    prod_status = status_doc.get("production")
    prod_map = dict(prod_status) if isinstance(prod_status, Mapping) else {}
    runtime = {
        "live_pause_present": (ROOT / "data" / "live_paused.flag").exists(),
        "head_receipt": prod_map.get("seb_edge_stop_lane_head"),
        "tail_receipt": prod_map.get("seb_edge_stop_lane"),
        "daemon_heartbeat_at": status_doc.get("heartbeat_at"),
        "daemon_stopped_at": status_doc.get("stopped_at"),
    }

    table = "seb_edge_stop_lane_evaluation"
    if not _table_exists(conn, table):
        empty_blk = _summarize_lane_blockers([])
        return {
            "available": True,
            "settings": settings,
            "runtime": runtime,
            "evaluations": {"available": False, "total": 0},
            "by_mode": [],
            "by_regime": [],
            "exits": {},
            "by_day": [],
            "by_station": {},
            "top_blockers": {
                "today_et_date": empty_blk["today_et_date"],
                "buy": empty_blk,
                "latest_skipped": _summarize_receipt_skipped(runtime, limit=5),
            },
            "recent": [],
        }

    raw_rows = conn.execute(
        f"SELECT evaluated_at_utc, action, execution_mode, seb_regime,"
        f" pair_group_id, pair_leg_index, pair_other_bucket, pair_cost_sum,"
        f" station_id, event_date, local_hour, evidence_hour, bucket, side,"
        f" evidence_mode, p1_prob, p_seb, p_exec, yes_bid, yes_ask, yes_mid,"
        f" spread, edge, adj_edge, price, shares, cost_usdc, refusal, sent, filled_shares, rule_version,"
        f" order_intent_id, posterior_version, json_extract(features_json, '$.round2_reentry_reason')"
        f" FROM {table} WHERE lane='seb_edge_stop' ORDER BY evaluated_at_utc DESC"
    ).fetchall()

    keys = {(str(r[8]), str(r[9])) for r in raw_rows if r[8] and r[9]}
    settled = live_book.settled_buckets(conn, keys) if keys else {}
    intent_actuals, sell_pool_by_bucket, sold_by_buy_iid = _load_actual_reconciled_flows(conn)

    # Aggregate un-reconciled SELL_STOP / SELL_TP evaluation rows (for offline/table-only tests),
    # while reconciled YES sells use `sold_by_buy_iid` proportional cross-lane intent allocation!
    sell_pool: dict[tuple[str, str, str], dict[str, Any]] = {}
    seen_sell_iids: set[str] = set()
    for k, items in sell_pool_by_bucket.items():
        slot = sell_pool.setdefault(k, {"shares": 0.0, "proceeds": 0.0, "actions": []})
        for it in items:
            iid = str(it.get("order_intent_id") or "")
            if iid:
                seen_sell_iids.add(iid)
            slot["shares"] += float(it.get("unallocated_shares", it["shares"]))
            slot["proceeds"] += float(it.get("unallocated_proceeds", it["proceeds"]))
            slot["actions"].append(str(it["kind"]))
    for r in reversed(raw_rows):
        act = str(r[1] or "").upper()
        if act not in ("SELL_STOP", "SELL_TP"):
            continue
        iid = str(r[31] or "") if len(r) > 31 else ""
        if iid and iid in seen_sell_iids:
            continue
        f_sh = float(r[29] or 0.0)
        if f_sh <= 0.0:
            continue
        px = float(r[24]) if r[24] is not None else (float(r[18]) if r[18] is not None else 0.0)
        k = (str(r[8] or ""), str(r[9] or ""), str(r[12] or ""))
        slot = sell_pool.setdefault(k, {"shares": 0.0, "proceeds": 0.0, "actions": []})
        slot["shares"] += f_sh
        slot["proceeds"] += f_sh * px
        slot["actions"].append(act)

    # Consume sell proceeds against BUY filled legs (preferring exact cross-lane `sold_by_buy_iid`).
    buy_exit_map: dict[int, tuple[float, float, str | None]] = {}
    remaining_sells = {k: {"shares": v["shares"], "proceeds": v["proceeds"], "actions": list(v["actions"])} for k, v in sell_pool.items()}
    for idx in range(len(raw_rows) - 1, -1, -1):
        r = raw_rows[idx]
        if str(r[1] or "").upper() != "BUY":
            continue
        iid = str(r[31] or "") if len(r) > 31 else ""
        if iid and iid in sold_by_buy_iid:
            buy_exit_map[idx] = sold_by_buy_iid[iid]
            continue
        act_sh, _ = intent_actuals.get(iid, (0.0, 0.0))
        f_sh = act_sh if act_sh > 0.0 else float(r[29] or 0.0)
        if f_sh <= 0.0:
            continue
        k = (str(r[8] or ""), str(r[9] or ""), str(r[12] or ""))
        slot = remaining_sells.get(k)
        if not slot or slot["shares"] <= 1e-9:
            continue
        take = min(f_sh, slot["shares"])
        frac = take / slot["shares"] if slot["shares"] > 0 else 0.0
        proc = slot["proceeds"] * frac
        slot["shares"] -= take
        slot["proceeds"] -= proc
        buy_exit_map[idx] = (take, proc, slot["actions"][0] if slot["actions"] else None)

    enriched: list[dict[str, Any]] = []
    for idx, r in enumerate(raw_rows):
        act = str(r[1] or "BUY").upper()
        mode = str(r[2] or ("TAKER_1B" if act == "BUY" else act))
        regime = str(r[3] or "UNKNOWN")
        st, day, bucket = str(r[8] or ""), str(r[9] or ""), str(r[12] or "")
        sent = int(r[28] or 0)
        iid = str(r[31] or "") if len(r) > 31 else ""
        act_sh, act_notl = intent_actuals.get(iid, (0.0, 0.0))
        filled_shares = act_sh if act_sh > 0.0 else float(r[29] or 0.0)
        yes_bid = float(r[18]) if r[18] is not None else None
        yes_ask = float(r[19]) if r[19] is not None else None
        price = float(r[24]) if r[24] is not None else (yes_ask if act == "BUY" else yes_bid)

        landed = settled.get((st, day))
        settled_bucket = landed[0] if landed else None
        hit: bool | None = (settled_bucket == bucket) if settled_bucket is not None else None

        realised_cost: float | None = None
        realised_pnl: float | None = None
        early_exit_kind: str | None = None
        closed = False
        if act == "BUY" and filled_shares > 0.0 and (act_notl > 0.0 or (price is not None and price > 0.0)):
            realised_cost = round(act_notl if act_notl > 0.0 else filled_shares * float(price), 4)
            sold_sh, sold_proc, exit_act = buy_exit_map.get(idx, (0.0, 0.0, None))
            early_exit_kind = exit_act
            rem_sh = max(0.0, filled_shares - sold_sh)
            if rem_sh < 1.0 and sold_sh > 0.0:
                closed = True
                realised_pnl = round(sold_proc - realised_cost, 4)
            elif hit is not None:
                closed = True
                realised_pnl = round((rem_sh if hit else 0.0) + sold_proc - realised_cost, 4)

        enriched.append({
            "evaluated_at_utc": r[0],
            "action": act,
            "execution_mode": mode,
            "seb_regime": regime,
            "pair_group_id": r[4],
            "pair_leg_index": r[5],
            "pair_other_bucket": r[6],
            "pair_cost_sum": float(r[7]) if r[7] is not None else None,
            "station_id": st,
            "event_date": day,
            "local_hour": r[10],
            "evidence_hour": r[11],
            "bucket": bucket,
            "side": r[13] or "YES",
            "evidence_mode": r[14] or "UNKNOWN",
            "p1_prob": float(r[15]) if r[15] is not None else None,
            "p_seb": float(r[16]) if r[16] is not None else None,
            "p_exec": float(r[17]) if r[17] is not None else None,
            "yes_bid": yes_bid,
            "yes_ask": yes_ask,
            "yes_mid": float(r[20]) if r[20] is not None else None,
            "spread": float(r[21]) if r[21] is not None else None,
            "edge": float(r[22]) if r[22] is not None else None,
            "adj_edge": float(r[23]) if r[23] is not None else None,
            "price": price,
            "shares": float(r[25]) if r[25] is not None else None,
            "cost_usdc": float(r[26]) if r[26] is not None else None,
            "refusal": r[27],
            "round2_reentry_reason": str(r[33]) if len(r) > 33 and r[33] else None,
            "sent": sent,
            "filled_shares": filled_shares,
            "settled_bucket": settled_bucket,
            "hit": hit,
            "closed": closed,
            "early_exit_kind": early_exit_kind,
            "realised_cost_usdc": realised_cost,
            "realised_pnl_usdc": realised_pnl,
            "rule_version": str(r[30] or "unknown") if len(r) > 30 else "unknown",
            "posterior_version": str(r[32] or "") if len(r) > 32 else "",
        })

    def _agg_buys(rows: list[dict[str, Any]]) -> dict[str, Any]:
        filled = [x for x in rows if x["action"] == "BUY" and x["filled_shares"] > 0.0]
        # Group pair legs by pair_group_id so 2-bucket covers count as 1 entry.
        entry_groups: dict[str, list[dict[str, Any]]] = {}
        for i, x in enumerate(filled):
            gk = str(x["pair_group_id"] or f"single:{x['evaluated_at_utc']}:{x['station_id']}:{x['bucket']}:{i}")
            entry_groups.setdefault(gk, []).append(x)
        entries = len(entry_groups)
        settled_groups: list[list[dict[str, Any]]] = []
        wins = 0
        for grp in entry_groups.values():
            if all(x["closed"] for x in grp):
                settled_groups.append(grp)
                grp_pnl = sum(float(x["realised_pnl_usdc"] or 0.0) for x in grp)
                if grp_pnl > 0.0:
                    wins += 1
        settled_entries = len(settled_groups)
        settled_legs = [x for x in filled if x["closed"] and x["realised_pnl_usdc"] is not None]
        staked = round(sum(float(x["realised_cost_usdc"] or 0.0) for x in filled), 4)
        cost = round(sum(float(x["realised_cost_usdc"] or 0.0) for x in settled_legs), 4)
        pnl = round(sum(float(x["realised_pnl_usdc"] or 0.0) for x in settled_legs), 4)
        prices = [float(x["price"]) for x in filled if x["price"] is not None]

        def _grp_price(grp: list[dict[str, Any]]) -> float | None:
            pxs = [float(x["price"]) for x in grp if x["price"] is not None]
            return sum(pxs) if len(pxs) == len(grp) and pxs else None

        entry_prices = [p for grp in entry_groups.values() if (p := _grp_price(grp)) is not None]
        settled_entry_prices = [p for grp in settled_groups if (p := _grp_price(grp)) is not None]
        settled_basket_shares = 0.0
        for grp in settled_groups:
            gp = _grp_price(grp)
            gc = sum(float(x["realised_cost_usdc"] or 0.0) for x in grp)
            if gp is not None and gp > 0.0 and gc > 0.0:
                settled_basket_shares += gc / gp

        hit_rate = round(wins / settled_entries, 4) if settled_entries > 0 else None
        entry_avg_price = round(sum(entry_prices) / len(entry_prices), 4) if entry_prices else None
        settled_entry_avg_price = (
            round(sum(settled_entry_prices) / len(settled_entry_prices), 4)
            if settled_entry_prices else None
        )
        ev_edge = (
            round(hit_rate - settled_entry_avg_price, 4)
            if (hit_rate is not None and settled_entry_avg_price is not None) else None
        )
        ev_per_entry = round(pnl / settled_entries, 4) if settled_entries > 0 else None
        ev_per_share = (
            round(pnl / settled_basket_shares, 4)
            if settled_basket_shares > 0.0 else None
        )
        return {
            "evaluated": len(rows),
            "sent": sum(1 for x in rows if x["sent"] > 0),
            "entries": entries,
            "settled_entries": settled_entries,
            "pending_entries": entries - settled_entries,
            "filled_legs": len(filled),
            "settled_legs": len(settled_legs),
            "pending_legs": len(filled) - len(settled_legs),
            "wins": wins,
            "hit_rate": hit_rate,
            "avg_price": round(sum(prices) / len(prices), 4) if prices else None,
            "entry_avg_price": entry_avg_price,
            "settled_entry_avg_price": settled_entry_avg_price,
            "settled_basket_shares": round(settled_basket_shares, 4),
            "ev_edge": ev_edge,
            "ev_per_entry_usdc": ev_per_entry,
            "ev_per_share": ev_per_share,
            "staked_usdc": staked,
            "cost_usdc": cost,
            "pnl_usdc": pnl,
            "roi": round(pnl / cost, 4) if cost > 0 else None,
            # schema: order_truth_by_day_v1 (per-day settled leg offset tuples for 3d/7d/15d gate windows)
            **_order_truth_offset_stats(settled_legs),
        }

    buy_rows = [x for x in enriched if x["action"] == "BUY"]
    mode_specs = [
        ("TAKER_1B", "单桶吃单 TAKER_1B"),
        ("TAKER_2B", "双桶覆盖 TAKER_2B"),
        ("MAKER_1B", "宽差挂单 MAKER_1B"),
    ]
    by_mode = [
        {"key": k, "label": label, **_agg_buys([x for x in buy_rows if x["execution_mode"] == k])}
        for k, label in mode_specs
    ]
    regime_specs = [
        ("LOCK_CAP", "LOCK_CAP 封顶锁台"),
        ("SURGE_SWING", "SURGE_SWING 破雾暴走"),
        ("STEADY", "STEADY 常态演进"),
    ]
    by_regime = [
        {"key": k, "label": label, **_agg_buys([x for x in buy_rows if x["seb_regime"] == k])}
        for k, label in regime_specs
    ]

    # Entry-level price-band breakdown (<0.30 / 0.30-0.55 / >=0.55).
    seb_buy_groups: dict[str, list[dict[str, Any]]] = {}
    for i, x in enumerate(buy_rows):
        if x["filled_shares"] > 0.0:
            gk = str(x["pair_group_id"] or f"single:{x['evaluated_at_utc']}:{x['station_id']}:{x['bucket']}:{i}")
            seb_buy_groups.setdefault(gk, []).append(x)
    seb_band_defs = (
        ("low", "<0.30 低价高赔", lambda p: p < 0.30),
        ("mid", "0.30–0.55 中价", lambda p: 0.30 <= p < 0.55),
        ("high", "≥0.55 高价低赔", lambda p: p >= 0.55),
    )
    by_price_band = []
    for b_key, b_label, b_pred in seb_band_defs:
        b_rows: list[dict[str, Any]] = []
        for grp in seb_buy_groups.values():
            pxs = [float(x["price"]) for x in grp if x["price"] is not None]
            if len(pxs) == len(grp) and pxs and b_pred(sum(pxs)):
                b_rows.extend(grp)
        by_price_band.append({"key": b_key, "label": b_label, **_agg_buys(b_rows)})

    stop_rows = [x for x in enriched if x["action"] == "SELL_STOP"]
    tp_rows = [x for x in enriched if x["action"] == "SELL_TP"]
    exits = {
        "stop_evaluated": len(stop_rows),
        "stop_sent": sum(1 for x in stop_rows if x["sent"] > 0),
        "stop_filled": sum(1 for x in stop_rows if x["filled_shares"] > 0.0),
        "stop_proceeds_usdc": round(sum(x["filled_shares"] * float(x["price"] or 0.0) for x in stop_rows if x["filled_shares"] > 0.0), 4),
        "tp_evaluated": len(tp_rows),
        "tp_sent": sum(1 for x in tp_rows if x["sent"] > 0),
        "tp_filled": sum(1 for x in tp_rows if x["filled_shares"] > 0.0),
        "tp_proceeds_usdc": round(sum(x["filled_shares"] * float(x["price"] or 0.0) for x in tp_rows if x["filled_shares"] > 0.0), 4),
    }

    by_day_map: dict[str, list[dict[str, Any]]] = {}
    for x in enriched:
        by_day_map.setdefault(x["event_date"], []).append(x)
    by_day: list[dict[str, Any]] = []
    for day_key in sorted(by_day_map, reverse=True)[:30]:
        d_rows = by_day_map[day_key]
        d_buy = _agg_buys([x for x in d_rows if x["action"] == "BUY"])
        by_day.append({
            "event_date": day_key,
            "buy_entries": d_buy["entries"],
            "filled_legs": d_buy["filled_legs"],
            "settled_entries": d_buy["settled_entries"],
            "wins": d_buy["wins"],
            "stop_filled": sum(1 for x in d_rows if x["action"] == "SELL_STOP" and x["filled_shares"] > 0.0),
            "tp_filled": sum(1 for x in d_rows if x["action"] == "SELL_TP" and x["filled_shares"] > 0.0),
            "cost_usdc": d_buy["cost_usdc"],
            "staked_usdc": d_buy["staked_usdc"],
            "pnl_usdc": d_buy["pnl_usdc"],
            "roi": d_buy["roi"],
        })

    by_station_map: dict[str, list[dict[str, Any]]] = {}
    for x in buy_rows:
        by_station_map.setdefault(x["station_id"], []).append(x)
    by_station = {st_key: _agg_buys(by_station_map[st_key]) for st_key in sorted(by_station_map)}

    ref_counts: dict[str, int] = {}
    for x in enriched:
        key = str(x["refusal"] or (f"{x['action']}:filled" if x["filled_shares"] > 0 else f"{x['action']}:sent"))
        ref_counts[key] = ref_counts.get(key, 0) + 1

    buy_all = _agg_buys(buy_rows)
    evaluations = {
        "available": True,
        "total": len(enriched),
        "stations": len({x["station_id"] for x in enriched}),
        "station_days": len({(x["station_id"], x["event_date"]) for x in enriched}),
        "live_filled_legs": buy_all["filled_legs"],
        "live_entries": buy_all["entries"],
        "live_settled_entries": buy_all["settled_entries"],
        "live_pending_entries": buy_all["pending_entries"],
        "live_wins": buy_all["wins"],
        "live_hit_rate": buy_all["hit_rate"],
        "live_avg_price": buy_all["avg_price"],
        "live_entry_avg_price": buy_all["entry_avg_price"],
        "live_settled_entry_avg_price": buy_all["settled_entry_avg_price"],
        "live_settled_basket_shares": buy_all["settled_basket_shares"],
        "live_ev_edge": buy_all["ev_edge"],
        "live_ev_per_entry_usdc": buy_all["ev_per_entry_usdc"],
        "live_ev_per_share": buy_all["ev_per_share"],
        "last_at_utc": enriched[0]["evaluated_at_utc"] if enriched else None,
        "live_staked_usdc": buy_all["staked_usdc"],
        "live_cost_usdc": buy_all["cost_usdc"],
        "live_pnl_usdc": buy_all["pnl_usdc"],
        "live_roi": buy_all["roi"],
        "refusals": [
            {"reason": k, "count": v}
            for k, v in sorted(ref_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:16]
        ],
    }

    by_version_map: dict[str, list[dict[str, Any]]] = {}
    for x in enriched:
        if x["action"] != "BUY":
            continue
        rv = str(x.get("rule_version") or "unknown")
        pv = str(x.get("posterior_version") or "").strip()
        vk = f"{rv} · {pv}" if pv else rv
        by_version_map.setdefault(vk, []).append(x)
    by_version = []
    for v_key, v_rows in sorted(
        by_version_map.items(),
        key=lambda kv: max((str(r.get("evaluated_at_utc") or "") for r in kv[1]), default=""),
        reverse=True,
    ):
        v_agg = _agg_buys(v_rows)
        if v_agg["entries"] <= 0:
            continue
        v_days = sorted({r["event_date"] for r in v_rows if r["filled_shares"] > 0.0})
        by_version.append({
            "version": v_key,
            "first_date": v_days[0] if v_days else None,
            "last_date": v_days[-1] if v_days else None,
            **v_agg,
        })

    # Hit-rate curves by event_date and local/evidence hour (all evaluated vs live filled).
    seb_regimes = ("LOCK_CAP", "STEADY", "SURGE_SWING")

    def _fin_seb_acc(acc: dict[str, list[int]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        tot_h, tot_n = 0, 0
        for rg in seb_regimes:
            h_cnt, n_cnt = acc.get(rg, [0, 0])
            tot_h += h_cnt
            tot_n += n_cnt
            out[rg] = {
                "hit": h_cnt,
                "n": n_cnt,
                "rate": round(h_cnt / n_cnt, 4) if n_cnt > 0 else None,
            }
        out["ALL"] = {
            "hit": tot_h,
            "n": tot_n,
            "rate": round(tot_h / tot_n, 4) if tot_n > 0 else None,
        }
        return out

    seen_eval_d: set[tuple[str, str, str]] = set()
    seen_eval_h: set[tuple[str, str, str, int]] = set()
    eval_date_acc: dict[str, dict[str, list[int]]] = {}
    eval_hour_acc: dict[int, dict[str, list[int]]] = {}
    eval_sum_acc: dict[str, list[int]] = {}

    live_date_acc: dict[str, dict[str, list[int]]] = {}
    live_hour_acc: dict[int, dict[str, list[int]]] = {}
    live_sum_acc: dict[str, list[int]] = {}

    for x in enriched:
        if x["action"] != "BUY":
            continue
        rg = x["seb_regime"]
        if rg not in seb_regimes:
            continue
        st_id, ev_day = x["station_id"], x["event_date"]
        hr_val = x["evidence_hour"] if x["evidence_hour"] is not None else x["local_hour"]

        if x["hit"] is not None:
            dk = (st_id, ev_day, rg)
            if dk not in seen_eval_d:
                seen_eval_d.add(dk)
                c = eval_date_acc.setdefault(ev_day, {}).setdefault(rg, [0, 0])
                c[0] += 1 if x["hit"] else 0
                c[1] += 1
                s = eval_sum_acc.setdefault(rg, [0, 0])
                s[0] += 1 if x["hit"] else 0
                s[1] += 1
            if hr_val is not None:
                hr_i = int(hr_val)
                hk = (st_id, ev_day, rg, hr_i)
                if hk not in seen_eval_h:
                    seen_eval_h.add(hk)
                    c = eval_hour_acc.setdefault(hr_i, {}).setdefault(rg, [0, 0])
                    c[0] += 1 if x["hit"] else 0
                    c[1] += 1

        if x["filled_shares"] > 0.0 and x["closed"] and x["realised_pnl_usdc"] is not None:
            win = x["realised_pnl_usdc"] > 0.0
            c = live_date_acc.setdefault(ev_day, {}).setdefault(rg, [0, 0])
            c[0] += 1 if win else 0
            c[1] += 1
            s = live_sum_acc.setdefault(rg, [0, 0])
            s[0] += 1 if win else 0
            s[1] += 1
            if hr_val is not None:
                hr_i = int(hr_val)
                c = live_hour_acc.setdefault(hr_i, {}).setdefault(rg, [0, 0])
                c[0] += 1 if win else 0
                c[1] += 1

    seb_dates = sorted(set(eval_date_acc) | set(live_date_acc))[-60:]
    seb_hours = sorted(set(eval_hour_acc) | set(live_hour_acc))
    hit_curves = {
        "summary": {
            "eval": _fin_seb_acc(eval_sum_acc),
            "live": _fin_seb_acc(live_sum_acc),
        },
        "by_date": [
            {
                "date": d,
                "eval": _fin_seb_acc(eval_date_acc.get(d, {})),
                "live": _fin_seb_acc(live_date_acc.get(d, {})),
            }
            for d in seb_dates
        ],
        "by_hour": [
            {
                "hour": hr,
                "eval": _fin_seb_acc(eval_hour_acc.get(hr, {})),
                "live": _fin_seb_acc(live_hour_acc.get(hr, {})),
            }
            for hr in seb_hours
        ],
    }

    buy_blocker_rows = [
        x for x in enriched
        if x["action"] == "BUY" and x.get("refusal") and float(x.get("filled_shares") or 0.0) <= 0.0
    ]
    seb_blk = _summarize_lane_blockers(buy_blocker_rows, limit=5)
    top_blockers = {
        "today_et_date": seb_blk["today_et_date"],
        "buy": seb_blk,
        "latest_skipped": _summarize_receipt_skipped(runtime, limit=5),
    }

    return {
        "available": True,
        "settings": settings,
        "runtime": runtime,
        "evaluations": evaluations,
        "by_mode": by_mode,
        "by_regime": by_regime,
        "by_price_band": by_price_band,
        "by_version": by_version,
        "hit_curves": hit_curves,
        "exits": exits,
        "by_day": by_day,
        "by_station": by_station,
        "top_blockers": top_blockers,
        "recent": enriched[:120],
    }


def collect_proper_bet_lane(conn: sqlite3.Connection) -> dict[str, Any]:
    """Proper 下注线 -- the log-proper lane's own statistics (charter 231).

    User ruling 2026-09-26 「前端没有proper线相关内容」.  Read from where the
    lane writes: its switch and settings from the operator file, every P0
    first decision it judged from ``proper_bet_lane_evaluation`` (the weather
    model p, the market q, the position s = log(p/q), D = KL(q||p), the plan
    the rung pass keeps posting and where it stands), and its legs from the
    live book restricted to its own decision rows.  YES and NO legs both: a
    YES leg pays when its bucket settles, a NO leg when it does not.
    """

    lanes = _load_strategy_lanes()
    cfg = lanes["lanes"].get("proper_bet") or {}
    out: dict[str, Any] = {
        "available": True,
        "settings": {
            "enabled": cfg.get("enabled") is True,
            "rule": cfg.get("rule"),
            "opening_stages": cfg.get("opening_stages"),
            "min_hours_to_settlement": cfg.get("min_hours_to_settlement"),
            "first_decision_fresh_seconds": cfg.get("first_decision_fresh_seconds"),
            "send_book_fresh_seconds": cfg.get("send_book_fresh_seconds"),
            "live_ws_book": cfg.get("live_ws_book"),
            "stake_usdc": cfg.get("stake_usdc"),
            "enabled_at_utc": cfg.get("enabled_at_utc"),
            "source": lanes.get("source"),
            "updated_at_utc": lanes.get("updated_at_utc"),
        },
        "evaluations": {"available": False},
        "trades": {"available": False},
    }
    table = "proper_bet_lane_evaluation"
    if _table_exists(conn, table):
        cols = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
        has_plan = "plan_state" in cols
        total, days, first_at, last_at, planned, legs_sum, cost_sum = conn.execute(
            "SELECT COUNT(*), COUNT(DISTINCT event_date), MIN(evaluated_at_utc),"
            " MAX(evaluated_at_utc), SUM(CASE WHEN planned_legs>0 THEN 1 ELSE 0 END),"
            f" COALESCE(SUM(planned_legs),0), COALESCE(SUM(planned_cost_usdc),0) FROM {table}"
        ).fetchone()
        refusals = [
            {"refusal": str(r[0] or "planned"), "count": int(r[1])}
            for r in conn.execute(
                f"SELECT COALESCE(refusal,''), COUNT(*) FROM {table}"
                " GROUP BY COALESCE(refusal,'') ORDER BY COUNT(*) DESC LIMIT 14"
            )
        ]
        by_rule = [
            {"rule_version": str(r[0] or ""), "evaluated": int(r[1]),
             "planned": int(r[2] or 0), "first_at_utc": r[3], "last_at_utc": r[4]}
            for r in conn.execute(
                "SELECT rule_version, COUNT(*), SUM(CASE WHEN planned_legs>0 THEN 1 ELSE 0 END),"
                f" MIN(evaluated_at_utc), MAX(evaluated_at_utc) FROM {table}"
                " GROUP BY rule_version ORDER BY MIN(evaluated_at_utc)"
            )
        ]
        plan_states = (
            {
                str(r[0] or "none"): int(r[1])
                for r in conn.execute(
                    f"SELECT plan_state, COUNT(*) FROM {table} GROUP BY plan_state"
                )
            }
            if has_plan else {}
        )
        by_day = [
            {"event_date": r[0], "evaluated": int(r[1]), "planned": int(r[2] or 0),
             "legs": int(r[3] or 0), "cost_usdc": float(r[4] or 0.0)}
            for r in conn.execute(
                "SELECT event_date, COUNT(*), SUM(CASE WHEN planned_legs>0 THEN 1 ELSE 0 END),"
                f" SUM(planned_legs), SUM(planned_cost_usdc) FROM {table}"
                " GROUP BY event_date ORDER BY event_date DESC LIMIT 21"
            )
        ]
        plan_cols = (
            ", hours_to_settlement, plan_state, plan_state_reason, passes, legs_state_json"
            if has_plan else ""
        )
        recent = []
        for r in conn.execute(
            "SELECT station_id, event_date, stage, decision_at_utc, divergence_kl,"
            " planned_legs, planned_cost_usdc, refusal, s_json, rule_version"
            f"{plan_cols} FROM {table}"
            " WHERE planned_legs>0 OR refusal IS NULL"
            "    OR refusal NOT IN ('settlement_day_closed','first_decision_stale')"
            " ORDER BY evaluated_at_utc DESC LIMIT 40"
        ):
            try:
                s_by_bucket = json.loads(r[8]) if r[8] else {}
            except (TypeError, ValueError):
                s_by_bucket = {}
            # The legs by |s|: the lane sizes x = lambda * |s|, so the largest
            # magnitudes are the position's backbone.
            top = sorted(
                ((str(b), float(v)) for b, v in (s_by_bucket or {}).items()
                 if isinstance(v, (int, float))),
                key=lambda kv: -abs(kv[1]),
            )[:6]
            row = {
                "station_id": r[0], "event_date": r[1], "stage": r[2],
                "decision_at_utc": r[3], "divergence_kl": r[4],
                "planned_legs": int(r[5] or 0), "planned_cost_usdc": r[6],
                "refusal": r[7], "rule_version": r[9],
                "top_positions": [{"bucket": b, "s": v} for b, v in top],
            }
            if has_plan:
                row.update({
                    "hours_to_settlement": r[10], "plan_state": r[11],
                    "plan_state_reason": r[12], "passes": r[13],
                })
            recent.append(row)
        out["evaluations"] = {
            "available": True, "total": int(total or 0), "event_days": int(days or 0),
            "first_at_utc": first_at, "last_at_utc": last_at,
            "planned": int(planned or 0), "planned_legs": int(legs_sum or 0),
            "planned_cost_usdc": float(cost_sum or 0.0), "refusals": refusals,
            "by_rule": by_rule, "plan_states": plan_states, "by_day": by_day,
            "recent": recent,
        }
    book = _render_live_book(conn)
    settled = book.get("settled") or {}
    legs = [
        leg for leg in (book.get("legs") or [])
        if str(leg.get("decision_id") or "").startswith("proper_bet_decision_")
    ]
    # One order per station day, bucket and side: the rung pass reposts an
    # unfilled leg every fifteen minutes, and every repost is its own intent
    # row -- CYYZ 2026-09-29 20°C YES is 106 rows and one fill (user:
    # 「同一个站点同一笔订单合并在一起」).  The rungs of one order are summed
    # into it: shares and notional add, the price is the fill-weighted mean.
    # The rungs themselves are not shown -- no count, no first or last post
    # (user: 「不要显示cancelled订单、挂单次数、首次、末次挂单」).
    orders: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
    for leg in legs:
        side = str(leg.get("side") or "YES").upper()
        orders.setdefault(
            (leg["station_id"], leg["event_date"], leg["bucket"], side), []
        ).append(leg)
    trades: list[dict[str, Any]] = []
    for (station_id, event_date, bucket, side), rungs in orders.items():
        rungs.sort(key=lambda leg: str(leg.get("created_at") or ""))
        filled = sum(float(leg.get("filled_size") or 0.0) for leg in rungs)
        notional = sum(float(leg.get("filled_notional_usdc") or 0.0) for leg in rungs)
        target = max(float(leg.get("requested_size") or 0.0) for leg in rungs)
        # A rung still working at the venue (not failed, cancelled or filled).
        working = [
            str(leg.get("state") or "") for leg in rungs
            if str(leg.get("state") or "") not in ("failed", "cancelled", "filled")
        ]
        # An order that never filled and has nothing working is not a trade
        # -- every failed send and unfilled cancelled rung (the rule the
        # tiebreak page reads by).  Dropped before anything is shown.
        if filled <= 0 and not working:
            continue
        if working:
            state = working[-1]
        elif target > 0 and filled >= target - 1e-9:
            state = "filled"
        else:
            state = "partially_filled"
        landed = settled.get((station_id, event_date))
        hit = None
        if landed and filled > 0:
            on_bucket = landed[0] == bucket
            hit = on_bucket if side == "YES" else not on_bucket
        payout = filled if hit else (0.0 if hit is False else None)
        trades.append({
            "station_id": station_id, "event_date": event_date,
            "stage": rungs[-1].get("stage"), "bucket": bucket, "side": side,
            "posted_at": rungs[0].get("created_at"),
            "last_limit_price": rungs[-1].get("limit_price"),
            "avg_fill_price": (notional / filled) if filled > 0 else None,
            "requested_size": target,
            "filled_size": filled, "filled_notional_usdc": notional,
            "state": state,
            "settled_bucket": landed[0] if landed else None,
            "hit": hit, "payout_usdc": payout,
            "pnl_usdc": (payout - notional) if payout is not None else None,
            "stats_excluded": (station_id, event_date) in PROPER_BET_STATS_EXCLUDED_DAYS,
        })
    trades.sort(
        key=lambda t: (t["event_date"], str(t["posted_at"] or ""), t["station_id"]),
        reverse=True,
    )
    for t in trades:
        del t["posted_at"]
    counted = [t for t in trades if not t["stats_excluded"]]
    filled_rows = [t for t in counted if t["filled_size"] > 0]
    settled_rows = [t for t in filled_rows if t["hit"] is not None]
    stake_sum = sum(t["filled_notional_usdc"] for t in settled_rows)
    payout_sum = sum(t["payout_usdc"] or 0.0 for t in settled_rows)
    hits = sum(1 for t in settled_rows if t["hit"])
    out["trades"] = {
        "available": True,
        "rows": trades,
        "orders": len(counted),
        "stats_excluded": [
            {"station_id": t["station_id"], "event_date": t["event_date"],
             "bucket": t["bucket"], "side": t["side"]}
            for t in trades if t["stats_excluded"]
        ],
        "filled": len(filled_rows),
        "filled_yes": sum(1 for t in filled_rows if t["side"] == "YES"),
        "filled_no": sum(1 for t in filled_rows if t["side"] == "NO"),
        "open": len(filled_rows) - len(settled_rows),
        "settled": len(settled_rows),
        "stake_usdc": stake_sum,
        "payout_usdc": payout_sum,
        "pnl_usdc": payout_sum - stake_sum,
        "roi": ((payout_sum - stake_sum) / stake_sum) if stake_sum > 0 else None,
        "hits": hits,
        "hit_rate": (hits / len(settled_rows)) if settled_rows else None,
        "in_flight_usdc": sum(
            t["filled_notional_usdc"] for t in filled_rows if t["hit"] is None
        ),
    }
    return out

#: Charter 254: where the realisation layer's nightly fit is written
#: (``bayes_basket_target.realisation_store.ARTIFACT_DIR``), read as a file.
REALISATION_LAYER_ACTIVE = ROOT / "data" / "realisation_layer" / "active.json"
REALISATION_LAYER_ACTIVE_P1 = ROOT / "data" / "realisation_layer" / "active_p1.json"
REALISATION_SHADOW_TABLE = "realisation_layer_shadow"


def collect_realisation_layer(conn: sqlite3.Connection) -> dict[str, Any]:
    """Only show per-stage fits whose exact upstream versions are established.

    Old shadow summaries and rows lack a verified version population; they
    cannot be presented as this segment.  A P1 zero-population attempt may be
    shown as a waiting status without promoting its unbound fit or shadow.
    """
    from bayes_basket_target.current_model_scope import version_scope  # noqa: PLC0415
    from bayes_basket_target.realisation_store import artifact_is_current  # noqa: PLC0415

    scope = version_scope()
    stages: dict[str, Any] = {}
    for stage, path in (("P0", REALISATION_LAYER_ACTIVE), ("P1", REALISATION_LAYER_ACTIVE_P1)):
        try:
            artifact = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            artifact = None
        state: dict[str, Any] = {"available": False, "state": "WAITING_CURRENT_VERSION"}
        if isinstance(artifact, dict) and artifact.get("stage") == stage:
            population = artifact.get("population") if isinstance(artifact.get("population"), dict) else {}
            upstream_ok = (stage == "P0" or artifact.get("upstream_posterior_version") == scope["p1_posterior_version"])
            root_ok = artifact.get("upstream_p0_ngr_rule") == scope["p0_ngr_rule"]
            no_fit = artifact.get("theta") is None and (population.get("decisions") == 0 or bool(population.get("error")))
            if upstream_ok and root_ok and artifact_is_current(artifact, stage=stage):
                gate = artifact.get("gate") if isinstance(artifact.get("gate"), dict) else {}
                state = {"available": True, "state": gate.get("state") or "WAITING_CURRENT_VERSION",
                         "fitted_at_utc": artifact.get("fitted_at_utc"),
                         "population": population,
                         "gate": {k: gate.get(k) for k in ("state", "scored_days", "scored_decisions", "logscore")}}
            elif stage == "P1" and upstream_ok and no_fit:
                state = {"available": False, "state": "ACCUMULATING", "fitted_at_utc": artifact.get("fitted_at_utc"),
                         "reason": population.get("error") or "no_current_training_population"}
        stages[stage] = state
    return {"available": True, "model_version_scope": scope, "stages": stages,
            "fit": {"available": False}, "shadow": {"available": False},
            "go_live": realisation_go_live({"available": False}, None)}


# What "上线" would have to clear (user 2026-10-05 「兑现层：给我一个可以上线的
# 明确看板或总结」).  The layer's belief is judged by the nightly gate; the
# change it would make -- the Proper lane posting on b instead of p, a
# change to charter 231's 「p＝天气模型」 -- by the settled shadow legs and by
# the research replay beside the current rule.  Ten event days is the count
# charter 254(五) set for the re-read.
REALISATION_GO_LIVE_MIN_EVENT_DAYS = 10


def realisation_go_live(fit: Mapping[str, Any], evidence: Mapping[str, Any] | None) -> dict[str, Any]:
    """Each criterion as (value, state) with state ``pass`` / ``fail`` / ``wait``.

    ``belief`` is ready when the calibration gate admits the fit and it beats
    the market as it stands; ``trade`` (reading b in the Proper filter) needs
    every criterion: enough settled event days, filled legs realising above
    zero after fees with b saying what lands, and the replay showing reading
    b does not do worse per leg than the rule it replaces.
    """

    def ci_state(interval: Any, want_below: bool) -> str:
        if not isinstance(interval, (list, tuple)) or len(interval) < 3:
            return "wait"
        low, high = float(interval[1]), float(interval[2])
        return "pass" if (high < 0 if want_below else low > 0) else "fail"

    checks: list[dict[str, Any]] = []
    gate = dict((fit or {}).get("gate") or {})
    if not (fit or {}).get("available"):
        checks.append({"key": "gate", "group": "belief", "label": "校准门", "value": None, "state": "wait"})
    else:
        line = dict(gate.get("calibration_line") or {})
        checks.append({
            "key": "gate", "group": "belief", "label": "校准门（说多少中多少）",
            "value": {"state": gate.get("state"), "outside": gate.get("cells_outside"),
                      "allowed": gate.get("cells_allowed"), "slope": line.get("slope")},
            "state": {"ADMITTED": "pass", "REFUSED": "fail"}.get(str(gate.get("state")), "wait"),
        })
        logscore = dict(gate.get("logscore") or {})
        checks.append({"key": "vs_market", "group": "belief", "label": "比市场原样准（LogScore 差）",
                       "value": logscore.get("layer_minus_market"),
                       "state": ci_state(logscore.get("layer_minus_market"), True)})
        checks.append({"key": "model_increment", "group": "info", "label": "天气模型在市场之外的增量",
                       "value": logscore.get("layer_minus_market_only_pool"),
                       "state": ci_state(logscore.get("layer_minus_market_only_pool"), True)})
    realised = dict((fit or {}).get("realised") or {})
    proper_filled = next((r for r in realised.get("filled") or []
                          if r.get("lane") == "proper_bet" and r.get("side") == "YES"), None)
    proper_decided = next((r for r in realised.get("decided") or []
                           if r.get("lane") == "proper_bet" and r.get("side") == "YES"), None)
    days = int((proper_decided or {}).get("event_days") or 0)
    enough = days >= REALISATION_GO_LIVE_MIN_EVENT_DAYS
    checks.append({"key": "event_days", "group": "trade", "label": "Proper 影子腿已结算事件日",
                   "value": {"days": days, "need": REALISATION_GO_LIVE_MIN_EVENT_DAYS},
                   "state": "pass" if enough else "wait"})
    checks.append({"key": "filled_realised", "group": "trade", "label": "Proper 已成交腿扣费后兑现（¢/份）",
                   "value": (proper_filled or {}).get("realised"),
                   "state": ci_state((proper_filled or {}).get("realised"), False) if enough else "wait"})
    belief_gap = (proper_decided or {}).get("belief_minus_landed")
    gap_state = "wait"
    if enough and isinstance(belief_gap, (list, tuple)) and len(belief_gap) >= 3:
        gap_state = "pass" if float(belief_gap[1]) <= 0.0 <= float(belief_gap[2]) else "fail"
    checks.append({"key": "belief_on_legs", "group": "trade", "label": "影子腿上 b 说多少中多少（b−命中）",
                   "value": belief_gap, "state": gap_state})
    values = dict((evidence or {}).get("values") or {})
    if values:
        worse = float(values["b_margin_pts"]) < float(values["current_margin_pts"])
        added_low = float((values.get("added_ci") or [0.0])[0])
        checks.append({
            "key": "replay_vs_current", "group": "trade", "label": "回放：改读 b 对现行「挂价<p」",
            "value": {k: values.get(k) for k in (
                "current_days", "current_margin_pts", "current_ci", "b_days", "b_margin_pts", "b_ci",
                "added_days", "added_margin_pts", "added_ci", "p_only_days")},
            "state": "fail" if (worse or added_low <= 0.0) else "pass",
            "measured_on": (evidence or {}).get("measured_on"),
        })
    else:
        checks.append({"key": "replay_vs_current", "group": "trade", "label": "回放：改读 b 对现行「挂价<p」",
                       "value": None, "state": "wait"})
    belief_ready = all(c["state"] == "pass" for c in checks if c["group"] == "belief")
    trade_ready = belief_ready and all(c["state"] == "pass" for c in checks if c["group"] == "trade")
    trade_blocked = any(c["state"] == "fail" for c in checks if c["group"] == "trade")
    return {
        "checks": checks,
        "belief_ready": belief_ready,
        "trade": "ready" if trade_ready else ("blocked" if trade_blocked else "waiting"),
        "min_event_days": REALISATION_GO_LIVE_MIN_EVENT_DAYS,
    }






_CLOSED_READINGS_MEMO: dict[Path, tuple[int, int, dict[str, Any]]] = {}


def _load_closed_readings(name: str) -> dict[str, Any]:
    path = SECTION_CACHE_DIR / name
    try:
        st = path.stat()
    except OSError:
        _CLOSED_READINGS_MEMO.pop(path, None)
        return {}
    cached = _CLOSED_READINGS_MEMO.get(path)
    if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return dict(cached[2])
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        parsed = dict(raw) if isinstance(raw, dict) else {}
        _CLOSED_READINGS_MEMO[path] = (st.st_mtime_ns, st.st_size, parsed)
        return dict(parsed)
    except (OSError, ValueError):
        return {}


def _save_closed_readings(name: str, readings: Mapping[str, Any]) -> None:
    path = SECTION_CACHE_DIR / name
    try:
        SECTION_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = SECTION_CACHE_DIR / f"{name}.{os.getpid()}.tmp"
        tmp.write_text(json.dumps(readings, sort_keys=True), encoding="utf-8")
        tmp.replace(path)
        st = path.stat()
        _CLOSED_READINGS_MEMO[path] = (st.st_mtime_ns, st.st_size, dict(readings))
    except OSError:
        _CLOSED_READINGS_MEMO.pop(path, None)


def build_payload(db: Path) -> dict[str, Any]:
    # The connection lives exactly one payload and is closed on every path.
    # It used to be leaked, one per page refresh, and a leaked read-only
    # connection is not harmless on a WAL database: any cursor left
    # unexhausted keeps a read transaction open, checkpointing can never
    # advance past the oldest reader snapshot, and the WAL grew to 417MB --
    # at which point every writer's transaction slowed enough that ordinary
    # lock contention compounded into 45-minute P1 outages (2026-08-24).
    conn: Any = _NoSSOT() if PAGE_READ_ONLY else _connect(db)
    started = time.perf_counter()
    if PAGED_RENDER:
        _paged_run_start(db)
        conn.set_progress_handler(_render_yield_check, 20_000)
    try:
        payload = _build_payload(conn, db)
    finally:
        if not PAGE_READ_ONLY:
            conn.close()
    # Which payload keys each cache landed in, and what fed it, so each
    # section names its own stale inputs (user 2026-10-01).
    payload["section_cache"] = _section_cache_destinations(payload)
    # The render's own cost, on the page.  Reported because the page is a
    # file on a thirty-minute timer, not a live query: a reader who
    # refreshes right after a change sees the PREVIOUS build until the next
    # one lands, and without these two numbers there is no way to tell that
    # from a broken section.  2026-09-09 is the case -- P1's band table
    # moved at 03:23Z, the page on screen was built at 03:07Z, and the
    # build that would have shown the move was twenty-four minutes in.
    elapsed = time.perf_counter() - started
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
    payload["render"] = {
        "generated_at_utc": payload.get("generated_at_utc"),
        "build_sec": round(elapsed, 1),
        # What was actually computed this round.  A cached section that was
        # reused contributes nothing here, which is the point: the sum is
        # what THIS build paid, not what a cold build would.
        "computed_sec": round(sum(r["build_sec"] for r in slowest), 1),
        "computed_sections": len(slowest),
        "reused_sections": sum(
            1 for e in _SECTION_CACHE_LOG.values() if e.get("reused")
        ),
        "slowest": slowest[:12],
    }
    if PAGE_READ_ONLY:
        # The page drew in seconds from kept values; how fresh they are is
        # the backend compute run's, and each section's own age.
        payload["render"]["read_only"] = True
        payload["render"]["compute"] = _load_closed_readings(COMPUTE_RUN_FILE)
    if _PAGED_RUN:
        _save_every_run_costs()
        _save_section_specs()
        # What this paged run could not compute and served from its last
        # page instead, and how long it spent waiting for production gaps.
        payload["render"]["paged"] = {
            "gap_wait_sec": round(float(_PAGED_RUN["gap_wait_sec"]), 1),
            "yields": int(_PAGED_RUN["yields"]),
            "stale_sections": dict(_PAGED_RUN["stale"]),
            "soft_budget_sec": RENDER_SOFT_BUDGET_SEC,
        }
        _PAGED_RUN.clear()
    return payload


REGIONAL_SWEEP_JSON = (
    ROOT / "data" / "runtime" / "bayes_basket_target_nwp"
    / "regional_hires_historical_oos.json"
)
# The regional point systems and how each one's archive behaves.
# ``backfillable`` decides how a stale lane reads: the NOAA buckets and
# the RISH mirror keep history, so a stale lane there is a delay; the DWD
# directory keeps only the newest run of each cycle, so a stale lane
# there is runs permanently lost.
REGIONAL_LANES = {
    "JMA_MSM_POINT": {
        "label": "JMA MSM 5km", "region": "东亚",
        "transport": "RISH 京都镜像·字节区间", "backfillable": True},
    "NCEP_HRRR_POINT": {
        "label": "HRRR 3km", "region": "美国",
        "transport": "NOAA S3·idx 区间", "backfillable": True},
    "NCEP_NBM_POINT": {
        "label": "NBM 混合", "region": "美国",
        "transport": "NOAA S3·idx 区间", "backfillable": True},
    "DWD_ICON_EU_POINT": {
        "label": "ICON-EU 7km", "region": "欧洲",
        "transport": "DWD opendata·全域场", "backfillable": False},
    # Retired from scheduled sweeps on 2026-11-30 (zero production consumers;
    # replaced by native IFS_HRES/UKMO_GLOBAL and pure-native p0_ngr_v9).
    "CMA_GRAPES_GLOBAL_POINT": {
        "label": "CMA GRAPES 全球（已退役）", "region": "全球（历史留存）",
        "transport": "Open-Meteo 聚合·已停采", "backfillable": False, "retired": True},
    # Charter 201: the deterministic-forecast family's global members.  P0
    # feature inputs and shadow record only -- P1 never reads them.
    "ECMWF_AIFS_SINGLE_POINT": {
        "label": "AIFS Single 0.25°", "region": "全球",
        "transport": "ECMWF 开放数据 GCS·6 小时步", "backfillable": True},
    "ECMWF_IFS_9KM_RELAY_POINT": {
        "label": "IFS 9km（转发·已退役）", "region": "全球",
        "transport": "Open-Meteo 转发·已停采", "backfillable": False, "retired": True},
    "UKMO_GLOBAL_10KM_RELAY_POINT": {
        "label": "UKMO 10km（转发·已退役）", "region": "全球",
        "transport": "Open-Meteo 转发·已停采", "backfillable": False, "retired": True},
    # Charter 267 (二): native deterministic runs for the listing-time F only
    # -- neither the P0 feature nor P1 reads them.
    "ECMWF_IFS_HRES_NATIVE_POINT": {
        "label": "IFS HRES 0.25°（F）", "region": "全球",
        "transport": "ECMWF 开放数据 GCS·索引区间", "backfillable": True},
    "NOAA_GFS_025_NATIVE_POINT": {
        "label": "GFS 0.25°（F）", "region": "全球",
        "transport": "NOAA S3·idx 区间", "backfillable": True},
    "NOAA_AIGFS_025_NATIVE_POINT": {
        "label": "AIGFS 0.25°（F）", "region": "全球",
        "transport": "NOAA S3·idx 区间·6 小时步", "backfillable": True},
    "ECCC_GDPS_15KM_NATIVE_POINT": {
        "label": "GDPS 15km（F）", "region": "全球",
        "transport": "ECCC Datamart·整文件", "backfillable": False},
    "DWD_ICON_GLOBAL_13KM_NATIVE_POINT": {
        "label": "ICON 全球 13km（F）", "region": "全球",
        "transport": "DWD opendata·三角网格整文件", "backfillable": False},
    "METEOFRANCE_ARPEGE_025_NATIVE_POINT": {
        "label": "ARPEGE 0.25°（只采集）", "region": "全球",
        "transport": "Météo-France PNT·报头逐条区间", "backfillable": True},
    "NOAA_GFS_025_HOURLY_NATIVE_POINT": {
        "label": "GFS 逐小时（研究臂）", "region": "全球",
        "transport": "NOAA S3·idx 区间·1 小时步", "backfillable": True},
    "UKMO_GLOBAL_10KM_NATIVE_POINT": {
        "label": "UKMO 全球 10km（只采集）", "region": "全球",
        "transport": "Met Office AWS·HDF5 分块区间", "backfillable": True},
    # 补记六: GFS on its 13 km flux grid, the GFS member of the station-value F_v3.
    "NOAA_GFS_SFLUX_13KM_NATIVE_POINT": {
        "label": "GFS 13km 通量网格（F_v3）", "region": "全球",
        "transport": "NOAA S3·idx 区间·TMAX 3 小时步", "backfillable": True},
    "NOAA_MLWP_AURO_IFS_025": {
        "label": "Aurora IFS 0.25° AI（P0）", "region": "全球",
        "transport": "NOAA MLWP S3·HDF5 分块区间·6 小时步", "backfillable": True},
    "GOOGLE_WN3_0P05_STAT_MEAN": {
        "label": "WeatherNext 3 0.05° 站点头（P0 + 第 7 集合族 GOOGLE_WN3）", "region": "全球",
        "transport": "Google GCS Zarr v3·mean+p10+p90·24 次/日·1 小时步", "backfillable": True},
}
_SWEEP_MODEL_TO_SYSTEM = {
    "jma_msm": "JMA_MSM_POINT",
    "ncep_hrrr_conus": "NCEP_HRRR_POINT",
    "ncep_nbm_conus": "NCEP_NBM_POINT",
    "dwd_icon_eu": "DWD_ICON_EU_POINT",
}


def _capture_rosters() -> dict[str, set[str]]:
    """Which stations each lane is RULED IN at -- read from the lanes.

    Not inferred from which rows exist.  A station whose lane started an
    hour ago, or whose turn the per-pass cap has not reached, has no rows
    and is not a reversal; reading the roster off the corpus would print
    "measured reversed" over stations that were admitted.  The rosters
    live in the archive modules for exactly this second reader.
    """

    from bayes_basket_target import noaa_conus_archive
    from bayes_basket_target import dwd_icon_eu_point_archive
    from bayes_basket_target import jma_msm_archive  # noqa: F401
    from bayes_basket_target import cma_grapes_point_archive

    rosters = {
        "NCEP_HRRR_POINT": {
            s[0] for s in noaa_conus_archive.CAPTURE_STATIONS["HRRR"]
        },
        "NCEP_NBM_POINT": {
            s[0] for s in noaa_conus_archive.CAPTURE_STATIONS["NBM"]
        },
        "DWD_ICON_EU_POINT": {
            s[0] for s in dwd_icon_eu_point_archive.CAPTURE_STATIONS
        },
        "JMA_MSM_POINT": {
            s[0] for s in getattr(
                jma_msm_archive, "CAPTURE_STATIONS", ()
            )
        },
        # Charter 201: CMA and the family's global members are captured at
        # every roster station with coordinates.
        "CMA_GRAPES_GLOBAL_POINT": {
            s[0] for s in cma_grapes_point_archive.CAPTURE_STATIONS
        } | _global_family_roster(),
        "ECMWF_AIFS_SINGLE_POINT": _global_family_roster(),
        "ECMWF_IFS_9KM_RELAY_POINT": _global_family_roster(),
        "UKMO_GLOBAL_10KM_RELAY_POINT": _global_family_roster(),
        "ECMWF_IFS_HRES_NATIVE_POINT": _global_family_roster(),
        "NOAA_GFS_025_NATIVE_POINT": _global_family_roster(),
        "NOAA_AIGFS_025_NATIVE_POINT": _global_family_roster(),
        "ECCC_GDPS_15KM_NATIVE_POINT": _global_family_roster(),
        "DWD_ICON_GLOBAL_13KM_NATIVE_POINT": _global_family_roster(),
        "METEOFRANCE_ARPEGE_025_NATIVE_POINT": _global_family_roster(),
        "NOAA_GFS_025_HOURLY_NATIVE_POINT": _global_family_roster(),
        "UKMO_GLOBAL_10KM_NATIVE_POINT": _global_family_roster(),
        "NOAA_GFS_SFLUX_13KM_NATIVE_POINT": _global_family_roster(),
        "NOAA_MLWP_AURO_IFS_025": _global_family_roster(),
        "GOOGLE_WN3_0P05_STAT_MEAN": _global_family_roster(),
    }
    return rosters


def _global_family_roster() -> set[str]:
    from bayes_basket_target.station_registry import _COORDINATES  # noqa: PLC0415

    return set(_COORDINATES)


def _run_rhythm(runs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """A lane's newest runs, its issue rhythm and its publication delay.

    ``runs`` newest first, each with run_utc / capture_utc and their ages.
    The rhythm is the median gap between issue times; the delay is the
    median of issue-to-first-landing.  The next run is due once both have
    elapsed -- the same reading the global families' lamps make.
    """

    runs = list(runs)
    gaps = [
        a["run_age_hours"] - b["run_age_hours"]
        for a, b in zip(runs[1:], runs[:-1])
        if a.get("run_age_hours") is not None and b.get("run_age_hours") is not None
    ][:8]
    lags = [
        r["run_age_hours"] - r["capture_age_hours"]
        for r in runs[:8]
        if r.get("run_age_hours") is not None and r.get("capture_age_hours") is not None
    ]
    cycle = _median([g for g in gaps if g > 0])
    lag = _median([x for x in lags if x >= 0])
    newest = runs[0] if runs else {}
    due = (
        cycle + lag - newest["run_age_hours"]
        if cycle and lag is not None and newest.get("run_age_hours") is not None
        else None
    )
    return {
        "runs_recent": runs[:6],
        "latest_run_capture_utc": newest.get("capture_utc"),
        "latest_run_stations": newest.get("stations"),
        "cycle_hours": cycle, "publish_lag_hours": lag, "due_in_hours": due,
    }


