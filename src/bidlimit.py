"""What may be sent on a bid placed: the one pure definition (`bid_limit`), and the typed facts it reads (the app's bid, its auction, a buy line
of the board with its time). It builds no call and holds none: the dry raiser (act.py) asks it what a raise would be, bidcall.py (the only write
path, imported by no entry point) asks it before it sends. The ids it joins on are the app's own, carried by the buy line's `act` block
(board.bid_act); a line's `key` is the board's, a different id space, and is never matched against the app's."""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from typing import Any, NamedTuple, TypeGuard

from approach import Spend, funded_room
from ffcore.laliga_api import parse_api_market

BOARD_MAX_AGE = timedelta(minutes=20)
CLOSE_MARGIN = timedelta(seconds=90)

NOT_ADVISED = "the board does not advise a raise on him"
NO_ACT = "the board line names no bid of the app's"
WRONG_ITEM = "the auction or bid is not the one the board line names"
NO_BID = "no bid of yours on the market for him"
NOT_PENDING = "your bid is not pending"
NOT_FINITE = "a number of the line, the bid or the cash room is not a finite number"
NO_TIME = "the board has no readable time"
STALE = "the board is over %d min old" % (BOARD_MAX_AGE.total_seconds() / 60)
CLOSING = "closes within 90 s (or no close time)"
CHANGED = "the app's bid is not the one the board placed"
NOT_ABOVE = "the advised bid is not above the placed one"
NO_ROOM = "no room above the bid (walk-away)"
NO_CASH = "cash at the lock or the bid limit leaves no room"
REFUSALS = (NOT_ADVISED, NO_ACT, WRONG_ITEM, NO_BID, NOT_PENDING, NOT_FINITE, NO_TIME, STALE, CLOSING, CHANGED, NOT_ABOVE, NO_ROOM, NO_CASH)


class Bid(NamedTuple):
    """A bid of yours on an auction as the app states it (`id`, `money` in euros, `status`: pending while the auction is open); the reply to a raise
    has the same fields."""
    id: str
    money: float
    status: str


class Item(NamedTuple):
    """An auction on the market: its `market` id and the app's id of the `player` on it (playerMaster.id), and when it `closes` (UTC, None if unstated)."""
    market: str
    player: str
    closes: datetime | None


class OnMarket(NamedTuple):
    """An auction and the bid of yours on it (None when there is none)."""
    item: Item
    bid: Bid | None


class Target(NamedTuple):
    """The app's ids a buy line acts on: `player` (playerMaster.id), `market` and `bid`."""
    player: str
    market: str
    bid: str


class BoardBuy(NamedTuple):
    """A buy line of the board (`line`, as decisions.json states it) and when the board was made (`made`, UTC; None if it states no readable time)."""
    line: dict[str, Any]
    made: datetime | None


class Limit(NamedTuple):
    """The most that may be sent on a bid, `amount` in whole euros (None when `why`, one of REFUSALS, names the refusal: a refusal has no amount)."""
    amount: int | None
    why: str | None


def utc(text: str) -> datetime:
    """A time as UTC: ISO (2026-11-27T19:52Z, with or without seconds or an offset)."""
    t = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _utc_or_none(text: str) -> datetime | None:
    try:
        return utc(text) if text else None
    except ValueError:
        return None


def bid_of(doc: Any) -> Bid | None:
    """The Bid in a document of the app (a bid, or the reply to a raise), None if it is not one."""
    if not isinstance(doc, dict) or doc.get("id") is None or doc.get("money") is None:
        return None
    try:
        return Bid(str(doc["id"]), float(doc["money"]), str(doc.get("status") or ""))
    except (TypeError, ValueError):
        return None


def on_market(market: Any) -> dict[str, OnMarket]:
    """The market as the app reads it (a list of items), by the app's id of the player on each; {} when it is not a list. A bid whose money is
    not a number is read as nan, which bid_limit refuses."""
    rows = parse_api_market(json.dumps([it for it in market if isinstance(it, dict)] if isinstance(market, list) else []), "")

    def money(text: str) -> float:
        try:
            return float(text or 0)
        except ValueError:
            return math.nan
    return {r["player_id"]: OnMarket(Item(r["market_id"], r["player_id"], _utc_or_none(r["expires_at"])),
                                     Bid(r["bid_id"], money(r["bid_money"]), r["bid_status"]) if r["bid_id"] else None) for r in rows}


def board_buys(board: dict[str, Any]) -> list[BoardBuy]:
    """Each buy line of the board with the board's time."""
    try:
        made: datetime | None = utc(board["generated_at"])
    except (KeyError, ValueError):
        made = None
    return [BoardBuy(b, made) for b in board.get("buys") or []]


def target_of(line: dict[str, Any]) -> Target | None:
    """The app's ids of the bid a buy line acts on (its one `act` entry), None when it names none or not all three."""
    acts = line.get("act")
    if not isinstance(acts, list) or len(acts) != 1 or not isinstance(acts[0], dict):
        return None
    got = [acts[0].get(k) for k in ("player", "market", "bid")]
    return None if any(x is None for x in got) else Target(*map(str, got))


def _number(x: Any) -> TypeGuard[float]:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def cash_room_of(board: dict[str, Any]) -> Spend:
    """The cash room of a board before any raise: nothing spent, the bid limit (`can_bid`) the floor; a `can_bid` that is not a finite number is nan,
    which bid_limit refuses."""
    can_bid = board.get("can_bid")
    return Spend(floor=float(can_bid) if _number(can_bid) else math.nan)


def spend(room: Spend, line: dict[str, Any], delta: float) -> Spend:
    """The cash room after a raise of `delta` on the buy line: approach.Spend.after at the line's funded room."""
    return room.after(delta, funded_room(line.get("funding") or {}))


def spent_by(board: dict[str, Any], held: dict[str, OnMarket], but: str) -> Spend:
    """The cash room of the board with the raises the app already holds: each buy line but `but` (a key) whose bid stands above the amount the board
    placed it at has spent the difference. Read from the app, so it does not depend on who sent them or in what order."""
    room = cash_room_of(board)
    for b in board_buys(board):
        t = target_of(b.line)
        on = held.get(t.player) if t is not None else None
        if t is None or on is None or on.bid is None or on.bid.id != t.bid or str(b.line.get("key")) == but:
            continue
        amount = b.line.get("amount")
        delta = on.bid.money - float(amount) if _number(amount) else math.nan
        if not math.isfinite(delta) or delta > 0:
            room = spend(room, b.line, delta)
    return room


def bid_limit(board_buy: BoardBuy, placed_bid: Bid | None, market_item: Item, now: datetime, cash_room: Spend) -> Limit:
    """THE one definition of what may be sent on a bid placed: the raise of the board's `board_buy`, as the app holds the bid (`placed_bid`) on
    `market_item`, at `now`, with `cash_room` the raises already advised or sent on the bids sharing the cash at the lock (approach.Spend, its floor
    the board's can_bid: cash_room_of). Raise only: an amount above the placed bid's money and never above min(the line's `to` (the advised cleared
    amount), its walk-away, the placed money plus cash_room.left(approach.funded_room of the line's funding)), floored to the euro; so a bid is
    never lowered, withdrawn or opened through it. Refused (a reason of REFUSALS, no amount) when the line advises no raise or names no bid
    (target_of), the auction or the bid is not the one it names (the app's ids, never the line's key), the bid is not pending, any number
    involved (the line's amount, to, walk-away, margins, the bid's money, the room's total and floor) is nan or infinite (the room's floor, the bid limit, must be finite: an
    unseeded Spend() has none and is refused, so a room is only ever built by cash_room_of), the board is over BOARD_MAX_AGE old, the auction closes within CLOSE_MARGIN of `now`, the app's money is not the
    board's `amount` (the owner moved it), or nothing above the placed bid is left. Pure: the same inputs give the same Limit; the amount scales
    with the money."""
    line = board_buy.line
    if line.get("move") != "raise" or line.get("to") is None:
        return Limit(None, NOT_ADVISED)
    target = target_of(line)
    if target is None:
        return Limit(None, NO_ACT)
    if (market_item.player, market_item.market) != (target.player, target.market):
        return Limit(None, WRONG_ITEM)
    if placed_bid is None:
        return Limit(None, NO_BID)
    if placed_bid.id != target.bid:
        return Limit(None, WRONG_ITEM)
    if placed_bid.status != "pending":
        return Limit(None, NOT_PENDING)
    funding = line.get("funding") or {}
    walk = line.get("walk_away")
    if not (all(_number(x) for x in (line["to"], line.get("amount"), placed_bid.money, cash_room.total))
            and all(x is None or _number(x) for x in (walk, funding.get("margin"), funding.get("lock_margin")))
            and math.isfinite(cash_room.floor)):
        return Limit(None, NOT_FINITE)
    if board_buy.made is None:
        return Limit(None, NO_TIME)
    if now - board_buy.made > BOARD_MAX_AGE:
        return Limit(None, STALE)
    if market_item.closes is None or market_item.closes - now <= CLOSE_MARGIN:
        return Limit(None, CLOSING)
    if abs(placed_bid.money - float(line["amount"])) > 0.5:
        return Limit(None, CHANGED)
    to = float(line["to"])
    if not to > placed_bid.money:
        return Limit(None, NOT_ABOVE)
    if math.floor(to if walk is None else min(to, walk)) <= placed_bid.money:
        return Limit(None, NO_ROOM)
    left = cash_room.left(funded_room(funding))
    if not left > 0:
        return Limit(None, NO_CASH)
    amount = math.floor(min(to, math.inf if walk is None else walk, placed_bid.money + left))
    return Limit(None, NO_CASH) if amount <= placed_bid.money else Limit(amount, None)


def selftest_line(key: str = "5978", amount: float = 10.0, to: float = 12.0, walk: float | None = 100.0, lock: float = 100.0, margin: float = 100.0,
                   move: str = "raise", act: bool = True) -> dict[str, Any]:
    """A buy line as the board states it, its key the board's (5978) and its act block the app's ids of the stored snapshot's Radu (2713, market 760541116,
    bid 63722946)."""
    return {"key": key, "name": "P", "amount": amount, "to": to, "walk_away": walk, "move": move, "net": 1.0,
            "funding": {"feasible": True, "margin": margin, "lock_margin": lock},
            "act": [{"player_team": None, "player": "2713", "market": "760541116", "bid": "63722946", "pos": "POR", "value": None}] if act else []}


SELFTEST_NOW = datetime(2026, 11, 29, 21, 6, 0, tzinfo=timezone.utc)
SELFTEST_MADE = "2026-11-29T21:00Z"
SELFTEST_ITEM = Item("760541116", "2713", datetime(2026, 11, 29, 21, 24, tzinfo=timezone.utc))
SELFTEST_BID = Bid("63722946", 10.0, "pending")
SELFTEST_SHOWN = {"discr": "marketPlayerLeague", "id": "760541116", "salePrice": 41356956, "expirationDate": "2026-11-29T22:24:00+01:00",
                  "status": "on_sale", "numberOfBids": 2, "playerMaster": {"id": "2713", "marketValue": 41356956},
                  "bid": {"id": "63722946", "money": 41356956, "status": "pending", "createdAt": "2026-11-28T22:25:13+01:00"}}


def _selftest() -> None:
    import random

    now, pend, item, free = SELFTEST_NOW, SELFTEST_BID, SELFTEST_ITEM, Spend(floor=1e9)
    line = selftest_line

    def buy(ln: dict[str, Any], made: str | None = SELFTEST_MADE) -> BoardBuy:
        return BoardBuy(ln, None if made is None else utc(made))

    # the field shapes, as the stored market snapshot states them (data/raw dt=2026-11-28T2138Z, api_market): ids are strings, the player id is
    # the app's (Radu 2713, the board's key 5978), the close carries an offset
    shown = SELFTEST_SHOWN
    got_market = on_market([shown, {**shown, "id": "7", "playerMaster": {"id": "5"}, "bid": None}, {**shown, "id": "8", "playerMaster": {"id": "6"},
                                                                                                    "bid": {"id": "9", "money": "x", "status": "pending"}}, "junk"])
    assert got_market["2713"] == OnMarket(Item("760541116", "2713", item.closes), Bid("63722946", 41356956, "pending"))
    assert got_market["5"] == OnMarket(Item("7", "5", item.closes), None) and math.isnan(got_market["6"].bid.money)  # type: ignore[union-attr]
    assert on_market(None) == {} and bid_of({"money": 3}) is None and bid_of({"id": 1, "money": 3.0}) == Bid("1", 3, "") and bid_of({"id": 1, "money": "x"}) is None
    assert target_of(line()) == Target("2713", "760541116", "63722946") and target_of(line(act=False)) is None
    assert target_of({"act": [{"player": "1", "market": None, "bid": "2"}]}) is None and target_of({"act": "x"}) is None

    reasons = set(REFUSALS)
    assert len(reasons) == 13
    for what, args, why in (
            ("move", (buy(line(move="hold")), pend, item, now, free), NOT_ADVISED),
            ("no to", (buy({**line(), "to": None}), pend, item, now, free), NOT_ADVISED),
            ("no act", (buy(line(act=False)), pend, item, now, free), NO_ACT),
            ("other player", (buy(line()), pend, item._replace(player="5978"), now, free), WRONG_ITEM),
            ("the key is not the app's id", (buy(line(key="2713", act=False)), pend, item, now, free), NO_ACT),
            ("other market", (buy(line()), pend, item._replace(market="7"), now, free), WRONG_ITEM),
            ("other bid", (buy(line()), pend._replace(id="1"), item, now, free), WRONG_ITEM),
            ("no bid", (buy(line()), None, item, now, free), NO_BID),
            ("won or lost", (buy(line()), pend._replace(status="accepted"), item, now, free), NOT_PENDING),
            ("no board time", (buy(line(), None), pend, item, now, free), NO_TIME),
            ("old board", (buy(line(), "2026-11-29T20:45Z"), pend, item, now, free), STALE),
            ("closing", (buy(line()), pend, item._replace(closes=now + CLOSE_MARGIN), now, free), CLOSING),
            ("no close", (buy(line()), pend, item._replace(closes=None), now, free), CLOSING),
            ("owner moved it", (buy(line()), pend._replace(money=11.0), item, now, free), CHANGED),
            ("lower", (buy(line(to=9.0)), pend, item, now, free), NOT_ABOVE),
            ("equal", (buy(line(to=10.0)), pend, item, now, free), NOT_ABOVE),
            ("walk-away", (buy(line(walk=10.9)), pend, item, now, free), NO_ROOM),
            ("no lock room", (buy(line(lock=0.0)), pend, item, now, free), NO_CASH),
            ("unfunded", (buy({**line(), "funding": {"feasible": False}}), pend, item, now, free), NO_CASH),
            ("no bid limit", (buy(line()), pend, item, now, Spend(floor=0.0)), NO_CASH),
            ("spent already", (buy(line(lock=5.0)), pend, item, now, Spend(5.0, 1e9)), NO_CASH),
            ("nan walk-away", (buy(line(walk=math.nan)), pend, item, now, free), NOT_FINITE),
            ("nan lock margin", (buy(line(lock=math.nan)), pend, item, now, free), NOT_FINITE),
            ("inf margin", (buy(line(margin=math.inf)), pend, item, now, free), NOT_FINITE),
            ("nan amount", (buy(line(amount=math.nan)), pend._replace(money=math.nan), item, now, free), NOT_FINITE),
            ("no amount", (buy({**line(), "amount": None}), pend, item, now, free), NOT_FINITE),
            ("nan to", (buy(line(to=math.nan)), pend, item, now, free), NOT_FINITE),
            ("inf to", (buy(line(to=math.inf)), pend, item, now, free), NOT_FINITE),
            ("nan money", (buy(line()), pend._replace(money=math.nan), item, now, free), NOT_FINITE),
            ("inf money", (buy(line()), pend._replace(money=math.inf), item, now, free), NOT_FINITE),
            ("a text", (buy(line(to="12")), pend, item, now, free), NOT_FINITE),  # type: ignore[arg-type]
            ("nan can_bid", (buy(line()), pend, item, now, Spend(floor=math.nan)), NOT_FINITE),
            ("-inf floor", (buy(line()), pend, item, now, Spend(floor=-math.inf)), NOT_FINITE),
            ("no floor seeded", (buy(line()), pend, item, now, Spend()), NOT_FINITE),
            ("no floor seeded, any total", (buy(line()), pend, item, now, Spend(3.0)), NOT_FINITE),
            ("nan spent", (buy(line()), pend, item, now, Spend(total=math.nan)), NOT_FINITE),
            ("no can_bid on the board", (buy(line()), pend, item, now, cash_room_of({})), NOT_FINITE),
            ("inf can_bid on the board", (buy(line()), pend, item, now, cash_room_of({"can_bid": math.inf})), NOT_FINITE)):
        lim = bid_limit(*args)
        assert lim == Limit(None, why) and why in reasons, (what, lim)
    assert all(bid_limit(*a).amount is None for a in ((buy(line(to=math.nan)), pend, item, now, free),)), "a refusal has no amount"
    assert bid_limit(buy(line()), pend, item._replace(closes=now + CLOSE_MARGIN + timedelta(seconds=1)), now, free) == Limit(12, None)
    assert bid_limit(buy(line(), "2026-11-29T20:46Z"), pend, item, now, free) == Limit(12, None), "a board 20 min old is fresh"
    assert bid_limit(buy(line(to=12.9, walk=None)), pend, item, now, free) == Limit(12, None), "whole euros down: never above what was cleared"
    assert bid_limit(buy(line(walk=11.5)), pend, item, now, free) == Limit(11, None)
    assert bid_limit(buy(line(lock=1.5)), pend, item, now, free) == Limit(11, None), "cut back to the cash room, not refused"
    assert cash_room_of({"can_bid": 5}) == Spend(floor=5.0) and cash_room_of({"can_bid": 1.5e6}).left(math.inf) == 1.5e6

    # over random boards and markets: never above any limit, never lowers, named refusals, scale, cumulative room
    rng, allowed = random.Random(158), 0
    for _ in range(600):
        placed = rng.randint(1, 50)
        ln = line(amount=float(placed), to=float(placed + rng.randint(-5, 30)) + rng.choice([0.0, 0.0, 0.5]),
                  walk=rng.choice([None, float(placed + rng.randint(-3, 30))]), lock=float(rng.randint(-2, 40)), margin=float(rng.randint(0, 40)))
        made = now - timedelta(minutes=rng.randint(0, 30))
        closes = now + timedelta(seconds=rng.randint(-10, 300))
        room = Spend(total=float(rng.randint(0, 20)), floor=float(rng.randint(0, 60)))
        bid = pend._replace(money=float(placed))
        got = bid_limit(BoardBuy(ln, made), bid, item._replace(closes=closes), now, room)
        if got.amount is None:
            assert got.why in reasons, got
        else:
            allowed += 1
            assert got.why is None and isinstance(got.amount, int) and got.amount > placed, "raise only, never lowers"
            assert got.amount <= ln["to"] and (ln["walk_away"] is None or got.amount <= ln["walk_away"]), "never above what was cleared or the walk-away"
            assert got.amount - placed <= room.left(min(ln["funding"]["margin"], ln["funding"]["lock_margin"])) + 1e-9, "within the cash room"
            assert now - made <= BOARD_MAX_AGE and closes - now > CLOSE_MARGIN, "fresh board, auction open"
        k = rng.choice([2, 3, 10])
        scaled = {**ln, "amount": ln["amount"] * k, "to": math.floor(ln["to"]) * k, "walk_away": None if ln["walk_away"] is None else math.floor(ln["walk_away"]) * k,
                  "funding": {"feasible": True, "margin": ln["funding"]["margin"] * k, "lock_margin": ln["funding"]["lock_margin"] * k}}
        flat = {**ln, "to": math.floor(ln["to"]), "walk_away": None if ln["walk_away"] is None else math.floor(ln["walk_away"])}
        small = bid_limit(BoardBuy(flat, made), bid, item._replace(closes=closes), now, Spend(room.total, room.floor))
        big = bid_limit(BoardBuy(scaled, made), bid._replace(money=placed * k), item._replace(closes=closes), now, Spend(room.total * k, room.floor * k))
        assert big == Limit(None if small.amount is None else small.amount * k, small.why), ("scale invariance", k, small, big)
        assert bid_limit(BoardBuy(ln, made), bid, item._replace(closes=closes), now, room) == got, "pure"
        junk = rng.choice([math.nan, math.inf, -math.inf])
        field = rng.choice(["to", "amount", "walk_away"])
        assert bid_limit(BoardBuy({**ln, field: junk}, made), bid, item._replace(closes=closes), now, room).amount is None, "no non-finite number gives an amount"
    assert 60 < allowed < 540, "the random boards reach both the allowed and the refused"
    for _ in range(100):
        olds = [rng.randint(1, 20) for _ in range(4)]
        cap, margins = float(rng.randint(1, 40)), [float(rng.randint(1, 30)) for _ in olds]
        room, total, lowest = Spend(floor=cap), 0.0, math.inf
        for p, m in zip(olds, margins):
            ln = line(amount=float(p), to=p + 15.0, lock=m, margin=m)
            lim = bid_limit(buy(ln), pend._replace(money=float(p)), item, now, room)
            if lim.amount is not None:
                room, total, lowest = spend(room, ln, lim.amount - p), total + lim.amount - p, min(lowest, m)
                assert total <= min(cap, lowest) + 1e-9, "the raises of one pass share the cash room: the least margin and the bid limit"

    # spent_by: the raises the app holds beyond the board's amounts, any order, any sender
    other = {**line(key="7", amount=10.0, to=14.0, lock=6.0, margin=6.0), "act": [{"player": "5", "market": "7", "bid": "9"}]}
    board = {"generated_at": SELFTEST_MADE, "can_bid": 50.0, "buys": [line(), other]}
    held = {"2713": OnMarket(item, pend), "5": OnMarket(Item("7", "5", item.closes), Bid("9", 14.0, "pending"))}
    assert spent_by(board, held, "5978") == Spend(4.0, 6.0), "the other line's raise of 4 is spent"
    assert spent_by(board, held, "7") == Spend(floor=50.0), "his own raise is not counted against himself"
    assert spent_by({**board, "buys": [other, line()]}, held, "5978") == spent_by(board, held, "5978"), "order free"
    assert spent_by(board, {"5": OnMarket(Item("7", "5", item.closes), Bid("9", 8.0, "pending"))}, "5978") == Spend(floor=50.0), "a lowered bid has spent nothing"
    assert math.isnan(spent_by(board, {"5": OnMarket(Item("7", "5", item.closes), Bid("9", math.nan, "pending"))}, "5978").total), "an unreadable bid poisons the room"
    assert spent_by(board, {"5": OnMarket(Item("7", "5", item.closes), Bid("1", 99.0, "pending"))}, "5978") == Spend(floor=50.0), "another bid's money is not his"
    _selftest_items()
    print("bidlimit self-test OK")


def _selftest_items() -> None:
    """The board's `do` item "raise to X by T" is the one the sender checks: X is the line's `to`, and bid_limit on the same board never allows more than X
    (equal to it, floored to the euro, when the room is not what binds); one item per line with an act block, none for a line the board does not raise."""
    import random

    import board
    rng = random.Random(163)
    equal = tight = 0
    for _ in range(200):
        placed = float(rng.randint(5, 30))
        ln = {**selftest_line(amount=placed, to=placed + rng.randint(1, 15) + rng.random(), walk=placed + rng.choice([2.0, 20.0, 99.0]),
                              lock=float(rng.randint(1, 30)), margin=float(rng.randint(1, 40)), move=rng.choice(["raise", "raise", "hold"])),
              "done": True, "to_win": 0.8, "win": 0.4, "pos": "POR", "gain": 2.0, "closes": "2026-11-29T21:24Z", "why": "w", "line": None,
              "why_not_placed": None}
        ln["to"] = min(ln["to"], ln["walk_away"])
        items = board.bid_items([ln], None)
        assert len(items) == (ln["move"] == "raise") and all(i["act"] == ln["act"] and i["until"] == ln["closes"] for i in items)
        if not items:
            continue
        got = bid_limit(BoardBuy(ln, utc(SELFTEST_MADE)), Bid("63722946", placed, "pending"), SELFTEST_ITEM, SELFTEST_NOW, cash_room_of({"can_bid": 99.0}))
        assert items[0]["amount"] == ln["to"] > placed
        if got.amount is not None:
            assert got.amount <= math.floor(items[0]["amount"]), "the sender never allows more than the item names"
            full = ln["to"] - placed <= min(ln["funding"]["margin"], ln["funding"]["lock_margin"])
            equal += full and got.amount == math.floor(items[0]["amount"])
            tight += not full
    assert equal > 20 and tight > 20, "the item is what the sender allows where the room does not bind, and an upper bound where it does"


if __name__ == "__main__":
    _selftest()
