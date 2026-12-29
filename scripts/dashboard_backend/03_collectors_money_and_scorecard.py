from __future__ import annotations

def _live_station_day_money(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """The station-day money of the live listing, one row per station-day
    and one per day: what the buys cost, what the settled bucket pays, what
    the sells brought in, and the two verdict words the station line wears.

    Until 2026-09-23 the browser re-derived every one of these leg by leg
    from ``rows`` -- a second copy of the money rule beside the live book's,
    the shape that let the 09-18 sell-leg miss be fixed on one side and not
    the other.  The rule, once, here: a basket every leg of which the
    station bar refused is left out (it never reached the exchange); a
    filled buy costs what the exchange reported filling (its ask notional
    when no reconciliation stands) and holds that many shares; the settled
    bucket pays one USDC per held share, less the shares a sell of that
    bucket already sold; a sell's proceeds are its fill notional (ask times
    size when none stands); a sell neither filled, failed nor cancelled is
    resting.  ``basket_covered`` is the basket's word (the settled bucket
    was among the buckets asked for, filled or not, user ruling 2026-09-14);
    ``holding_hit`` is the fills' word (something filled and the day paid
    anything, settlement or proceeds).
    """

    BARRED = "live_station_barred"
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        key = (str(row.get("station_id") or ""), str(row.get("event_date") or ""))
        group = groups.setdefault(key, {"buys": {}, "sells": []})
        if str(row.get("order_action") or "BUY") == "SELL":
            group["sells"].append(row)
        else:
            group["buys"].setdefault(str(row.get("decision_id") or ""), []).append(row)

    def _num(value: Any) -> float:
        try:
            return float(value or 0.0)
        except (TypeError, ValueError):
            return 0.0

    station_rows: list[dict[str, Any]] = []
    days: dict[str, dict[str, Any]] = {}
    for (station, day), group in sorted(groups.items()):
        baskets = [
            legs for legs in group["buys"].values()
            if not (legs and all(str(l.get("reason") or "") == BARRED for l in legs))
        ]
        barred = len(group["buys"]) - len(baskets)
        sells = group["sells"]
        truth, source = "", ""
        for leg in [l for legs in group["buys"].values() for l in legs] + sells:
            if leg.get("settled_bucket"):
                truth = str(leg["settled_bucket"])
                source = str(leg.get("settled_bucket_source") or "")
                break
        buy_legs = filled = 0
        cost = held = held_no = 0.0
        asked: set[str] = set()
        for legs in baskets:
            for leg in legs:
                buy_legs += 1
                # A NO leg (charters 231, 234) is no bucket a basket asked
                # for, and it pays on every bucket but its own.
                no_leg = str(leg.get("side") or "").upper() == "NO"
                if not no_leg:
                    asked.add(str(leg.get("bucket")))
                if str(leg.get("state") or "") != "filled":
                    continue
                filled += 1
                size = _num(leg.get("filled_size")) or _num(leg.get("requested_size"))
                cost += (_num(leg.get("filled_notional_usdc"))
                         or _num(leg.get("requested_notional_usdc")))
                if truth and no_leg and str(leg.get("bucket")) != truth:
                    held_no += size
                elif truth and not no_leg and str(leg.get("bucket")) == truth:
                    held += size
        sold_legs = resting = 0
        proceeds = sold_of_truth = 0.0
        for leg in sells:
            state = str(leg.get("state") or "")
            sold = _num(leg.get("filled_size")) or (
                _num(leg.get("requested_size")) if state == "filled" else 0.0)
            if sold > 0:
                sold_legs += 1
                proceeds += (_num(leg.get("filled_notional_usdc"))
                             or sold * _num(leg.get("limit_price")))
                if truth and str(leg.get("bucket")) == truth:
                    sold_of_truth += sold
            if state not in ("filled", "failed", "cancelled"):
                resting += 1
        settlement = max(held - sold_of_truth, 0.0) + held_no
        payout = settlement + proceeds
        day_row = days.setdefault(day, {
            "event_date": day, "stations": 0, "baskets": 0, "barred_baskets": 0,
            "buy_legs": 0, "filled_legs": 0, "cost_usdc": 0.0,
            "settlement_usdc": 0.0, "sell_proceeds_usdc": 0.0, "payout_usdc": 0.0,
            "sold_legs": 0, "resting_sells": 0,
            "settled_stations": 0, "hit_stations": 0, "day_settled": False,
            "pnl_usdc": None, "_unsettled": 0,
        })
        day_row["barred_baskets"] += barred
        if not baskets and not sells:
            continue
        covered = bool(truth) and truth in asked
        station_rows.append({
            "station_id": station, "event_date": day,
            "baskets": len(baskets), "barred_baskets": barred,
            "buy_legs": buy_legs, "filled_legs": filled,
            "cost_usdc": round(cost, 4),
            "settled_bucket": truth, "settled_bucket_source": source,
            "basket_covered": covered,
            "settlement_usdc": round(settlement, 4),
            "sell_legs": len(sells), "sold_legs": sold_legs,
            "resting_sells": resting,
            "sell_proceeds_usdc": round(proceeds, 4),
            "payout_usdc": round(payout, 4),
            "pnl_usdc": round(payout - cost, 4) if truth else None,
            "holding_hit": filled > 0 and payout > 0,
        })
        day_row["stations"] += 1
        day_row["baskets"] += len(baskets)
        day_row["buy_legs"] += buy_legs
        day_row["filled_legs"] += filled
        day_row["cost_usdc"] += cost
        day_row["settlement_usdc"] += settlement
        day_row["sell_proceeds_usdc"] += proceeds
        day_row["payout_usdc"] += payout
        day_row["sold_legs"] += sold_legs
        day_row["resting_sells"] += resting
        if baskets:
            if truth:
                day_row["settled_stations"] += 1
                day_row["hit_stations"] += int(covered)
            else:
                day_row["_unsettled"] += 1
    day_rows: list[dict[str, Any]] = []
    for day in sorted(days):
        d = days[day]
        d["day_settled"] = d["baskets"] > 0 and d.pop("_unsettled") == 0
        for key in ("cost_usdc", "settlement_usdc", "sell_proceeds_usdc", "payout_usdc"):
            d[key] = round(d[key], 4)
        d["pnl_usdc"] = round(d["payout_usdc"] - d["cost_usdc"], 4) if d["day_settled"] else None
        day_rows.append(d)
    return {"rows": station_rows, "days": day_rows}


def _collect_live_orders(conn: sqlite3.Connection) -> dict[str, Any]:
    """The order book: how many, worth how much, and what came back.

    Two books, never mixed.  ``live_submit_authorized=1`` is the only
    thing that makes a row live -- the column exists on rows minted after
    the go-live migration widened the CHECK, and the 1406 rows that
    predate it are all 0.  The top-level counts are the live book, so the
    card's headline cannot quietly count paper intents; ``book`` is the
    whole intent table with the split named on every row, because an
    intent lane that is minting every cycle and never leaving the gateway
    is the state this system is actually in and it was invisible here.

    ROI and PnL come off the reconciliation table -- what the exchange
    said it filled -- and never off the paper ledger.  The settled bucket
    label comes from ``_live_settled_buckets``: the settler's own row where
    the paper book seated the day, and otherwise the truth lane scored
    through the settler's own two functions.  Nothing about the per-station
    grid is re-implemented here (°C and 2°F stations do not share one),
    because an audit that restates a rule invents its own findings -- but
    reading the paper table *alone* was its own error, and a quieter one:
    it made a live basket's verdict depend on whether a different book
    happened to seat the same station-day.  Money is entirely the live fill
    columns: cost is what was paid, payout is one unit per share on the
    bucket truth landed in.
    """

    out: dict[str, Any] = {
        "intent_count": 0, "submitted_count": 0, "accepted_count": 0,
        "notional_usdc": 0.0, "matched_notional_usdc": 0.0, "rows": [],
        "exchange": {}, "pnl": {}, "plan_state": {},
        "market_slugs": {},
    }
    if not _table_exists(conn, "basket_target_order_intents"):
        return out
    # Newest two hundred, PLUS every basket that actually bought something.
    # The cap alone was hiding exactly the days worth looking at: on
    # 2026-09-11 the newest two hundred were all disarmed intents dated
    # 09-10 to 09-13, while every filled leg on the book -- 107 of them,
    # 09-06 through 09-11 -- fell outside the window.  A listing that
    # cannot contain a fill cannot show whether a basket won, which is
    # what the reader opens it for.
    try:
        has_recon = _table_exists(conn, "basket_target_order_reconciliations")
        # An intents table from before the sell lanes has no direction
        # column; every row on it is a buy.
        has_action = "order_action" in {
            str(info[1]) for info in conn.execute(
                "PRAGMA table_info(basket_target_order_intents)"
            )
        }
        rows = conn.execute(
            "SELECT i.order_intent_id, i.decision_id, i.bucket, i.side,"
            " i.limit_price, i.requested_size, i.requested_notional_usdc,"
            " i.state, i.created_at, d.station_id, d.event_date,"
            " i.target_execution_hard_deadline_at,"
            + (" i.order_action," if has_action else " 'BUY',")
            + (" COALESCE(r.filled_size,0), COALESCE(r.filled_notional_usdc,0)"
               if has_recon else " 0, 0") +
            " FROM basket_target_order_intents i"
            " LEFT JOIN auto_trade_decisions d ON d.decision_id=i.decision_id"
            + (" LEFT JOIN basket_target_order_reconciliations r"
               "   ON r.order_intent_id=i.order_intent_id" if has_recon else "") +
            " WHERE i.live_submit_authorized=1 AND ("
            "   i.order_intent_id IN ("
            "     SELECT order_intent_id FROM basket_target_order_intents"
            "     WHERE live_submit_authorized=1"
            "     ORDER BY created_at DESC LIMIT 200)"
            "   OR i.decision_id IN ("
            "     SELECT decision_id FROM basket_target_order_intents"
            "     WHERE live_submit_authorized=1 AND state='filled')"
            # Every sell: a resting recycle sell can stand for days and
            # the newest-200 window would drop it while it still rests.
            + ("   OR i.order_action='SELL'" if has_action else "") +
            " )"
            " ORDER BY i.created_at DESC"
        ).fetchall()
    except sqlite3.Error:
        return out
    # The sell lanes (0.99 recycle, charter 144 sell-back) mint their own
    # decision id, ``<lane>_decision_<STATION>_<YYYY-MM-DD>``, with no row in
    # ``auto_trade_decisions`` -- so the join above left their station and
    # day empty and the station-day listing had nowhere to draw them
    # (user, 2026-09-18: 挂单卖出不显示).  The id names both.
    rows = [
        tuple(row[:9])
        + _lane_station_day(str(row[1]), row[9], row[10])
        + tuple(row[11:])
        for row in rows
    ]
    # The count of intents, not the count of rows this listing kept.  It
    # used to be ``len(rows)``, so the tile read "200 笔" for as long as
    # there were at least two hundred -- a number that describes the LIMIT
    # above and nothing about the book.
    # Count AND notional off the whole book, for the same reason: a total
    # summed over the listed rows describes the window, and printing it
    # beside a whole-book count makes the tile two different populations.
    try:
        total, notional = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(requested_notional_usdc),0)"
            " FROM basket_target_order_intents WHERE live_submit_authorized=1"
        ).fetchone()
        out["intent_count"] = int(total)
        out["notional_usdc"] = float(notional or 0.0)
    except sqlite3.Error:
        out["intent_count"] = len(rows)
    out["listed_count"] = len(rows)
    # Why a leg ended the way it did, from its latest event: the venue's
    # refusal text, the gateway's, or the submission gate's (held, barred,
    # disarmed).  A state alone -- failed, cancelled -- was the whole story
    # the board told on 2026-09-05, and it was not enough to act on.
    latest_event: dict[str, tuple[str, str]] = {}
    if _table_exists(conn, "basket_target_order_events"):
        try:
            for intent_id, event_type, event_json in conn.execute(
                "SELECT e.order_intent_id, e.event_type, e.event_json"
                " FROM basket_target_order_events e"
                " JOIN basket_target_order_intents i"
                "   ON i.order_intent_id=e.order_intent_id"
                " WHERE i.live_submit_authorized=1"
                " ORDER BY e.observed_at ASC, e.event_id ASC"
            ):
                try:
                    reason = str(
                        (json.loads(str(event_json or "{}")) or {}).get("reason")
                        or ""
                    )
                except (TypeError, ValueError):
                    reason = ""
                latest_event[str(intent_id)] = (str(event_type), reason)
        except sqlite3.Error:
            latest_event = {}
    # Which station-days have settled, and on which bucket -- resolved the
    # same way the PnL below resolves it, so a date the board collapses is
    # a date whose money is already counted.  Both halves of this panel
    # call one resolver for exactly that reason: they used to share a query
    # instead, and a source that moved under one of them would have left
    # the other reading the old table and disagreeing about which baskets
    # had a verdict.
    settled_bucket = _live_settled_buckets(conn, {
        (str(r[9] or ""), str(r[10] or "")) for r in rows
    })
    for row in rows:
        station = str(row[9] or "")
        day = str(row[10] or "")
        event_type, reason = latest_event.get(str(row[0]), ("", ""))
        out["rows"].append({
            "order_intent_id": str(row[0]), "decision_id": str(row[1]),
            "bucket": str(row[2]), "side": str(row[3]),
            # BUY or SELL; ``side`` is the token's (YES), not the direction.
            "order_action": str(row[12] or "BUY"),
            "lane": _intent_lane(str(row[1])),
            "filled_size": float(row[13] or 0.0),
            "filled_notional_usdc": float(row[14] or 0.0),
            "limit_price": row[4], "requested_size": row[5],
            "requested_notional_usdc": row[6], "state": str(row[7]),
            "created_at": str(row[8]),
            # A leg is not a basket.  The decision is what the solver sized
            # as one joint action, so the panel has to be able to put the
            # legs of one basket back together -- read as five unrelated
            # single-bucket orders, this table says the system buys buckets
            # one at a time, which is the opposite of what it does.
            "station_id": station,
            "event_date": day,
            "execution_deadline_at": str(row[11] or ""),
            "execution_window_seconds": _window_seconds(row[8], row[11]),
            "event_type": event_type,
            "reason": reason,
            "settled_bucket": settled_bucket.get((station, day), ("", ""))[0],
            # Which source said so.  ``production_label`` is production's
            # settlement label; ``truth_lane`` is a day whose label is not
            # written yet, scored off the truth that stands and the day's
            # own ladder.
            "settled_bucket_source": (
                settled_bucket.get((station, day), ("", ""))[1]
            ),
        })
    # What each basket's own plan recorded -- the centre rung and the day's
    # shape.  Keyed by decision, because the decision is the basket: a
    # station-day carries several and they share neither.
    out["station_days"] = _live_station_day_money(out["rows"])
    out["plan_state"] = _live_basket_plan_state(conn, out["rows"])
    out["market_slugs"] = _live_market_slugs(conn, out["rows"])
    if _table_exists(conn, "basket_target_order_events"):
        try:
            for kind, count, matched in conn.execute(
                "SELECT e.event_type, COUNT(*),"
                " COALESCE(SUM(e.matched_notional_usdc),0)"
                " FROM basket_target_order_events e"
                " JOIN basket_target_order_intents i"
                "   ON i.order_intent_id=e.order_intent_id"
                " WHERE i.live_submit_authorized=1 GROUP BY e.event_type"
            ):
                kind_l = str(kind).lower()
                if "accept" in kind_l or "submit" in kind_l:
                    out["submitted_count"] += int(count)
                if "accept" in kind_l:
                    out["accepted_count"] += int(count)
                out["matched_notional_usdc"] += float(matched or 0.0)
        except sqlite3.Error:
            pass
    out["notional_usdc"] = round(out["notional_usdc"], 4)
    out["matched_notional_usdc"] = round(out["matched_notional_usdc"], 4)
    out["exchange"] = _collect_order_exchange(conn)
    out["pnl"] = _collect_live_pnl(conn)
    return out


def _collect_order_exchange(conn: sqlite3.Connection) -> dict[str, Any]:
    """What came back from the gateway, on the live book only."""

    live_join = (
        " JOIN basket_target_order_intents i"
        "   ON i.order_intent_id=t.order_intent_id"
        " WHERE i.live_submit_authorized=1"
    )
    ex: dict[str, Any] = {
        "events": 0, "event_types": [], "reconciliations": 0,
        "transitions": 0, "filled_size": 0.0, "filled_notional_usdc": 0.0,
        "by_state": [], "blocking": [],
    }
    if _table_exists(conn, "basket_target_order_events"):
        try:
            ex["event_types"] = [
                {"event_type": str(kind), "count": int(count)}
                for kind, count in conn.execute(
                    "SELECT t.event_type, COUNT(*)"
                    " FROM basket_target_order_events t" + live_join +
                    " GROUP BY t.event_type ORDER BY COUNT(*) DESC"
                )
            ]
        except sqlite3.Error:
            ex["event_types"] = []
        ex["events"] = sum(item["count"] for item in ex["event_types"])
    if _table_exists(conn, "basket_target_order_reconciliations"):
        try:
            ex["by_state"] = [
                {"state": str(state), "count": int(count),
                 "filled_size": round(float(size or 0.0), 4),
                 "filled_notional_usdc": round(float(notional or 0.0), 4)}
                for state, count, size, notional in conn.execute(
                    "SELECT t.state, COUNT(*),"
                    " COALESCE(SUM(t.filled_size),0),"
                    " COALESCE(SUM(t.filled_notional_usdc),0)"
                    " FROM basket_target_order_reconciliations t" + live_join +
                    " GROUP BY t.state ORDER BY COUNT(*) DESC"
                )
            ]
            ex["blocking"] = [
                {"reason": str(reason), "count": int(count)}
                for reason, count in conn.execute(
                    # Only reconciliations that are still open.  The
                    # blocking_reason column keeps its last value after the
                    # question is settled, so counting every non-null one
                    # reported a resolved verdict as an outstanding blocker:
                    # order_never_reached_exchange is the answer, not the
                    # obstacle, and the board would have shown it as
                    # "对账阻断 x1" indefinitely over an order proven never
                    # to have been placed.
                    "SELECT t.blocking_reason, COUNT(*)"
                    " FROM basket_target_order_reconciliations t" + live_join +
                    "   AND t.blocking_reason IS NOT NULL"
                    "   AND t.state NOT IN ("
                    "     'resolved_filled','resolved_cancelled',"
                    "     'resolved_partial','resolved_not_placed')"
                    " GROUP BY t.blocking_reason ORDER BY COUNT(*) DESC LIMIT 8"
                )
            ]
        except sqlite3.Error:
            ex["by_state"] = []
        ex["reconciliations"] = sum(item["count"] for item in ex["by_state"])
        ex["filled_size"] = round(
            sum(item["filled_size"] for item in ex["by_state"]), 4)
        ex["filled_notional_usdc"] = round(
            sum(item["filled_notional_usdc"] for item in ex["by_state"]), 4)
    if _table_exists(conn, "basket_target_execution_transition_versions"):
        try:
            ex["transitions"] = int(conn.execute(
                "SELECT COUNT(*)"
                " FROM basket_target_execution_transition_versions t"
                + live_join
            ).fetchone()[0])
        except sqlite3.Error:
            pass
    return ex


def _collect_live_pnl(conn: sqlite3.Connection) -> dict[str, Any]:
    """ROI and PnL of the live book, off live fills and settled truth.

    One row per filled live intent: cost is the notional the exchange
    reported filling, payout is one USDC per share when truth landed in
    that intent's bucket and zero otherwise.  A filled leg whose
    station-day has no settled bucket yet is counted as pending, never
    scored as a loss -- an unsettled day that reads as a zero payout is
    how a live book would look worse than it is every afternoon.

    "Has no settled bucket yet" is ``_live_settled_buckets``, the same
    resolver the basket listing reads.  Sharing it is the point: while this
    function read the paper settlement table by itself, every live fill on
    a station-day the paper book never seated stayed pending forever, so
    the ROI tile was computed over a subset chosen by a different book's
    seating rule and called itself the live book's ROI.
    """

    pnl: dict[str, Any] = {
        "available": False, "reason": "还没有实盘成交",
        "filled_legs": 0, "won_legs": 0, "pending_legs": 0,
        "cost_usdc": 0.0, "payout_usdc": 0.0, "pnl_usdc": 0.0,
        "roi": None, "station_days": 0, "by_station": [],
    }
    needed = ("basket_target_order_reconciliations",
              "basket_target_order_intents", "auto_trade_decisions")
    if not all(_table_exists(conn, name) for name in needed):
        pnl["reason"] = "执行账本表还没建"
        return pnl
    # The live book's own loader, shared with the money board, the daily
    # table, the roster, the go-live gates and the automatic bar, so every
    # one of them counts the same legs.  Its settled buckets come from the
    # same resolver as the basket listing above: a filled leg counted
    # pending here while its basket upstairs shows a verdict is two numbers
    # for one fact, and the reader has no way to tell which one to believe.
    book = _render_live_book(conn)
    sold_yes_by_iid = book.get("sold_by_intent") or {}
    sold_no_by_iid = book.get("no_sold_by_intent") or {}
    fills = [
        (leg["station_id"], leg["event_date"], leg["bucket"],
         leg["filled_size"], leg["filled_notional_usdc"],
         leg.get("side", "YES"), str(leg.get("order_intent_id") or ""))
        for leg in book["legs"] if leg["filled_size"] > 0
    ]
    if not fills:
        pnl["reason"] = "还没有一笔实盘成交"
        return pnl
    settled = book["settled"]
    per_station: dict[str, dict[str, float]] = {}
    days: set[tuple[str, str]] = set()
    for station, day, bucket, size, notional, side, iid in fills:
        key = (str(station), str(day))
        landed = settled.get(key)
        truth = landed[0] if landed else None
        cost = float(notional or 0.0)
        acc = per_station.setdefault(str(station), {
            "legs": 0.0, "won": 0.0, "pending": 0.0,
            "cost": 0.0, "payout": 0.0, "by_day": {},
        })
        acc["legs"] += 1
        if truth is None:
            acc["pending"] += 1
            pnl["pending_legs"] += 1
            continue
        days.add(key)
        is_no = str(side).upper() == "NO"
        sold_sh, sold_proc = (sold_no_by_iid if is_no else sold_yes_by_iid).get(iid, (0.0, 0.0))
        rem_sh = max(0.0, float(size or 0.0) - float(sold_sh or 0.0))
        # A NO leg (charter 231) pays when its bucket does not settle; sold shares pay their actual sale proceeds.
        pays = (str(bucket) == truth) != is_no
        payout = (rem_sh if pays else 0.0) + float(sold_proc or 0.0)
        acc["cost"] += cost
        acc["payout"] += payout
        acc["won"] += 1 if payout > 0 else 0
        day_acc = acc["by_day"].setdefault(str(day), [0.0, 0.0])
        day_acc[0] += cost
        day_acc[1] += payout
        pnl["filled_legs"] += 1
        pnl["won_legs"] += 1 if payout > 0 else 0
        pnl["cost_usdc"] += cost
        pnl["payout_usdc"] += payout
    pnl["station_days"] = len(days)
    pnl["pnl_usdc"] = round(pnl["payout_usdc"] - pnl["cost_usdc"], 4)
    pnl["cost_usdc"] = round(pnl["cost_usdc"], 4)
    pnl["payout_usdc"] = round(pnl["payout_usdc"], 4)
    pnl["roi"] = (
        round(pnl["pnl_usdc"] / pnl["cost_usdc"], 6)
        if pnl["cost_usdc"] > 0 else None
    )
    # The trailing window the go-live table reads beside the paper book's:
    # the last five event dates this book settled, taken across the whole
    # live book so every station is cut at the same dates -- the same shape
    # as the paper column next to it, counted off live fills only.
    recent_dates = sorted({day for _station, day in days})[-5:]
    recent_floor = recent_dates[0] if recent_dates else ""
    pnl["recent_window_dates"] = recent_dates

    def _station_row(station: str, acc: dict[str, Any]) -> dict[str, Any]:
        recent = [v for day, v in acc["by_day"].items() if day >= recent_floor]
        recent_cost = sum(v[0] for v in recent)
        recent_payout = sum(v[1] for v in recent)
        return {
            "station_id": station, "legs": int(acc["legs"]),
            "won": int(acc["won"]), "pending": int(acc["pending"]),
            "settled_legs": int(acc["legs"] - acc["pending"]),
            "settled_days": len(acc["by_day"]),
            "cost_usdc": round(acc["cost"], 4),
            "pnl_usdc": round(acc["payout"] - acc["cost"], 4),
            "roi": (round((acc["payout"] - acc["cost"]) / acc["cost"], 6)
                    if acc["cost"] > 0 else None),
            "recent_days": len(recent),
            "recent_pnl_usdc": round(recent_payout - recent_cost, 4),
            "recent_roi": (
                round((recent_payout - recent_cost) / recent_cost, 6)
                if recent_cost > 0 else None
            ),
        }

    pnl["by_station"] = sorted((
        _station_row(station, acc) for station, acc in per_station.items()
    ), key=lambda item: item["cost_usdc"], reverse=True)
    pnl["available"] = pnl["filled_legs"] > 0
    if not pnl["available"]:
        pnl["reason"] = "成交腿都还没结算"
    return pnl


def _live_scope() -> dict[str, Any]:
    """The live membership, from the one place that owns it.

    Imported lazily: this module is also loaded by tooling that has no
    business starting anything, and the control server module is where the
    rule lives rather than a service that has to be running.
    """

    import sys as _sys  # noqa: PLC0415
    _scripts = str(ROOT / "scripts")
    if _scripts not in _sys.path:
        _sys.path.insert(0, _scripts)
    from live_control_server import live_stations  # noqa: PLC0415

    return live_stations()


def collect_station_difficulty(conn: sqlite3.Connection) -> dict[str, Any]:
    """Per-station difficulty readings for the go-live page.

    Split out of ``collect_live_readiness`` on 2026-09-24.  That section is
    the live book's and is read on every render, but these two readings
    read every truth row and 1,215 P0 claims' JSON (45 s of overflow pages
    alone), move by the week, and gate nothing.  A paged render builds them
    as ``station_difficulty`` and hands them in.
    """

    import datetime as _dt

    # Two per-station difficulty readings (2026-09-01 investigation).
    # ``climate_jump``: mean |Tmax(d) - Tmax(d-1)| from the truth table --
    # the station's weather temperament, slow-moving and exogenous to the
    # book.  It passed every hygiene check the investigation ran (feature
    # from pre-08-27 truth only, neutral in the early window p=0.56,
    # predictive in the late one p=0.023, stable across cut points), which
    # none of the ledger-derived screens did.  ``shape_gap``: the model's
    # own mean-to-mode split, pool scope over the last 14 days -- the
    # downstream shadow of the same difficulty (r=+0.32), kept beside it as
    # corroboration.  Both are instruments for the operator's manual bar
    # rulings, not gates: the hand-picked list is the only station screen
    # that has ever beaten random on this book.
    climate_jump: dict[str, float] = {}
    try:
        truth_rows = collections.defaultdict(dict)
        for sid, day, tmax in conn.execute(
            "SELECT station_id, local_date, official_tmax_c"
            " FROM calibration_station_daily_high_truth"
        ):
            truth_rows[str(sid)][str(day)] = float(tmax)
        for sid, days in truth_rows.items():
            ordered = sorted(days)
            jumps = [
                abs(days[ordered[i]] - days[ordered[i - 1]])
                for i in range(1, len(ordered))
            ]
            if len(jumps) >= 8:
                climate_jump[sid] = sum(jumps) / len(jumps)
    except sqlite3.OperationalError:
        pass
    shape_gap: dict[str, float] = {}
    try:
        gap_floor = (
            _dt.date.today() - _dt.timedelta(days=14)
        ).isoformat()
        # The last P0 of each station-day, chosen in SQL.
        #
        # Third of this shape in this function -- the timezone map and the
        # first-claim lookup were the other two -- and the only one that had
        # no index to fall back on at all.  Measured 2026-09-09 against the
        # live store: ``SCAN basket_probability_envelope``, 44,392 rows read
        # off a 38 GB file to return 720 station-days, 134.8s, with every
        # row's 8.6 KB lineage_json turned over to reach four small columns.
        # That was half of this section's 272s, and this section is 40% of
        # the render.
        #
        # Two things make it seekable.  ``state='COMMITTED'`` is the leading
        # column of basket_probability_envelope_publisher_scope_idx, and it
        # is the filter every other reader of this table already applies --
        # an audit column counting uncommitted envelopes was the defect, not
        # the feature.  And "latest" moves from created_at, which no index
        # carries, to decision_at_utc, which is the instant the stage
        # selector and the P0-M lane already mean by it.
        #
        # Verified equivalent before the switch, on the live store: 720
        # station-days both ways, all 720 rowids identical, none only-old,
        # none only-new.  2.36s, covering index, no table visits.
        latest = {
            (str(sid), str(day)): int(rowid)
            for sid, day, _decided, rowid in conn.execute(
                "SELECT station_id, event_date, MAX(decision_at_utc), rowid"
                " FROM basket_probability_envelope"
                " WHERE state='COMMITTED' AND event_date >= ? AND stage='P0'"
                " GROUP BY station_id, event_date",
                (gap_floor,),
            )
        }
        import re as _re
        gaps: dict[str, list[float]] = collections.defaultdict(list)
        rowids = list(latest.values())
        rid_station = {rowid: key[0] for key, rowid in latest.items()}
        for i in range(0, len(rowids), 500):
            part = rowids[i:i + 500]
            for rowid, pj in conn.execute(
                "SELECT rowid, probabilities_json"
                " FROM basket_probability_envelope WHERE rowid IN (%s)"
                % ",".join(map(str, part))
            ):
                try:
                    raw = {
                        b: float(v) for b, v in json.loads(pj or "{}").items()
                        if float(v) > 0
                    }
                except (TypeError, ValueError):
                    continue
                if len(raw) < 3:
                    continue
                ords = {}
                for b in raw:
                    m = _re.match(r"^\s*(-?\d+)", str(b))
                    if not m:
                        ords = None
                        break
                    ords[b] = int(m.group(1))
                if not ords:
                    continue
                total = sum(raw.values())
                mean_o = sum(ords[b] * v / total for b, v in raw.items())
                mode_o = ords[max(raw, key=lambda b: raw[b])]
                gaps[rid_station[rowid]].append(abs(mean_o - mode_o))
        for sid, values in gaps.items():
            if len(values) >= 3:
                shape_gap[sid] = sum(values) / len(values)
    except sqlite3.OperationalError:
        pass
    # The live book, per station.  The gates' money -- settled station-days
    # and ROI -- and the add / release candidates read it (user rulings,
    # 2026-09-16: the paper ledger is a rule comparator, and a reader
    # deciding whether a station may trade real money asked for what that
    # station's real money did).  Read once here and handed to
    # the return below, so the row and the money card are the same
    # collector's output.  A station with live fills is listed even when the
    # paper book never seated it: LTAC and NZWN had traded live and had no
    # row on this table at all.
    return {"climate_jump": climate_jump, "shape_gap": shape_gap}


def collect_live_readiness(
    conn: sqlite3.Connection,
    difficulty: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Control-plane state for the top live switch, lane switches and stake dials.

    The legacy per-station P&L / difficulty table was retired from the board
    (2026-12-09), so this collector reads only the local control files and
    avoids the ~128s SSOT live-book/difficulty scan.
    """

    del conn
    lane_pnl: dict[str, Any] = {"by_lane": {}, "by_station": {}}
    live_orders: dict[str, Any] = {}

    def _config(path: Path) -> dict[str, Any]:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    policy = _config(ROOT / "config/trading/portfolio_capital_policy_v1.json")
    # Charter 141: the three capital dials, as the resident will read them.
    capital_layer = _config(ROOT / "config/trading/capital_layer_v1.json")
    # The runtime contract the mode selects, which is the rule production
    # itself follows (weather_basket_yes_daemon.py, and the budget read in
    # production_worker.py).  This panel read the no-live file
    # unconditionally, so after the go-live migration minted the live twin
    # it reported live_submit_authorized=false about a system whose
    # contract said true -- the same mistake production_worker.py already
    # carries a comment about, and it went unnoticed there for the same
    # reason: the two files carry the same budget.  Naming the file that
    # was read is the part that makes it impossible to repeat.
    live_mode = _live_execution_mode() == "production_live"
    runtime_path = ROOT / "config/bayes_basket_target" / (
        "live_runtime_v1.json" if live_mode else "no_live_runtime_v1.json"
    )
    runtime = _config(runtime_path)
    intent = _config(ROOT / "config/trading/live_intent_v1.json")
    exclusion_doc = _config(
        ROOT / "config/trading/live_station_exclusions_v1.json"
    )
    exclusions_set = barred_station_set()
    exclusions = sorted(exclusions_set)
    auto_barred = sorted({
        str(row.get("station") or "").strip().upper()
        for row in (exclusion_doc.get("auto_excluded_stations") or [])
        if isinstance(row, dict) and row.get("station")
    })
    # Candidates, recomputed every render so the list tracks the data -- and
    # candidates only.  Fourteen automatic rules were walk-forward tested on
    # 2026-08-30 and the best was p=0.346 against excluding stations at
    # random, so nothing here may move a station by itself; the criteria earn
    # their keep by putting one in front of a person with its numbers.  The
    # money on each side of the bar moved to the money board with the live
    # book (``collect_live_money``), 2026-09-16.
    # The batch that would actually trade, derived the way the control server
    # derives it: in all_except_barred mode the stored list is empty and
    # reading it would report a live open of nothing.
    # Ask the control plane rather than re-deriving it.  This page had its own
    # copy of the membership rule for one afternoon and the two drifted the
    # moment a waiver appeared: the server had LIMC live, the board drew it as
    # probation, and a reader comparing them had no way to tell which one was
    # the system.  One rule, one owner, read here.
    scope = _live_scope()
    scope_mode = scope["scope"]
    minimum = int(scope.get("minimum_settlements") or 0)
    allowlist_set = set(scope["stations"])
    probation_set = set(scope["probation"])
    waived_set = set(scope.get("probation_waivers") or [])
    held_set = set(scope.get("probation_holds") or [])
    # Which of the two bar lists a station is on.  The switch behaves
    # differently on them -- releasing an automatic bar has to record an
    # operator ruling too, or the next sweep undoes the click -- so the row
    # has to be able to say which one it is looking at.
    operator_barred = sorted({
        str(row.get("station") or "").strip().upper()
        for row in (exclusion_doc.get("excluded_stations") or [])
        if isinstance(row, dict) and row.get("station")
    })
    # Lightweight 49-station roster directly from the local control plane and
    # STATION_LABELS (zero SSOT scan; <5ms), so the 站点闸门 table always renders
    # every station and its manual gate switches.
    all_station_ids = sorted(
        allowlist_set
        | probation_set
        | exclusions_set
        | waived_set
        | held_set
        | set(STATION_LABELS)
    )
    climate_jump = (difficulty or {}).get("climate_jump") or {}
    shape_gap = (difficulty or {}).get("shape_gap") or {}
    shape_spread_by_st: dict[str, dict[str, Any]] = {}

    def _board_bucket_centers_c(bkts: list[Any]) -> list[float | None]:
        import re as _re

        parsed: list[tuple[float | None, float, bool, str]] = []
        for b in bkts:
            s = str(b or "").strip()
            m = _re.match(r"^(-?\d+(?:\.\d+)?)°C$", s)
            if m:
                parsed.append((float(m.group(1)), 1.0, True, ""))
                continue
            m = _re.match(r"^(-?\d+(?:\.\d+)?)\s*(?:°F)?\s*(?:-|–|to)\s*(-?\d+(?:\.\d+)?)\s*°F$", s, _re.I)
            if m:
                lo, hi = float(m.group(1)), float(m.group(2))
                parsed.append(((0.5 * (lo + hi) - 32.0) * 5.0 / 9.0, (hi - lo + 1.0) * 5.0 / 9.0, True, ""))
                continue
            m = _re.match(r"^(?:<=|≤)?\s*(-?\d+(?:\.\d+)?)°C(?:\s+or\s+below)?$", s, _re.I)
            if m:
                parsed.append((float(m.group(1)), 1.0, False, "lo"))
                continue
            m = _re.match(r"^(?:>=|≥)?\s*(-?\d+(?:\.\d+)?)°C(?:\s+or\s+higher)?$", s, _re.I)
            if m:
                parsed.append((float(m.group(1)), 1.0, False, "hi"))
                continue
            m = _re.match(r"^(?:<=|≤)?\s*(-?\d+(?:\.\d+)?)°F(?:\s+or\s+below)?$", s, _re.I)
            if m:
                parsed.append(((float(m.group(1)) - 0.5 - 32.0) * 5.0 / 9.0, 10.0 / 9.0, False, "lo"))
                continue
            m = _re.match(r"^(?:>=|≥)?\s*(-?\d+(?:\.\d+)?)°F(?:\s+or\s+higher)?$", s, _re.I)
            if m:
                parsed.append(((float(m.group(1)) + 0.5 - 32.0) * 5.0 / 9.0, 10.0 / 9.0, False, "hi"))
                continue
            parsed.append((None, 1.0, False, ""))
        fw = next((w for _c, w, fin, _t in parsed if fin and w > 0.0), 1.0)
        centers: list[float | None] = []
        for idx, (c, _w, fin, tail) in enumerate(parsed):
            if fin:
                centers.append(c)
            elif tail == "lo" and idx + 1 < len(parsed) and parsed[idx + 1][2] and parsed[idx + 1][0] is not None:
                centers.append(float(parsed[idx + 1][0]) - fw)
            elif tail == "hi" and idx - 1 >= 0 and parsed[idx - 1][2] and parsed[idx - 1][0] is not None:
                centers.append(float(parsed[idx - 1][0]) + fw)
            else:
                centers.append(c)
        return centers

    try:
        board_path = ROOT / "tmp" / "seb_bsm_board.json"
        if board_path.is_file():
            board_doc = json.loads(board_path.read_text(encoding="utf-8"))
            for st_k, st_v in (board_doc.get("stations") or {}).items():
                if not isinstance(st_v, dict):
                    continue
                sab = st_v.get("stage_a_bsm")
                if not isinstance(sab, dict):
                    continue
                info_st: dict[str, Any] = {"day": str(st_v.get("day") or "")}
                sp_raw = sab.get("shape_spread_c")
                if isinstance(sp_raw, (int, float)) and math.isfinite(float(sp_raw)):
                    info_st["shape_spread_c"] = round(float(sp_raw), 4)
                sf_raw = sab.get("sigma_fut_c")
                if isinstance(sf_raw, (int, float)) and math.isfinite(float(sf_raw)):
                    info_st["sigma_fut_c"] = round(float(sf_raw), 4)
                mix_d = sab.get("mixture") if isinstance(sab.get("mixture"), dict) else {}
                se_raw = mix_d.get("sigma_eff_c")
                if isinstance(se_raw, (int, float)) and math.isfinite(float(se_raw)):
                    info_st["sigma_eff_c"] = round(float(se_raw), 4)
                elif "sigma_fut_c" in info_st:
                    info_st["sigma_eff_c"] = info_st["sigma_fut_c"]
                tau_raw = sab.get("tau")
                if isinstance(tau_raw, (int, float)) and math.isfinite(float(tau_raw)):
                    info_st["seb_tau"] = round(float(tau_raw), 4)
                pl_raw = sab.get("p_peak_locked")
                if isinstance(pl_raw, (int, float)) and math.isfinite(float(pl_raw)):
                    info_st["p_peak_locked"] = round(float(pl_raw), 4)
                bkts_raw = st_v.get("buckets")
                s3_d = sab.get("s3_pooling") if isinstance(sab.get("s3_pooling"), dict) else {}
                p0_vec = s3_d.get("prior_p0")
                p1_vec = st_v.get("probabilities")
                if (
                    isinstance(bkts_raw, list)
                    and isinstance(p0_vec, list)
                    and len(bkts_raw) == len(p0_vec)
                    and len(bkts_raw) > 1
                ):
                    centers = _board_bucket_centers_c(bkts_raw)
                    live_flags = (
                        [float(p1_vec[i] or 0.0) > 0.0 for i in range(len(bkts_raw))]
                        if isinstance(p1_vec, list) and len(p1_vec) == len(bkts_raw)
                        else [True] * len(bkts_raw)
                    )
                    pts = [
                        (float(c), max(0.0, float(p0_vec[i] or 0.0)))
                        for i, c in enumerate(centers)
                        if c is not None and math.isfinite(float(c)) and live_flags[i]
                    ]
                    w_sum = sum(p for _c, p in pts)
                    if len(pts) >= 2 and w_sum > 1e-9:
                        mu0 = sum(c * p for c, p in pts) / w_sum
                        var0 = max(0.0, sum(p * ((c - mu0) ** 2) for c, p in pts) / w_sum)
                        sp0 = math.sqrt(var0)
                        if sp0 > 1e-6:
                            info_st["sigma_p0_c"] = round(sp0, 4)
                            if "sigma_fut_c" in info_st:
                                info_st["sigma_fut_p0_ratio"] = round(float(info_st["sigma_fut_c"]) / sp0, 3)
                if len(info_st) > 1:
                    shape_spread_by_st[str(st_k).upper()] = info_st
    except Exception:
        pass
    try:
        from bayes_basket_target.contracts import P0_MOS_POSTERIOR_VERSION as _ACTIVE_P1_VER
        art_path = ROOT / "config" / "artifacts" / f"{_ACTIVE_P1_VER}.json"
        seb_cfg_path = ROOT / "config" / "trading" / "seb_bayes_p1_v1.json"
        if seb_cfg_path.is_file():
            seb_cfg = json.loads(seb_cfg_path.read_text(encoding="utf-8"))
            rel_art = str(seb_cfg.get("artifact_path") or "").strip()
            if rel_art:
                cand_art = Path(rel_art)
                art_path = cand_art if cand_art.is_absolute() else (ROOT / cand_art)
        if art_path.is_file():
            from bayes_basket_target.seb_bayes_p1 import (
                _artifact_dims as _seb_artifact_dims,
                is_cool_season as _seb_is_cool,
            )
            art_doc = json.loads(art_path.read_text(encoding="utf-8"))
            art_sch = str(art_doc.get("schema") or "")
            _n_phys, _n_flux, _n_sc, _n_pool = _seb_artifact_dims(art_sch)
            sc4_idx = 4 + _n_flux + 4
            phys_full = ((art_doc.get("modes") or {}).get("FULL_SAT") or {}).get("physics_by_station_season") or {}
            today_iso = datetime.now(timezone.utc).date().isoformat()
            for sid in all_station_ids:
                info = shape_spread_by_st.setdefault(sid, {})
                ev_d = info.get("day") or today_iso
                sk = f"{sid}:{'cool' if _seb_is_cool(ev_d, sid) else 'warm'}"
                vec = phys_full.get(sk)
                if isinstance(vec, list) and len(vec) > sc4_idx:
                    sc4 = float(vec[sc4_idx])
                    info["shape_spread_sc4"] = round(sc4, 4)
                    if info.get("shape_spread_c") is not None:
                        info["shape_spread_mult"] = round(math.exp(sc4 * max(0.0, float(info["shape_spread_c"]))), 3)
    except Exception:
        pass
    from bayes_basket_target.station_archetypes import STATION_TO_ARCHETYPE as _ST_ARCH

    stations: list[dict[str, Any]] = [
        {
            "station": sid,
            "station_label": STATION_LABELS.get(sid, ""),
            "archetype": _ST_ARCH.get(sid, ""),
            "climate_jump_c": climate_jump.get(sid),
            "shape_gap_buckets": shape_gap.get(sid),
            "shape_spread_c": (shape_spread_by_st.get(sid) or {}).get("shape_spread_c"),
            "shape_spread_sc4": (shape_spread_by_st.get(sid) or {}).get("shape_spread_sc4"),
            "shape_spread_mult": (shape_spread_by_st.get(sid) or {}).get("shape_spread_mult"),
            "sigma_fut_c": (shape_spread_by_st.get(sid) or {}).get("sigma_fut_c"),
            "sigma_eff_c": (shape_spread_by_st.get(sid) or {}).get("sigma_eff_c"),
            "sigma_p0_c": (shape_spread_by_st.get(sid) or {}).get("sigma_p0_c"),
            "sigma_fut_p0_ratio": (shape_spread_by_st.get(sid) or {}).get("sigma_fut_p0_ratio"),
            "seb_tau": (shape_spread_by_st.get(sid) or {}).get("seb_tau"),
            "p_peak_locked": (shape_spread_by_st.get(sid) or {}).get("p_peak_locked"),
        }
        for sid in all_station_ids
    ]
    return {
        "available": True,
        "stations": stations,
        "lane_pnl_totals": lane_pnl["by_lane"],
        "kelly": capital_layer.get("kelly_fraction", 0.25),
        "exposure": policy.get("portfolio_risk_fraction"),
        "station_sizing": capital_layer.get("station_day_sizing_fraction", 0.065),
        "station_ceiling": capital_layer.get("station_day_ceiling_fraction", 0.10),
        "budget_usdc": runtime.get("target_remaining_budget_usdc"),
        # Charter 146/252: each dialled lane's per-trade stake and the lane
        # switches, as the resident will read them.
        "lane_stakes": {
            name: (
                (_load_strategy_lanes()["lanes"].get(str(dial.get("lane") or name)) or {}).get(
                    str(dial.get("field") or "stake_usdc")
                )
                if (_load_strategy_lanes()["lanes"].get(str(dial.get("lane") or name)) or {}).get(
                    str(dial.get("field") or "stake_usdc")
                ) is not None
                else (_load_strategy_lanes()["lanes"].get(str(dial.get("lane") or name)) or {}).get("stake_usdc")
            )
            for name, dial in _STAKE_DIALS.items()
        },
        "lane_daily_costs": {
            name: (_load_strategy_lanes()["lanes"].get(name) or {}).get("max_daily_cost_usdc")
            for name in _DAILY_COST_DIALS
        },
        "strategy_lanes": {
            name: bool(lane.get("enabled") is True)
            for name, lane in _load_strategy_lanes()["lanes"].items()
        },
        "live_enabled": intent.get("live_enabled"),
        # What the system is, not what it was when this panel was written.
        # The banner used to state "三重合同仍锁 no_live" as a fixed string,
        # and the arming prompt promised "它不下单" -- both true only until
        # the go-live migration ran, after which the panel was reassuring the
        # operator about a system that had stopped being that system.
        "execution_mode": _live_execution_mode(),
        "submission_paused": (ROOT / "data" / "live_paused.flag").is_file(),
        # The live book, distinguished at the row level.  An intent minted
        # with live_submit_authorized=1 is a live order by identity -- the
        # widened CHECK is what the go-live migration existed to change --
        # while every pre-migration row carries 0.  Counted fresh at render
        # so the panel and the ledger cannot say different things.
        "live_orders": live_orders,
        # The round-trip that proved the chain, kept as the record it is.
        # Before it, every claim about whether this machine could reach the
        # exchange was inference: the region gate read the website's geoblock
        # and the exchange itself had not been asked since 2026-08-07.
        "chain_probe": _read_chain_probe(),
        # Asked of the exchange, not of our own records.  An order this
        # machine placed and then lost track of -- which happened on
        # 2026-08-31, for eighteen minutes -- is invisible to every table we
        # own and visible here.
        "station_scope": scope_mode,
        "minimum_settlements_to_qualify": minimum,
        "station_probation_waivers": sorted(waived_set),
        # The third switch: a qualified station the operator is holding back.
        # Reported apart from probation itself because the two look identical
        # on the board and are not the same fact -- one is arithmetic, the
        # other is somebody's decision this morning.
        "station_probation_holds": sorted(held_set),
        "station_allowlist": sorted(allowlist_set),
        "station_probation": sorted(probation_set),
        # The bar, not just the pass.  A station absent from the allowlist
        # might be merely unselected; one on this list is refused, and the
        # station table below marks the difference so the two do not read
        # the same.
        "station_exclusions": exclusions,
        "auto_barred": auto_barred,
        "operator_barred": operator_barred,
        "contracts": {
            "execution_mode": runtime.get("execution_mode"),
            "live_submit_authorized": runtime.get("live_submit_authorized"),
            "calls_order_gateway": runtime.get("calls_order_gateway"),
            "places_orders": runtime.get("places_orders"),
            "policy_scope": policy.get("authority_scope"),
            "runtime_config": runtime_path.name,
            "minted_at_utc": runtime.get("minted_at_utc"),
        },
    }


def collect_center_width(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """The two scalars that move the served distribution, per stage.

    ``delta_c`` slides the centre, ``width_lambda`` stretches or squeezes it.
    They are fitted per stage and must stay per stage: P0 sees a model blend,
    P1 sees that blend after the day's own observations have narrowed it, and
    one pair of numbers cannot be right for both.
    """

    if not _table_exists(conn, "calibration_center_width_table"):
        return []
    served = {
        str(stage): rest
        for stage, *rest in conn.execute(
            "SELECT stage, delta_c, width_lambda, fitted_at_utc,"
            " serving_day_count, evidence_json"
            " FROM calibration_center_width_table WHERE activated=1"
        )
    }
    journal: dict[str, list[Any]] = {}
    if _table_exists(conn, "calibration_center_width_fit_journal"):
        for stage, *rest in conn.execute(
            "SELECT stage, fitted_at_utc, outcome, delta_c, width_lambda,"
            " serving_day_count, serving_cell_count, forward_nll_gain,"
            " evidence_json"
            " FROM calibration_center_width_fit_journal"
            " ORDER BY fitted_at_utc DESC"
        ):
            journal.setdefault(str(stage), list(rest))
    rows = []
    for stage in ("P0", "P1"):
        active = served.get(stage)
        last = journal.get(stage)
        evidence: dict[str, Any] = {}
        if active:
            try:
                evidence = json.loads(active[4])
            except (ValueError, TypeError):
                evidence = {}
        outcome = str(last[1]) if last else ""
        if active:
            # P0 is served by charter 281's regression; these scalars only
            # shape its fallback vector (user 2026-11-02 「改成回退链」).
            state, health = ("回退链在用", "green") if stage == "P0" else ("已生效", "green")
        elif outcome == "NOT_WIRED":
            state, health = "未接线", "amber"
        elif outcome == "ACCUMULATING":
            state, health = "攒证据中", "amber"
        elif outcome == "REFUSED_FORWARD":
            state, health = "试算后更差，不采用", "green"
        elif outcome == "INCUMBENT_VETOED":
            # Charter 138: the lane retired its own pair because undoing it
            # beat serving it.  No active row here is a verdict, not a hole,
            # and identity is what the stage is deliberately serving.
            state, health = "现役被否决退役 · 按恒等服务", "green"
        else:
            state, health = "无记录", "amber"
        rows.append({
            "stage": stage,
            "meaning": STAGE_MEANING.get(stage, ""),
            "state": state,
            "health": health,
            # No activated row is not "no data": the runtime serves the
            # identity pair in that case, which is a served decision and
            # the one P1 is living under.  Printing "—" for it read as a
            # hole in the page (user report, 2026-09-12: "p1无数据") and
            # hid the fact that P1's untouched width is currently the
            # right one -- its only fitted row, 0.825 from 2026-08-16,
            # would narrow a distribution that measures 9% too narrow
            # already.
            "delta_c": active[0] if active else 0.0,
            "width_lambda": active[1] if active else 1.0,
            "served_identity": active is None,
            # Served scalars come from the active row; the evidence behind
            # them comes from the newest journal entry, because the active
            # row is only rewritten when the scalars change and would
            # otherwise report a fit age of however long they have held.
            "fitted_at_utc": str(last[0]) if last else (
                active[2] if active else None
            ),
            "fit_age_hours": _age_hours(
                str(last[0]) if last else (active[2] if active else None)
            ),
            "serving_days": (
                int(last[4]) if last
                else (int(active[3]) if active else 0)
            ),
            "serving_cells": (
                int(last[5]) if last
                else evidence.get("serving_cell_count")
            ),
            "forward_nll_gain": (
                float(last[6]) if last else evidence.get("forward_nll_gain")
            ),
            "last_outcome": outcome,
            # Charter 228: what the newest nightly refit decided and on what
            # -- the candidate against the incumbent on both proper scores,
            # and the veto (would undoing the incumbent be better).  The
            # retired NLL-gain threshold is not printed: it no longer gates.
            "verdict": _center_width_verdict(last[7] if last else None),
            **_refit_countdown(
                int(last[4]) if last else (int(active[3]) if active else 0)
            ),
            **_evidence_clock(conn, stage),
        })
    return rows


def _center_width_verdict(evidence_json: Any) -> dict[str, Any] | None:
    """The newest refit's two-score verdict, off its journal row (charter 228)."""

    try:
        evidence = json.loads(evidence_json) if evidence_json else None
    except (TypeError, ValueError):
        return None
    if not isinstance(evidence, Mapping):
        return None
    veto = evidence.get("incumbent_veto") or {}
    gate = veto.get("gate") or {}
    return {
        "gate_rule": evidence.get("gate_rule"),
        "candidate_delta_c": evidence.get("absolute_delta_c"),
        "candidate_width_lambda": evidence.get("absolute_width_lambda"),
        # Candidate minus incumbent, forward: positive is the candidate
        # scoring better on that score.
        "logscore_gain": evidence.get("forward_nll_gain"),
        "brier_gain": evidence.get("forward_brier_gain"),
        "forward_days": evidence.get("forward_day_count"),
        "forward_cells": evidence.get("forward_cell_count"),
        # Undoing the incumbent minus keeping it: positive is keeping it
        # scoring better; the interval is the station-day bootstrap's.
        "veto_logscore": gate.get("d_logscore"),
        "veto_logscore_ci": gate.get("ci_logscore"),
        "veto_brier": gate.get("d_brier"),
        "veto_brier_ci": gate.get("ci_brier"),
        "veto_days": veto.get("day_count"),
    }


def _refit_countdown(serving_days: int) -> dict[str, Any]:
    """How many more days before this stage may refit, said out loud.

    The card carried the two numbers -- "证据 2 天 / 需 8 天" -- in the same
    muted line as the cell count, and a reader who wants to know when a
    stale scalar can be corrected had to subtract them (user ruling,
    2026-09-12).  P0 is the case that made it matter: it serves a width
    fitted 2026-09-03, three days before the climate blend came out from
    under it, and the only thing standing between that and a clean refit
    is the day count.

    The date is an estimate and says so: a day counts only if it carried
    enough serving cells, so one calendar day is an upper bound on
    progress, and the date can only slip -- it slips all the way back to
    the start whenever the served version moves, which is what the
    evidence clock below the countdown is for.
    """

    try:
        from bayes_basket_target.center_width_store import MIN_QUALIFYING_DAYS
    except ImportError:
        return {"days_remaining": None, "earliest_refit_date": None}
    remaining = max(0, int(MIN_QUALIFYING_DAYS) - int(serving_days))
    return {
        "days_remaining": remaining,
        "earliest_refit_date": (
            (date.today() + timedelta(days=remaining)).isoformat()
            if remaining else None
        ),
    }


def _evidence_clock(conn: sqlite3.Connection, stage: str) -> dict[str, Any]:
    """Why this stage is still accumulating: where its floor sits and who set it.

    The fit's evidence floor is the latest of three bounds, and the AST
    fingerprint is the one that moves without anyone deciding anything: it
    hashes the serving functions, so a commit that only records a receipt
    or opens an inert replay door resets the floor exactly as a genuine
    arithmetic change does.  Measured 2026-08-27, three P0 generations
    landed in four hours and P1 has never once held a fingerprint for the
    eight days the layer needs.  Without this on the page the layer just
    reads "攒证据中" forever with nothing saying what keeps restarting it.
    """

    out: dict[str, Any] = {
        "min_qualifying_days": None,
        "ast_fingerprint": None,
        "ast_first_seen_utc": None,
        "ast_generations": None,
        "ast_days_held": None,
        "ast_longest_quiet_days": None,
        "watchdog_discrepancy": None,
        "served_version": None,
    }
    try:
        from bayes_basket_target import serving_arithmetic
        from bayes_basket_target.center_width_store import MIN_QUALIFYING_DAYS
    except ImportError:
        return out
    out["min_qualifying_days"] = MIN_QUALIFYING_DAYS
    try:
        # Charter 284 补记三: it joins envelopes older than the hot window.
        history = _history_conn(conn, (
            "basket_probability_envelope", *MAIN_COLD_TABLES,
        ))
        try:
            alarm = serving_arithmetic.watchdog(history, stage=stage)
        finally:
            if history is not conn:
                history.close()
        out["watchdog_discrepancy"] = bool(alarm.get("discrepancy"))
        out["served_version"] = alarm.get("served_version")
    except (sqlite3.OperationalError, SectionNotReady):
        pass
    try:
        current = serving_arithmetic.fingerprint(stage)
        stamps = [
            (str(sha), str(seen))
            for sha, seen in conn.execute(
                "SELECT fingerprint_sha256, first_seen_utc"
                " FROM calibration_serving_arithmetic"
                " WHERE stage=? ORDER BY first_seen_utc",
                (stage,),
            )
        ]
    except sqlite3.OperationalError:
        return out
    if not stamps:
        return out
    out["ast_generations"] = len(stamps)
    seen_by_sha = {sha: seen for sha, seen in stamps}
    first_seen = seen_by_sha.get(str(current or ""))
    if first_seen:
        out["ast_fingerprint"] = str(current)[:10]
        out["ast_first_seen_utc"] = first_seen
        held = _age_hours(first_seen)
        out["ast_days_held"] = None if held is None else held / 24.0
    moments = [seen for _sha, seen in stamps]
    gaps = [
        (_age_hours(a) or 0.0) - (_age_hours(b) or 0.0)
        for a, b in zip(moments, moments[1:])
    ]
    newest_age = _age_hours(moments[-1])
    if newest_age is not None:
        gaps.append(newest_age)
    if gaps:
        out["ast_longest_quiet_days"] = max(gaps) / 24.0
    return out


# Thresholds for the six-layer scorecard.  Every one of them is anchored to
# something the system already means, not to a number from a textbook:
#
# * temperature errors are counted in RUNGS, never in degrees.  The ladder is
#   not one width: a Fahrenheit book steps two degrees F per rung (1.11C) and
#   a Celsius book one degree C, and 35 of the 46 stations are Celsius.  A
#   fixed degree tolerance would hold the two books to different standards,
#   and a rung is also the thing being traded -- picking the bucket is the
#   decision, so "off by one rung" is the error that costs money.  Half a
#   rung of bias is where the centre starts landing on the wrong rung
#   systematically; a full rung is where it usually does.
# * probability scores are judged against the same climatology baseline the
#   OOS gate uses, because a raw CRPS is not comparable across stations.
# * spread is judged against realised error: a calibrated ensemble states an
#   uncertainty that matches the error it actually makes (spread-skill ~ 1).
#   Too narrow is overconfidence, too wide is an ensemble saying nothing.
# * ECE is in probability units, where 5% is the usual "well calibrated" bar.
# * bootstrap width is relative, because it answers only "do we have enough
#   days to trust the number above", not "is the number good".
SCORECARD_THRESHOLDS = {
    "bias_rungs": (0.3, 0.8),        # |bias| in market rungs, either book
    "mae_rungs": (1.0, 1.5),         # one rung / one and a half rungs
    "crps_skill": (0.10, 0.0),       # share better than climatology, higher better
    "brier_skill": (0.10, 0.0),      # ditto
    "pit_deviation": (0.04, 0.08),   # max |empirical - uniform| over PIT bins
    "ece": (0.05, 0.10),             # expected calibration error
    "conditional_gap": (0.05, 0.10),  # worst well-populated reliability bin
    "weight_distance": (0.10, 0.25),       # half-L1 gap, served vs production re-solve
    "spread_skill": (0.20, 0.45),    # |ratio - 1|, ensemble spread vs realised error
    "ci_relative": (0.15, 0.30),     # bootstrap half-width / value
}


# Where the truth lands relative to the distribution the seat is built on,
# split by how wide that distribution called itself (2026-09-05, user asked
# for the sigma-tier landing table on the page).  The centre/width section
# above says what the layer *does*; this says whether what it serves is
# where the day actually went, which is the question the seat rule and the
# positive-EV gate both read through the mean+-1 window.
# The cuts ABOVE production's last width-tier boundary are the page's own:
# the serving path has one tier up there, and splitting it is a reading
# choice about where flat days land, not a claim about the axis.
CENTER_LANDING_DISPLAY_CUTS = (2.5, 3.0)
CENTER_LANDING_FLAT_RUNGS = 2.5
_CENTER_LANDING_WORDS = ("尖", "中", "宽", "平", "最平")


def _rungs(value: float) -> str:
    """1.44 and 2.0, not 1.44 and 2 -- these are read side by side."""

    return f"{value:.1f}" if float(value).is_integer() else f"{value:g}"


def _center_landing_tiers() -> tuple[tuple[float, float, str, str], ...]:
    """The sigma tiers this page slices on, read off the serving path.

    The lower cuts are NOT the page's to choose.  They are
    ``WIDTH_TIER_BOUNDARIES_RUNGS`` -- the boundaries the width fit and the
    serving transform share, whose first value is also ``SIGMA_FLOOR_RUNGS``
    (1.44 rungs: below it the served claim's standardised error has sd
    0.95, above it 0.67, measured 2026-09-05).  They were copied here as
    literals when this table was added, and a copied boundary is how a page
    ends up slicing on an axis production has moved off: the boundaries are
    a research switch (``PM_CENTER_WIDTH_TIER_BOUNDARIES``), so they can
    change without anyone opening this file.  Read them instead, and fall
    back to the measured pair only if the package cannot be imported --
    with the fallback stated as one number in one place.
    """

    try:                                             # noqa: PLC0415
        from bayes_basket_target.center_width_calibration import (
            WIDTH_TIER_BOUNDARIES_RUNGS as served,
        )
        bounds = tuple(sorted(float(value) for value in served))
    except Exception:                                # pragma: no cover
        bounds = (1.44, 2.0)
    cuts = list(bounds) + [
        cut for cut in CENTER_LANDING_DISPLAY_CUTS if cut > bounds[-1]
    ]
    edges = [0.0] + cuts + [99.0]
    tiers = []
    for index, (low, high) in enumerate(zip(edges, edges[1:])):
        word = (
            _CENTER_LANDING_WORDS[index]
            if index < len(_CENTER_LANDING_WORDS)
            else f"第{index + 1}档"
        )
        if index == 0:
            label = f"{word} <{_rungs(high)}"
        elif high >= 99.0:
            label = f"{word} ≥{_rungs(low)}"
        else:
            label = f"{word} {_rungs(low)}-{_rungs(high)}"
        key = ("narrow", "mid", "wide", "flat", "flattest")[index] \
            if index < 5 else f"tier{index}"
        tiers.append((low, high, key, label))
    return tuple(tiers)


CENTER_LANDING_TIERS = _center_landing_tiers()
CENTER_LANDING_STAGE_MEANING = {
    "P0": "开仓：模型融合出的第一版概率",
    "P_seb": "盘中物理：纯 SEB 实况物理后验（未与 P0 融合）",
    "P1": "盯盘：当天实测进来后的滚动更新",
}


def _center_landing_bootstrap(
    by_day: dict[str, list[float]], draws: int = 600, seed: int = 11
) -> tuple[float | None, float | None]:
    """A 95% interval for the mean, resampling whole days.

    The day is the unit because one weather day is shared across stations:
    resampling cells would call a fleet-wide warm day forty-five
    independent observations and shrink the interval to nothing.
    """

    days = list(by_day)
    if not days:
        return None, None
    rng = random.Random(seed)
    means = []
    for _ in range(draws):
        pick = [rng.choice(days) for _ in days]
        values = [value for day in pick for value in by_day[day]]
        if values:
            means.append(sum(values) / len(values))
    if not means:
        return None, None
    means.sort()
    return (
        means[int(0.025 * (len(means) - 1))],
        means[int(0.975 * (len(means) - 1))],
    )


def _stored_seat_shapes(
    conn: sqlite3.Connection | None = None,
) -> dict[tuple[str, str, str], dict[str, Any]]:
    """Charter 131's seat window for every served cell, as the backend
    board-readings job computed it (``board_readings.seat_windows``).

    Read, not computed (user rulings 2026-10-02 「只读是读后端算出来的」 /
    「新开一个后端读数任务」): keyed on (station, event date, the cell's
    decision instant), which is how a serving cell names itself.  A cell the
    job has not reached yet has no seat until its next run.  ``conn`` is
    unused; the readings live beside the store, not in it.
    """

    from bayes_basket_target.board_readings import load_reading  # noqa: PLC0415

    reading = load_reading("seat_windows") or {}
    seats: dict[tuple[str, str, str], dict[str, Any]] = {}
    for key, seat in ((reading.get("value") or {}).get("seats") or {}).items():
        parts = str(key).split("|")
        if seat and len(parts) == 3:
            seats[(parts[0], parts[1], parts[2])] = seat
    return seats


def _center_landing_group(
    members: Sequence[Mapping[str, Any]], **head: Any
) -> dict[str, Any]:
    """One row of the landing table: bias, interval, and the window accounts.

    The seat, mode and retired-window columns average over the cells that
    have that window (a cell the runtime would not seat has no seat window
    but still lands somewhere), so ``seat_cells`` travels with them.
    """

    errors = [float(row["error"]) for row in members]
    count = len(errors)
    mean_error = sum(errors) / count
    spread = (
        math.sqrt(
            sum((value - mean_error) ** 2 for value in errors) / (count - 1)
        )
        if count > 1 else None
    )
    by_event: dict[str, list[float]] = {}
    for row in members:
        by_event.setdefault(str(row["event_date"]), []).append(
            float(row["error"])
        )
    low, high = _center_landing_bootstrap(by_event)

    def _account(prefix: str) -> dict[str, Any]:
        have = [row for row in members if row.get(f"{prefix}_claim") is not None]
        if not have:
            return {
                f"{prefix}_cells": 0,
                f"{prefix}_claim": None,
                f"{prefix}_cover": None,
                f"{prefix}_ratio": None,
            }
        claim = sum(float(row[f"{prefix}_claim"]) for row in have) / len(have)
        cover = sum(int(row[f"{prefix}_hit"]) for row in have) / len(have)
        return {
            f"{prefix}_cells": len(have),
            f"{prefix}_claim": claim,
            f"{prefix}_cover": cover,
            f"{prefix}_ratio": cover / claim if claim > 0.0 else None,
        }

    seated = [row for row in members if row.get("seat_claim") is not None]
    out: dict[str, Any] = dict(head)
    out.update({
        "cells": count,
        "bias_rungs": mean_error,
        "ci_low": low,
        "ci_high": high,
        "median_rungs": sorted(errors)[count // 2],
        "sd_rungs": spread,
        "warm_share": sum(1 for value in errors if value > 0.0) / count,
        # Among the cells with a seat: the skew state comes with the seat
        # the backend computed, and a cell without one has none.
        "skewed_share": (
            sum(1 for row in seated if int(row.get("sign") or 0) != 0)
            / len(seated) if seated else None
        ),
        "same_window_share": (
            sum(1 for row in seated if row.get("same_window")) / len(seated)
            if seated else None
        ),
        "significant": bool(
            low is not None and high is not None
            and (low > 0.0 or high < 0.0)
        ),
    })
    out.update(_account("seat"))
    out.update(_account("mode"))
    out.update(_account("legacy"))
    return out


# The product's north star and its panel (user, 2026-09-23: 北极星指标是离散
# 温度桶概率的 Reliability 和 Resolution; charter 211, 2026-09-24: the model's
# only objective is the discrete bucket distribution P(Y=k|X), judged on
# bucket Brier + LogScore + Reliability + Resolution; RMSE and CRPS are
# intermediate diagnostics, shown but never a verdict).  Scored on the
# served cells the landing table already reads, so there is one sample and
# no second scan of the book.
#
# The Murphy decomposition follows the fusion-weight study's convention
# (docs/research/fusion_weight_comparison_20260922/pareto_metrics): every
# bucket is a one-vs-rest event, a station-day carries mass one split evenly
# over its K buckets, and the probability bins are fixed in advance.  Same
# bins and weights, so the served numbers here and the candidate numbers in
# the study read on one scale.  The binning correction is kept, never
# dropped: mean bucket Brier = REL - RES + UNC + correction.
CORE_RELIABILITY_EDGES = (
    0.0, 0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0,
)
# The floor the width and band lanes' own ``_cell_nll`` scores a
# zero-probability hit at (13.8 nats); the page counts those hits beside it.
CORE_NLL_FLOOR = 1e-6
CORE_ROLLING_DAYS = 7


def _core_cell(
    probabilities: Mapping[str, float],
    keys: Sequence[str],
    settled: str,
    mean_c: float,
    actual: float,
    rung_c: float,
) -> dict[str, Any]:
    """One served cell's RMSE / CRPS / NLL inputs and its bucket vector."""

    total = sum(float(probabilities[key]) for key in keys)
    ordered = [float(probabilities[key]) / total for key in keys]
    hit = keys.index(settled)
    cumulative = crps_rungs = 0.0
    for index, value in enumerate(ordered):
        cumulative += value
        crps_rungs += (cumulative - (1.0 if index >= hit else 0.0)) ** 2
    p_hit = ordered[hit]
    return {
        "error_c": float(mean_c) - float(actual),
        # Rung-spaced ladder: the discrete CRPS in rungs times the rung's
        # width in degrees is the CRPS of the step CDF in degrees.
        "crps_c": crps_rungs * float(rung_c),
        "nll": -math.log(max(p_hit, CORE_NLL_FLOOR)),
        "zero_hit": p_hit <= 0.0,
        "probabilities": ordered,
        "hit": hit,
    }


def _core_murphy(cells: Sequence[tuple[float, Mapping[str, Any]]]) -> dict[str, Any]:
    """REL / RES / UNC / binning correction over weighted served cells."""

    bins = len(CORE_RELIABILITY_EDGES) - 1
    stats = [[0.0] * 5 for _ in range(bins)]  # W, P, Y, P^2, PY
    for weight, core in cells:
        share = weight / len(core["probabilities"])
        for index, value in enumerate(core["probabilities"]):
            happened = 1.0 if index == core["hit"] else 0.0
            # [lo, hi) bins, the study's ``searchsorted(side='right') - 1``.
            slot = min(bins - 1, max(0, bisect_right(
                CORE_RELIABILITY_EDGES, value) - 1))
            row = stats[slot]
            row[0] += share
            row[1] += share * value
            row[2] += share * happened
            row[3] += share * value * value
            row[4] += share * value * happened
    total = sum(row[0] for row in stats)
    if total <= 0.0:
        return {}
    base = sum(row[2] for row in stats) / total
    reliability = resolution = ece = 0.0
    diagram = []
    for index, (w, p, y, _p2, _py) in enumerate(stats):
        if w <= 0.0:
            continue
        reliability += (p - y) ** 2 / w
        resolution += w * (y / w - base) ** 2
        ece += abs(p - y)
        diagram.append({
            "lo": CORE_RELIABILITY_EDGES[index],
            "hi": CORE_RELIABILITY_EDGES[index + 1],
            "weight": w / total, "promised": p / w, "happened": y / w,
        })
    reliability /= total
    resolution /= total
    uncertainty = base * (1.0 - base)
    brier = (
        sum(row[3] for row in stats) - 2.0 * sum(row[4] for row in stats)
        + sum(row[2] for row in stats)
    ) / total
    return {
        "reliability": reliability, "resolution": resolution,
        "uncertainty": uncertainty, "mean_bucket_brier": brier,
        "binning_correction": brier - (reliability - resolution + uncertainty),
        "ece": ece / total, "base_rate": base, "diagram": diagram,
    }


def _core_metrics(entries: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Station-day-weighted north star and the three constraints.

    A station-day counts once however many three-hour cells it served, the
    same rule the fusion study and the scorecard hold.
    """

    cells = [row for row in entries if row.get("core")]
    if not cells:
        return {}
    copies = Counter((row["station"], row["event_date"]) for row in cells)
    weighted = [
        (1.0 / copies[(row["station"], row["event_date"])], row["core"])
        for row in cells
    ]
    total = sum(weight for weight, _core in weighted)

    def _mean(key: str) -> float:
        return sum(weight * float(core[key]) for weight, core in weighted) / total

    out = {
        "rmse_c": math.sqrt(sum(
            weight * core["error_c"] ** 2 for weight, core in weighted
        ) / total),
        "bias_c": _mean("error_c"),
        "crps_c": _mean("crps_c"),
        "nll": _mean("nll"),
        "zero_hits": sum(1 for _weight, core in weighted if core["zero_hit"]),
        "bucket_brier": sum(
            weight * sum(
                (value - (1.0 if index == core["hit"] else 0.0)) ** 2
                for index, value in enumerate(core["probabilities"])
            )
            for weight, core in weighted
        ) / total,
        "cells": len(cells),
        "station_days": len(copies),
        "event_days": len({day for _station, day in copies}),
    }
    out.update(_core_murphy(weighted))
    return out


def _core_daily(entries: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Per event day, plus the north star pooled over the trailing week.

    A single day's REL/RES rests on ~45 station-days and swings with the
    weather; the trailing seven days is the line to read, the day's own
    value rides along.
    """

    by_day: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in entries:
        if row.get("core"):
            by_day[str(row["event_date"])].append(row)
    days = sorted(by_day)
    out = []
    for position, day in enumerate(days):
        own = _core_metrics(by_day[day])
        trailing = [
            row for earlier in days[max(0, position - CORE_ROLLING_DAYS + 1):position + 1]
            for row in by_day[earlier]
        ]
        copies = Counter((row["station"], row["event_date"]) for row in trailing)
        pooled = _core_murphy([
            (1.0 / copies[(row["station"], row["event_date"])], row["core"])
            for row in trailing
        ]) if trailing else {}
        out.append({
            "event_date": day,
            "station_days": own.get("station_days"),
            "rmse_c": own.get("rmse_c"),
            "crps_c": own.get("crps_c"),
            "nll": own.get("nll"),
            "bucket_brier": own.get("bucket_brier"),
            "reliability": own.get("reliability"),
            "resolution": own.get("resolution"),
            "reliability_7d": pooled.get("reliability"),
            "resolution_7d": pooled.get("resolution"),
        })
    return out


#: Each closed (stage, station, day)'s landing cells, kept by paged runs
#: (``_landing_entries``).
RENDER_CLOSED_LANDING_CELLS = "_closed_landing_cells.json"
RENDER_COLD_BRIDGE_HISTORY_MEMO = "_cold_bridge_history_memo.json"
#: Charter 281 live pure-native p0_ngr launch UTC (calibrated_native_cross_ensemble_p0_v35):
#: from this instant on, P0 station calibration windows exclude retired pre-p0_ngr
#: consensus-bridge / center-width envelopes.
CHARTER_281_P0_NGR_LIVE_START_UTC = "2026-11-25T03:00:00Z"
#: Charter 285 live P0+MOS Bayes launch UTC: from this instant on, P1 scoring
#: admits only live ``p0_mos_bayes_*`` envelopes and excludes retired legacy
#: ``p1_joint_likelihood_*`` side-evidence rows.
CHARTER_285_MOS_LIVE_START_UTC = "2026-11-24T00:00:00Z"
#: Headline recent window (settled event days) for North Star cards so
#: current-chain accuracy is not diluted by two-month-old retired versions.
CORE_RECENT_DAYS = 7


def _landing_memo_salt() -> str:
    """What a kept day's cells were built by: the cell sampling, the entry,
    and the centre rule the entry reads."""

    from bayes_basket_target import center_width_store  # noqa: PLC0415

    parts = [
        "landing_cell_memo_v2", CHARTER_285_MOS_LIVE_START_UTC, _center_landing_salt(),
        _loaded_source(_center_landing_entry), _loaded_source(_core_cell),
        _loaded_source(center_width_store.serving_cells_by_day),
        _loaded_source(center_width_store._serving_cell),
    ]
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def _bridge_history_cold_schema(conn: sqlite3.Connection) -> str | None:
    """Return the attached cold schema name (e.g. ``cold_1``) when
    ``basket_probability_bridge_history`` is backed by a cold-history TEMP VIEW."""

    row = conn.execute(
        "SELECT sql FROM sqlite_temp_master"
        " WHERE type='view' AND name='basket_probability_bridge_history'"
    ).fetchone()
    if not row or not row[0]:
        return None
    match = re.search(
        r'\bFROM\s+(cold_\d+)\."?basket_probability_bridge_history"?',
        str(row[0]),
    )
    return match.group(1) if match else None


def _cold_db_file_signature(conn: sqlite3.Connection, cold_schema: str) -> str | None:
    """Stable ``path|mtime_ns|size`` key for an on-disk attached cold SQLite file.

    Returns ``None`` for ``:memory:`` or missing files so unit tests never read
    or write shared memo files.
    """

    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
    except sqlite3.Error:
        return None
    db_file = next((str(r[2] or "") for r in rows if str(r[1]) == cold_schema), "")
    if not db_file:
        return None
    try:
        path = Path(db_file).resolve()
        st = path.stat()
    except OSError:
        return None
    if st.st_size <= 0:
        return None
    return f"{path}|{st.st_mtime_ns}|{st.st_size}"


def _cold_bridge_history_unbounded_spans(
    conn: sqlite3.Connection, cold_schema: str, stage: str,
) -> list[tuple[str, str, str, str]]:
    """Unbounded ``(station_id, event_date, first_utc, last_utc)`` spans for
    ``cold_schema.basket_probability_bridge_history``, memoized on hot SSD by
    the cold archive file's ``(path, mtime_ns, size)`` so renders do not re-scan
    the external USB HDD when ``weather_cold`` is unchanged."""

    sig = _cold_db_file_signature(conn, cold_schema)
    memo = _load_closed_readings(RENDER_COLD_BRIDGE_HISTORY_MEMO) if sig else {}
    if sig and memo.get("sig") == sig:
        cached_spans = (memo.get("spans") or {}).get(stage)
        if isinstance(cached_spans, list):
            return [
                (str(row[0]), str(row[1]), str(row[2]), str(row[3]))
                for row in cached_spans
                if isinstance(row, (list, tuple)) and len(row) == 4
            ]
    has_asof = conn.execute(
        f"SELECT 1 FROM {cold_schema}.sqlite_master"
        " WHERE type='index' AND name='basket_probability_bridge_history__cold_asof_idx'"
    ).fetchone()
    cold_hint = (
        " INDEXED BY basket_probability_bridge_history__cold_asof_idx"
        if has_asof else ""
    )
    rows_out = [
        (str(station), str(day), str(first), str(last))
        for station, day, first, last in conn.execute(
            "SELECT station_id, event_date, MIN(decision_at_utc), MAX(decision_at_utc)"
            f" FROM {cold_schema}.basket_probability_bridge_history{cold_hint}"
            " WHERE stage=?"
            " GROUP BY station_id, event_date",
            (stage,),
        )
        if first is not None and last is not None
    ]
    if sig:
        next_memo = dict(memo) if memo.get("sig") == sig else {"sig": sig}
        spans_map = dict(next_memo.get("spans") or {})
        spans_map[stage] = [list(item) for item in rows_out]
        next_memo["spans"] = spans_map
        _save_closed_readings(RENDER_COLD_BRIDGE_HISTORY_MEMO, next_memo)
    return rows_out


def _cold_bridge_history_stage_counts(
    conn: sqlite3.Connection, cold_schema: str,
) -> tuple[dict[str, int], int | None]:
    """Per-stage row counts and ``MAX(rowid)`` of ``cold_schema.basket_probability_bridge_history``,
    memoized on hot SSD by the cold archive file's ``(path, mtime_ns, size)``."""

    sig = _cold_db_file_signature(conn, cold_schema)
    memo = _load_closed_readings(RENDER_COLD_BRIDGE_HISTORY_MEMO) if sig else {}
    if sig and memo.get("sig") == sig and isinstance(memo.get("counts"), dict) and "max_rowid" in memo:
        counts = {str(k): int(v) for k, v in memo["counts"].items()}
        max_rid = memo["max_rowid"]
        return counts, (int(max_rid) if max_rid is not None else None)
    counts = {
        str(stage): int(cnt)
        for stage, cnt in conn.execute(
            f"SELECT stage, COUNT(*) FROM {cold_schema}.basket_probability_bridge_history"
            " WHERE stage IN ('P0', 'P1') GROUP BY stage"
        )
    }
    max_row = conn.execute(
        f"SELECT MAX(rowid) FROM {cold_schema}.basket_probability_bridge_history"
    ).fetchone()
    max_rowid = int(max_row[0]) if max_row and max_row[0] is not None else None
    if sig:
        next_memo = dict(memo) if memo.get("sig") == sig else {"sig": sig}
        next_memo["counts"] = counts
        next_memo["max_rowid"] = max_rowid
        _save_closed_readings(RENDER_COLD_BRIDGE_HISTORY_MEMO, next_memo)
    return counts, max_rowid


def _bridge_history_span_query(
    conn: sqlite3.Connection,
    *,
    stage: str,
    min_decided: str | None = None,
    max_decided: str | None = None,
) -> dict[tuple[str, str], list[str]]:
    """Per-(station_id, event_date) ``[MIN(decision_at_utc), MAX(decision_at_utc)]``
    over ``basket_probability_bridge_history``, avoiding full cold-view scans.

    When cold history is attached, ``basket_probability_bridge_history`` is a
    ``UNION ALL`` TEMP VIEW with a per-row ``NOT EXISTS`` anti-join against
    ``main``.  SQLite cannot satisfy an unbounded ``GROUP BY`` on that view via
    covering indexes; instead it walks ``stage_decided_idx`` across the whole
    cold archive on USB HDD with heap lookups and a temp B-tree (~600s/stage).
    Because ``MIN`` and ``MAX`` are idempotent over exact-rowid overlaps between
    ``main`` and ``cold_*``, querying ``main`` and ``cold_*`` separately (using
    the time-bounded ``(stage, decision_at_utc)`` index when bounded, or hot-SSD
    memoized ``cold_*`` spans when unbounded) returns the exact same spans.
    """

    where = ["stage=?"]
    params: list[Any] = [stage]
    if min_decided:
        where.append("decision_at_utc>=?")
        params.append(str(min_decided))
    if max_decided:
        where.append("decision_at_utc<?")
        params.append(str(max_decided))
    where_sql = " AND ".join(where)
    has_scope_idx = bool(
        conn.execute(
            "SELECT 1 FROM main.sqlite_master"
            " WHERE type='index' AND name='basket_probability_bridge_history_stage_scope_idx'"
        ).fetchone()
    )
    main_hint = (
        " INDEXED BY basket_probability_bridge_history_stage_scope_idx"
        if has_scope_idx else ""
    )
    cold_schema = _bridge_history_cold_schema(conn)
    if not cold_schema:
        return {
            (str(station), str(day)): [str(first), str(last)]
            for station, day, first, last in conn.execute(
                "SELECT station_id, event_date, MIN(decision_at_utc), MAX(decision_at_utc)"
                f" FROM basket_probability_bridge_history{main_hint} WHERE {where_sql}"
                " GROUP BY station_id, event_date",
                params,
            )
            if first is not None and last is not None
        }
    spans: dict[tuple[str, str], list[str]] = {}
    for station, day, first, last in conn.execute(
        "SELECT station_id, event_date, MIN(decision_at_utc), MAX(decision_at_utc)"
        f" FROM main.basket_probability_bridge_history{main_hint} WHERE {where_sql}"
        " GROUP BY station_id, event_date",
        params,
    ):
        if first is not None and last is not None:
            spans[(str(station), str(day))] = [str(first), str(last)]
    unbounded_cold = _cold_bridge_history_unbounded_spans(conn, cold_schema, stage)
    if not min_decided and not max_decided:
        cold_iter = unbounded_cold
    else:
        cold_iter = []
        for st_c, day_c, first_c, last_c in unbounded_cold:
            if min_decided and last_c < str(min_decided):
                continue
            if max_decided and first_c >= str(max_decided):
                continue
            if (not min_decided or first_c >= str(min_decided)) and (
                not max_decided or last_c < str(max_decided)
            ):
                cold_iter.append((st_c, day_c, first_c, last_c))
                continue
            c_where = ["station_id=?", "event_date=?", "stage=?"]
            c_params: list[Any] = [st_c, day_c, stage]
            if min_decided:
                c_where.append("decision_at_utc>=?")
                c_params.append(str(min_decided))
            if max_decided:
                c_where.append("decision_at_utc<?")
                c_params.append(str(max_decided))
            row = conn.execute(
                "SELECT MIN(decision_at_utc), MAX(decision_at_utc)"
                f" FROM {cold_schema}.basket_probability_bridge_history"
                f" WHERE {' AND '.join(c_where)}",
                c_params,
            ).fetchone()
            if row and row[0] is not None and row[1] is not None:
                cold_iter.append((st_c, day_c, str(row[0]), str(row[1])))
    for station_s, day_s, first_s, last_s in cold_iter:
        key = (station_s, day_s)
        prev = spans.get(key)
        if prev is None:
            spans[key] = [first_s, last_s]
        else:
            if first_s < prev[0]:
                prev[0] = first_s
            if last_s > prev[1]:
                prev[1] = last_s
    return spans


def _bridge_history_exact_scope_span(
    conn: sqlite3.Connection,
    *,
    stage: str,
    station: str,
    day: str,
    cold_schema: str | None,
) -> tuple[str | None, str | None]:
    """Exact ``(MIN(decision_at_utc), MAX(decision_at_utc))`` for one
    ``(stage, station_id, event_date)`` via covering-index seeks on ``main``
    (``stage_scope_idx``) and ``cold_*`` (``cold_asof_idx``), never scanning
    table heaps across a 14-day lookback window."""

    if not cold_schema:
        row = conn.execute(
            "SELECT MIN(decision_at_utc), MAX(decision_at_utc)"
            " FROM basket_probability_bridge_history"
            " WHERE stage=? AND station_id=? AND event_date=?",
            (stage, station, day),
        ).fetchone()
        return (str(row[0]), str(row[1])) if row and row[0] and row[1] else (None, None)
    first_best: str | None = None
    last_best: str | None = None
    for sql, params in (
        (
            "SELECT MIN(decision_at_utc), MAX(decision_at_utc)"
            " FROM main.basket_probability_bridge_history"
            " WHERE stage=? AND station_id=? AND event_date=?",
            (stage, station, day),
        ),
        (
            "SELECT MIN(decision_at_utc), MAX(decision_at_utc)"
            f" FROM {cold_schema}.basket_probability_bridge_history"
            " WHERE station_id=? AND event_date=? AND stage=?",
            (station, day, stage),
        ),
    ):
        row = conn.execute(sql, params).fetchone()
        if not row or row[0] is None or row[1] is None:
            continue
        lo, hi = str(row[0]), str(row[1])
        if first_best is None or lo < first_best:
            first_best = lo
        if last_best is None or hi > last_best:
            last_best = hi
    return first_best, last_best


def _landing_station_day_spans(
    conn: sqlite3.Connection,
    *,
    stage: str,
    floor: str | None,
    until: str | None,
) -> list[tuple[str, str, str, str]]:
    """Station-day decision spans ``(station, day, first, last)`` relevant to
    ``[floor, until)``, preserving exact ``first < floor`` cut detection and
    exact ``last`` bounds for straddling days via covering-index seeks instead
    of multi-day cold heap scans."""

    upper = str(until) if until and not str(until).startswith("9999-") else None
    if not floor and not upper:
        spans = _bridge_history_span_query(conn, stage=stage)
        return [(s, d, bounds[0], bounds[1]) for (s, d), bounds in spans.items()]
    spans = _bridge_history_span_query(
        conn, stage=stage, min_decided=floor, max_decided=upper,
    )
    if not spans:
        return []
    cold_schema = _bridge_history_cold_schema(conn)
    # Only station-days near ``floor`` (event_date <= floor + 7d) can have an
    # earlier decision before ``floor``, and only station-days near ``until``
    # (event_date >= until - 3d) can have a later decision at/after ``until``.
    # Exact per-scope covering seeks check those boundary candidates without
    # scanning multi-day ranges of the cold archive.
    floor_dt = _parse_utc_opt(floor) if floor else None
    upper_dt = _parse_utc_opt(upper) if upper else None
    floor_day_cap = (
        (floor_dt + timedelta(days=7)).date().isoformat()
        if floor_dt is not None else None
    )
    upper_day_min = (
        (upper_dt - timedelta(days=3)).date().isoformat()
        if upper_dt is not None else None
    )
    for (station, day), bounds in spans.items():
        near_floor = bool(floor and (floor_day_cap is None or day <= floor_day_cap))
        near_upper = bool(upper and (upper_day_min is None or day >= upper_day_min))
        if not near_floor and not near_upper:
            continue
        exact_first, exact_last = _bridge_history_exact_scope_span(
            conn, stage=stage, station=station, day=day, cold_schema=cold_schema,
        )
        if exact_first is not None and exact_first < bounds[0]:
            bounds[0] = exact_first
        if exact_last is not None and exact_last > bounds[1]:
            bounds[1] = exact_last
    return [(s, d, bounds[0], bounds[1]) for (s, d), bounds in spans.items()]


def _fetch_p1_pseb_probabilities(
    conn: sqlite3.Connection,
    cell_keys: Sequence[tuple[str, str, str]],
) -> dict[tuple[str, str, str], dict[str, float]]:
    """Point-seek canonical ``P_seb`` bucket distributions for freshly sampled P1 cells.

    Uses covering index ``basket_probability_bridge_history_rank_idx`` joined to
    ``basket_probability_envelope_checkpoint_idx`` (O(log N) per cell, ~4 ms/cell),
    and only runs on uncached ``todo`` cells so closed-day memo hits do zero DB reads.
    """

    if not cell_keys or not _table_exists(conn, "basket_probability_envelope"):
        return {}
    q = (
        "SELECT json_extract(e.lineage_json, '$.mos_bayes_update_json')"
        " FROM basket_probability_bridge_history h"
        " JOIN basket_probability_envelope e ON e.checkpoint_id = h.checkpoint_id"
        " WHERE h.stage='P1' AND h.station_id=? AND h.event_date=? AND h.decision_at_utc=?"
        " LIMIT 1"
    )
    out: dict[tuple[str, str, str], dict[str, float]] = {}
    seen: set[tuple[str, str, str]] = set()
    for st, day, dec in cell_keys:
        if not (st and day and dec):
            continue
        ck = (str(st), str(day), str(dec))
        if ck in seen:
            continue
        seen.add(ck)
        try:
            row = conn.execute(q, ck).fetchone()
        except sqlite3.Error:
            continue
        if not row or not row[0]:
            continue
        try:
            upd = json.loads(row[0])
            sb = upd.get("seb_bayes_p1") if isinstance(upd, Mapping) else None
            pseb = sb.get("canonical_pseb_bucket_probabilities") if isinstance(sb, Mapping) else None
            if isinstance(pseb, Mapping) and pseb:
                out[ck] = {str(k): float(v) for k, v in pseb.items() if v is not None}
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
    return out


def _landing_entries(
    conn: sqlite3.Connection,
    truth: Mapping[tuple[str, str], float],
    stored_seats: Mapping[Any, Any] | None,
    *,
    stage: str,
    floor: str | None,
    until: str | None = None,
) -> dict[str, list[tuple[str, dict[str, Any]]]]:
    """Each event day's landing entries for one stage, decisions from
    ``floor`` on (and before ``until`` when bounded), as ``(decision_at_utc,
    entry)`` in serving order.

    The same cells ``serving_cells_by_day(min_decision_at_utc=floor)``
    yields, each through ``_center_landing_entry``.  A closed station-day
    whose every decision is at or after the floor samples exactly as it
    would with no floor, so a paged run keeps those
    (``RENDER_CLOSED_LANDING_CELLS``, checked against the day's truth) and
    reads only the rest -- from the earliest of their first decisions, the
    floor itself for a day it cuts (user 2026-10-20 「为什么要全量读历史」 /
    「改」: the centre landing re-read every serving cell since the version
    floor three times an hour-to-four, for days long settled).
    """

    from bayes_basket_target.center_width_store import serving_cells_by_day  # noqa: PLC0415

    memo_salt = _landing_memo_salt()
    memo = _load_closed_readings(RENDER_CLOSED_LANDING_CELLS) if _PAGED_RUN else {}
    kept: dict[str, Any] = (
        dict(memo["days"])
        if memo.get("salt") == memo_salt and isinstance(memo.get("days"), dict)
        else {}
    )
    by_day: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    todo: dict[tuple[str, str], bool] = {}
    # The days the floor cuts are read from the floor to their last decision;
    # each whole day over its own decision span, overlapping spans merged.
    # One read from the earliest new day on re-read every held day after it
    # (user 2026-11-03 「前端所有都是改为只读按日增量的部分」).
    whole_spans: list[tuple[str, str]] = []
    cut_through: str | None = None

    def _seated(station: str, day: str, decided: str) -> bool:
        seat = (stored_seats or {}).get((station, day, decided))
        return bool(seat and seat.get("seat_keys"))
    for station, day, first, last in _landing_station_day_spans(
        conn, stage=stage, floor=floor, until=until,
    ):
        key = (str(station), str(day))
        actual = truth.get(key)
        if actual is None or (floor and str(last) < floor):
            continue
        whole_day = not floor or str(first) >= floor
        held = kept.get(f"{stage}|{key[0]}|{key[1]}")
        # A held day is reused while its truth stands and the seats the
        # backend job had stored for its cells are the ones stored now: a
        # settled day takes no new decision, but its seat windows can land
        # after it is first read.
        if (
            whole_day and isinstance(held, dict) and held.get("truth") == actual
            and (
                "seated" not in held
                or held["seated"] == [
                    _seated(key[0], key[1], str(decided)) for decided, _entry in held.get("cells") or []
                ]
            )
        ):
            by_day[key[1]].extend(
                (str(decided), entry) for decided, entry in held.get("cells") or []
            )
            continue
        todo[key] = whole_day
        if whole_day:
            whole_spans.append((str(first), str(last)))
        elif cut_through is None or str(last) > cut_through:
            cut_through = str(last)
    if not todo:
        return by_day
    fresh: dict[tuple[str, str], list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    reads = []
    if cut_through is not None:
        reads.append((str(floor), cut_through, False))
    merged: list[list[str]] = []
    for low, high in sorted(whole_spans):
        if merged and low <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], high)
        else:
            merged.append([low, high])
    reads.extend((low, high, True) for low, high in merged)
    extra_kw: dict[str, Any] = {}
    if stage == "P1" and "exclude_legacy_p1_from" in inspect.signature(serving_cells_by_day).parameters:
        extra_kw["exclude_legacy_p1_from"] = CHARTER_285_MOS_LIVE_START_UTC
    raw_cells: list[tuple[tuple[str, str], dict[str, Any]]] = []
    for low, high, wants_whole in reads:
        for cells in serving_cells_by_day(
            conn, truth, stage=stage, min_decision_at_utc=low, max_decision_at_utc=high,
            **extra_kw,
        ).values():
            for cell in cells:
                key = (str(cell["station_id"]), str(cell["event_date"]))
                if todo.get(key) is not wants_whole:
                    continue
                raw_cells.append((key, cell))
    pseb_map: dict[tuple[str, str, str], dict[str, float]] = (
        _fetch_p1_pseb_probabilities(
            conn,
            [
                (str(c["station_id"]), str(c["event_date"]), str(c.get("decision_at_utc") or ""))
                for _k, c in raw_cells
            ],
        )
        if stage == "P1" and raw_cells
        else {}
    )
    for key, cell in raw_cells:
        ck = (str(cell["station_id"]), str(cell["event_date"]), str(cell.get("decision_at_utc") or ""))
        entry = _center_landing_entry(
            stage, cell, truth, stored_seats,
            pseb_probabilities=pseb_map.get(ck),
        )
        if entry is not None:
            fresh[key].append((str(cell.get("decision_at_utc") or ""), entry))
    for key in todo:
        by_day[key[1]].extend(fresh.get(key) or [])
    # Every whole day is held as soon as it has truth: settled, it takes no
    # new decision, and a truth revision or a newly stored seat reads it again.
    closed = {
        f"{stage}|{key[0]}|{key[1]}": {
            "truth": truth[key], "cells": [list(item) for item in fresh.get(key) or []],
            "seated": [_seated(key[0], key[1], decided) for decided, _entry in fresh.get(key) or []],
        }
        for key, whole_day in todo.items()
        if whole_day
    }
    if _PAGED_RUN and closed:
        kept.update(closed)
        for retired_key in [k for k in kept if k.startswith("P0-M|")]:
            kept.pop(retired_key, None)
        _save_closed_readings(
            RENDER_CLOSED_LANDING_CELLS, {"salt": memo_salt, "days": kept},
        )
    return by_day


def collect_center_landing(
    conn: sqlite3.Connection,
    *,
    windows: Mapping[str, Mapping[str, str]] | None = None,
) -> dict[str, Any]:
    """Truth minus the served mean, in rungs, by how wide the day claimed to be.

    Read off the centre/width layer's own serving cells (one decision per
    station-day-stage-hourblock, anchored at the served-arithmetic
    boundary) and the official truth, so the population is the one that
    layer fits on and nothing here re-derives a rule.  Distances are in
    rungs of each station's own ladder (charter 53(b)), which is what makes
    a Celsius and a Fahrenheit market comparable in one column.

    The seat-window columns read the window charter 131 seats on each cell,
    as the backend board-readings job computed it (``_stored_seat_shapes``),
    and every row is also split by the day's three-state reading, because on
    a skewed day the seat and the mean +-1 window are different sets of rungs.
    """

    try:
        from bayes_basket_target.basket_kernel.support import (
            SKEW_STATE_LEFT,
            SKEW_STATE_RIGHT,
            SKEW_STATE_SYMMETRIC,
        )
        from bayes_basket_target.center_width_calibration import (  # noqa: F401 -- _center_landing_entry's
            sigma_floor_lift_v1,
        )
        from bayes_basket_target.center_width_store import (
            _evidence_floor,
            _truth,
        )
    except ImportError:
        return {}
    if not _table_exists(conn, "basket_probability_bridge_history"):
        return {}
    truth = _truth(conn)
    stored_seats = _stored_seat_shapes(conn)
    state_labels = (
        (SKEW_STATE_SYMMETRIC, "symmetric", "对称"),
        (SKEW_STATE_LEFT, "left", "左偏（冷尾）"),
        (SKEW_STATE_RIGHT, "right", "右偏（暖尾）"),
    )
    stages_out: list[dict[str, Any]] = []
    for stage in ("P0", "P1"):
        # ``windows`` replays an earlier version's span for comparison (user,
        # 2026-09-18: 显示，做对比): [since, until) of that version's cells.
        window = (windows or {}).get(stage) if windows is not None else None
        if windows is not None and not window:
            continue
        until = str(window["until"]) if window else None
        try:
            if window:
                floor = str(window["since"])
            elif stage == "P1":
                # Charter 285: anchor P1 landing at the live p0_mos_bayes epoch
                # (2026-11-24) so minor MOS version bumps (v5->v7->v8) never
                # reset settled evidence to 0 days and retired legacy P1 stays out.
                raw_floor = _evidence_floor(conn, stage=stage, caller_bound=None)
                floor = (
                    CHARTER_285_MOS_LIVE_START_UTC
                    if (not raw_floor or str(raw_floor) > CHARTER_285_MOS_LIVE_START_UTC)
                    else str(raw_floor)
                )
            else:
                floor = _evidence_floor(conn, stage=stage, caller_bound=None)
            by_day = _landing_entries(
                conn, truth, stored_seats, stage=stage, floor=floor, until=until,
            )
        except Exception:  # noqa: BLE001 -- a panel must not blank the page
            continue
        landings: list[dict[str, Any]] = [
            entry
            for day in sorted(by_day)
            for decided, entry in by_day[day]
            if not (until and decided >= until)
        ]
        if not landings:
            continue
        rows = []
        for lower, upper, key, label in CENTER_LANDING_TIERS:
            members = [
                row for row in landings if lower <= row["sigma"] < upper
            ]
            if not members:
                continue
            rows.append(_center_landing_group(members, tier=key, label=label))
        states = []
        for state, key, label in state_labels:
            members = [row for row in landings if row["state"] == state]
            if not members:
                continue
            states.append(_center_landing_group(
                members, state=key, label=label,
                share=len(members) / len(landings),
            ))
        flat = [
            row for row in landings
            if row["sigma"] >= CENTER_LANDING_FLAT_RUNGS
        ]
        by_station: dict[str, list[float]] = {}
        for row in flat:
            by_station.setdefault(row["station"], []).append(row["error"])
        flat_stations = sorted(
            (
                {
                    "station": station,
                    "cells": len(values),
                    "bias_rungs": sum(values) / len(values),
                    "warm_share": sum(
                        1 for value in values if value > 0.0
                    ) / len(values),
                    "days": len({
                        row["event_date"] for row in flat
                        if row["station"] == station
                    }),
                }
                for station, values in by_station.items()
                if len(values) >= 8
            ),
            key=lambda entry: -abs(entry["bias_rungs"]),
        )[:10]
        daily_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in landings:
            daily_rows[row["event_date"]].append(row)
        daily = []
        for day_key in sorted(daily_rows):
            group = daily_rows[day_key]
            seated = [row for row in group if row["seat_claim"] is not None]
            daily.append({
                "event_date": day_key,
                "cells": len(group),
                "bias_rungs": sum(row["error"] for row in group) / len(group),
                "sigma_rungs": sum(row["sigma"] for row in group) / len(group),
                "seat_cells": len(seated),
                "seat_claim": (
                    sum(row["seat_claim"] for row in seated) / len(seated)
                    if seated else None
                ),
                "seat_cover": (
                    sum(row["seat_hit"] for row in seated) / len(seated)
                    if seated else None
                ),
            })
        core_by_day = {row["event_date"]: row for row in _core_daily(landings)}
        for row in daily:
            row.update({
                key: value for key, value in core_by_day.get(
                    row["event_date"], {}
                ).items() if key != "event_date"
            })
        all_ev_days = sorted(daily_rows)
        if stage == "P1":
            mos_days = [d for d in all_ev_days if d >= CHARTER_285_MOS_LIVE_START_UTC[:10]]
            recent_days = mos_days[-CORE_RECENT_DAYS:] if mos_days else all_ev_days[-CORE_RECENT_DAYS:]
        else:
            recent_days = all_ev_days[-CORE_RECENT_DAYS:]
        recent_set = set(recent_days)
        recent_landings = [row for row in landings if row["event_date"] in recent_set]
        core_recent = _core_metrics(recent_landings) if recent_landings else {}
        if core_recent:
            core_recent["since"] = recent_days[0]
            core_recent["through"] = recent_days[-1]
            core_recent["scope"] = "mos_live" if (stage == "P1" and recent_days[0] >= CHARTER_285_MOS_LIVE_START_UTC[:10]) else "recent_7d"
        stages_out.append({
            "stage": stage,
            "meaning": CENTER_LANDING_STAGE_MEANING.get(stage, ""),
            "cells": len(landings),
            "days": len(by_day),
            "core": _core_metrics(landings),
            "core_recent": core_recent,
            "daily": daily,
            "until": until,
            "since": (floor or "")[:10],
            "unseated_cells": sum(
                1 for row in landings if row["seat_claim"] is None
            ),
            "rows": rows,
            "states": states,
            "flat_stations": flat_stations,
            "stations": _station_calibration_rows(landings),
            "flat_cells": len(flat),
        })
        if stage == "P1":
            pseb_landings = [
                {
                    **row,
                    "core": row["core_pseb"],
                    "error": float(row.get("error_pseb", row["error"])),
                    "sigma": float(row.get("sigma_pseb", row["sigma"])),
                }
                for row in landings
                if isinstance(row.get("core_pseb"), Mapping)
            ]
            if pseb_landings:
                pseb_daily_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
                for row in pseb_landings:
                    pseb_daily_rows[row["event_date"]].append(row)
                pseb_daily = []
                for day_key in sorted(pseb_daily_rows):
                    group = pseb_daily_rows[day_key]
                    pseb_daily.append({
                        "event_date": day_key,
                        "cells": len(group),
                        "bias_rungs": sum(row["error"] for row in group) / len(group),
                        "sigma_rungs": sum(row["sigma"] for row in group) / len(group),
                    })
                pseb_core_by_day = {row["event_date"]: row for row in _core_daily(pseb_landings)}
                for row in pseb_daily:
                    row.update({
                        key: value for key, value in pseb_core_by_day.get(
                            row["event_date"], {}
                        ).items() if key != "event_date"
                    })
                pseb_days = sorted(pseb_daily_rows)
                pseb_mos_days = [d for d in pseb_days if d >= CHARTER_285_MOS_LIVE_START_UTC[:10]]
                pseb_rec_days = pseb_mos_days[-CORE_RECENT_DAYS:] if pseb_mos_days else pseb_days[-CORE_RECENT_DAYS:]
                pseb_rec_set = set(pseb_rec_days)
                pseb_rec_entries = [row for row in pseb_landings if row["event_date"] in pseb_rec_set]
                pseb_core_recent = _core_metrics(pseb_rec_entries) if pseb_rec_entries else {}
                if pseb_core_recent:
                    pseb_core_recent["since"] = pseb_rec_days[0]
                    pseb_core_recent["through"] = pseb_rec_days[-1]
                    pseb_core_recent["scope"] = (
                        "mos_live" if pseb_rec_days[0] >= CHARTER_285_MOS_LIVE_START_UTC[:10] else "recent_7d"
                    )
                stages_out.insert(
                    len(stages_out) - 1,
                    {
                        "stage": "P_seb",
                        "meaning": CENTER_LANDING_STAGE_MEANING["P_seb"],
                        "cells": len(pseb_landings),
                        "days": len(pseb_daily_rows),
                        "core": _core_metrics(pseb_landings),
                        "core_recent": pseb_core_recent,
                        "daily": pseb_daily,
                        "until": until,
                        "since": (floor or "")[:10],
                        "unseated_cells": len(pseb_landings),
                        "rows": [],
                        "states": [],
                        "flat_stations": [],
                        "stations": {},
                        "flat_cells": 0,
                    },
                )
    if not stages_out:
        return {}
    return {
        "schema": "center_landing_v2",
        "flat_threshold_rungs": CENTER_LANDING_FLAT_RUNGS,
        "seat_rule": _center_landing_rule(),
        "stages": stages_out,
    }


def _center_landing_entry(
    stage: str,
    cell: Mapping[str, Any],
    truth: Mapping[tuple[str, str], float],
    stored_seats: Mapping[tuple[str, str, str], Mapping[str, Any]] | None = None,
    *,
    pseb_probabilities: Mapping[str, float] | None = None,
) -> dict[str, Any] | None:
    """One serving cell's landing: truth minus the served mean in rungs, the
    served width, the seat window's claim and hit, and the core readings.

    None for a cell with no truth or no measurable rung.  The one place a
    cell becomes a landing, for the centre landing's tiers and for the
    station rank's per-day readings alike.
    """

    from bayes_basket_target.center_width_calibration import (  # noqa: PLC0415
        sigma_floor_lift_v1,
    )

    probabilities = cell["probabilities"]
    keys = cell["ordered_keys"]
    centers = cell["key_centers_c"]
    actual = truth.get((cell["station_id"], cell["event_date"]))
    if actual is None:
        return None
    try:
        _lift, sigma_c, rung_c = sigma_floor_lift_v1(
            probabilities,
            ordered_keys=keys,
            key_centers_c=centers,
            floor_rungs=0.0,
        )
    except (ValueError, KeyError):
        return None
    if rung_c <= 0.0:
        return None
    total = sum(probabilities.values())
    if total <= 0.0:
        return None
    mean_c = sum(
        centers[index] * probabilities[key]
        for index, key in enumerate(keys)
    ) / total
    peak = max(
        range(len(keys)),
        key=lambda index: (probabilities[keys[index]], -index),
    )
    # The retired window (charter 49/79): the bucket nearest the mean point
    # and one rung either side.  Kept as a comparison column so a reader can
    # see what the ruled shape changed.
    legacy_centre = min(
        range(len(keys)),
        key=lambda index: (abs(centers[index] - mean_c), index),
    )

    def _cover(names: Sequence[str]) -> tuple[float, int]:
        return (
            sum(probabilities[name] for name in names) / total,
            1 if cell["settled_bucket"] in names else 0,
        )

    mode_names = keys[max(0, peak - 1):peak + 2]
    legacy_names = keys[max(0, legacy_centre - 1):legacy_centre + 2]
    seat = (stored_seats or {}).get((
        str(cell["station_id"]), str(cell["event_date"]),
        str(cell.get("decision_at_utc") or ""),
    ))
    if seat is not None and not seat.get("seat_keys"):
        seat = None
    entry: dict[str, Any] = {
        "sigma": sigma_c / rung_c,
        "error": (float(actual) - mean_c) / rung_c,
        "state": seat["state"] if seat else None,
        "sign": seat["sign"] if seat else 0,
        "seat_claim": None,
        "seat_hit": None,
        "same_window": None,
        "station": cell["station_id"],
        "event_date": cell["event_date"],
        "core": _core_cell(
            probabilities, keys, cell["settled_bucket"],
            mean_c, float(actual), rung_c,
        ),
    }
    if seat is not None:
        claim, hit = _cover(seat["seat_keys"])
        entry["seat_claim"] = claim
        entry["seat_hit"] = hit
        entry["same_window"] = set(seat["seat_keys"]) == set(mode_names)
    entry["mode_claim"], entry["mode_hit"] = _cover(mode_names)
    entry["legacy_claim"], entry["legacy_hit"] = _cover(legacy_names)
    if (
        stage == "P1"
        and isinstance(pseb_probabilities, Mapping)
        and all(k in pseb_probabilities for k in keys)
    ):
        pseb_total = sum(max(0.0, float(pseb_probabilities[k])) for k in keys)
        if pseb_total > 0.0:
            pseb_clean = {k: max(0.0, float(pseb_probabilities[k])) for k in keys}
            pseb_mean_c = sum(
                centers[index] * pseb_clean[key]
                for index, key in enumerate(keys)
            ) / pseb_total
            try:
                _pl, pseb_sigma_c, _pr = sigma_floor_lift_v1(
                    pseb_clean,
                    ordered_keys=keys,
                    key_centers_c=centers,
                    floor_rungs=0.0,
                )
            except (ValueError, KeyError):
                pseb_sigma_c = sigma_c
            entry["core_pseb"] = _core_cell(
                pseb_clean, keys, cell["settled_bucket"],
                pseb_mean_c, float(actual), rung_c,
            )
            entry["error_pseb"] = (float(actual) - pseb_mean_c) / rung_c
            entry["sigma_pseb"] = pseb_sigma_c / rung_c
    return entry


#: A station ranks only once it has this many settled station-days in the
#: window; below it the row is listed, unranked, so a station two days into
#: the window cannot head either list on one warm afternoon.
STATION_RANK_MIN_DAYS = 3


def _station_calibration_rows(
    entries: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Every station's centre and width calibration in one window, ranked.

    User, 2026-09-23: 前端…按照站点维度来看：模型的中心校准排序、分布校准排序.
    Read off the same landings the stage's tiers and daily lines are cut
    from, so a station's row and the fleet's headline are one population.
    A station-day counts once however many three-hour cells it served (the
    rule ``_core_metrics`` holds): each cell's readings are averaged into
    its station-day first, and a station's numbers are means over its
    station-days, with the standard error taken across them.

    Centre: truth minus the served mean, in rungs of the station's own
    ladder (charter 53(b): what puts a Celsius and a Fahrenheit market in
    one column) and in degrees.  Ranked by |bias| in rungs; a bias more
    than two standard errors from zero is marked, not gated.  Width: the
    served sigma over the realised error, the scorecard's 宽度 ÷ 实际误差
    (root mean served variance over root mean square error): 1 is
    calibrated, above it too wide, below it too narrow -- ranked by how
    far the log ratio sits from zero.  The seat window's cover minus its
    claim, CRPS, NLL and zero-probability hits ride along as columns, and
    the fleet's own pooled numbers sit beside the rows so a station is
    read against the fleet, not against zero.

    Station-level bias is real but does not persist (measured 2026-09-17:
    r=+0.26 across disjoint halves), so these are readings, not a
    correction -- the page says so.
    """

    per_station: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for (station, _event), reading in _station_day_readings(entries).items():
        per_station[station].append(reading)
    return _station_calibration_rank(per_station)


def _station_day_readings(
    entries: Sequence[Mapping[str, Any]],
) -> dict[tuple[str, str], dict[str, Any]]:
    """Each station-day's one vote: its cells' readings averaged into it.

    A plain JSON-able dict per ``(station, event_date)``, so a closed day's
    reading can be kept across renders (``collect_station_calibration_windows``).
    """

    by_day: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for row in entries:
        if row.get("core") and row.get("sigma") is not None:
            by_day[(str(row["station"]), str(row["event_date"]))].append(row)

    def _day(cells: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        n = len(cells)
        seated = [c for c in cells if c.get("seat_claim") is not None]
        return {
            "error_rungs": sum(float(c["error"]) for c in cells) / n,
            # ``core.error_c`` is served mean minus truth; the page reads
            # truth minus served mean everywhere (负＝预测偏暖).
            "error_c": -sum(float(c["core"]["error_c"]) for c in cells) / n,
            "variance_rungs": sum(float(c["sigma"]) ** 2 for c in cells) / n,
            "crps_c": sum(float(c["core"]["crps_c"]) for c in cells) / n,
            "nll": sum(float(c["core"]["nll"]) for c in cells) / n,
            "zero_hit": any(bool(c["core"]["zero_hit"]) for c in cells),
            "seat_claim": (
                sum(float(c["seat_claim"]) for c in seated) / len(seated)
                if seated else None
            ),
            "seat_hit": (
                sum(float(c["seat_hit"]) for c in seated) / len(seated)
                if seated else None
            ),
            "cells": n,
        }

    return {key: _day(cells) for key, cells in by_day.items()}


def _station_calibration_rank(
    per_station: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, Any]:
    """The ranked table off each station's station-day readings
    (``_station_day_readings``); ``_station_calibration_rows`` says what
    every column means."""

    per_station = {station: obs for station, obs in per_station.items() if obs}
    if not per_station:
        return {}

    def _summary(obs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        n = len(obs)
        errs = [float(o["error_rungs"]) for o in obs]
        bias = sum(errs) / n
        sd = (
            (sum((e - bias) ** 2 for e in errs) / (n - 1)) ** 0.5
            if n > 1 else None
        )
        se = sd / n ** 0.5 if sd is not None else None
        rmse_rungs = (sum(e * e for e in errs) / n) ** 0.5
        sigma_rungs = (sum(float(o["variance_rungs"]) for o in obs) / n) ** 0.5
        spread = (
            sigma_rungs / rmse_rungs
            if rmse_rungs > 0.0 and sigma_rungs > 0.0 else None
        )
        errs_c = [float(o["error_c"]) for o in obs]
        seated = [o for o in obs if o["seat_claim"] is not None]
        seat_claim = (
            sum(float(o["seat_claim"]) for o in seated) / len(seated)
            if seated else None
        )
        seat_cover = (
            sum(float(o["seat_hit"]) for o in seated) / len(seated)
            if seated else None
        )
        return {
            "station_days": n,
            "cells": sum(int(o["cells"]) for o in obs),
            "bias_rungs": bias,
            "se_rungs": se,
            "significant": bool(se is not None and se > 0.0 and abs(bias) > 2.0 * se),
            "bias_c": sum(errs_c) / n,
            "mae_c": sum(abs(e) for e in errs_c) / n,
            # How far truth lands from the served mean, in rungs: the
            # centre's accuracy with no cancellation across days or
            # stations, and no small-sample lift (|mean bias| over seven
            # days reads its own noise as bias).
            "mae_rungs": sum(abs(e) for e in errs) / n,
            "rmse_c": (sum(e * e for e in errs_c) / n) ** 0.5,
            "sigma_rungs": sigma_rungs,
            "rmse_rungs": rmse_rungs,
            "spread_ratio": spread,
            # Relative standard error of a spread ratio over n days,
            # 1/sqrt(2n): 35% on four station-days, 24% on nine.  The
            # page prints it beside the ratio so 2.0 on four days is
            # not read as a finding.
            "spread_rel_se": (1.0 / (2.0 * n)) ** 0.5 if spread else None,
            "seat_days": len(seated),
            "seat_claim": seat_claim,
            "seat_cover": seat_cover,
            "seat_gap": (
                seat_cover - seat_claim
                if seat_claim is not None and seat_cover is not None else None
            ),
            "crps_c": sum(float(o["crps_c"]) for o in obs) / n,
            "nll": sum(float(o["nll"]) for o in obs) / n,
            "zero_hit_days": sum(1 for o in obs if o["zero_hit"]),
        }

    rows = []
    for station in sorted(per_station):
        row = _summary(per_station[station])
        row["station"] = station
        row["station_label"] = STATION_LABELS.get(station, "")
        row["ranked"] = row["station_days"] >= STATION_RANK_MIN_DAYS
        rows.append(row)
    ranked = [r for r in rows if r["ranked"]]
    for position, row in enumerate(sorted(
        ranked, key=lambda r: (abs(r["bias_rungs"]), r["station"])
    ), start=1):
        row["centre_rank"] = position
    widths = [r for r in ranked if r["spread_ratio"]]
    for position, row in enumerate(sorted(
        widths, key=lambda r: (abs(math.log(r["spread_ratio"])), r["station"])
    ), start=1):
        row["width_rank"] = position
    for row in rows:
        row.setdefault("centre_rank", None)
        row.setdefault("width_rank", None)
    rows.sort(key=lambda r: (
        0 if r["centre_rank"] is not None else 1,
        r["centre_rank"] or 0,
        r["station"],
    ))
    fleet = _summary([obs for days in per_station.values() for obs in days])
    return {
        "min_days": STATION_RANK_MIN_DAYS,
        "stations": len(rows),
        "ranked": len(ranked),
        "fleet": fleet,
        # The scorecard's own bands, so the page grades a station's bias
        # and width on the scale it grades the fleet.
        "thresholds": {
            "bias_rungs": list(SCORECARD_THRESHOLDS["bias_rungs"]),
            "spread": list(SCORECARD_THRESHOLDS["spread_skill"]),
        },
        "rows": rows,
    }


def collect_station_markets(
    conn: sqlite3.Connection,
) -> dict[str, dict[str, str]]:
    """Each station's newest listed market, ``station -> {slug, event_date}``.

    For the link on a station's name wherever the page lists stations
    rather than station-days (user, 2026-09-23: 站点增加超链接到市场盘口).
    Read from the registry the collector reads, never rebuilt from city
    and date (the rule ``_live_market_slugs`` holds).  The newest snapshot
    is the current listing -- every refresh writes the whole listing under
    one sha -- so the lookup is one seek on (snapshot, station) per station
    and the newest event day under it: 0.03 s for 48 stations.  Walking a
    station's own rows for its newest slug was measured at 21-29 s (8,800
    rows a station, the slug only on the table page), and ordering the
    registry by refresh time at 314 s; neither belongs on a render.  A
    station not in the current listing gets no entry rather than a stale
    or guessed one.
    """

    if not (
        _table_exists(conn, "basket_target_market_registry")
        and _table_exists(conn, "basket_target_market_registry_snapshot")
    ):
        return {}
    out: dict[str, dict[str, str]] = {}
    try:
        latest = conn.execute(
            "SELECT snapshot_sha256 FROM basket_target_market_registry_snapshot"
            " ORDER BY ingested_at_utc DESC LIMIT 1"
        ).fetchone()
        if not latest:
            return {}
        sha = str(latest[0])
        stations = [
            str(row[0]) for row in conn.execute(
                "SELECT DISTINCT station_id FROM basket_target_market_registry"
                " WHERE snapshot_sha256=? AND station_id IS NOT NULL"
                " AND station_id<>''",
                (sha,),
            )
        ]
        for station in stations:
            found = conn.execute(
                "SELECT slug, event_date FROM basket_target_market_registry"
                " WHERE snapshot_sha256=? AND station_id=?"
                " AND slug IS NOT NULL AND slug<>''"
                " ORDER BY event_date DESC LIMIT 1",
                (sha, station),
            ).fetchone()
            if found:
                out[station] = {
                    "slug": str(found[0]), "event_date": str(found[1]),
                }
    except sqlite3.Error:
        return out
    return out


def _center_landing_rule() -> dict[str, Any]:
    """The rule constants the landing table reads but does not spell out.

    Named in the page so a reader sees which seat rule and which skew gate
    the columns were built under, and folded into the section cache's salt
    so a change to any of them cannot keep serving a cached table built
    under the previous one (the fingerprint only hashes collector source).
    """

    try:                                             # noqa: PLC0415
        from bayes_basket_target.basket_kernel.delta_v2 import (
            SEAT_SHAPE_RULE_VERSION,
        )
        from bayes_basket_target.delta_v2_runtime import (
            LADDER_CENTER_DEFINITION,
            SKEW_GAP_THRESHOLD_SIGMA,
        )
    except ImportError:
        return {}
    return {
        "seat_shape_rule": SEAT_SHAPE_RULE_VERSION,
        "skew_threshold_sigma": float(SKEW_GAP_THRESHOLD_SIGMA),
        "centre_definition": str(LADDER_CENTER_DEFINITION),
    }


def _center_landing_salt() -> str:
    helpers = "".join(_loaded_source(helper) for helper in (
        _stored_seat_shapes, _center_landing_group, _core_cell,
        _core_murphy, _core_metrics, _core_daily,
        _center_landing_entry, _station_calibration_rows,
        _station_day_readings, _station_calibration_rank,
    )) + repr((CORE_RELIABILITY_EDGES, CORE_NLL_FLOOR, CORE_ROLLING_DAYS))
    return json.dumps(_center_landing_rule(), sort_keys=True) + helpers


def _grade(value: float | None, key: str, *, higher_better: bool = False) -> str:
    """Green / amber / red for one metric, or grey when it is not measurable."""

    if value is None:
        return "muted"
    good, warn = SCORECARD_THRESHOLDS[key]
    if higher_better:
        return "green" if value >= good else ("amber" if value >= warn else "red")
    return "green" if value <= good else ("amber" if value <= warn else "red")


def _worst(healths: list[str]) -> str:
    for level in ("red", "amber", "green"):
        if level in healths:
            return level
    return "muted"


def _bucket_order(centers: dict[str, float]) -> list[str]:
    return sorted(centers, key=lambda key: centers[key])


def _truth_bucket(centers: dict[str, float], order: list[str], truth: float) -> str:
    """Which market rung the settled high actually landed on.

    The end rungs are open ("20C or below"), so the nearest centre is the
    right answer there too -- clamping falls out of the same comparison.
    """

    return min(order, key=lambda key: abs(centers[key] - truth))


# Reading rules for the scorecard sample (2026-09-17 review).  Eight
# settled event days is the bar the width lane already holds its own fit to
# (``center_width_store.MIN_QUALIFYING_DAYS``), and it is also the fewest
# whole days a day-level bootstrap can resample into an interval.
SCORECARD_MIN_EVENT_DAYS = 8
SCORECARD_MAX_WINDOW_DAYS = 45
PIT_BIN_COUNT = 10
#: Nominal central intervals the coverage diagnostic reads, 1 - alpha.
COVERAGE_LEVELS = (0.5, 0.8, 0.9)


#: The per-row scores the scorecard averages (``_prediction_scores``, plus
#: the flat reference's two), every one entering only as a weighted mean.
#: Each closed station-day's scorecard group sums, kept by paged runs
#: (``collect_calibration_scorecard``).
RENDER_CLOSED_SCORECARD_DAYS = "_closed_scorecard_days.json"


def _scorecard_day_memo_salt() -> str:
    """What a kept station-day's sums were computed by: the row scoring and
    its grids.  The collector's own fingerprint does not see these."""

    parts = [
        "scorecard_day_memo_v2_forward_only",
        _loaded_source(_prediction_scores), _loaded_source(_bucket_order),
        _loaded_source(_reliability_bin),
        repr((PIT_BIN_COUNT, tuple(COVERAGE_LEVELS), _SCORECARD_LINEAR_KEYS)),
    ]
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


#: Fine reliability bins for intraday P1 so the 60-80% heavy-stake band is
#: never diluted by the 90-100% locked-peak mass inside a pooled ">=50%" bin.
P1_RELIABILITY_FINE_EDGES: tuple[tuple[str, float, float], ...] = (
    ("0-30%", 0.00, 0.30),
    ("30-40%", 0.30, 0.40),
    ("40-50%", 0.40, 0.50),
    ("50-60%", 0.50, 0.60),
    ("60-70%", 0.60, 0.70),
    ("70-80%", 0.70, 0.80),
    ("80-90%", 0.80, 0.90),
    ("90-100%", 0.90, 1.01),
)
P1_RELIABILITY_FINE_MIN_N = 25.0


def _p1_fine_bin_label(promised: float) -> str:
    for label, lo, hi in P1_RELIABILITY_FINE_EDGES:
        if lo <= promised < hi:
            return label
    return P1_RELIABILITY_FINE_EDGES[-1][0]


def _p1_bin_bootstrap_ci(
    day_list: list[str],
    by_day_bins: Mapping[str, Mapping[str, list[float]]],
    label: str,
    *,
    draws: int = 1000,
) -> tuple[float | None, float | None]:
    if len(day_list) < SCORECARD_MIN_EVENT_DAYS:
        return None, None
    rng = random.Random(20261218)
    diffs: list[float] = []
    n_days = len(day_list)
    for _ in range(draws):
        sp = sh = sw = 0.0
        for dt in rng.choices(day_list, k=n_days):
            cell = by_day_bins[dt].get(label)
            if cell is not None:
                sp += cell[0]
                sh += cell[1]
                sw += cell[2]
        if sw > 0:
            diffs.append((sh - sp) / sw)
    if len(diffs) < 20:
        return None, None
    diffs.sort()
    return diffs[int(0.025 * len(diffs))], diffs[int(0.975 * len(diffs))]


def _grade_p1_fine_bin(
    *,
    n: float,
    gap: float,
    ci_low: float | None,
    ci_high: float | None,
    event_days: int,
) -> tuple[str, bool]:
    significant = bool(
        ci_low is not None and ci_high is not None and (ci_low > 0.0 or ci_high < 0.0)
    )
    if event_days < SCORECARD_MIN_EVENT_DAYS or n < P1_RELIABILITY_FINE_MIN_N:
        return "muted", significant
    abs_gap = abs(gap)
    if abs_gap > 0.10 and significant:
        return "red", significant
    if abs_gap > 0.05:
        return "amber", significant
    return "green", significant


def _collect_p1_high_prob_reliability(
    conn: sqlite3.Connection,
) -> dict[str, Any] | None:
    """Fine-bin intraday P1 reliability off served landing cells (MOS/SEB era).

    Reuses ``_landing_entries(..., stage='P1')`` (incremental closed-day memo),
    so there is no full SSOT rescan.  Splits ``>=50%`` into 10-point bands so
    the heavy-stake 60-80% zone is never masked by 90-100% locked-peak rungs.
    """

    if not _table_exists(conn, "basket_probability_bridge_history"):
        return None
    try:
        from bayes_basket_target.center_width_store import _truth  # noqa: PLC0415
    except ImportError:
        return None
    truth = _truth(conn)
    if not truth:
        return None
    stored_seats = _stored_seat_shapes(conn)
    window_floor = (
        (_now().date() - timedelta(days=SCORECARD_MAX_WINDOW_DAYS)).isoformat()
        + "T00:00:00Z"
    )
    floor = max(CHARTER_285_MOS_LIVE_START_UTC, window_floor)
    by_day = _landing_entries(conn, truth, stored_seats, stage="P1", floor=floor)
    if not by_day:
        return {"available": False, "since": floor}

    by_station_day: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for day, items in by_day.items():
        for _decided, entry in items:
            core = entry.get("core") if isinstance(entry, Mapping) else None
            if not isinstance(core, Mapping):
                continue
            probs = core.get("probabilities")
            hit = core.get("hit")
            if not probs or hit is None:
                continue
            station = str(entry.get("station") or "")
            if not station:
                continue
            by_station_day[(station, str(day))].append(core)
    if not by_station_day:
        return {"available": False, "since": floor}

    by_day_bins: dict[str, dict[str, list[float]]] = defaultdict(
        lambda: defaultdict(lambda: [0.0, 0.0, 0.0])
    )
    cell_count = 0
    for (_station, day), cores in by_station_day.items():
        weight = 1.0 / len(cores)
        day_slots = by_day_bins[day]
        for core in cores:
            cell_count += 1
            hit_idx = int(core["hit"])
            for idx, raw_p in enumerate(core["probabilities"]):
                p = float(raw_p)
                y = 1.0 if idx == hit_idx else 0.0
                label = _p1_fine_bin_label(p)
                slot = day_slots[label]
                slot[0] += weight * p
                slot[1] += weight * y
                slot[2] += weight
                if 0.60 <= p < 0.80:
                    c_slot = day_slots["__band_60_80__"]
                    c_slot[0] += weight * p
                    c_slot[1] += weight * y
                    c_slot[2] += weight

    day_list = sorted(by_day_bins.keys())
    n_days = len(day_list)
    recent_days = set(day_list[-7:])

    def _summarize(label: str, lo: float, hi: float, *, include_recent: bool = False) -> dict[str, Any]:
        sp = sum(by_day_bins[dt][label][0] for dt in day_list if label in by_day_bins[dt])
        sh = sum(by_day_bins[dt][label][1] for dt in day_list if label in by_day_bins[dt])
        sw = sum(by_day_bins[dt][label][2] for dt in day_list if label in by_day_bins[dt])
        if sw <= 0:
            return {
                "bin": label, "lo": lo, "hi": hi, "n": 0.0,
                "promised": None, "happened": None, "gap": None,
                "ci_low": None, "ci_high": None, "significant": False,
                "health": "muted",
            }
        pm, hm = sp / sw, sh / sw
        gap = hm - pm
        ci_low, ci_high = _p1_bin_bootstrap_ci(day_list, by_day_bins, label)
        health, significant = _grade_p1_fine_bin(
            n=sw, gap=gap, ci_low=ci_low, ci_high=ci_high, event_days=n_days,
        )
        out: dict[str, Any] = {
            "bin": label, "lo": lo, "hi": hi, "n": sw,
            "promised": pm, "happened": hm, "gap": gap,
            "ci_low": ci_low, "ci_high": ci_high, "significant": significant,
            "health": health,
        }
        if include_recent:
            rp = sum(by_day_bins[dt][label][0] for dt in recent_days if label in by_day_bins[dt])
            rh = sum(by_day_bins[dt][label][1] for dt in recent_days if label in by_day_bins[dt])
            rw = sum(by_day_bins[dt][label][2] for dt in recent_days if label in by_day_bins[dt])
            out["recent_7d"] = (
                {"n": rw, "promised": rp / rw, "happened": rh / rw, "gap": (rh - rp) / rw}
                if rw > 0 else None
            )
        return out

    bins = [_summarize(label, lo, hi) for label, lo, hi in P1_RELIABILITY_FINE_EDGES]
    total_w = sum(row["n"] for row in bins)
    ece = (
        sum((row["n"] / total_w) * abs(row["gap"]) for row in bins if row["n"] > 0 and row["gap"] is not None)
        if total_w > 0 else None
    )
    band_60_80 = _summarize("__band_60_80__", 0.60, 0.80, include_recent=True)
    band_60_80["bin"] = "60-80%"

    high_healths = [
        row["health"] for row in bins if row["lo"] >= 0.50 and row["health"] != "muted"
    ]
    if band_60_80["health"] != "muted":
        high_healths.append(band_60_80["health"])
    overall_health = _worst(high_healths) if high_healths else "muted"

    if n_days < SCORECARD_MIN_EVENT_DAYS:
        verdict = f"P1 高概率细箱攒证据中（{n_days}/{SCORECARD_MIN_EVENT_DAYS} 个事件日）"
    elif band_60_80["gap"] is not None and band_60_80["health"] in ("amber", "red"):
        side = "偏保守（说少了）" if band_60_80["gap"] > 0 else "偏自信（说多了）"
        verdict = (
            f"P1 60–80% 重仓段{side} {abs(band_60_80['gap']) * 100:.1f} 个百分点"
            f"（说 {band_60_80['promised']:.1%} · 中 {band_60_80['happened']:.1%}）"
        )
    elif overall_health in ("amber", "red"):
        worst_hi = max(
            (r for r in bins if r["lo"] >= 0.50 and r["health"] in ("amber", "red") and r["gap"] is not None),
            key=lambda r: abs(r["gap"]),
            default=None,
        )
        if worst_hi is not None:
            side = "偏保守" if worst_hi["gap"] > 0 else "偏自信"
            verdict = (
                f"P1 {worst_hi['bin']} 段{side} {abs(worst_hi['gap']) * 100:.1f} 个百分点"
                f"（说 {worst_hi['promised']:.1%} · 中 {worst_hi['happened']:.1%}）"
            )
        else:
            verdict = "P1 高概率段存在显著偏离"
    elif overall_health == "green":
        verdict = (
            f"P1 各高概率细箱贴合良好（整体 ECE {ece:.2%}，"
            f"60–80% 偏离 {band_60_80['gap']:+.1%}）"
            if ece is not None and band_60_80["gap"] is not None
            else "P1 各高概率细箱贴合良好"
        )
    else:
        verdict = "P1 高概率细箱样本仍在积累（单箱权重 < 25 站日）"

    return {
        "available": True,
        "since": floor,
        "event_days": n_days,
        "station_days": len(by_station_day),
        "cells": cell_count,
        "ece": ece,
        "min_n": P1_RELIABILITY_FINE_MIN_N,
        "bins": bins,
        "band_60_80": band_60_80,
        "health": overall_health,
        "verdict": verdict,
    }


_SCORECARD_LINEAR_KEYS = (
    "error", "abs_error", "square_error", "error_c", "abs_error_c",
    "square_error_c", "rung_c", "crps", "brier", "variance_rungs",
    "variance_c", "flat_crps", "flat_brier",
    *(f"coverage_{round(level * 100)}" for level in COVERAGE_LEVELS),
)


def _prediction_scores(
    probability: dict[str, float],
    centers: dict[str, float],
    truth: float,
) -> dict[str, float] | None:
    """Every per-day quantity the six layers are built from."""

    order = _bucket_order(centers)
    if not order:
        return None
    total = sum(probability.get(key, 0.0) for key in order)
    if total <= 0:
        return None
    probabilities = [probability.get(key, 0.0) / total for key in order]
    values = [centers[key] for key in order]
    actual_key = _truth_bucket(centers, order, truth)
    actual_index = order.index(actual_key)

    # Rung width read off the station's own ladder rather than from the unit
    # column: 1.0C on a Celsius book, 1.11C on a Fahrenheit one, and correct
    # by construction for any ladder either book grows later.
    steps = sorted(
        values[index + 1] - values[index] for index in range(len(values) - 1)
    )
    rung_c = steps[len(steps) // 2] if steps else 1.0
    if rung_c <= 0:
        return None

    mean = sum(p * v for p, v in zip(probabilities, values))
    variance = sum(p * (v - mean) ** 2 for p, v in zip(probabilities, values))
    error = mean - truth

    # CRPS over the bucket ladder, and the Brier score across all rungs.
    crps = 0.0
    cumulative = 0.0
    for index, p in enumerate(probabilities):
        cumulative += p
        crps += (cumulative - (1.0 if index >= actual_index else 0.0)) ** 2
    brier = sum(
        (p - (1.0 if index == actual_index else 0.0)) ** 2
        for index, p in enumerate(probabilities)
    )
    # Randomised PIT, taken in expectation so the page needs no random draw.
    # A discrete forecast puts the truth somewhere in [F(below), F(at)], and
    # the randomised PIT is uniform on that interval; spreading one unit of
    # mass across it is exactly the average over every draw.  Under a
    # calibrated forecast the ten bins are then equal by construction.
    #
    # Until 2026-09-17 this was the mid-PIT, ``F(below) + p/2``, described
    # as randomised.  The mid-PIT is not uniform when calibrated: every
    # truth lands mid-bucket, so a forecast with 30-40% on its peak bucket
    # humps in the middle on its own.  Measured on the page's own sample,
    # a perfectly calibrated forecast would have read 0.115 in the middle
    # and 0.082 at the ends, and the page's 5.7% deviation was 4.0% as a
    # randomised PIT -- the bars doubled the hump they were reporting.
    lower = sum(probabilities[:actual_index])
    upper = lower + probabilities[actual_index]
    pit_bins = [0.0] * PIT_BIN_COUNT
    if upper - lower <= 1e-12:
        pit_bins[min(PIT_BIN_COUNT - 1, max(0, int(lower * PIT_BIN_COUNT)))] = 1.0
    else:
        for index in range(PIT_BIN_COUNT):
            left = max(lower, index / PIT_BIN_COUNT)
            right = min(upper, (index + 1) / PIT_BIN_COUNT)
            if right > left:
                pit_bins[index] = (right - left) / (upper - lower)
    pit_total = sum(pit_bins)
    pit_bins = [value / pit_total for value in pit_bins]
    # Interval coverage on the same randomised PIT: the nominal 1 - alpha
    # central interval [q(alpha/2), q(1 - alpha/2)] holds the truth exactly
    # when the PIT lands in [alpha/2, 1 - alpha/2].  On a discrete ladder the
    # whole-rung interval always over-covers; taken in expectation over the
    # truth rung's PIT span, a calibrated forecast covers exactly 1 - alpha.
    coverage = {}
    for level in COVERAGE_LEVELS:
        low, high = (1.0 - level) / 2.0, (1.0 + level) / 2.0
        if upper - lower <= 1e-12:
            inside = 1.0 if low <= lower <= high else 0.0
        else:
            inside = max(0.0, min(upper, high) - max(lower, low)) / (upper - lower)
        coverage[f"coverage_{round(level * 100)}"] = inside
    # The reliability diagram is built from EVERY rung, not just the settled
    # one: each (promised probability, did it happen) pair is one observation.
    # Scoring only the settled rung would take a biased sample of high
    # probabilities and report a base rate of 1 instead of 1/rungs.
    reliability_pairs = [
        (p, 1.0 if index == actual_index else 0.0)
        for index, p in enumerate(probabilities)
    ]
    return {
        # Rung-denominated, so a Celsius and a Fahrenheit book average
        # together honestly.  The degree figures ride along for display only.
        "error": error / rung_c,
        "abs_error": abs(error) / rung_c,
        "square_error": (error / rung_c) ** 2,
        "error_c": error,
        "abs_error_c": abs(error),
        "square_error_c": error * error,
        "rung_c": rung_c,
        "crps": crps,
        "brier": brier,
        "pit_bins": pit_bins,
        # Variance, not standard deviation: a calibrated forecast's mean
        # squared error equals its mean VARIANCE, so the width that answers
        # RMSE is the root of the averaged variance.  Averaging standard
        # deviations first reads narrower by Jensen -- 1.25 against 1.43 on
        # the 2026-09-17 sample -- and flattered a too-wide book.
        "variance_rungs": variance / (rung_c * rung_c),
        "variance_c": variance,
        "reliability_pairs": reliability_pairs,
        **coverage,
    }


def _cluster_bootstrap_half_width(
    clusters: Mapping[str, tuple[float, float]],
    draws: int = 600,
    seed: int = 7,
) -> float | None:
    """Half-width of a 95% interval on a weighted mean, resampling whole days.

    ``clusters`` maps an event day to ``(sum of weight * value, sum of
    weight)``.  Every station's error on one day shares that day's weather,
    so rows are not independent draws: resampled one row at a time, the
    2026-09-17 sample reported +-0.004 rungs on its MAE where resampling
    event days gives +-0.056, fifteen times wider.
    """

    keys = sorted(key for key, (_value, weight) in clusters.items() if weight > 0)
    if len(keys) < SCORECARD_MIN_EVENT_DAYS:
        return None
    rng = random.Random(seed)
    means = []
    for _ in range(draws):
        value_sum = weight_sum = 0.0
        for _day in keys:
            value, weight = clusters[keys[rng.randrange(len(keys))]]
            value_sum += value
            weight_sum += weight
        means.append(value_sum / weight_sum)
    means.sort()
    low = means[int(0.025 * draws)]
    high = means[int(0.975 * draws)]
    return (high - low) / 2.0


def _reliability_decomposition(
    pairs: list[tuple[float, float]] | list[tuple[float, float, float]],
    bins: int = 10,
) -> dict[str, float | list[dict[str, Any]]]:
    """Murphy's decomposition, on the probability given to the settled rung.

    Reliability is the gap between what was promised and what happened,
    resolution is how far the forecasts move away from the base rate, and the
    two only mean something together: a forecast that always says the base
    rate is perfectly reliable and completely useless.

    A pair may carry a third element, its weight; ``n`` in each bin is then
    the summed weight, so a population threshold reads in the same units the
    sample is weighted in.
    """

    if not pairs:
        return {"ece": None, "reliability": None, "resolution": None,
                "uncertainty": None, "bins": []}
    buckets: dict[int, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])
    for pair in pairs:
        promised, happened = float(pair[0]), float(pair[1])
        weight = float(pair[2]) if len(pair) > 2 else 1.0
        slot = buckets[_reliability_bin(promised)]
        slot[0] += weight * promised
        slot[1] += weight * happened
        slot[2] += weight
    return _reliability_from_buckets(buckets)


def _reliability_bin(promised: float) -> int:
    """Five-percent steps capped at 50% (user ruling, 2026-08-25): the band
    cards in section six now render on the same grid, so the knob table and
    this audit finally line up row for row.  Everything promised at half or
    more pools into one open top bin -- claims that high are rare enough
    that finer rows would be noise wearing labels."""

    return min(10, max(0, int(float(promised) / 0.05)))


def _reliability_from_buckets(
    buckets: "Mapping[int, list[float]]",
) -> dict[str, float | list[dict[str, Any]]]:
    """``_reliability_decomposition`` from its bins' (weighted promised,
    weighted happened, weight) sums -- all it ever read of the pairs, so a
    caller can sum them as it goes instead of keeping every pair."""

    total = sum(slot[2] for slot in buckets.values())
    happened_total = sum(slot[1] for slot in buckets.values())
    if total <= 0:
        return {"ece": None, "reliability": None, "resolution": None,
                "uncertainty": None, "bins": []}
    base_rate = happened_total / total
    ece = reliability = resolution = 0.0
    rows = []
    for index in sorted(buckets):
        promised_sum, happened_sum, weight = buckets[index]
        if weight <= 0:
            continue
        share = weight / total
        mean_promised = promised_sum / weight
        mean_happened = happened_sum / weight
        ece += share * abs(mean_promised - mean_happened)
        reliability += share * (mean_promised - mean_happened) ** 2
        resolution += share * (mean_happened - base_rate) ** 2
        rows.append({
            "bin": (
                "≥50%" if index >= 10
                else f"{index * 5}-{index * 5 + 5}%"
            ),
            "n": weight,
            "promised": mean_promised,
            "happened": mean_happened,
        })
    return {
        "ece": ece,
        "reliability": reliability,
        "resolution": resolution,
        "uncertainty": base_rate * (1.0 - base_rate),
        "bins": rows,
    }


def _previous_version_window(
    conn: sqlite3.Connection, stage: str
) -> dict[str, str] | None:
    """The span the version before the served one ran: [its start, now's).

    Both ends are the bumps' own declarations
    (``serving_arithmetic.STAGE_VERSION_EFFECTIVE_FROM``), so the comparison
    moves by itself on the next bump.  None when the served version declares
    no start or nothing before it declared one.
    """

    if stage == "P1":
        # Charter 285: production P1 switched to p0_mos_bayes_* (live from
        # 2026-11-24). Compare current MOS Bayes epoch against immediately
        # preceding retired legacy P1 (v49) when live MOS rows exist.
        try:
            from bayes_basket_target.contracts import P0_MOS_POSTERIOR_VERSION  # noqa: PLC0415
            from bayes_basket_target import serving_arithmetic as sa  # noqa: PLC0415

            mos_start = conn.execute(
                "SELECT MIN(decision_at_utc) FROM basket_probability_envelope"
                " WHERE stage='P1' AND state='COMMITTED'"
                " AND event_date >= '2026-11-23'"
                " AND posterior_version LIKE 'p0_mos_bayes_%'"
            ).fetchone()[0]
            if mos_start:
                declared = sorted(
                    (str(at), str(version))
                    for version, at in (sa.STAGE_VERSION_EFFECTIVE_FROM.get("P1") or {}).items()
                    if str(at) < str(mos_start)
                )
                if declared:
                    prev_since, prev_ver = declared[-1]
                    return {
                        "version": prev_ver,
                        "since": prev_since,
                        "until": str(mos_start),
                        "current_version": str(P0_MOS_POSTERIOR_VERSION),
                    }
        except Exception:  # noqa: BLE001
            pass

    try:
        from bayes_basket_target import serving_arithmetic as sa  # noqa: PLC0415
        from bayes_basket_target.center_width_store import (  # noqa: PLC0415
            served_arithmetic_anchor,
        )
        anchor = served_arithmetic_anchor(conn, stage=stage)
    except Exception:  # noqa: BLE001 -- a comparison must not blank the page
        return None
    declared = sorted(
        (str(at), str(version))
        for version, at in (sa.STAGE_VERSION_EFFECTIVE_FROM.get(stage) or {}).items()
    )
    current = next((v for at, v in declared if at == str(anchor)), None)
    earlier = [(at, v) for at, v in declared if anchor and at < str(anchor)]
    if not anchor or not current or not earlier:
        return None
    since, version = earlier[-1]
    return {
        "version": version, "since": since, "until": str(anchor),
        "current_version": current,
    }


def _previous_version_windows(conn: sqlite3.Connection) -> dict[str, dict[str, str]]:
    return {
        stage: window for stage in ("P0", "P1")
        if (window := _previous_version_window(conn, stage))
    }


MODEL_ACCURACY_TREND_DAYS = 21


def _version_marks() -> list[dict[str, str]]:
    """Every declared version start, for the trend lines' markers."""

    try:
        from bayes_basket_target import serving_arithmetic as sa  # noqa: PLC0415
    except ImportError:
        return []
    marks = [
        {"stage": stage, "version": version, "at": at,
         "label": "v" + version.rsplit("_v", 1)[-1] if "_v" in version else version}
        for stage in ("P0", "P0-M", "P1")
        for version, at in sorted(
            (sa.STAGE_VERSION_EFFECTIVE_FROM.get(stage) or {}).items(),
            key=lambda item: item[1],
        )
    ]
    marks.append({
        "stage": "P1", "version": "p0_mos_bayes",
        "at": CHARTER_285_MOS_LIVE_START_UTC, "label": "MOS",
    })
    return marks


def collect_model_accuracy_trend(
    conn: sqlite3.Connection, *, since: str
) -> dict[str, Any]:
    """The accuracy board's trend lines: the scorecard's and the centre
    landing's own readings, per event day, over the last three weeks and
    across every version boundary (marked, never cut)."""

    until = "9999-12-31T00:00:00Z"
    card = collect_calibration_scorecard(
        conn, window_override={"since": since, "until": until,
                               "version": "trend"},
    )
    landing = collect_center_landing(
        conn, windows={stage: {"since": since, "until": until}
                       for stage in ("P0", "P1")},
    )
    return {
        "since": since,
        "days": MODEL_ACCURACY_TREND_DAYS,
        "forecast_daily": card.get("daily") or [],
        # Every station ranked over the same three weeks (user,
        # 2026-09-23): the served evidence window is four to ten days,
        # which is two to nine station-days a station.
        "landing_stations": {
            st["stage"]: st.get("stations") or {}
            for st in (landing.get("stages") or [])
        },
        "landing_daily": {
            st["stage"]: st.get("daily") or []
            for st in (landing.get("stages") or [])
        },
        # The north star and the three constraints pooled over the whole
        # trend window, across versions: the stable headline while a fresh
        # version has a day or two settled.
        "landing_core": {
            st["stage"]: st.get("core") or {}
            for st in (landing.get("stages") or [])
        },
        "version_marks": _version_marks(),
    }


#: Closed-day memo for P0 / P_seb / P1 daily truth hit-rate curves.
RENDER_CLOSED_STAGE_HIT_RATE_DAYS = "_closed_stage_hit_rate_days.json"
STAGE_HIT_RATE_MEMO_SCHEMA = "stage_hit_rate_daily_v4"
STAGE_HIT_RATE_DAYS = 30
STAGE_HIT_RATE_DEFAULT_SLOT = "tau_050"
STAGE_HIT_RATE_DEFAULT_EDITION = "d15"
STAGE_HIT_RATE_DAY_WINDOWS: tuple[tuple[str, str, int], ...] = (
    ("d3", "3天", 3),
    ("d7", "7天", 7),
    ("d15", "15天", 15),
)
STAGE_HIT_RATE_MIN_POSITIVE_TAU = 0.05
STAGE_HIT_RATE_MAX_TAU_LAG = 0.30
STAGE_HIT_RATE_FREEZE_SLOTS: tuple[dict[str, Any], ...] = (
    {
        "key": "tau_040",
        "label": "早盘 τ=0.40",
        "short": "τ=0.40",
        "tau": 0.40,
        "desc": "SEB 热力升温进度 τ≤0.40（贴合实盘早盘买入中位 τ=0.40）",
    },
    {
        "key": "tau_050",
        "label": "正午 τ=0.50",
        "short": "τ=0.50",
        "tau": 0.50,
        "desc": "SEB 热力升温进度 τ≤0.50（信封实测升温过半，已吃足上午升温且未到锁顶）",
    },
    {
        "key": "tau_060",
        "label": "午后 τ=0.60",
        "short": "τ=0.60",
        "tau": 0.60,
        "desc": "SEB 热力升温进度 τ≤0.60（午后升温末段，峰值前关键验证点）",
    },
    {
        "key": "tau_070",
        "label": "临峰 τ=0.70",
        "short": "τ=0.70",
        "tau": 0.70,
        "desc": "SEB 热力升温进度 τ≤0.70（临近最高温锁顶前后，观察后期收敛）",
    },
)
STAGE_HIT_RATE_CLUSTERS_5: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "C1_COAST",
        "C1 海岸冷涌",
        (
            "KLAX", "KSFO", "FACT", "LLBG", "LTFM", "RJTT", "RCSS", "RKSI",
            "NZWN", "OEJN", "KLGA", "CYYZ", "EGLC", "EHAM", "KHOU", "KORD",
            "KSEA", "RKPK", "RPLL", "SAEZ", "WMKK", "WSSS", "ZSPD", "ZSQD",
        ),
    ),
    ("C2_BASIN", "C2 封闭盆地", ("ZUCK", "ZUUU", "ZHHH", "LIMC")),
    ("C3_HIGHLAND", "C3 高原焚风", ("MMMX", "KDEN", "LTAC", "SBGR", "LEMD", "ZBAA")),
    ("C4_HIGHLAT", "C4 高纬锋面", ("EDDM", "EFHK", "EPWA", "LFPB", "UUWW")),
    (
        "C5_DRYLINE_MONSOON",
        "C5 干线季风",
        ("KAUS", "KDAL", "KATL", "VILK", "OPKC", "MPMG", "ZGGG", "ZGSZ", "KMIA"),
    ),
)
_STAGE_HIT_STATION_TO_CLUSTER5: dict[str, str] = {
    st: ckey for ckey, _clbl, sts in STAGE_HIT_RATE_CLUSTERS_5 for st in sts
}


def _solar_utc_for_tau(lat: float, lon: float, event_date: str, target_tau: float) -> str:
    """Closed-form NOAA UTC ISO timestamp when local solar progress reaches ``target_tau``."""

    y, m, d = (int(part) for part in str(event_date).split("-"))
    yday = datetime(y, m, d, 12, 0, tzinfo=timezone.utc).timetuple().tm_yday
    gamma = (2.0 * math.pi / 365.0) * (yday - 1)
    decl = (
        0.006918
        - 0.399912 * math.cos(gamma)
        + 0.070257 * math.sin(gamma)
        - 0.006758 * math.cos(2.0 * gamma)
        + 0.000907 * math.sin(2.0 * gamma)
        - 0.002697 * math.cos(3.0 * gamma)
        + 0.00148 * math.sin(3.0 * gamma)
    )
    eot = 229.18 * (
        0.000075
        + 0.001868 * math.cos(gamma)
        - 0.032077 * math.sin(gamma)
        - 0.014615 * math.cos(2.0 * gamma)
        - 0.040849 * math.sin(2.0 * gamma)
    )
    phi = math.radians(float(lat))
    cos_ha0 = max(-1.0, min(1.0, -math.tan(phi) * math.tan(decl)))
    ha0_deg = math.degrees(math.acos(cos_ha0))
    sunrise_solar_min = 720.0 - 4.0 * ha0_deg
    sunset_solar_min = 720.0 + 4.0 * ha0_deg
    solar_min = sunrise_solar_min + float(target_tau) * (sunset_solar_min - sunrise_solar_min)
    dt_utc = datetime(y, m, d, 0, 0, tzinfo=timezone.utc) + timedelta(
        minutes=(solar_min - eot - 4.0 * float(lon))
    )
    return dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_stage_hit_station_coords() -> dict[str, tuple[float, float]]:
    coords: dict[str, tuple[float, float]] = {}
    atlas_path = ROOT / "config" / "stations" / "station_climate_terrain_atlas_v1.json"
    if atlas_path.is_file():
        try:
            doc = json.loads(atlas_path.read_text(encoding="utf-8"))
            st_map = doc.get("stations") if isinstance(doc.get("stations"), Mapping) else doc
            if isinstance(st_map, Mapping):
                for st, info in st_map.items():
                    if not isinstance(info, Mapping):
                        continue
                    lat, lon = info.get("latitude"), info.get("longitude")
                    if lat is not None and lon is not None:
                        coords[str(st)] = (float(lat), float(lon))
        except Exception:  # noqa: BLE001
            pass
    if not coords:
        try:
            from bayes_basket_target import station_registry as _sr  # noqa: PLC0415
            raw = getattr(_sr, "STATION_COORDS", None) or getattr(_sr, "STATION_COORDINATES", None) or {}
            for st, pair in raw.items():
                if isinstance(pair, (list, tuple)) and len(pair) >= 2:
                    coords[str(st)] = (float(pair[0]), float(pair[1]))
        except Exception:  # noqa: BLE001
            pass
    return coords


def _argmax_prob_bucket(
    probs: Mapping[str, Any] | None,
    ords: Mapping[str, Any] | None,
) -> str | None:
    if not isinstance(probs, Mapping) or not probs:
        return None
    best_k: str | None = None
    best_key: tuple[float, int] | None = None
    for k, v in probs.items():
        try:
            fv = float(v)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(fv):
            continue
        ks = str(k)
        try:
            ord_v = int((ords or {}).get(ks, 0))
        except (TypeError, ValueError):
            ord_v = 0
        cand = (fv, -ord_v)
        if best_key is None or cand > best_key:
            best_key = cand
            best_k = ks
    return best_k


def _short_seb_generation_label(version: str) -> str:
    v = str(version or "").strip()
    if not v:
        return "现行版"
    if v.startswith("p0_seb_bayes_"):
        v = v[len("p0_seb_bayes_"):]
    elif v.startswith("p0_mos_bayes_"):
        v = "mos_" + v[len("p0_mos_bayes_"):]
    if v.endswith("_nextgen"):
        v = v[:-len("_nextgen")]
    return v or str(version)


def _seb_version_sort_key(version: str, latest_day: str = "") -> tuple[tuple[int, ...], str, str]:
    v = str(version or "").strip()
    tail = v.split("_v", 1)[1] if "_v" in v else v
    nums = tuple(int(part) for part in re.findall(r"\d+", tail))
    return (nums, str(latest_day or ""), v)


def _resolve_active_seb_generation() -> tuple[str, str]:
    """Return ``(active_seb_posterior_version, short_label)`` from live production config."""

    seb_rel = ""
    outer_ver = ""
    mos_cfg = ROOT / "config" / "trading" / "mos_bayes_production_v1.json"
    if mos_cfg.is_file():
        try:
            doc = json.loads(mos_cfg.read_text(encoding="utf-8"))
            seb_rel = str(doc.get("seb_artifact_path") or "").strip()
            outer_ver = str(doc.get("posterior_version") or "").strip()
        except Exception:  # noqa: BLE001
            pass
    if not seb_rel:
        seb_cfg = ROOT / "config" / "trading" / "seb_bayes_p1_v1.json"
        if seb_cfg.is_file():
            try:
                doc = json.loads(seb_cfg.read_text(encoding="utf-8"))
                seb_rel = str(doc.get("artifact_path") or "").strip()
                outer_ver = outer_ver or str(doc.get("posterior_version") or "").strip()
            except Exception:  # noqa: BLE001
                pass
    active_ver = ""
    if seb_rel:
        art_path = ROOT / seb_rel
        if art_path.is_file():
            try:
                art_doc = json.loads(art_path.read_text(encoding="utf-8"))
                active_ver = str(
                    art_doc.get("version") or art_doc.get("posterior_version") or ""
                ).strip()
            except Exception:  # noqa: BLE001
                pass
    active_ver = active_ver or outer_ver
    return active_ver, _short_seb_generation_label(active_ver)


def collect_stage_hit_rate_daily(
    conn: sqlite3.Connection,
    *,
    days: int = STAGE_HIT_RATE_DAYS,
) -> dict[str, Any]:
    """Daily Top-1 truth bucket hit-rate curves for P0, P_seb and P1 frozen at
    dimensionless SEB thermal heating progress ``seb_bayes_p1.tau <= target_tau``
    checkpoints (0.40 / 0.50 / 0.60 / 0.70), segmented by Charter 255 model
    generation (defaulting to the active production generation while retaining
    a full-history toggle with legacy version disclosure).

    Uses covering-index seeks on ``basket_probability_envelope``, batched
    monotonic binary search over ``seb_bayes_p1.tau``, and per-day closed-day
    memoization so warm renders touch only newly settled days.
    """

    if not (
        _table_exists(conn, "basket_probability_envelope")
        and _table_exists(conn, "basket_station_day_settlement_label")
    ):
        return {"available": False, "reason": "missing_tables"}

    geo_map = _load_stage_hit_station_coords()
    if not geo_map:
        return {"available": False, "reason": "missing_station_coords"}

    today_utc = _now().date()
    since_day = (today_utc - timedelta(days=max(1, int(days)))).isoformat()
    today_str = today_utc.isoformat()
    close_cutoff_day = (today_utc - timedelta(days=2)).isoformat()

    truth_by_day: dict[str, dict[str, str]] = defaultdict(dict)
    for st, ev_d, bucket, _rev in conn.execute(
        "SELECT station_id, event_date, settled_bucket, MAX(truth_revision_no)"
        " FROM basket_station_day_settlement_label"
        " WHERE event_date >= ? AND event_date <= ?"
        " GROUP BY station_id, event_date",
        (since_day, today_str),
    ):
        if st and ev_d and bucket:
            truth_by_day[str(ev_d)][str(st)] = str(bucket)

    if not truth_by_day:
        return {"available": False, "reason": "no_settled_truth"}

    truth_hashes: dict[str, str] = {}
    for ev_d, st_map in truth_by_day.items():
        canon = "|".join(f"{s}={st_map[s]}" for s in sorted(st_map))
        truth_hashes[ev_d] = hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]

    memo = _load_closed_readings(RENDER_CLOSED_STAGE_HIT_RATE_DAYS)
    kept_days: dict[str, Any] = (
        dict(memo.get("days") or {})
        if memo.get("schema") == STAGE_HIT_RATE_MEMO_SCHEMA and isinstance(memo.get("days"), dict)
        else {}
    )

    slot_keys = tuple(s["key"] for s in STAGE_HIT_RATE_FREEZE_SLOTS)
    day_records: dict[str, dict[str, dict[str, list[Any]]]] = {}
    todo_days: list[str] = []
    for ev_d in sorted(truth_by_day):
        held = kept_days.get(ev_d)
        if (
            isinstance(held, dict)
            and held.get("truth_hash") == truth_hashes[ev_d]
            and isinstance(held.get("slots"), dict)
            and all(sk in held["slots"] for sk in slot_keys)
        ):
            day_records[ev_d] = held["slots"]
        else:
            todo_days.append(ev_d)

    if todo_days:
        env_cols = {
            str(r[1])
            for r in conn.execute("PRAGMA table_info(basket_probability_envelope)")
        }
        has_post_ver = "posterior_version" in env_cols
        post_ver_expr = "posterior_version" if has_post_ver else "''"

        placeholders = ",".join("?" for _ in todo_days)
        p1_raw_idx: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
        for ev_d, st, dec_utc, stage, env_id in conn.execute(
            "SELECT event_date, station_id, decision_at_utc, stage, envelope_id"
            " FROM basket_probability_envelope"
            f" WHERE state='COMMITTED' AND event_date IN ({placeholders})",
            todo_days,
        ):
            if stage == "P1" and st in truth_by_day.get(str(ev_d), {}):
                p1_raw_idx[(str(st), str(ev_d))].append((str(dec_utc), str(env_id)))

        # Sort ascending by decision_at_utc and reject stale previous-day frames (>18h before local solar noon).
        p1_idx: dict[tuple[str, str], list[tuple[str, str]]] = {}
        for (st, ev_d), rows in p1_raw_idx.items():
            rows.sort()
            geo = geo_map.get(st)
            if geo:
                noon_utc = _solar_utc_for_tau(geo[0], geo[1], ev_d, 0.50)
                try:
                    dt_noon = datetime.fromisoformat(noon_utc.replace("Z", "+00:00"))
                    filtered: list[tuple[str, str]] = []
                    for ts_s, eid_s in rows:
                        try:
                            dt_ch = datetime.fromisoformat(ts_s.replace("Z", "+00:00"))
                            if (dt_noon - dt_ch).total_seconds() > 18 * 3600:
                                continue
                        except ValueError:
                            pass
                        filtered.append((ts_s, eid_s))
                    rows = filtered
                except ValueError:
                    pass
            if rows:
                p1_idx[(st, ev_d)] = rows

        p1_payloads: dict[
            str,
            tuple[dict[str, Any], dict[str, Any], dict[str, Any], str, float, str, float | None],
        ] = {}
        tau_by_eid: dict[str, float | None] = {}
        p0_ckpts: set[str] = set()

        def _parse_bucket_centers_c(
            probs_map: Mapping[str, Any],
            ords_map: Mapping[str, Any] | None,
        ) -> dict[str, float]:
            ordered_keys = sorted(
                (str(k) for k in probs_map),
                key=lambda k: (int((ords_map or {}).get(k, 0)), k),
            )
            parsed: list[tuple[str, float | None, float, bool, str]] = []
            for bk in ordered_keys:
                s = bk.strip()
                low_s = s.lower()
                is_f = ("°f" in low_s) or ("f" in low_s and "°c" not in low_s and "c" not in low_s)
                is_lo = any(tok in low_s for tok in ("below", "under", "lower", "≤", "<=", "以下"))
                is_hi = any(tok in low_s for tok in ("higher", "above", "over", "≥", ">=", "以上", "+"))
                m_rng = re.search(
                    r"(-?\d+(?:\.\d+)?)\s*(?:(?:°?\s*[cf]\s+)?to\s+|[-–—]\s*)(-?\d+(?:\.\d+)?)",
                    s,
                    re.I,
                )
                if m_rng:
                    a_v, b_v = float(m_rng.group(1)), float(m_rng.group(2))
                    c_raw = 0.5 * (a_v + b_v)
                    w_raw = abs(b_v - a_v) + 1.0
                    c_c = (c_raw - 32.0) * 5.0 / 9.0 if is_f else c_raw
                    w_c = (w_raw * 5.0 / 9.0) if is_f else w_raw
                    parsed.append((bk, c_c, max(w_c, 0.5), True, ""))
                    continue
                m_one = re.search(r"(-?\d+(?:\.\d+)?)", s)
                if not m_one:
                    parsed.append((bk, None, 1.0, False, ""))
                    continue
                v_raw = float(m_one.group(1))
                w_c = (2.0 * 5.0 / 9.0) if is_f else 1.0
                if is_lo or is_hi:
                    c_edge = (v_raw - 32.0) * 5.0 / 9.0 if is_f else v_raw
                    parsed.append((bk, c_edge, w_c, False, "lo" if is_lo else "hi"))
                else:
                    c_c = (v_raw - 32.0) * 5.0 / 9.0 if is_f else v_raw
                    parsed.append((bk, c_c, w_c, True, ""))
            step_w = next((w for _k, _c, w, fin, _t in parsed if fin and w > 0.0), 1.0)
            out_c: dict[str, float] = {}
            for idx_b, (bk, c_val, _w, fin, tail) in enumerate(parsed):
                if fin and c_val is not None:
                    out_c[bk] = c_val
                elif tail == "lo" and (idx_b + 1) < len(parsed) and parsed[idx_b + 1][3] and parsed[idx_b + 1][1] is not None:
                    out_c[bk] = float(parsed[idx_b + 1][1]) - step_w
                elif tail == "hi" and idx_b > 0 and parsed[idx_b - 1][3] and parsed[idx_b - 1][1] is not None:
                    out_c[bk] = float(parsed[idx_b - 1][1]) + step_w
                elif c_val is not None:
                    out_c[bk] = c_val - (0.5 * step_w if tail == "lo" else (-0.5 * step_w if tail == "hi" else 0.0))
            return out_c

        def _fetch_p1_eids(eids: set[str] | list[str]) -> None:
            missing = sorted(e for e in set(eids) if e not in tau_by_eid)
            for i in range(0, len(missing), 200):
                chunk = missing[i:i + 200]
                ph = ",".join("?" for _ in chunk)
                for eid, pr_raw, ord_raw, pos_ver, p0_ck, upd_raw in conn.execute(
                    f"SELECT envelope_id, probabilities_json, bucket_ordinals_json, {post_ver_expr},"
                    " json_extract(lineage_json, '$.p0_root_checkpoint_id'),"
                    " json_extract(lineage_json, '$.mos_bayes_update_json')"
                    f" FROM basket_probability_envelope WHERE envelope_id IN ({ph})",
                    chunk,
                ):
                    eid_s = str(eid)
                    tau_parsed: float | None = None
                    if upd_raw and p0_ck:
                        try:
                            upd = json.loads(upd_raw)
                            sb = upd.get("seb_bayes_p1") if isinstance(upd, Mapping) else None
                            if isinstance(sb, Mapping):
                                pseb = sb.get("canonical_pseb_bucket_probabilities")
                                tau_actual = sb.get("tau")
                                if (
                                    isinstance(pseb, Mapping)
                                    and pseb
                                    and tau_actual is not None
                                    and math.isfinite(float(tau_actual))
                                ):
                                    tau_parsed = float(tau_actual)
                                    p1_probs = json.loads(pr_raw or "{}")
                                    ords = json.loads(ord_raw or "{}")
                                    sb_ver = str(
                                        sb.get("posterior_version") or pos_ver or ""
                                    ).strip()
                                    sf_f: float | None = None
                                    sf_raw = sb.get("sigma_fut_c")
                                    if sf_raw is not None:
                                        try:
                                            sf_v = float(sf_raw)
                                            if math.isfinite(sf_v) and sf_v >= 0.0:
                                                sf_f = sf_v
                                        except (TypeError, ValueError):
                                            pass
                                    p1_payloads[eid_s] = (
                                        p1_probs, ords, dict(pseb), str(p0_ck), tau_parsed, sb_ver, sf_f,
                                    )
                        except Exception:  # noqa: BLE001
                            tau_parsed = None
                    tau_by_eid[eid_s] = tau_parsed

        # Probe final frame of each station-day once so pre-SEB days short-circuit immediately.
        _fetch_p1_eids([rows[-1][1] for rows in p1_idx.values()])

        # Batched upper-bound binary search for latest frame with seb_bayes_p1.tau <= slot["tau"].
        searches: dict[tuple[str, str, str], list[int]] = {}
        slot_tau_map = {str(s["key"]): float(s["tau"]) for s in STAGE_HIT_RATE_FREEZE_SLOTS}
        for (st, ev_d), rows in p1_idx.items():
            for sk in slot_keys:
                searches[(sk, st, ev_d)] = [0, len(rows) - 1, -1]

        for _depth in range(12):
            probe_eids: list[str] = []
            for (_sk, st, ev_d), box in searches.items():
                if box[0] <= box[1]:
                    mid = (box[0] + box[1]) // 2
                    probe_eids.append(p1_idx[(st, ev_d)][mid][1])
            if not probe_eids:
                break
            _fetch_p1_eids(probe_eids)
            for (sk, st, ev_d), box in searches.items():
                lo, hi, _best = box
                if lo > hi:
                    continue
                rows = p1_idx[(st, ev_d)]
                mid = (lo + hi) // 2
                tv = tau_by_eid.get(rows[mid][1])
                tau_target = slot_tau_map[sk]
                if tv is None:
                    if tau_by_eid.get(rows[hi][1]) is None:
                        box[0] = hi + 1
                    else:
                        box[0] = mid + 1
                elif tv <= tau_target + 1e-9:
                    box[2] = mid
                    box[0] = mid + 1
                else:
                    box[1] = mid - 1

        # One-step right-neighbor polish against rare 1-frame P0-refresh tau wobble.
        neighbor_eids = [
            p1_idx[(st, ev_d)][box[2] + 1][1]
            for (_sk, st, ev_d), box in searches.items()
            if box[2] >= 0 and (box[2] + 1) < len(p1_idx[(st, ev_d)])
        ]
        if neighbor_eids:
            _fetch_p1_eids(neighbor_eids)

        picks: dict[tuple[str, str, str], str] = {}
        for (sk, st, ev_d), box in searches.items():
            best_idx = box[2]
            if best_idx < 0:
                continue
            rows = p1_idx[(st, ev_d)]
            tau_target = slot_tau_map[sk]
            while (best_idx + 1) < len(rows):
                nxt_eid = rows[best_idx + 1][1]
                nxt_tv = tau_by_eid.get(nxt_eid)
                if nxt_tv is not None and nxt_tv <= tau_target + 1e-9:
                    best_idx += 1
                else:
                    break
            chosen_eid = rows[best_idx][1]
            payload = p1_payloads.get(chosen_eid)
            if not payload:
                continue
            tau_f = payload[4]
            min_tau = max(STAGE_HIT_RATE_MIN_POSITIVE_TAU, tau_target - STAGE_HIT_RATE_MAX_TAU_LAG)
            if tau_f < min_tau - 1e-9 or tau_f > tau_target + 1e-9:
                continue
            picks[(sk, st, ev_d)] = chosen_eid
            p0_ckpts.add(payload[3])

        p0_payloads: dict[str, tuple[dict[str, Any], dict[str, Any], str, float | None]] = {}
        ck_list = sorted(p0_ckpts)
        for i in range(0, len(ck_list), 200):
            chunk = ck_list[i:i + 200]
            ph = ",".join("?" for _ in chunk)
            for ck, pr_raw, ord_raw, p0_ver, ngr_raw, ctrs_raw in conn.execute(
                f"SELECT checkpoint_id, probabilities_json, bucket_ordinals_json, {post_ver_expr},"
                " json_extract(lineage_json, '$.p0_ngr_json'),"
                " json_extract(lineage_json, '$.native_calibrated_system_centers_c_json')"
                f" FROM basket_probability_envelope WHERE checkpoint_id IN ({ph}) AND stage='P0'",
                chunk,
            ):
                try:
                    sp_c: float | None = None
                    model_vals: list[float] = []
                    if ctrs_raw:
                        try:
                            c_obj = json.loads(ctrs_raw) if isinstance(ctrs_raw, str) else ctrs_raw
                            if isinstance(c_obj, Mapping):
                                for mv in c_obj.values():
                                    if mv is not None and math.isfinite(float(mv)):
                                        model_vals.append(float(mv))
                        except Exception:  # noqa: BLE001
                            pass
                    if ngr_raw:
                        try:
                            n_obj = json.loads(ngr_raw) if isinstance(ngr_raw, str) else ngr_raw
                            if isinstance(n_obj, Mapping):
                                det_map = n_obj.get("deterministic")
                                if isinstance(det_map, Mapping):
                                    for dv in det_map.values():
                                        if isinstance(dv, Mapping) and dv.get("day_max_c") is not None:
                                            dm = float(dv["day_max_c"])
                                            if math.isfinite(dm):
                                                model_vals.append(dm)
                                if len(model_vals) < 2 and n_obj.get("sd_det_c") is not None:
                                    sdd = float(n_obj["sd_det_c"])
                                    if math.isfinite(sdd) and sdd >= 0.0:
                                        sp_c = round(sdd, 4)
                        except Exception:  # noqa: BLE001
                            pass
                    if len(model_vals) >= 2:
                        sp_c = round(float(statistics.pstdev(model_vals)), 4)
                    p0_payloads[str(ck)] = (
                        json.loads(pr_raw or "{}"),
                        json.loads(ord_raw or "{}"),
                        str(p0_ver or "").strip(),
                        sp_c,
                    )
                except Exception:  # noqa: BLE001
                    continue

        memo_dirty = False
        for ev_d in todo_days:
            slots_day: dict[str, dict[str, list[Any]]] = {sk: {} for sk in slot_keys}
            st_truth = truth_by_day[ev_d]
            for sk in slot_keys:
                for st, tb in sorted(st_truth.items()):
                    eid = picks.get((sk, st, ev_d))
                    if not eid or eid not in p1_payloads:
                        continue
                    p1_probs, ords, pseb_probs, p0_ck, tau_f, sb_ver, sf_f = p1_payloads[eid]
                    p0_quad = p0_payloads.get(p0_ck)
                    if not p0_quad:
                        continue
                    p0_probs, p0_ords, p0_ver, p0_spread_c = p0_quad
                    h0 = 1 if _argmax_prob_bucket(p0_probs, p0_ords) == tb else 0
                    hs = 1 if _argmax_prob_bucket(pseb_probs, ords) == tb else 0
                    h1 = 1 if _argmax_prob_bucket(p1_probs, ords) == tb else 0
                    p0_t = round(float(p0_probs.get(tb, 0.0) or 0.0), 4)
                    ps_t = round(float(pseb_probs.get(tb, 0.0) or 0.0), 4)
                    p1_t = round(float(p1_probs.get(tb, 0.0) or 0.0), 4)
                    tau_r = round(tau_f, 3) if tau_f is not None else -1.0

                    # Compute P1 posterior mean directly from P1 bucket probabilities on the same
                    # bucket-center grid as truth_c (never read lineage.model_center_c, which is
                    # inherited from the pre-market P0 root envelope).
                    centers_map = _parse_bucket_centers_c(p1_probs, ords)
                    truth_c = centers_map.get(tb)
                    p1_mu_c: float | None = None
                    if centers_map:
                        w_p1 = 0.0
                        s_p1 = 0.0
                        for bk, pv_raw in p1_probs.items():
                            bk_s = str(bk)
                            if bk_s in centers_map:
                                pv = max(0.0, float(pv_raw or 0.0))
                                w_p1 += pv
                                s_p1 += pv * centers_map[bk_s]
                        if w_p1 > 1e-9:
                            p1_mu_c = s_p1 / w_p1
                    err_c = (
                        round(float(truth_c - p1_mu_c), 4)
                        if (truth_c is not None and p1_mu_c is not None and math.isfinite(truth_c - p1_mu_c))
                        else None
                    )

                    sig_rat: float | None = None
                    if sf_f is not None and centers_map:
                        live_pts = [
                            (centers_map[str(bk)], max(0.0, float(p0_probs.get(str(bk), 0.0) or 0.0)))
                            for bk, pv_raw in p1_probs.items()
                            if str(bk) in centers_map and float(pv_raw or 0.0) > 0.0
                        ]
                        w0_sum = sum(pw for _c, pw in live_pts)
                        if len(live_pts) >= 2 and w0_sum > 1e-9:
                            mu0_l = sum(cv * pw for cv, pw in live_pts) / w0_sum
                            var0_l = max(0.0, sum(pw * ((cv - mu0_l) ** 2) for cv, pw in live_pts) / w0_sum)
                            sp0_l = math.sqrt(var0_l)
                            if sp0_l > 1e-6:
                                sig_rat = round(float(sf_f / sp0_l), 4)

                    sf_r = round(float(sf_f), 4) if sf_f is not None else None
                    slots_day[sk][st] = [
                        h0, hs, h1, p0_t, ps_t, p1_t, tau_r, sb_ver, p0_ver,
                        err_c, p0_spread_c, sf_r, sig_rat,
                    ]
            day_records[ev_d] = slots_day
            if ev_d <= close_cutoff_day:
                kept_days[ev_d] = {
                    "truth_hash": truth_hashes[ev_d],
                    "slots": slots_day,
                }
                memo_dirty = True

        if memo_dirty:
            # Prune memo entries older than 90 days to keep disk file compact.
            prune_cut = (today_utc - timedelta(days=90)).isoformat()
            pruned = {d: v for d, v in kept_days.items() if d >= prune_cut}
            _save_closed_readings(
                RENDER_CLOSED_STAGE_HIT_RATE_DAYS,
                {"schema": STAGE_HIT_RATE_MEMO_SCHEMA, "days": pruned},
            )

    def _agg_daily(rows_list: list[list[Any]], ev_d: str) -> dict[str, Any]:
        n = len(rows_list)
        return {
            "event_date": ev_d,
            "n": n,
            "p0_hit": round(sum(float(r[0]) for r in rows_list) / n, 4),
            "pseb_hit": round(sum(float(r[1]) for r in rows_list) / n, 4),
            "p1_hit": round(sum(float(r[2]) for r in rows_list) / n, 4),
            "p0_prob": round(sum(float(r[3]) for r in rows_list) / n, 4),
            "pseb_prob": round(sum(float(r[4]) for r in rows_list) / n, 4),
            "p1_prob": round(sum(float(r[5]) for r in rows_list) / n, 4),
        }

    active_seb_ver, active_seb_short = _resolve_active_seb_generation()

    def _compile_day_window(win_key: str, win_label: str, max_days_per_station: int) -> dict[str, Any]:
        ed_stations_seen: set[str] = set()
        ed_versions_seen: set[str] = set()
        ed_slots_out: list[dict[str, Any]] = []
        max_sd = 0
        max_ed = 0

        for slot in STAGE_HIT_RATE_FREEZE_SLOTS:
            sk = str(slot["key"])
            # Per-station most recent `max_days_per_station` settled event days so every station
            # has an equal, non-truncated N-day window regardless of timezone settlement lag.
            st_dates_map: dict[str, list[str]] = defaultdict(list)
            for ev_d in sorted(day_records):
                raw_st_map = day_records[ev_d].get(sk) or {}
                for st in raw_st_map:
                    st_dates_map[st].append(ev_d)
            allowed_pairs: set[tuple[str, str]] = {
                (st, ev_d)
                for st, d_list in st_dates_map.items()
                for ev_d in d_list[-max_days_per_station:]
            }

            filtered_by_day: dict[str, dict[str, list[Any]]] = {}
            for ev_d in sorted(day_records):
                raw_st_map = day_records[ev_d].get(sk) or {}
                kept_st = {
                    st: rec
                    for st, rec in raw_st_map.items()
                    if (st, ev_d) in allowed_pairs
                }
                if kept_st:
                    filtered_by_day[ev_d] = kept_st

            active_dates = sorted(filtered_by_day)
            date_to_idx = {ev_d: i for i, ev_d in enumerate(active_dates)}
            daily_rows: list[dict[str, Any]] = []
            cluster_daily: dict[str, list[dict[str, Any]]] = defaultdict(list)
            st_accum: dict[str, list[float]] = {}
            station_daily: dict[str, list[list[Any]]] = defaultdict(list)
            tot_n = tot_h0 = tot_hs = tot_h1 = 0
            tot_p0 = tot_ps = tot_p1 = 0.0
            fl_err_n = fl_sp_n = fl_sf_n = fl_sr_n = 0
            fl_err_sum = fl_mae_sum = fl_sp_sum = fl_sf_sum = fl_sr_sum = 0.0
            taus_actual: list[float] = []

            for ev_d in active_dates:
                st_rows = filtered_by_day[ev_d]
                vals = list(st_rows.values())
                daily_rows.append(_agg_daily(vals, ev_d))
                by_cluster_day: dict[str, list[list[Any]]] = defaultdict(list)
                d_idx = date_to_idx[ev_d]
                for st, rec in sorted(st_rows.items()):
                    ed_stations_seen.add(st)
                    if len(rec) >= 8 and rec[7]:
                        ed_versions_seen.add(str(rec[7]))
                    ckey = _STAGE_HIT_STATION_TO_CLUSTER5.get(st)
                    if ckey:
                        by_cluster_day[ckey].append(rec)
                    tot_n += 1
                    tot_h0 += int(rec[0])
                    tot_hs += int(rec[1])
                    tot_h1 += int(rec[2])
                    tot_p0 += float(rec[3])
                    tot_ps += float(rec[4])
                    tot_p1 += float(rec[5])
                    if len(rec) >= 7 and rec[6] is not None and float(rec[6]) >= 0.0:
                        taus_actual.append(float(rec[6]))
                    err_v = float(rec[9]) if len(rec) >= 10 and rec[9] is not None else None
                    sp_v = float(rec[10]) if len(rec) >= 11 and rec[10] is not None else None
                    sf_v = float(rec[11]) if len(rec) >= 12 and rec[11] is not None else None
                    sr_v = float(rec[12]) if len(rec) >= 13 and rec[12] is not None else None
                    acc = st_accum.get(st)
                    if acc is None:
                        acc = [0.0] * 16
                        st_accum[st] = acc
                    acc[0] += 1.0
                    acc[1] += float(rec[0])
                    acc[2] += float(rec[1])
                    acc[3] += float(rec[2])
                    acc[4] += float(rec[3])
                    acc[5] += float(rec[4])
                    acc[6] += float(rec[5])
                    if err_v is not None and math.isfinite(err_v):
                        acc[7] += 1.0
                        acc[8] += err_v
                        acc[9] += abs(err_v)
                        fl_err_n += 1
                        fl_err_sum += err_v
                        fl_mae_sum += abs(err_v)
                    if sp_v is not None and math.isfinite(sp_v):
                        acc[10] += 1.0
                        acc[11] += sp_v
                        fl_sp_n += 1
                        fl_sp_sum += sp_v
                    if sf_v is not None and math.isfinite(sf_v):
                        acc[12] += 1.0
                        acc[13] += sf_v
                        fl_sf_n += 1
                        fl_sf_sum += sf_v
                    if sr_v is not None and math.isfinite(sr_v):
                        acc[14] += 1.0
                        acc[15] += sr_v
                        fl_sr_n += 1
                        fl_sr_sum += sr_v
                    station_daily[st].append([
                        d_idx, int(rec[0]), int(rec[1]), int(rec[2]),
                        round(float(rec[3]), 4), round(float(rec[4]), 4), round(float(rec[5]), 4),
                        round(err_v, 4) if err_v is not None else None,
                        round(sp_v, 4) if sp_v is not None else None,
                        round(sf_v, 4) if sf_v is not None else None,
                        round(sr_v, 4) if sr_v is not None else None,
                    ])
                for ckey, cvals in by_cluster_day.items():
                    cluster_daily[ckey].append(_agg_daily(cvals, ev_d))

            station_summary = []
            for st in sorted(st_accum):
                acc = st_accum[st]
                cnt, h0s, hss, h1s, p0s, pss, p1s = acc[:7]
                n_i = int(cnt)
                en_i = int(acc[7])
                spn_i = int(acc[10])
                sfn_i = int(acc[12])
                srn_i = int(acc[14])
                station_summary.append({
                    "station": st,
                    "label": STATION_LABELS.get(st, ""),
                    "cluster": _STAGE_HIT_STATION_TO_CLUSTER5.get(st, ""),
                    "n": n_i,
                    "p0_hits": int(h0s),
                    "pseb_hits": int(hss),
                    "p1_hits": int(h1s),
                    "p0_hit": round(h0s / n_i, 4) if n_i else None,
                    "pseb_hit": round(hss / n_i, 4) if n_i else None,
                    "p1_hit": round(h1s / n_i, 4) if n_i else None,
                    "p0_prob": round(p0s / n_i, 4) if n_i else None,
                    "pseb_prob": round(pss / n_i, 4) if n_i else None,
                    "p1_prob": round(p1s / n_i, 4) if n_i else None,
                    "p1_err_n": en_i,
                    "p1_bias_c": round(acc[8] / en_i, 4) if en_i else None,
                    "p1_mae_c": round(acc[9] / en_i, 4) if en_i else None,
                    "spread_c": round(acc[11] / spn_i, 4) if spn_i else None,
                    "sigma_fut_c": round(acc[13] / sfn_i, 4) if sfn_i else None,
                    "sigma_fut_p0_ratio": round(acc[15] / srn_i, 4) if srn_i else None,
                })

            taus_actual.sort()
            med_tau = round(taus_actual[len(taus_actual) // 2], 2) if taus_actual else None
            max_sd = max(max_sd, tot_n)
            max_ed = max(max_ed, len(daily_rows))
            ed_slots_out.append({
                **slot,
                "dates": active_dates,
                "summary": {
                    "station_days": tot_n,
                    "event_days": len(daily_rows),
                    "median_tau": med_tau,
                    "p0_hit": round(tot_h0 / tot_n, 4) if tot_n else None,
                    "pseb_hit": round(tot_hs / tot_n, 4) if tot_n else None,
                    "p1_hit": round(tot_h1 / tot_n, 4) if tot_n else None,
                    "p0_prob": round(tot_p0 / tot_n, 4) if tot_n else None,
                    "pseb_prob": round(tot_ps / tot_n, 4) if tot_n else None,
                    "p1_prob": round(tot_p1 / tot_n, 4) if tot_n else None,
                    "p1_err_n": fl_err_n,
                    "p1_bias_c": round(fl_err_sum / fl_err_n, 4) if fl_err_n else None,
                    "p1_mae_c": round(fl_mae_sum / fl_err_n, 4) if fl_err_n else None,
                    "spread_c": round(fl_sp_sum / fl_sp_n, 4) if fl_sp_n else None,
                    "sigma_fut_c": round(fl_sf_sum / fl_sf_n, 4) if fl_sf_n else None,
                    "sigma_fut_p0_ratio": round(fl_sr_sum / fl_sr_n, 4) if fl_sr_n else None,
                },
                "daily": daily_rows,
                "cluster_daily": dict(cluster_daily),
                "stations": station_summary,
                "station_daily": dict(station_daily),
            })

        versions_sorted = sorted(ed_versions_seen)
        legacy_versions = [
            v for v in versions_sorted
            if active_seb_ver and v != active_seb_ver
        ]
        clusters_meta = [
            {
                "key": ckey,
                "label": clbl,
                "stations": [st for st in sts if st in ed_stations_seen],
            }
            for ckey, clbl, sts in STAGE_HIT_RATE_CLUSTERS_5
            if any(st in ed_stations_seen for st in sts)
        ]
        station_labels = {st: STATION_LABELS.get(st, "") for st in sorted(ed_stations_seen)}
        return {
            "key": win_key,
            "label": win_label,
            "window_days": int(max_days_per_station),
            "versions_seen": versions_sorted,
            "legacy_versions_count": len(legacy_versions),
            "station_days": max_sd,
            "event_days": max_ed,
            "slots": ed_slots_out,
            "clusters": clusters_meta,
            "station_labels": station_labels,
        }

    editions_map: dict[str, dict[str, Any]] = {
        w_key: _compile_day_window(w_key, w_lbl, w_days)
        for w_key, w_lbl, w_days in STAGE_HIT_RATE_DAY_WINDOWS
    }
    ed_default = editions_map[STAGE_HIT_RATE_DEFAULT_EDITION]

    if all(ed["station_days"] == 0 for ed in editions_map.values()):
        return {"available": False, "reason": "no_paired_pseb_days"}

    return {
        "available": True,
        "days": int(days),
        "default_slot": STAGE_HIT_RATE_DEFAULT_SLOT,
        "default_edition": STAGE_HIT_RATE_DEFAULT_EDITION,
        "window_order": [w_key for w_key, _lbl, _d in STAGE_HIT_RATE_DAY_WINDOWS],
        "active_seb_version": active_seb_ver,
        "active_seb_short": active_seb_short,
        "editions": editions_map,
        "slots": ed_default["slots"],
        "clusters": ed_default["clusters"] or editions_map["d15"]["clusters"],
        "station_labels": editions_map["d15"]["station_labels"] or ed_default["station_labels"],
        "version_marks": _version_marks(),
    }


#: 逐站校准排序's windows (user, 2026-09-24: 增加最近7天、30天和累计，突出中心
#: 最准的那列): settled event days in the last 7 and 30 days, and every one
#: the stage has served, across versions.
STATION_RANK_WINDOWS = (
    ("d7", "近 7 天", 7),
    ("d30", "近 30 天", 30),
    ("all", "累计", None),
)
#: A station-day's reading is kept across renders once its event day is this
#: far back: no stage decides it any more, and charter 207's truth revisions
#: land within about three days.  A kept day whose truth has moved since is
#: read again anyway.
STATION_DAY_CLOSED_DAYS = 4
#: What the windowed table shows of a station row.
STATION_RANK_WINDOW_ROW_KEYS = (
    "station", "station_label", "ranked", "station_days", "bias_rungs",
    "se_rungs", "significant", "bias_c", "mae_rungs", "spread_ratio",
    "spread_rel_se", "centre_rank", "width_rank",
)


def _station_rank_stage_floor(stage: str, *, now_dt: datetime) -> str | None:
    """Active-architecture evidence anchor for ``逐站校准排序``'s cumulative window.

    Cuts ``P0`` at Charter 281's pure-native ``p0_ngr`` launch
    (``2026-11-25T03:00:00Z``) and ``P1`` at Charter 285's ``p0_mos_bayes`` /
    SEB launch (``2026-11-24T00:00:00Z``) once the evaluation clock is at or
    past that epoch (or any newer ``STAGE_EVIDENCE_EPOCH``), stripping retired
    pre-11-24/25 legacy wide-tail envelopes without resetting evidence across
    minor v11->v17 / v35->v37 bumps.
    """

    epoch = (
        CHARTER_281_P0_NGR_LIVE_START_UTC
        if stage == "P0"
        else CHARTER_285_MOS_LIVE_START_UTC
    )
    try:
        from bayes_basket_target import serving_arithmetic as sa  # noqa: PLC0415

        sa_epoch = (sa.STAGE_EVIDENCE_EPOCH or {}).get(stage)
        if sa_epoch and str(sa_epoch) > epoch:
            epoch = str(sa_epoch)
    except ImportError:
        pass
    aware_now = (
        now_dt.astimezone(timezone.utc)
        if now_dt.tzinfo is not None
        else now_dt.replace(tzinfo=timezone.utc)
    )
    now_utc_iso = aware_now.strftime("%Y-%m-%dT%H:%M:%SZ")
    return epoch if now_utc_iso >= epoch else None


def collect_station_calibration_windows(
    conn: sqlite3.Connection,
) -> dict[str, Any]:
    """逐站校准排序 over three windows -- the last 7 days, the last 30, and
    cumulative settled days since each stage's active architecture anchor --
    and, per stage, the window whose centre landed closest to truth.

    ``P0`` cuts at Charter 281's pure-native ``p0_ngr`` epoch and ``P1`` cuts
    at Charter 285's ``p0_mos_bayes`` / SEB epoch so retired pre-11-24/25
    wide-tail legacy rows never pollute the cumulative reading, while closed
    post-anchor days still reuse ``_landing_entries``'s incremental memo.
    """

    try:
        from bayes_basket_target.center_width_calibration import (  # noqa: F401 -- _center_landing_entry's
            sigma_floor_lift_v1,
        )
        from bayes_basket_target.center_width_store import _truth
    except ImportError:
        return {}
    if not _table_exists(conn, "basket_probability_bridge_history"):
        return {}
    truth = _truth(conn)
    stored_seats = _stored_seat_shapes(conn)
    now_dt = _now()
    today = now_dt.date()
    windows = [
        {
            "key": key,
            "label": label,
            "since": (
                (today - timedelta(days=days)).isoformat() if days else None
            ),
        }
        for key, label, days in STATION_RANK_WINDOWS
    ]
    stages_out: dict[str, Any] = {}
    for stage in ("P0", "P1"):
        floor = _station_rank_stage_floor(stage, now_dt=now_dt)
        by_day = _landing_entries(conn, truth, stored_seats, stage=stage, floor=floor)
        readings = _station_day_readings(
            [entry for cells in by_day.values() for _decided, entry in cells]
        )
        if not readings:
            continue
        tables: dict[str, Any] = {}
        for window in windows:
            per_station: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for (station, day), reading in readings.items():
                if window["since"] is None or day >= window["since"]:
                    per_station[station].append(reading)
            table = _station_calibration_rank(per_station)
            if table:
                table["rows"] = [
                    {key: row.get(key) for key in STATION_RANK_WINDOW_ROW_KEYS}
                    for row in table["rows"]
                ]
            tables[window["key"]] = table
        scored = [
            window["key"] for window in windows
            if (tables.get(window["key"]) or {}).get("fleet", {}).get(
                "mae_rungs"
            ) is not None
        ]
        stages_out[stage] = {
            "first_day": min(day for _station, day in readings),
            "anchor_utc": floor,
            "windows": tables,
            "best_centre_window": min(
                scored,
                key=lambda key: tables[key]["fleet"]["mae_rungs"],
            ) if scored else None,
        }
    if not stages_out:
        return {}
    return {
        "as_of": today.isoformat(),
        "windows": windows,
        "stages": stages_out,
    }


def _scorecard_window(conn: sqlite3.Connection) -> dict[str, Any]:
    """Where the scored sample starts: P0's serving-arithmetic anchor.

    The scorecard read a calendar window over an append-only table, so a
    rule change never reached it: on 2026-09-17 the stable pool (charter
    134) had served for three days while 95% of the scored station-day-leads
    were decided under the contest it replaced, and the retired rule's too-
    wide book (width/error 1.53) painted the sharpness, PIT and calibration
    lamps for a book serving at 1.00.  The anchor is the same boundary the
    band audit and the fitting lanes already cut at.  The calendar window
    stays as an outer cap, and is the whole window only when no anchor can
    be read -- which the header then says.
    """

    try:
        from bayes_basket_target.center_width_store import (  # noqa: PLC0415
            evidence_anchor,
        )
    except ImportError:
        return {"anchor": None, "anchor_state": "unavailable"}
    try:
        anchor = evidence_anchor(conn, stage="P0")
    except Exception:  # noqa: BLE001 -- a broken anchor store is a reading, not a crash
        return {"anchor": None, "anchor_state": "error"}
    if not anchor:
        return {"anchor": None, "anchor_state": "missing"}
    return {"anchor": str(anchor), "anchor_state": "ok"}


def _parse_utc(stamp: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def collect_calibration_scorecard(
    conn: sqlite3.Connection,
    *,
    window_override: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Six layers of calibration quality, each reduced to one verdict.

    The scores already existed in pieces across the page; what was missing
    was a judgement.  Every layer here answers "is this good" with a colour
    and a sentence, and keeps the number beside it as the evidence rather
    than the headline.

    Two rules on the sample, both from the 2026-09-17 review.  It starts at
    P0's serving-arithmetic anchor (``_scorecard_window``).  And each
    station x event day x lead counts once: the evaluation table writes a
    row per candidate view, cycle, season bin and re-evaluation, a median 59
    rows per station-day and up to 1,459, so an unweighted mean was a vote
    of whichever scopes the pool happened to mint most.  Weighted equally,
    the calibration lamp's worst bin moved from ">=50% under-claimed by 7.7
    points" to "25-30% under-claimed by 5.6", and the >=50% bin read 58.5%
    promised against 58.2% happened.
    """

    if not _table_exists(
        conn, "calibration_cross_native_ensemble_oos_prediction"
    ):
        return {"available": False}
    truth: dict[tuple[str, str], float] = {}
    for station, day, tmax in conn.execute(
        "SELECT station_id, local_date, official_tmax_c"
        " FROM calibration_station_daily_high_truth"
        " WHERE qc_status='ACCEPTED' ORDER BY revision_no"
    ):
        truth[(str(station), str(day))] = float(tmax)
    if not truth:
        return {"available": False}

    # ``window_override`` scores an earlier version's span, [since, until),
    # beside the current one (user, 2026-09-18: 显示，做对比).
    window = (
        {"anchor": str(window_override["since"]), "anchor_state": "previous_version",
         "until": str(window_override["until"]),
         "version": window_override.get("version")}
        if window_override else _scorecard_window(conn)
    )
    until_at = (
        _parse_utc(str(window_override["until"])) if window_override else None
    )
    anchor_at = _parse_utc(window["anchor"]) if window["anchor"] else None
    if window["anchor"] and anchor_at is None:
        window = {"anchor": None, "anchor_state": "unparseable"}
    window["max_days"] = SCORECARD_MAX_WINDOW_DAYS
    # The SQL bound is the anchor's whole second, which can only admit a few
    # rows too many; the exact comparison below drops them.
    anchor_prefix = (
        anchor_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        if anchor_at is not None else ""
    )

    # Summed per (station, event day, lead) as the rows are read, never kept
    # (user 2026-10-20 「看板研究渲染为什么这么大」): the window held 1.37M rows,
    # 680 MB of JSON, and every row stayed in memory as a dict with its
    # reliability pairs until the read ended -- 1.2 GB for a few thousand
    # groups.  Every lamp below reads a group's mean at weight one, and the
    # reliability decomposition its bin sums, so a group needs its row count
    # and sums only.
    #
    # And a settled day is read once (user 2026-10-20 「为什么要全量读历史」
    # / 「改」): the whole 45-day window was re-read and re-scored every
    # three hours, three times over (this window, the previous version's,
    # the 21-day trend), although a closed day's rows never change.  A paged
    # run keeps each closed station-day's group sums
    # (``RENDER_CLOSED_SCORECARD_DAYS``), checked against the day's row count
    # and highest rowid off the scope index (no JSON read), and reads only
    # the days it does not hold -- or whose decisions straddle this window's
    # edges, which are read and filtered row by row as before.
    groups: dict[tuple[str, str, str], dict[str, Any]] = {}
    row_count = 0
    stations: set[str] = set()
    latest = ""
    # The flat reference depends only on the ladder and the truth, so it is
    # scored once per (ladder, truth), not once per row: half of the
    # 1.34M scorings of 2026-10-02 were this one number recomputed.
    flat_by_ladder: dict[tuple[str, float], dict[str, Any] | None] = {}

    def _in_window(decided: Any) -> bool:
        if anchor_at is None:
            return True
        decided_at = _parse_utc(str(decided))
        if decided_at is None or decided_at < anchor_at:
            return False
        return until_at is None or decided_at < until_at

    def _score(probabilities_json: Any, centers_json: Any, actual: float) -> dict[str, Any] | None:
        try:
            probability = json.loads(probabilities_json)
            centers = {
                str(key): float(value)
                for key, value in json.loads(centers_json).items()
            }
        except (ValueError, TypeError, AttributeError):
            return None
        scores = _prediction_scores(probability, centers, actual)
        if scores is None:
            return None
        # The no-skill reference, a flat forecast over the same ladder.  It
        # is not the gate's climatology, but measured on the 2026-09-17
        # sample it scores alike (mean CRPS 2.05 against 2.06 for a 60-day
        # kernel climatology built with the gate's own function), because a
        # summer window drifts off an autumn event as far as flat does.
        flat_key = (str(centers_json), actual)
        if flat_key in flat_by_ladder:
            flat_scores = flat_by_ladder[flat_key]
        else:
            order = _bucket_order(centers)
            flat_scores = _prediction_scores(
                {key: 1.0 / len(order) for key in order}, centers, actual
            )
            flat_by_ladder[flat_key] = flat_scores
        if flat_scores is None:
            return None
        scores["flat_crps"] = flat_scores["crps"]
        scores["flat_brier"] = flat_scores["brier"]
        return scores

    def _new_slot() -> dict[str, Any]:
        return {
            "rows": 0, "pit_bins": [0.0] * PIT_BIN_COUNT,
            "reliability": defaultdict(lambda: [0.0, 0.0, 0.0]),
            **{name: 0.0 for name in _SCORECARD_LINEAR_KEYS},
        }

    def _add(slot: dict[str, Any], scores: Mapping[str, Any]) -> None:
        slot["rows"] += 1
        for name in _SCORECARD_LINEAR_KEYS:
            slot[name] += scores[name]
        bins = slot["pit_bins"]
        for index, value in enumerate(scores["pit_bins"]):
            bins[index] += value
        reliability = slot["reliability"]
        for promised, happened in scores["reliability_pairs"]:
            cell = reliability[_reliability_bin(promised)]
            cell[0] += promised
            cell[1] += happened
            cell[2] += 1.0

    def _take(station: str, day: str, lead: str, slot: Mapping[str, Any]) -> None:
        groups[(station, day, lead)] = {
            "station": station, "event_date": day, "lead": lead,
            **{name: slot[name] for name in _SCORECARD_LINEAR_KEYS},
            "rows": slot["rows"], "pit_bins": list(slot["pit_bins"]),
            "reliability": {int(index): list(cell) for index, cell in slot["reliability"].items()},
        }

    has_prediction_id = "prediction_id" in {
        str(col[1])
        for col in conn.execute(
            "PRAGMA table_info(calibration_cross_native_ensemble_oos_prediction)"
        ).fetchall()
    }
    if has_prediction_id:
        window["sample_scope"] = "served_p0_forward_only"
    memo_salt = _scorecard_day_memo_salt()
    memo = _load_closed_readings(RENDER_CLOSED_SCORECARD_DAYS) if _PAGED_RUN else {}
    kept: dict[str, Any] = (
        dict(memo["days"])
        if memo.get("salt") == memo_salt and isinstance(memo.get("days"), dict)
        else {}
    )
    # Every scored station-day is held, open ones too: an open day only grows,
    # and the next run reads just its new rows.
    newly_closed: dict[str, Any] = {}
    in_horizon: set[str] = set()
    # Each station-day of the horizon, off the covering scope index: the
    # station list lets it seek; on its own the window scanned 2.27M rows
    # (query-plan guard, 2026-10-15).  Every station in this table is in
    # the registry.
    for station, day, row_total, first, last, top_rowid in conn.execute(
        "SELECT station_id, event_date, COUNT(*), MIN(decision_at_utc),"
        " MAX(decision_at_utc), MAX(rowid)"
        " FROM calibration_cross_native_ensemble_oos_prediction"
        " WHERE station_id IN (SELECT station_id FROM calibration_station_registry)"
        " AND event_date>=date('now',?)"
        " GROUP BY station_id, event_date",
        (f"-{SCORECARD_MAX_WINDOW_DAYS} days",),
    ):
        station, day = str(station), str(day)
        actual = truth.get((station, day))
        if actual is None:
            continue
        memo_key = f"{station}|{day}"
        in_horizon.add(memo_key)
        if anchor_at is not None and str(last) < anchor_prefix:
            continue
        first_at, last_at = _parse_utc(str(first)), _parse_utc(str(last))
        if until_at is not None and first_at is not None and first_at >= until_at:
            continue
        whole_day = anchor_at is None or (
            first_at is not None and last_at is not None
            and first_at >= anchor_at
            and (until_at is None or last_at < until_at)
        )
        held = kept.get(memo_key)
        if not (
            whole_day and isinstance(held, dict)
            and held.get("truth") == actual
            and (anchor_at is None or held.get("all_parse"))
        ):
            held = None
        if held is not None and (
            held.get("rows") == int(row_total)
            and held.get("top_rowid") == int(top_rowid)
        ):
            for lead, slot in (held.get("leads") or {}).items():
                _take(station, day, str(lead), slot)
            row_count += int(held.get("scored") or 0)
            if held.get("scored"):
                stations.add(station)
                latest = max(latest, str(held.get("latest") or ""))
            continue
        # A held day that only grew reads only its new rows (user 2026-11-03
        # 「把它改成只读按日增量的部分」): the table is insert-only, so the
        # rows past the held highest rowid are exactly the new ones -- 1.06M
        # of the window's 2.11M rows were re-read every run, the open days
        # (469k) and closed days the re-evaluations had appended to (283k)
        # whole.  Cold offload deletes superseded rows: the held rows still
        # counted are checked off the index first, and a day that lost any is
        # read whole.  The rowid and count kept are the ones actually read,
        # never the GROUP BY's, so a row landing between the two reads is not
        # counted twice.
        extend = held is not None and int(held.get("top_rowid") or 0) < int(top_rowid) and conn.execute(
            "SELECT COUNT(*) FROM calibration_cross_native_ensemble_oos_prediction"
            " WHERE station_id=? AND event_date=? AND rowid<=?",
            (station, day, int(held.get("top_rowid") or 0)),
        ).fetchone()[0] == int(held.get("rows") or -1)
        day_leads: dict[str, dict[str, Any]] = {}
        day_scored = 0
        day_latest = ""
        all_parse = True
        read_rows = 0
        read_top = 0
        if extend:
            for lead, slot in (held.get("leads") or {}).items():
                restored = _new_slot()
                restored["rows"] = int(slot["rows"])
                restored["pit_bins"] = list(slot["pit_bins"])
                for name in _SCORECARD_LINEAR_KEYS:
                    restored[name] = float(slot[name])
                for index, cell in (slot.get("reliability") or {}).items():
                    restored["reliability"][int(index)] = list(cell)
                day_leads[str(lead)] = restored
            day_scored = int(held.get("scored") or 0)
            day_latest = str(held.get("latest") or "")
            read_rows = int(held.get("rows") or 0)
            read_top = int(held.get("top_rowid") or 0)
        # Read whole: every row of the day, so a held day's sums are the
        # day's, whatever window asked; this window's own share is filtered.
        window_leads: dict[str, dict[str, Any]] = {}
        window_scored = 0
        window_latest = ""
        row_sql = (
            "SELECT rowid, lead_bucket, probabilities_json, bucket_centers_c_json, decision_at_utc, prediction_id"
            if has_prediction_id else
            "SELECT rowid, lead_bucket, probabilities_json, bucket_centers_c_json, decision_at_utc, NULL"
        )
        for rowid, lead, probabilities_json, centers_json, decided, prediction_id in conn.execute(
            f"{row_sql}"
            " FROM calibration_cross_native_ensemble_oos_prediction"
            " WHERE station_id=? AND event_date=? AND rowid>?",
            (station, day, read_top if extend else 0),
        ):
            read_rows += 1
            read_top = max(read_top, int(rowid))
            if _parse_utc(str(decided)) is None:
                all_parse = False
            # Exclude retired cross-native ensemble linear pool rows
            # (native-oos-prediction-*) so the P0 scorecard evaluates actual
            # served forward P0 (native-forward-prediction-*) only.
            if prediction_id is not None and str(prediction_id).startswith(
                "native-oos-prediction-"
            ):
                continue
            # Calendar leads (d0/d1/d2) were retired for hour buckets; rows
            # under the old vocabulary stop in mid-August and would drag stale
            # scopes into a board that is meant to read as current.
            if not str(lead).startswith("h"):
                continue
            scores = _score(probabilities_json, centers_json, actual)
            if scores is None:
                continue
            _add(day_leads.setdefault(str(lead), _new_slot()), scores)
            day_scored += 1
            day_latest = max(day_latest, str(decided))
            if not extend and _in_window(decided):
                _add(window_leads.setdefault(str(lead), _new_slot()), scores)
                window_scored += 1
                window_latest = max(window_latest, str(decided))
        if extend:
            # A whole day lies inside the window, so its sums are the window's.
            window_leads, window_scored, window_latest = day_leads, day_scored, day_latest
        for lead, slot in window_leads.items():
            _take(station, day, lead, slot)
        row_count += window_scored
        if window_scored:
            stations.add(station)
            latest = max(latest, window_latest)
        newly_closed[memo_key] = {
            "truth": actual, "rows": read_rows, "top_rowid": read_top,
            "all_parse": all_parse, "scored": day_scored, "latest": day_latest,
            "leads": {
                lead: {
                    **{name: slot[name] for name in _SCORECARD_LINEAR_KEYS},
                    "rows": slot["rows"], "pit_bins": slot["pit_bins"],
                    "reliability": {str(index): cell for index, cell in slot["reliability"].items()},
                }
                for lead, slot in day_leads.items()
            },
        }
    if _PAGED_RUN and (newly_closed or set(kept) - in_horizon):
        kept = {key: value for key, value in kept.items() if key in in_horizon}
        kept.update(newly_closed)
        _save_closed_readings(
            RENDER_CLOSED_SCORECARD_DAYS, {"salt": memo_salt, "days": kept},
        )

    if not groups:
        return {"available": False, "window": window}
    # Every lamp below is a weighted mean, sum(w*x)/sum(w), with w one over
    # the copies of its (station, day, lead) -- so each of those groups
    # contributes exactly its own mean at weight one; the numbers are the
    # same up to the order of a float sum.  Reliability: each group's bin
    # sums at the same one-over-copies weight.
    copies = {key: slot["rows"] for key, slot in groups.items()}
    reliability_buckets: dict[int, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])
    scored = []
    for slot in groups.values():
        share = 1.0 / slot["rows"]
        for index, cell in slot.pop("reliability").items():
            total_cell = reliability_buckets[index]
            total_cell[0] += share * cell[0]
            total_cell[1] += share * cell[1]
            total_cell[2] += share * cell[2]
        for name in _SCORECARD_LINEAR_KEYS:
            slot[name] *= share
        slot["pit_bins"] = [value * share for value in slot["pit_bins"]]
        del slot["rows"]
        slot["weight"] = 1.0
        scored.append(slot)
    groups.clear()
    station_days = {(row["station"], row["event_date"]) for row in scored}
    event_days = {row["event_date"] for row in scored}
    accumulating = len(event_days) < SCORECARD_MIN_EVENT_DAYS

    def _mean(rows: list[dict[str, Any]], key: str) -> float | None:
        weight = sum(row["weight"] for row in rows)
        if weight <= 0:
            return None
        return sum(row["weight"] * row[key] for row in rows) / weight

    def _skill(rows: list[dict[str, Any]], key: str) -> float | None:
        ours, theirs = _mean(rows, key), _mean(rows, f"flat_{key}")
        if ours is None or theirs is None or theirs <= 0:
            return None
        return 1.0 - ours / theirs

    def _width_ratio(rows: list[dict[str, Any]]) -> float | None:
        variance = _mean(rows, "variance_rungs")
        square = _mean(rows, "square_error")
        if variance is None or not square:
            return None
        return (variance ** 0.5) / (square ** 0.5)

    def _day_clusters(key: str) -> dict[str, tuple[float, float]]:
        clusters: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
        for row in scored:
            slot = clusters[row["event_date"]]
            slot[0] += row["weight"] * row[key]
            slot[1] += row["weight"]
        return {day: (slot[0], slot[1]) for day, slot in clusters.items()}

    # ---- layer 1: point forecast --------------------------------------
    bias = _mean(scored, "error")
    mae = _mean(scored, "abs_error")
    rmse = (_mean(scored, "square_error") or 0.0) ** 0.5
    bias_c = _mean(scored, "error_c")
    mae_c = _mean(scored, "abs_error_c")
    rmse_c = (_mean(scored, "square_error_c") or 0.0) ** 0.5
    point_health = _worst([
        _grade(abs(bias) if bias is not None else None, "bias_rungs"),
        _grade(mae, "mae_rungs"),
    ])

    # ---- layer 2: probability -----------------------------------------
    crps_skill = _skill(scored, "crps")
    brier_skill = _skill(scored, "brier")
    total_weight = sum(row["weight"] for row in scored)
    pit_bins = [
        sum(row["weight"] * row["pit_bins"][index] for row in scored)
        / total_weight
        for index in range(PIT_BIN_COUNT)
    ]
    pit_deviation = max(
        abs(value - 1.0 / PIT_BIN_COUNT) for value in pit_bins
    )
    probability_health = _worst([
        _grade(crps_skill, "crps_skill", higher_better=True),
        _grade(brier_skill, "brier_skill", higher_better=True),
        _grade(pit_deviation, "pit_deviation"),
    ])

    # ---- layer 3: calibration -----------------------------------------
    decomposition = _reliability_from_buckets(reliability_buckets)
    ece = decomposition["ece"]
    # ECE alone hides the shape.  Four fifths of all (rung, day) pairs sit in
    # the 0-10% bin, where the gap is tiny, so a weighted average stays small
    # even when every confident forecast is off by ten points.  The worst
    # well-populated bin is what says whether a number can be acted on.
    # ``n`` is summed weight: 100 station-day-lead rungs, not 100 rows.
    populated = [
        row for row in decomposition["bins"] if float(row["n"]) >= 100
    ]
    conditional_gap = max(
        (abs(row["promised"] - row["happened"]) for row in populated),
        default=None,
    )
    conditional_signed = None
    if populated:
        worst = max(
            populated, key=lambda row: abs(row["promised"] - row["happened"])
        )
        conditional_signed = worst["happened"] - worst["promised"]
    calibration_health = _worst([
        _grade(ece, "ece"),
        _grade(conditional_gap, "conditional_gap"),
    ])
    # Interval coverage: empirical against nominal per level, the most
    # operational of the three calibration diagnostics.  Diagnostic only --
    # no lamp reads it.
    interval_coverage = [
        {
            "nominal": level,
            "empirical": _mean(scored, f"coverage_{round(level * 100)}"),
            "ci_half_width": _cluster_bootstrap_half_width(
                _day_clusters(f"coverage_{round(level * 100)}")
            ),
        }
        for level in COVERAGE_LEVELS
    ]

    # ---- layer 5: sharpness (read against realised error) --------------
    width_rungs = (_mean(scored, "variance_rungs") or 0.0) ** 0.5
    width_c = (_mean(scored, "variance_c") or 0.0) ** 0.5
    spread_skill = _width_ratio(scored)
    sharpness_health = _grade(
        abs(spread_skill - 1.0) if spread_skill is not None else None,
        "spread_skill",
    )

    # ---- layer 6: stability --------------------------------------------
    mae_ci = _cluster_bootstrap_half_width(_day_clusters("abs_error"))
    crps_ci = _cluster_bootstrap_half_width(_day_clusters("crps"))
    ci_relative = None
    if mae_ci is not None and mae:
        ci_relative = mae_ci / mae
    stability_health = _grade(ci_relative, "ci_relative")

    rows = []
    order = {name: index for index, (name, _label) in enumerate(LEAD_LABELS)}
    by_lead: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in scored:
        by_lead[row["lead"]].append(row)
    for lead in sorted(by_lead, key=lambda name: order.get(name, 9)):
        group = by_lead[lead]
        group_bias = _mean(group, "error")
        group_mae = _mean(group, "abs_error")
        group_rmse = (_mean(group, "square_error") or 0.0) ** 0.5
        group_ratio = _width_ratio(group)
        group_crps_skill = _skill(group, "crps")
        rows.append({
            "lead_bucket": lead,
            "lead_label": dict(LEAD_LABELS).get(lead, lead),
            "station_days": len({
                (row["station"], row["event_date"]) for row in group
            }),
            "bias_rungs": group_bias,
            "mae_rungs": group_mae,
            "rmse_rungs": group_rmse,
            "bias_c": _mean(group, "error_c"),
            "mae_c": _mean(group, "abs_error_c"),
            "crps_skill": group_crps_skill,
            "brier_skill": _skill(group, "brier"),
            "spread_skill": group_ratio,
            "coverage": {
                str(round(level * 100)): _mean(
                    group, f"coverage_{round(level * 100)}"
                )
                for level in COVERAGE_LEVELS
            },
            "bias_health": _grade(
                abs(group_bias) if group_bias is not None else None,
                "bias_rungs",
            ),
            "mae_health": _grade(group_mae, "mae_rungs"),
            "crps_health": _grade(
                group_crps_skill, "crps_skill", higher_better=True
            ),
            "spread_health": _grade(
                abs(group_ratio - 1.0) if group_ratio is not None else None,
                "spread_skill",
            ),
        })

    fusion = _collect_fusion_layer(conn)
    layers = [
        {
            "key": "point",
            "name": "点预测",
            "question": "中心到底准不准",
            "health": point_health,
            "verdict": _point_verdict(bias, mae),
            "detail": (
                f"偏差 {bias:+.2f} 档（{bias_c:+.2f}°C） · "
                f"平均误差 {mae:.2f} 档（{mae_c:.2f}°C） · "
                f"均方根 {rmse:.2f} 档（{rmse_c:.2f}°C）"
            ) if bias is not None and mae is not None else "证据不足",
        },
        {
            "key": "probability",
            "name": "概率预测",
            "question": "概率说得准不准",
            "health": probability_health,
            "verdict": _probability_verdict(crps_skill, pit_deviation),
            "detail": (
                f"CRPS 比气候好 {crps_skill:.0%} · "
                f"Brier 好 {brier_skill:.0%} · "
                f"PIT 最大偏离 {pit_deviation:.1%}"
            ) if crps_skill is not None and brier_skill is not None
            else "证据不足",
        },
        {
            "key": "calibration",
            "name": "校准",
            "question": "说 70% 是不是真的 70%",
            "health": calibration_health,
            "verdict": _calibration_verdict(
                decomposition, conditional_gap, conditional_signed
            ),
            "detail": (
                f"整体 ECE {ece:.1%} · 最差分箱偏离 {conditional_gap:.1%} · "
                f"分辨力 {decomposition['resolution']:.4f}"
            ) if ece is not None and conditional_gap is not None
            else "证据不足",
        },
        {
            "key": "fusion",
            "name": "模型融合",
            "question": "几家模型的权重分对了吗",
            "health": fusion["health"],
            "verdict": fusion["verdict"],
            "detail": fusion["detail"],
        },
        {
            "key": "sharpness",
            "name": "分布锐度",
            "question": "分布宽窄配不配它的准度",
            "health": sharpness_health,
            "verdict": _sharpness_verdict(spread_skill),
            "detail": (
                f"宽度 {width_rungs:.2f} 档（{width_c:.2f}°C，方差均值开方） · "
                f"实际误差 {rmse:.2f} 档 · 宽度/误差 {spread_skill:.2f}"
            ) if spread_skill is not None else "证据不足",
        },
        {
            "key": "stability",
            "name": "稳定性",
            "question": "上面这些数字靠不靠得住",
            "health": stability_health,
            "verdict": _stability_verdict(
                ci_relative, len(station_days), len(event_days)
            ),
            "detail": (
                # mae_ci bootstraps `abs_error`, which is rung-denominated so
                # a Celsius and a Fahrenheit book average together honestly.
                # Labelling it °C read one rung as one degree, which is only
                # true on the 34 Celsius stations.
                f"{len(station_days):,} 个站日 · {len(event_days)} 个事件日"
                f" · 按事件日重采样，平均误差 95% 区间 ±{mae_ci:.3f} 档"
                f" · CRPS ±{crps_ci:.3f}"
            ) if mae_ci is not None and crps_ci is not None
            else f"{len(station_days):,} 个站日 · {len(event_days)} 个事件日",
        },
    ]
    if accumulating:
        # Every lamp but fusion reads this sample; fusion reads the served
        # seats and keeps its own colour.  The numbers stay in ``detail`` so
        # the reading is visible while it cannot yet be judged.
        for layer in layers:
            if layer["key"] == "fusion":
                continue
            layer["health"] = "muted"
            layer["verdict"] = (
                f"攒证据 {len(event_days)}/{SCORECARD_MIN_EVENT_DAYS} 个事件日："
                "证据起点（宪章 202：跨版本不清零）之后的已结算样本还不够下结论，下面的数字只作参考"
            )
    # Per event day, for the accuracy board's trend lines (user, 2026-09-18:
    # 把模型准不准、中心、宽度等集中到一个看板…能直观的看各项指标及趋势).  The
    # same weighted rows as every lamp above; nothing re-scored.
    by_day_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in scored:
        by_day_rows[row["event_date"]].append(row)
    daily = []
    for day in sorted(by_day_rows):
        group = by_day_rows[day]
        daily.append({
            "event_date": day,
            "station_days": len({row["station"] for row in group}),
            "bias_c": _mean(group, "error_c"),
            "mae_c": _mean(group, "abs_error_c"),
            "bias_rungs": _mean(group, "error"),
            "crps_skill": _skill(group, "crps"),
            "spread_skill": _width_ratio(group),
            "width_c": (_mean(group, "variance_c") or 0.0) ** 0.5,
        })
    metrics = {
        "bias_rungs": bias, "bias_c": bias_c, "mae_rungs": mae, "mae_c": mae_c,
        "rmse_c": rmse_c, "crps_skill": crps_skill, "brier_skill": brier_skill,
        "pit_deviation": pit_deviation, "ece": ece,
        "conditional_gap": conditional_gap, "width_c": width_c,
        "spread_skill": spread_skill, "station_days": len(station_days),
        "event_days": len(event_days),
    }
    p1_high_prob_reliability = (
        _collect_p1_high_prob_reliability(conn)
        if window_override is None else None
    )
    return {
        "available": True,
        "overall": _worst([layer["health"] for layer in layers]),
        "layers": layers,
        "metrics": metrics,
        "daily": daily,
        "rows": rows,
        "pit_bins": pit_bins,
        "reliability_bins": decomposition["bins"],
        "p1_high_prob_reliability": p1_high_prob_reliability,
        "interval_coverage": interval_coverage,
        "fusion_pairs": fusion["pairs"],
        "fusion_summary": fusion["summary"],
        "window": window,
        "accumulating": accumulating,
        "min_event_days": SCORECARD_MIN_EVENT_DAYS,
        "row_count": row_count,
        "station_day_count": len(station_days),
        "station_day_lead_count": len(copies),
        "event_day_count": len(event_days),
        "station_count": len(stations),
        "latest_decision_at_utc": latest or None,
        "latest_age_hours": _age_hours(latest or None),
    }


