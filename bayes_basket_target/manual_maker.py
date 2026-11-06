"""Manual maker orders that follow the book (user 2026-11-06 「实盘下单器：改为吃单和挂单两种方式，
挂单改为best+1,1分钟更新一次」; caps 「每腿填上限价」, sells too 「买卖都加挂单」).

A buy rests one tick above the best bid of everyone else, a sell one tick below
the best ask of everyone else, never crossing the other side (post-only) and
never past the operator's own bound: a buy's highest price, a sell's lowest.
Every ``REQUOTE_SECONDS`` the control service (``live_control_server``) walks
the working orders: it reads the exchange's own view of the resting order
(cumulative fill), and when the target price has moved it cancels, confirms
the cancel on the exchange, and posts the remainder at the new price.  A
cancel or a post whose outcome is not known stops that order in
``reconcile`` -- it is never re-posted on a guess.

State is this file's own JSON beside the other manual receipts; nothing here
writes the SSOT or touches a lane.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from . import manual_basket_order as M
from .order_submission import classify_submission_response
from .resting_ladder_lifecycle import _exchange_view

STATE_PATH = M.ROOT / "data/manual_maker_orders.json"
LOCK_PATH = STATE_PATH.with_suffix(".lock")
MAX_STATE_BYTES = 2 * 1024 * 1024
REQUOTE_SECONDS = 60.0
MAX_WORKING = 40
KEEP_CLOSED = 200
EPS = 1e-9
TERMINAL = {"matched", "filled", "cancelled", "canceled", "expired", "invalid", "unmatched"}
_THREAD_LOCK = threading.Lock()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(at: datetime) -> str:
    return at.isoformat().replace("+00:00", "Z")


def _client():
    if str(M.ROOT) not in __import__("sys").path:
        __import__("sys").path.insert(0, str(M.ROOT))
    from clob_order_service_client import ClobOrderServiceClient  # noqa: PLC0415

    return ClobOrderServiceClient(timeout_seconds=20.0)


class Gateway:
    """The four gateway calls a maker order needs; tests pass a fake."""

    def place(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        return M._gateway(payload)

    def reconcile(self, key: str) -> Mapping[str, Any]:
        return M._gateway_reconcile(key)

    def cancel(self, order_id: str, key: str) -> Mapping[str, Any]:
        return _client().cancel_order({"order_id": order_id, "idempotency_key": key})

    def lookup(self, order_id: str) -> Mapping[str, Any]:
        return _client().lookup_exchange_order({"order_id": order_id})

    def position(self, token: str) -> Mapping[str, Any]:
        from .manual_basket_sell import _lookup  # noqa: PLC0415

        return _lookup(token)


# --------------------------------------------------------------------------- pricing

def _tick(row: Mapping[str, Any], price: float) -> float:
    return M.venue_tick(price, row.get("venue_tick"))


def _floor_tick(price: float, tick: float) -> float:
    return round(math.floor(price / tick + 1e-9) * tick, 6)


def _ceil_tick(price: float, tick: float) -> float:
    return round(math.ceil(price / tick - 1e-9) * tick, 6)


def _without_own(levels: list, own_price: float | None, own_size: float) -> list:
    """The book less our own resting size at our own price."""

    out = []
    for price, size in levels:
        if own_price is not None and abs(price - own_price) < EPS:
            size -= own_size
        if size > 1e-6:
            out.append((price, size))
    return out


def target_price(row: Mapping[str, Any], *, action: str, side: str, bound: float,
                 own_price: float | None = None, own_size: float = 0.0) -> tuple[float | None, str]:
    """Best-of-others ± one tick, inside the spread and the operator's bound."""

    bids = sorted(row.get("bids" if side == "YES" else "no_bids") or [], key=lambda x: -x[0])
    asks = sorted(row.get("asks" if side == "YES" else "no_asks") or [], key=lambda x: x[0])
    if action == "BUY":
        others = _without_own(bids, own_price, own_size)
        best_ask = asks[0][0] if asks else None
        tick = _tick(row, (others[0][0] if others else best_ask) or 0.5)
        price = (others[0][0] + tick) if others else tick
        if best_ask is not None and price > best_ask - tick + EPS:
            price = best_ask - tick
        capped = price > bound + EPS
        price = _floor_tick(min(price, bound), tick)
        if price <= EPS:
            return None, "买一＋1 落在 0 以下"
        return price, ("已到上限价" if capped else "")
    others = _without_own(asks, own_price, own_size)
    best_bid = bids[0][0] if bids else None
    tick = _tick(row, (others[0][0] if others else best_bid) or 0.5)
    price = (others[0][0] - tick) if others else 1.0 - tick
    if best_bid is not None and price < best_bid + tick - EPS:
        price = best_bid + tick
    floored = price < bound - EPS
    price = _ceil_tick(max(price, bound), tick)
    if price >= 1.0 - EPS:
        return None, "卖一−1 落在 1 以上"
    return price, ("已到最低价" if floored else "")


# --------------------------------------------------------------------------- state

def _load() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return {"orders": {}}
    if STATE_PATH.stat().st_size > MAX_STATE_BYTES:
        raise M.ManualOrderError("挂单状态文件超限")
    return json.loads(STATE_PATH.read_text(encoding="utf-8") or '{"orders": {}}')


def _save(state: dict[str, Any]) -> None:
    orders = state.get("orders") or {}
    closed = sorted((o for o in orders.values() if o["status"] != "working" and o["status"] != "reconcile"),
                    key=lambda o: o.get("updated_at") or "")
    for o in closed[:-KEEP_CLOSED] if len(closed) > KEEP_CLOSED else []:
        orders.pop(o["id"], None)
    raw = json.dumps(state, ensure_ascii=False)
    if len(raw.encode()) > MAX_STATE_BYTES or shutil.disk_usage(STATE_PATH.parent).free < 64 * 1024 * 1024:
        raise M.ManualOrderError("挂单状态或剩余磁盘超限")
    temp = STATE_PATH.with_suffix(".tmp")
    with temp.open("w", encoding="utf-8") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    temp.replace(STATE_PATH)


class _Locked:
    """The process lock and the file lock: one walker over the state at a time."""

    def __enter__(self):
        _THREAD_LOCK.acquire()
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        self.handle = LOCK_PATH.open("a")
        fcntl.flock(self.handle, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        try:
            fcntl.flock(self.handle, fcntl.LOCK_UN)
            self.handle.close()
        finally:
            _THREAD_LOCK.release()


# --------------------------------------------------------------------------- one order

def _note(order: dict, text: str, now: datetime) -> None:
    order["note"] = text
    order["updated_at"] = _iso(now)


def _book(order: Mapping[str, Any], db: Path, now: datetime) -> Mapping[str, Any]:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
    try:
        conn.execute("PRAGMA query_only=1")
        book = M.latest_book(conn, order["station"], order["event_date"], now)
    finally:
        conn.close()
    at = M._utc(book.get("observed_at"))
    if at is None or (now - at).total_seconds() > M.MAX_BOOK_AGE_SECONDS:
        raise M.ManualOrderError(f"盘口过期（{book.get('observed_at')}）")
    row = (book.get("buckets") or {}).get(order["bucket"])
    if not row:
        raise M.ManualOrderError("本桶不在这一天的梯子上")
    token = row["token_id"] if order["side"] == "YES" else row.get("no_token") or ""
    if token != order["token"]:
        raise M.ManualOrderError("盘口 token 已变化")
    return row


def _filled(order: Mapping[str, Any], child_matched: float = 0.0) -> float:
    return float(order.get("base_filled") or 0.0) + child_matched


def _close_child(order: dict, matched: float, status: str) -> None:
    child = order.pop("child", None)
    if child:
        order["base_filled"] = round(_filled(order, matched), 6)
        order.setdefault("history", []).append({**child, "matched": matched, "final_status": status})
        order["history"] = order["history"][-20:]


def _post(order: dict, price: float, size: float, gw: Gateway, now: datetime) -> str:
    order["seq"] = int(order.get("seq") or 0) + 1
    key = hashlib.sha256(f"{M.STRATEGY_ID}|MAKER|{order['id']}|{order['seq']}".encode()).hexdigest()
    payload = {"strategy_id": M.STRATEGY_ID, "order_intent_id": f"manual-maker-{order['id']}-{order['seq']}",
               "idempotency_key": key, "token_id": order["token"], "outcome_side": order["side"],
               "side": order["action"], "price": price, "size": size,
               "order_type": "GTC", "post_only": True}
    try:
        response = dict(gw.place(payload))
    except Exception as exc:  # noqa: BLE001 -- the post may have left
        response = {"transport_ambiguous": True, "error": type(exc).__name__}
    verdict = classify_submission_response(response, order_type="GTC")
    if verdict["event_type"] == "UNKNOWN_POST":
        verdict, _ = M._settle_unknown({"payload": payload}, gw.reconcile)
    fill = verdict.get("fill") or {}
    if verdict["event_type"] in {"POST_ACK", "FILL"} and fill.get("exchange_order_id"):
        order["child"] = {"order_id": str(fill["exchange_order_id"]), "key": key, "price": price,
                          "size": size, "posted_at": _iso(now)}
        return "posted"
    if verdict["event_type"] == "UNKNOWN_POST":
        order["status"] = "reconcile"
        order["pending"] = {"key": key, "price": price, "size": size}
        _note(order, "挂单结果未知，已对账仍未确定：这一单停止重挂，等人工核对", now)
        return "unknown"
    _note(order, f"挂单被拒：{verdict.get('reason') or response.get('error') or verdict['event_type']}（下一轮再试）", now)
    return "refused"


def _settle_pending(order: dict, gw: Gateway, now: datetime) -> None:
    """A post whose outcome was unknown, looked up again (read only)."""

    pending = order["pending"]
    verdict, _ = M._settle_unknown({"payload": {"order_type": "GTC", "idempotency_key": pending["key"]}},
                                   gw.reconcile, sleep=lambda _s: None)
    fill = verdict.get("fill") or {}
    if verdict["event_type"] in {"POST_ACK", "FILL"} and fill.get("exchange_order_id"):
        order["child"] = {"order_id": str(fill["exchange_order_id"]), "key": pending["key"],
                          "price": pending["price"], "size": pending["size"], "posted_at": _iso(now)}
    elif verdict["event_type"] != M.NEVER_REACHED:
        return
    order.pop("pending", None)
    order["status"] = "working"
    _note(order, "已对账：" + ("挂单在交易所，继续跟盘口" if order.get("child") else "挂单没到交易所，重新挂"), now)


def step(order: dict, *, gw: Gateway, db: Path = M.DEFAULT_DB, now: datetime | None = None) -> dict:
    """One walk over one working order: sync the fill, re-price, move if needed."""

    now = now or _now()
    if order["status"] == "reconcile" and order.get("pending"):
        _settle_pending(order, gw, now)
    if order["status"] != "working":
        return order
    child = order.get("child")
    matched = 0.0
    if child:
        view = _exchange_view(gw.lookup(child["order_id"]))
        if not view["ok"] and not view["status"]:
            _note(order, f"查询挂单失败：{view['error'] or '无答复'}（下一轮再查）", now)
            return order
        matched = min(float(view["size_matched"]), float(child["size"]))
        if view["status"] in TERMINAL and not view["status_inferred_from_not_found"]:
            _close_child(order, matched, view["status"])
            child, matched = None, 0.0
    target = float(order["target_shares"])
    filled = _filled(order, matched)
    order["filled"] = round(filled, 6)
    if filled >= target - 1e-6:
        if child:  # a resting remainder of zero is the matched order itself
            _close_child(order, matched, "matched")
        order["status"] = "done"
        _note(order, "已全部成交", now)
        return order
    try:
        row = _book(order, db, now)
    except M.ManualOrderError as exc:
        _note(order, f"{exc}（挂单不动，下一轮再看）", now)
        return order
    own_left = (float(child["size"]) - matched) if child else 0.0
    price, why = target_price(row, action=order["action"], side=order["side"], bound=float(order["bound"]),
                              own_price=child["price"] if child else None, own_size=own_left)
    if price is None:
        _note(order, why, now)
        return order
    if child and abs(float(child["price"]) - price) < EPS:
        _note(order, f"挂在 {price:.3f}{'，' + why if why else ''}，已成交 {filled:.2f}/{target:.2f}", now)
        return order
    if child:
        cancel = gw.cancel(child["order_id"], f"{child['key']}:cancel")
        if cancel.get("ok") is not True:
            order["status"] = "reconcile"
            _note(order, f"撤单未确认（{cancel.get('error') or '无答复'}）：这一单停止重挂，等人工核对", now)
            return order
        view = _exchange_view(gw.lookup(child["order_id"]))
        if view["status"] not in TERMINAL:
            _note(order, f"撤单后交易所仍显示 {view['status'] or '未知'}（下一轮再看）", now)
            return order
        matched = min(float(view["size_matched"]), float(child["size"]))
        _close_child(order, matched, view["status"])
        filled = _filled(order)
        order["filled"] = round(filled, 6)
    remaining = math.floor((target - filled) * 100 + 1e-6) / 100
    minimum = float(row.get("min_order_size") or 0)
    if remaining < minimum - 1e-9:
        order["status"] = "done"
        _note(order, f"剩 {remaining:.2f} 份低于最小单 {minimum:g} 份，结束", now)
        return order
    if order["action"] == "SELL":
        answer = gw.position(order["token"])
        if answer.get("ok") is not True:
            _note(order, f"交易所持仓未知（{answer.get('error') or '无答复'}），本轮不挂", now)
            return order
        held = math.floor(float(answer.get("shares") or 0) * 100 + 1e-6) / 100
        remaining = min(remaining, held)
        if remaining < minimum - 1e-9:
            order["status"] = "done"
            _note(order, f"持仓只剩 {held:.2f} 份，低于最小单，结束", now)
            return order
    if _post(order, price, remaining, gw, now) == "posted":
        _note(order, f"挂在 {price:.3f}{'，' + why if why else ''}，已成交 {filled:.2f}/{target:.2f}", now)
    return order


# --------------------------------------------------------------------------- entry points

def _validated_bound(value: Any, label: str) -> float:
    try:
        bound = float(value)
    except (TypeError, ValueError) as exc:
        raise M.ManualOrderError(f"{label}不是数") from exc
    if not (0.0 < bound < 1.0):
        raise M.ManualOrderError(f"{label}必须在 0 与 1 之间")
    return bound


def start(*, action: str, station: str, event_date: str, bucket: str, side: str, token: str,
          shares: float, bound: float, batch_id: str, gw: Gateway | None = None,
          db: Path = M.DEFAULT_DB, now: datetime | None = None) -> dict:
    """Register one maker order and post its first rung at once."""

    now = now or _now()
    gw = gw or Gateway()
    order = {"id": f"{batch_id[:16]}-{secrets.token_hex(3)}", "action": action, "station": station,
             "event_date": event_date, "bucket": bucket, "side": side, "token": token,
             "target_shares": shares, "bound": bound, "status": "working", "base_filled": 0.0,
             "filled": 0.0, "created_at": _iso(now), "updated_at": _iso(now), "batch_id": batch_id}
    with _Locked():
        state = _load()
        working = [o for o in state["orders"].values() if o["status"] in {"working", "reconcile"}]
        if len(working) >= MAX_WORKING:
            raise M.ManualOrderError(f"在挂的挂单已有 {len(working)} 条，先撤掉一些")
        if any(o["token"] == token and o["action"] == action and o["status"] in {"working", "reconcile"} for o in working):
            raise M.ManualOrderError(f"{bucket} {side} 已有一条{'买' if action == 'BUY' else '卖'}挂单在跟盘口，先撤掉它")
        state["orders"][order["id"]] = order
        _save(state)
        step(order, gw=gw, db=db, now=now)
        _save(state)
    return order


def start_buy_legs(request: Mapping[str, Any], plan: Mapping[str, Any], *, gw: Gateway | None = None,
                   db: Path = M.DEFAULT_DB, now: datetime | None = None) -> list[dict]:
    """The maker legs of a manual basket: each one a following order under its own cap."""

    caps = {(str(l.get("bucket") or ""), str(l.get("side") or "YES").upper()): l.get("max_price")
            for l in request.get("legs") or []}
    out = []
    for leg in plan["legs"]:
        p = leg["payload"]
        cap = caps.get((leg["bucket"], leg.get("side", "YES")))
        bound = _validated_bound(p["price"] if cap in (None, "") else cap, f"{leg['bucket']} 最高价")
        order = start(action="BUY", station=plan["station"], event_date=plan["event_date"],
                      bucket=leg["bucket"], side=leg.get("side", "YES"), token=p["token_id"],
                      shares=float(p["size"]), bound=bound, batch_id=plan["batch_id"], gw=gw, db=db, now=now)
        out.append(order)
    return out


def start_sell(request: Mapping[str, Any], *, gw: Gateway | None = None, db: Path = M.DEFAULT_DB,
               now: datetime | None = None) -> dict:
    from .manual_basket_sell import _book as sell_book, _identity, _number  # noqa: PLC0415

    station, day, bucket, side = _identity(request)
    if request.get("confirm") != "SELL":
        raise M.ManualOrderError("缺少 SELL 确认")
    batch = str(request.get("batch_id") or "")
    if not re.fullmatch(r"[A-Za-z0-9-]{8,64}", batch):
        raise M.ManualOrderError("batch_id 不合法")
    gw = gw or Gateway()
    now = now or _now()
    book = sell_book(station, day, db, now)
    row = (book.get("buckets") or {}).get(bucket)
    if not row:
        raise M.ManualOrderError("本桶不在该站日梯子上")
    token = str(row.get("token_id" if side == "YES" else "no_token") or "")
    answer = gw.position(token) if token else {"ok": False, "error": "本桶没有登记对应 token"}
    if answer.get("ok") is not True:
        raise M.ManualOrderError(f"交易所持仓未知（{answer.get('error') or '无答复'}），不能挂卖")
    held = _number(answer.get("shares"), "持仓")
    shares = _number(request.get("shares"), "份数")
    if shares <= 0 or abs(shares * 100 - round(shares * 100)) > 1e-6:
        raise M.ManualOrderError("卖出份数须为正数且最多两位小数")
    if shares > held + 1e-9:
        raise M.ManualOrderError(f"卖出 {shares:.2f} 份超过交易所持仓 {held:.2f} 份")
    if shares < float(row.get("min_order_size") or 0):
        raise M.ManualOrderError(f"卖出 {shares:.2f} 份低于最小单 {row['min_order_size']} 份")
    bound = _validated_bound(request.get("min_price"), "最低价")
    return start(action="SELL", station=station, event_date=day, bucket=bucket, side=side, token=token,
                 shares=shares, bound=bound, batch_id=batch, gw=gw, db=db, now=now)


def cancel(order_id: str, *, gw: Gateway | None = None, now: datetime | None = None) -> dict:
    """The operator stops one order: cancel its resting rung and confirm it on the exchange."""

    now = now or _now()
    gw = gw or Gateway()
    with _Locked():
        state = _load()
        order = state["orders"].get(order_id)
        if order is None:
            raise M.ManualOrderError("没有这条挂单")
        if order["status"] not in {"working", "reconcile"}:
            return order
        if order.get("pending"):
            _settle_pending(order, gw, now)
            if order.get("pending"):
                _note(order, "上一次挂单结果仍未知：不能确认撤单，请到交易所核对", now)
                _save(state)
                return order
        child = order.get("child")
        if child:
            answer = gw.cancel(child["order_id"], f"{child['key']}:cancel:operator")
            view = _exchange_view(gw.lookup(child["order_id"]))
            if answer.get("ok") is not True or view["status"] not in TERMINAL:
                order["status"] = "reconcile"
                _note(order, f"撤单未确认（{answer.get('error') or view['status'] or '无答复'}）：请到交易所核对", now)
                _save(state)
                return order
            _close_child(order, min(float(view["size_matched"]), float(child["size"])), view["status"])
        order["filled"] = round(_filled(order), 6)
        order["status"] = "cancelled"
        _note(order, f"已撤单，成交 {order['filled']:.2f}/{float(order['target_shares']):.2f}", now)
        _save(state)
        return order


def listing(station: str, event_date: str) -> dict:
    with _Locked():
        state = _load()
    rows = [o for o in state["orders"].values() if o["station"] == station and o["event_date"] == event_date]
    rows.sort(key=lambda o: (o["status"] not in {"working", "reconcile"}, o.get("created_at") or ""), reverse=False)
    return {"station": station, "event_date": event_date, "requote_seconds": REQUOTE_SECONDS,
            "orders": [{k: v for k, v in o.items() if k not in {"token", "history"}} for o in rows[:30]]}


def tick_all(*, gw: Gateway | None = None, db: Path = M.DEFAULT_DB) -> dict:
    gw = gw or Gateway()
    walked = 0
    with _Locked():
        state = _load()
        for order in state["orders"].values():
            if order["status"] not in {"working", "reconcile"} or (order["status"] == "reconcile" and not order.get("pending")):
                continue
            try:
                step(order, gw=gw, db=db)
            except Exception as exc:  # noqa: BLE001 -- one order's trouble is noted, the rest walk
                _note(order, f"本轮出错：{type(exc).__name__}: {exc}"[:200], _now())
            walked += 1
        _save(state)
    return {"walked": walked}


def run_forever(stop: threading.Event | None = None) -> None:
    """The control service's walker thread."""

    stop = stop or threading.Event()
    while not stop.wait(REQUOTE_SECONDS):
        try:
            tick_all()
        except Exception as exc:  # noqa: BLE001 -- the walker never dies
            __import__("sys").stderr.write(f"manual_maker walk failed: {type(exc).__name__}: {exc}\n")
