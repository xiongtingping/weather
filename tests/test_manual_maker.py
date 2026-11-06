"""Manual maker orders that follow the book: best ± one tick, inside the bound, re-quoted safely."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from bayes_basket_target import manual_maker as MM

NOW = datetime(2026, 11, 6, 4, 0, tzinfo=timezone.utc)


def _row(bids, asks, tick=0.01, minimum=5.0):
    return {"token_id": "TOK", "no_token": "NOTOK", "bids": bids, "asks": asks, "venue_tick": tick,
            "min_order_size": minimum,
            "no_bids": [(round(1 - p, 6), q) for p, q in asks], "no_asks": [(round(1 - p, 6), q) for p, q in bids]}


class FakeGateway:
    def __init__(self):
        self.orders = {}
        self.posts = []
        self.cancels = []
        self.cancel_ok = True
        self.held = 50.0
        self.n = 0

    def place(self, payload):
        self.n += 1
        oid = f"0xORD{self.n}"
        self.orders[oid] = {"status": "live", "matched": 0.0}
        self.posts.append(payload)
        return {"ok": True, "orderID": oid, "status": "live", "exchange_order_id": oid,
                "response": {"orderID": oid, "status": "live", "success": True}}

    def reconcile(self, key):
        return {"error": "order_never_reached_exchange"}

    def cancel(self, order_id, key):
        self.cancels.append(order_id)
        if not self.cancel_ok:
            return {"ok": False, "error": "timeout"}
        self.orders[order_id]["status"] = "cancelled"
        return {"ok": True}

    def lookup(self, order_id):
        o = self.orders[order_id]
        return {"ok": True, "status": o["status"], "response": {"status": o["status"], "size_matched": str(o["matched"])}}

    def position(self, token):
        return {"ok": True, "shares": self.held}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(MM, "STATE_PATH", tmp_path / "maker.json")
    monkeypatch.setattr(MM, "LOCK_PATH", tmp_path / "maker.lock")
    book = {"row": _row([(0.20, 100)], [(0.25, 100)])}
    monkeypatch.setattr(MM, "_book", lambda order, db, now: book["row"])
    return book


def test_buy_price_is_best_other_bid_plus_one_tick_inside_spread_and_cap():
    row = _row([(0.20, 100)], [(0.25, 100)])
    assert MM.target_price(row, action="BUY", side="YES", bound=0.5) == (0.21, "")
    # our own 10 at 0.21 is not "someone else's best"
    row = _row([(0.21, 10), (0.20, 100)], [(0.25, 100)])
    assert MM.target_price(row, action="BUY", side="YES", bound=0.5, own_price=0.21, own_size=10)[0] == 0.21
    # outbid to 0.22: follow to 0.23, but not past the cap
    row = _row([(0.22, 50), (0.21, 10)], [(0.30, 100)])
    assert MM.target_price(row, action="BUY", side="YES", bound=0.225, own_price=0.21, own_size=10) == (0.22, "已到上限价")
    # one tick of spread: join just under the ask, never cross it
    row = _row([(0.24, 5)], [(0.25, 100)])
    assert MM.target_price(row, action="BUY", side="YES", bound=0.9)[0] == 0.24


def test_sell_price_is_best_other_ask_minus_one_tick_never_under_floor():
    row = _row([(0.20, 100)], [(0.25, 100)])
    assert MM.target_price(row, action="SELL", side="YES", bound=0.1)[0] == 0.24
    assert MM.target_price(row, action="SELL", side="YES", bound=0.245) == (0.25, "已到最低价")
    # NO side reads the mirrored book: NO asks are 1 - YES bids
    assert MM.target_price(row, action="SELL", side="NO", bound=0.1)[0] == 0.79


def test_follows_outbid_and_counts_partial_fills(env):
    gw = FakeGateway()
    order = MM.start(action="BUY", station="ZUUU", event_date="2026-11-06", bucket="22°C", side="YES",
                     token="TOK", shares=20.0, bound=0.30, batch_id="batch-0001", gw=gw, now=NOW)
    assert gw.posts[-1]["price"] == 0.21 and gw.posts[-1]["post_only"] is True and gw.posts[-1]["size"] == 20.0
    first = order["child"]["order_id"]
    # unchanged book (our own order on top): keep, no cancel
    env["row"] = _row([(0.21, 20), (0.20, 100)], [(0.25, 100)])
    MM.step(order, gw=gw, now=NOW)
    assert gw.cancels == [] and order["child"]["order_id"] == first
    # 6 shares fill, then someone bids 0.23: cancel, confirm, re-post the 14 left at 0.24
    gw.orders[first]["matched"] = 6.0
    env["row"] = _row([(0.23, 50), (0.21, 14)], [(0.26, 100)])
    MM.step(order, gw=gw, now=NOW)
    assert gw.cancels == [first]
    assert gw.posts[-1]["price"] == 0.24 and gw.posts[-1]["size"] == 14.0
    assert order["filled"] == 6.0 and order["status"] == "working"
    # the rest fills: done
    second = order["child"]["order_id"]
    gw.orders[second] = {"status": "matched", "matched": 14.0}
    MM.step(order, gw=gw, now=NOW)
    assert order["status"] == "done" and order["filled"] == 20.0


def test_unconfirmed_cancel_stops_the_order_without_reposting(env):
    gw = FakeGateway()
    order = MM.start(action="BUY", station="ZUUU", event_date="2026-11-06", bucket="22°C", side="YES",
                     token="TOK", shares=20.0, bound=0.30, batch_id="batch-0002", gw=gw, now=NOW)
    gw.cancel_ok = False
    env["row"] = _row([(0.23, 50), (0.21, 20)], [(0.26, 100)])
    MM.step(order, gw=gw, now=NOW)
    assert order["status"] == "reconcile" and len(gw.posts) == 1
    MM.step(order, gw=gw, now=NOW)
    assert len(gw.posts) == 1


def test_sell_is_capped_by_the_exchange_position_and_operator_cancel_confirms(env):
    gw = FakeGateway()
    gw.held = 8.0
    order = MM.start(action="SELL", station="ZUUU", event_date="2026-11-06", bucket="22°C", side="YES",
                     token="TOK", shares=10.0, bound=0.10, batch_id="batch-0003", gw=gw, now=NOW)
    assert gw.posts[-1]["side"] == "SELL" and gw.posts[-1]["price"] == 0.24 and gw.posts[-1]["size"] == 8.0
    done = MM.cancel(order["id"], gw=gw, now=NOW)
    assert done["status"] == "cancelled" and gw.cancels


def test_one_following_order_per_token_and_side(env):
    gw = FakeGateway()
    MM.start(action="BUY", station="ZUUU", event_date="2026-11-06", bucket="22°C", side="YES",
             token="TOK", shares=20.0, bound=0.30, batch_id="batch-0004", gw=gw, now=NOW)
    with pytest.raises(MM.M.ManualOrderError):
        MM.start(action="BUY", station="ZUUU", event_date="2026-11-06", bucket="22°C", side="YES",
                 token="TOK", shares=5.0, bound=0.30, batch_id="batch-0005", gw=gw, now=NOW)
