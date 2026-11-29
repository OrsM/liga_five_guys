"""The one write path of a bid: `send_raise`, the raise of a bid already placed, to the amount bidlimit.bid_limit allows. It is imported by no entry point of
this repo (the import graph says so, and the selftest checks it): act.py's timers, CLIs and services cannot reach it, and a bid is sent only by a
future caller that hands it a call (act.Reader's `call`). The only route to a live bid is a dashboard tap by the owner.

The app's contract, as recovered from the commits that sent bids (8944ca47 to 15d18efb): the bid of yours on an auction is changed by
PUT {base}/v1/competition/1/league/{league}/market/{market}/bid/{bid}?x-lang=es with {"money": N}, whole euros up; the reply is {id, money, status:
'pending'}; the market read right after can lag, so it is read back up to READS times, READ_WAIT apart. Placing a first bid is POST .../market/{market}/bid
and taking one back DELETE .../market/{market}/bid/{bid}/cancel; neither exists here (a placing would be a guarded `send_place`, built with #158)."""
from __future__ import annotations

import json
import math
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, NamedTuple

from act import LEAGUE, OK, Reader
from bidlimit import (CHANGED, NO_ACT, NO_BID, NOT_ABOVE, NOT_FINITE, Bid, BoardBuy, Item, bid_limit, bid_of, board_buys, on_market,
                      spent_by, target_of)
from ffcore.laliga_api import API_MARKET_URL

REBID_URL = LEAGUE + "/market/{market}/bid/{bid}?x-lang=es"
READS = 5
READ_WAIT = 2.0
NOT_ON_BOARD = "the board has no such buy line"
ABOVE_LIMIT = "above the most that may be sent"

Nap = Callable[[float], None]
Clock = Callable[[], datetime]


class Outcome(NamedTuple):
    """What a bid call did: `bid` as the app holds it afterwards, and `why` it was refused or failed (None when it is done)."""
    bid: Bid | None
    why: str | None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _held_on(app: Reader, market: str) -> Bid | None:
    """The bid of yours on the auction `market` as the market shows it now."""
    held = next((h for h in on_market(app.get(API_MARKET_URL)).values() if h.item.market == market), None)
    return held.bid if held else None


def _read_back(app: Reader, market: str, money: float, nap: Nap) -> Bid | None:
    """The bid of yours on the auction as the market shows it, read again (READS times, READ_WAIT apart) until it is `money`."""
    got = None
    for i in range(READS):
        if i:
            nap(READ_WAIT)
        if (got := _held_on(app, market)) is not None and got.money == money:
            break
    return got


def _raise_to(app: Reader, item: Item, bid: Bid, money: int, nap: Nap) -> Outcome:
    """Your `bid` on `item` raised to `money` whole euros, above its money (the caller has asked bid_limit): its own reply (pending, at `money`) is the
    bid, else the market is read back. Private: a raise is sent through send_raise only."""
    status, reply = app.call("PUT", app.url(REBID_URL, market=item.market, bid=bid.id), {"money": money})
    if status not in OK:
        return Outcome(None, "the app said %d: %s" % (status, json.dumps(reply)[:200]))
    sent = bid_of(reply)
    if sent is not None and sent.money == money and sent.status == "pending":
        return Outcome(sent, None)
    got = _read_back(app, item.market, money, nap)
    return Outcome(got, None) if got is not None and got.money == money else Outcome(None, "sent, but the market shows %s" % (got.money if got else None))


def send_raise(app: Reader, board: dict[str, Any], key: str, target: float | None = None, clock: Clock = _utcnow, nap: Nap = time.sleep) -> Outcome:
    """The board's raise on its buy line `key`, to `target` euros (up to the whole euro; the most bid_limit allows if None), sent on the app `app`
    reads and calls through. Everything that makes it safe is here, not in the caller: the market is read now and the bid is the app's, the clock is read
    after that read (`clock`, injectable), the cash room is the bid limit of the board's can_bid less the raises the app already holds on the board's
    other lines (bidlimit.spent_by, so any number of taps in any order share one cash at the lock), and nothing is sent unless bidlimit.bid_limit gives an
    amount at or above the target. A bid already at the target is done and nothing is sent (a second call does nothing). Sends one PUT or none, never a
    first bid, a lowering or a withdrawal."""
    market = app.get(API_MARKET_URL)
    now = clock()
    held = on_market(market)
    board_buy: BoardBuy | None = next((b for b in board_buys(board) if str(b.line.get("key")) == str(key)), None)
    if board_buy is None:
        return Outcome(None, NOT_ON_BOARD)
    t = target_of(board_buy.line)
    if t is None:
        return Outcome(None, NO_ACT)
    on = held.get(t.player)
    if on is None or on.bid is None:
        return Outcome(None, NO_BID)
    if target is not None and not (isinstance(target, (int, float)) and math.isfinite(target)):
        return Outcome(None, NOT_FINITE)
    if target is not None and on.bid.id == t.bid and on.bid.money == math.ceil(target):
        return Outcome(on.bid, None)
    limit = bid_limit(board_buy, on.bid, on.item, now, spent_by(board, held, str(key)))
    if limit.amount is None:
        return Outcome(None, limit.why)
    money = limit.amount if target is None else math.ceil(target)
    if money <= on.bid.money:
        return Outcome(None, NOT_ABOVE)
    if money > limit.amount:
        return Outcome(None, ABOVE_LIMIT)
    return _raise_to(app, on.item, on.bid, money, nap)


def _selftest() -> None:
    import ast
    import random
    from datetime import timedelta
    from pathlib import Path

    import bidlimit as bl

    base, league, now = "https://api", "77", bl.SELFTEST_NOW
    reasons = set(bl.REFUSALS) | {NOT_ON_BOARD, ABOVE_LIMIT}
    shown, line = bl.SELFTEST_SHOWN, bl.selftest_line

    class FakeApp:
        """The app: a market of {market id: [app player id, bid or None, close]}, every call recorded, a change shown on the market `lag` reads late."""

        def __init__(self, market: dict[str, list[Any]], lag: int = 0, answer: int = 200, echo: bool = True) -> None:
            self.market, self.lag, self.answer, self.echo, self.hidden = market, lag, answer, echo, 0
            self.calls: list[tuple[str, str, Any]] = []
            self.naps: list[float] = []

        def call(self, method: str, url: str, body: dict[str, Any] | None) -> tuple[int, Any]:
            self.calls.append((method, url, body))
            if method == "GET":
                hide, self.hidden = self.hidden, max(0, self.hidden - 1)
                return 200, [{"id": m, "discr": "marketPlayerLeague", "expirationDate": close, "playerMaster": {"id": player},
                              "bid": None if bid is None or hide else {"id": bid.id, "money": bid.money, "status": bid.status}}
                             for m, (player, bid, close) in self.market.items()]
            if self.answer not in OK:
                return self.answer, {"message": "no"}
            market = url.split("/market/")[1].split("/")[0]
            old = self.market[market][1]
            self.market[market][1] = got = Bid(old.id if old else "900", float((body or {})["money"]), "pending")
            self.hidden = self.lag
            return 200, {"id": got.id, "money": got.money, "status": "pending"} if self.echo else {}

        def reader(self) -> Reader:
            return Reader(self.call, base, league)

        def changes(self) -> list[tuple[str, str, Any]]:
            return [c for c in self.calls if c[0] != "GET"]

    def fake(placed: float | None = 10.0, lag: int = 0, **kw: Any) -> FakeApp:
        return FakeApp({"760541116": ["2713", None if placed is None else Bid("63722946", placed, "pending"), shown["expirationDate"]]}, lag, **kw)

    def board(*lines: dict[str, Any], made: str = bl.SELFTEST_MADE, can_bid: float = 1e9) -> dict[str, Any]:
        return {"generated_at": made, "can_bid": can_bid, "buys": list(lines)}

    def clock(at: datetime = now) -> Clock:
        return lambda: at

    def send(f: FakeApp, b: dict[str, Any], key: str = "5978", target: float | None = None, at: datetime = now) -> Outcome:
        return send_raise(f.reader(), b, key, target, clock(at), f.naps.append)

    url = base + "/v1/competition/1/league/77/market/760541116/bid/63722946?x-lang=es"

    # the call: URL, method, body, reply, whole euros up, read back
    f = fake()
    assert send(f, board(line())) == Outcome(Bid("63722946", 12, "pending"), None) and f.changes() == [("PUT", url, {"money": 12})], f.calls
    f = fake()
    assert send(f, board(line(to=12.9, walk=None)), target=11.2).bid == Bid("63722946", 12, "pending") and f.changes() == [("PUT", url, {"money": 12})], "whole euros up"
    f = fake(lag=2, echo=False)
    assert send(f, board(line())).bid == Bid("63722946", 12, "pending") and f.naps == [READ_WAIT] * 2, "the market shows it late: read again before calling it lost"
    f = fake(lag=READS + 3, echo=False)
    got = send(f, board(line()))
    assert got.bid is None and "sent, but" in (got.why or "") and len(f.changes()) == 1 and len(f.naps) == READS - 1
    f = fake(answer=409)
    assert "the app said 409" in (send(f, board(line())).why or "") and len(f.changes()) == 1

    # refused: nothing sent, a reason named
    for what, b, kw in (("hold", board(line(move="hold")), {}), ("no act", board(line(act=False)), {}), ("old board", board(line()), {"at": now + timedelta(minutes=30)}),
                        ("no cash", board(line(lock=0.0)), {}), ("no can_bid", board(line(), can_bid=math.nan), {}),
                        ("key is the app's id", board(line()), {"key": "2713"}), ("no such line", board(line()), {"key": "1"}),
                        ("nan target", board(line()), {"target": math.nan}),
                        ("inf target", board(line()), {"target": math.inf}), ("above the limit", board(line()), {"target": 13.0}),
                        ("below the bid", board(line()), {"target": 9.0})):
        f = fake()
        got = send(f, b, **kw)
        assert got.bid is None and got.why in reasons and f.changes() == [], (what, got)
    f = fake(None)
    assert send(f, board(line())) == Outcome(None, NO_BID) and f.changes() == [], "no bid of yours: never opens one"
    f = fake(11.0)
    assert send(f, board(line())) == Outcome(None, CHANGED) and f.changes() == [], "the owner moved it"
    f = FakeApp({"760541116": ["5978", Bid("63722946", 10.0, "pending"), shown["expirationDate"]]})
    assert send(f, board(line())) == Outcome(None, NO_BID) and f.changes() == [], "an auction of the line's key as the app's id is another player's"
    f = FakeApp({"760541116": ["2713", Bid("999", 10.0, "pending"), shown["expirationDate"]]})
    assert send(f, board(line())).why == bl.WRONG_ITEM and f.changes() == [], "another bid than the board named"

    # idempotent: a second call with the same target does nothing
    f = fake()
    first = send(f, board(line()), target=12.0)
    again = send(f, board(line()), target=12.0)
    assert first == again == Outcome(Bid("63722946", 12, "pending"), None) and len(f.changes()) == 1, "the same target twice: one send"
    assert send(f, board(line())).why == CHANGED and len(f.changes()) == 1, "the board's bid is no longer the app's: nothing more"

    # one cash at the lock: the raises the app holds on the board's other lines are spent, whatever sent them
    other = {**line(key="7", amount=10.0, to=14.0, lock=6.0, margin=6.0), "act": [{"player": "5", "market": "7", "bid": "9"}]}
    two = {"760541116": ["2713", Bid("63722946", 10.0, "pending"), shown["expirationDate"]], "7": ["5", Bid("9", 14.0, "pending"), shown["expirationDate"]]}
    f = FakeApp({k: list(v) for k, v in two.items()})
    got = send(f, board(line(lock=100.0), other, can_bid=5.0))
    assert got.bid is not None and got.bid.money == 11 and f.changes()[0][2] == {"money": 11}, "the 4 raised on the other line leave 1 of the 5"

    # over random boards: one change at most, a raise only, never above the advised amount, a refusal sends nothing
    rng = random.Random(158)
    for _ in range(150):
        placed = rng.randint(1, 30)
        ln = line(amount=float(placed), to=float(placed + rng.randint(-3, 20)), lock=float(rng.randint(0, 25)))
        f = fake(float(placed))
        got = send(f, board(ln), target=rng.choice([None, float(placed + rng.randint(-2, 20)) + rng.choice([0.0, 0.4])]))
        sent = f.changes()
        assert len(sent) <= 1 and all(m == "PUT" for m, _u, _b in sent), "at most one send, never a withdraw or a first bid"
        assert all(placed < b["money"] <= ln["to"] for _m, _u, b in sent), "never lowers, never above the advised amount"
        assert (len(sent) == 1) == (got.why is None and got.bid is not None and got.bid.money > placed), (got, sent)
        assert got.why is None or got.why in reasons or got.why.startswith(("the app said", "sent, but")), got

    # the write path is reached by no entry point: no module of src/ or tools/ but this one imports it, and act.py and bidlimit.py build no call
    here = Path(__file__).resolve()
    for path in [*here.parent.rglob("*.py"), *(here.parent.parent / "tools").rglob("*.py")]:
        if path == here or "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text())
        names = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names} | \
            {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} | \
            {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
        assert "bidcall" not in names, "%s imports bidcall" % path.name
    for shell in (here.parent.parent / "tools").glob("lfg-*"):
        assert "bidcall" not in shell.read_text(), shell.name
    for mod in ("act.py", "bidlimit.py"):
        text = (here.parent / mod).read_text()
        assert "send_raise" not in text.split("def _selftest")[0].replace("bidcall.send_raise", ""), mod
    assert "http_call" not in Path(__file__).read_text().split("def _selftest")[0] and "httpx" not in Path(__file__).read_text().split("def _selftest")[0]
    print("bidcall self-test OK")


if __name__ == "__main__":
    _selftest()
