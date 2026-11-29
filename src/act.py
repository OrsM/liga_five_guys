"""Act on the board: the one thing done from the phone, listing your players for sale at their value.

A request names the line (its label). It is acted on if that line is still on the board as it stands now, whatever board the
phone saw it on, and is one the app can do. A line carries what it acts on as the app knows it (board.py's act: each
player's place in your team, value), so nothing here reads the store. The calls are the app's own
(fantasy-api.llt-services.com, as LaLigaApp makes them).

    python src/act.py accept REQUESTS.json  # what lfg-watch runs: each request's result, as JSON
    python src/act.py ensure                # what lfg-list runs: the squad's unlisted players listed, one JSON line
    python src/act.py raise [--dry]         # what lfg-raise runs: DRY ONLY, what raising the placed bids to the board's `to` would do

The app's bid calls (place, raise_to, withdraw, and send_raise, the guarded raise) are functions of an App a caller builds from a call; nothing here
builds one for them, no timer, CLI or service calls them, and the raiser above is dry: mode "live" is refused. bid_limit is the one definition of what
may be sent, read by the dry raiser and by send_raise alike.
"""
from __future__ import annotations

import json
import math
import os
import sys
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from typing import Any, NamedTuple

from approach import Spend, funded_room
from ffcore import records as rec
from ffcore.auth import API_BASE, TokenStore
from ffcore.decision_facts import TEAM_SELLER
from ffcore.laliga_api import API_LEAGUES_URL, API_MARKET_URL, API_TEAMS_URL, parse_api_leagues, parse_api_market, parse_api_teams
import ingest
from ingest import HEADERS, TIMEOUT

# One call to the app: (method, url, JSON body or None) to (status, JSON reply).
Call = Callable[[str, str, dict[str, Any] | None], tuple[int, Any]]
Nap = Callable[[float], None]

LEAGUE = "{base}/v1/competition/1/league/{league}"
SELL_URL = LEAGUE + "/market/sell?x-lang=es"
BID_URL = LEAGUE + "/market/{market}/bid?x-lang=es"
REBID_URL = LEAGUE + "/market/{market}/bid/{bid}?x-lang=es"
CANCEL_URL = LEAGUE + "/market/{market}/bid/{bid}/cancel?x-lang=es"
PLAYER_URL = "{base}/v1/competition/1/player/{player}/league/{league}?x-lang=es"
OK = (200, 201, 204)
ALREADY_LISTED = "030.01.52"

REPORT = Path(os.environ.get("LFG_REPORTS", "reports")) / "decisions.json"

# The raiser (dry only). State lives beside the other units' (lfg-list's list.log, run.lock).
STATE = Path(os.environ.get("LFG_STATE", str(Path.home() / ".local/state/lfg")))
MADRID = ZoneInfo("Europe/Madrid")
WINDOW = (timedelta(hours=22), timedelta(hours=22, minutes=24) - timedelta(seconds=90))   # Madrid time of day: lock at the close, never after
SECOND_PASS = timedelta(hours=22, minutes=12)       # the 22:06 pass is 1, the 22:20 pass 2
BOARD_MAX_AGE = timedelta(minutes=20)
CLOSE_MARGIN = timedelta(seconds=90)
PER_NIGHT = 2                                       # raises of one auction in one evening
READS = 5                                           # the market shows a placed bid a moment late: read back this many times,
READ_WAIT = 2.0                                     # this many seconds apart


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class App:
    """The app, as one request acts on it: your league in it, and each call made through call."""

    def __init__(self, call: Call, base: str, league: str, nap: Nap = time.sleep) -> None:
        self.call, self.base, self.league, self.nap = call, base, league, nap

    def url(self, template: str, **ids: Any) -> str:
        return template.format(base=self.base, league=self.league, **ids)

    def get(self, template: str, **ids: Any) -> Any:
        """A read, None unless the app answers it."""
        status, reply = self.call("GET", self.url(template, **ids), None)
        return reply if status == 200 else None

    def change(self, method: str, template: str, body: dict[str, Any] | None = None, **ids: Any) -> tuple[str | None, Any]:
        """A change: (None if the app takes it, else what it said, and its reply)."""
        status, reply = self.call(method, self.url(template, **ids), body)
        return (None if status in OK else "the app said %d: %s" % (status, json.dumps(reply)[:200])), reply

    def send(self, method: str, template: str, body: dict[str, Any] | None = None, **ids: Any) -> str | None:
        """A change, None if the app takes it, else what it said."""
        return self.change(method, template, body, **ids)[0]


def home(call: Call, base: str) -> tuple[str, str] | str:
    """Your league's id in the app and your team's in it, or "!" and why not."""
    status, leagues = call("GET", API_LEAGUES_URL.format(base=base), None)
    got = [(r["league_id"], r["team_id"]) for r in parse_api_leagues(json.dumps(leagues), "")] \
        if status == 200 else []
    if len(got) != 1:
        return "!the app's leagues: %s" % (status if status != 200 else "%d, not one" % len(got))
    return got[0]


def list_all(app: App, line: dict[str, Any]) -> tuple[bool, str]:
    """Each player of the line put on the market at his value, or at the
    app's now if it has risen since the board (it refuses a price under it). Offers on them are yours to take; a listed player
    still plays for you."""
    refused: list[str] = []
    for p in line["act"]:
        now = (app.get(PLAYER_URL, player=p["player"]) or {}).get("playerMaster") or {}
        why = app.send("POST", SELL_URL, {"playerId": int(p["player_team"]),
                                          "salePrice": int(round(max(p["value"] or 0, now.get("marketValue") or 0)))})
        if why and ALREADY_LISTED not in why:
            refused.append(why)
    if refused:
        return False, "listed %d of %d; the app refused %d: %s" % (
            len(line["act"]) - len(refused), len(line["act"]), len(refused), refused[0])
    return True, "listed %s: on the market at their value" % line["label"].removeprefix("list ")


class Ensured(NamedTuple):
    """What ensure_listed did: the names listed, the (name, reason) pairs the app refused, how many were already listed."""
    listed: list[str]
    refused: list[tuple[str, str]]
    already: int


def ensure_listed(app: App, team: str) -> Ensured:
    """Every player of team's squad, as the app reads it now, that has no listing of the team in the league market and no
    bid placed on him is put on the market (list_all, one line each, so a refusal names its player and does not stop the
    others). A player without a playerTeam id (not yet in the squad) is left alone, and one the app says is already listed
    counts as listed. A second run lists nothing. Never raises: an unreadable app or an error is a refusal of "the app"."""
    try:
        teams, market = app.get(API_TEAMS_URL), app.get(API_MARKET_URL)
        if not isinstance(teams, list) or not isinstance(market, list):
            return Ensured([], [("the app", "squad or market not readable")], 0)
        rows = parse_api_market(json.dumps(market), "")
        listed = {r["player_id"] for r in rows if r["seller"] == TEAM_SELLER}
        bid_on = {r["player_id"] for r in rows if r["bid_id"]}
        squad = [r for r in parse_api_teams(json.dumps(teams), "")
                 if r["table"] == "api_teams" and r["team_id"] == team and r["player_team_id"]]
        todo = [r for r in squad if r["player_id"] not in listed | bid_on]
        out = Ensured([], [], len(squad) - len(todo))
        for r in todo:
            ok, message = list_all(app, {"label": "list " + r["player_name"], "act": [
                {"player_team": r["player_team_id"], "player": r["player_id"], "value": float(r["market_value"] or 0)}]})
            if ok:
                out.listed.append(r["player_name"])
            else:
                out.refused.append((r["player_name"], message))
        return out
    except Exception as e:
        return Ensured([], [("the app", "%s: %s" % (type(e).__name__, e))], 0)


def ensure(call: Call, base: str) -> Ensured:
    """ensure_listed for the one team and league the login holds. Never raises."""
    try:
        h = home(call, base)
    except Exception as e:
        h = "!%s: %s" % (type(e).__name__, e)
    if isinstance(h, str):
        return Ensured([], [("the app", h[1:])], 0)
    return ensure_listed(App(call, base, h[0]), h[1])


def accept(req: dict[str, Any], board: dict[str, Any], call: Call, base: str) -> dict[str, Any]:
    """What the request accepts, done in the app, or why not."""
    out = {"requested_at": req.get("requested_at"), "label": req.get("label"), "amount": req.get("amount")}

    def done(ok: bool, message: str) -> dict[str, Any]:
        return {**out, "state": "placed" if ok else "failed", "message": message, "at": _now()}

    line = next((d for d in board.get("do") or [] if d.get("label") == req.get("label") and d.get("what") == "list"
                 and d.get("act") and d.get("accepts") == [None]), None)
    if line is None:
        return done(False, "that line is no longer on the board: refresh")
    if req.get("amount") is not None:
        return done(False, "a list line takes no amount")
    h = home(call, base)
    if isinstance(h, str):
        return done(False, h[1:])
    return done(*list_all(App(call, base, h[0]), line))


class Bid(NamedTuple):
    """A bid of yours on an auction as the app states it (`id`, `money` in whole euros, `status`: pending while the auction is open); the
    reply to a place or a raise has the same fields."""
    id: str
    money: int
    status: str


class Item(NamedTuple):
    """An auction on the market: its `market` id (the app's), the `player` on it and when it `closes` (UTC, None if unstated)."""
    market: str
    player: str
    closes: datetime | None


class OnMarket(NamedTuple):
    """An auction and the bid of yours on it (None when there is none)."""
    item: Item
    bid: Bid | None


class Outcome(NamedTuple):
    """What a bid call did: `bid` as the app holds it afterwards, and `why` it was refused or failed (None when it is done)."""
    bid: Bid | None
    why: str | None


def bid_of(doc: Any) -> Bid | None:
    """The Bid in a document of the app (a market item's `bid`, or the reply to a place or a raise), None if it is not one."""
    if not isinstance(doc, dict) or doc.get("id") is None or doc.get("money") is None:
        return None
    return Bid(str(doc["id"]), int(doc["money"]), str(doc.get("status") or ""))


def on_market(market: Any) -> dict[str, OnMarket]:
    """The market as the app reads it (a list of items), by the player on each; {} when it is not a list."""
    rows = parse_api_market(json.dumps([it for it in market if isinstance(it, dict)] if isinstance(market, list) else []), "")
    return {r["player_id"]: OnMarket(Item(r["market_id"], r["player_id"], _utc_or_none(r["expires_at"])),
                                     Bid(r["bid_id"], int(float(r["bid_money"] or 0)), r["bid_status"]) if r["bid_id"] else None) for r in rows}


def _utc_or_none(text: str) -> datetime | None:
    try:
        return _utc(text) if text else None
    except ValueError:
        return None


NOT_ADVISED = "the board does not advise a raise on him"
WRONG_ITEM = "the auction is another player's"
NO_BID = "no bid of yours on the market for him"
NOT_PENDING = "your bid is not pending"
NO_TIME = "the board has no readable time"
STALE = "the board is over %d min old" % (BOARD_MAX_AGE.total_seconds() / 60)
CLOSING = "closes within 90 s (or no close time)"
CHANGED = "the app's bid is not the one the board placed"
NOT_ABOVE = "the advised bid is not above the placed one"
NO_ROOM = "no room above the bid (walk-away)"
NO_CASH = "cash at the lock or the bid limit leaves no room"
ABOVE_LIMIT = "above the most that may be sent"


class BoardBuy(NamedTuple):
    """A buy line of the board (`line`, as decisions.json states it) and when the board was made (`made`, UTC; None if it states no readable time)."""
    line: dict[str, Any]
    made: datetime | None


def board_buys(board: dict[str, Any]) -> list[BoardBuy]:
    """Each buy line of the board with the board's time."""
    try:
        made: datetime | None = _utc(board["generated_at"])
    except (KeyError, ValueError):
        made = None
    return [BoardBuy(b, made) for b in board.get("buys") or []]


class Limit(NamedTuple):
    """The most that may be sent on a bid, `amount` in whole euros (None when `why` names the refusal)."""
    amount: int | None
    why: str | None


def bid_limit(board_buy: BoardBuy, placed_bid: Bid | None, market_item: Item, now: datetime, cash_room: Spend) -> Limit:
    """THE one definition of what may be sent on a bid placed: the raise of the board's `board_buy`, as the app holds the bid (`placed_bid`) on
    `market_item`, at `now`, with `cash_room` the raises already advised this pass (approach.Spend, seeded with floor = the board's can_bid).
    Raise only: an amount above the placed bid's money and never above min(the line's `to` (the advised cleared amount), its walk-away, the
    placed money plus cash_room.left(approach.funded_room of the line's funding)), floored to the euro; so a bid is never lowered, withdrawn or
    opened through it. Refused (with the reason, a constant above) when the line advises no raise, the auction or the bid is not the line's, the board
    is over BOARD_MAX_AGE old, the auction closes within CLOSE_MARGIN of `now`, the app's money is not the board's `amount` (the owner moved it), or
    nothing above the placed bid is left. Pure: the same inputs give the same Limit; the amount scales with the money."""
    buy = board_buy.line
    if buy.get("move") != "raise" or buy.get("to") is None:
        return Limit(None, NOT_ADVISED)
    if market_item.player != str(buy.get("key")):
        return Limit(None, WRONG_ITEM)
    if placed_bid is None:
        return Limit(None, NO_BID)
    if placed_bid.status != "pending":
        return Limit(None, NOT_PENDING)
    if board_buy.made is None:
        return Limit(None, NO_TIME)
    if now - board_buy.made > BOARD_MAX_AGE:
        return Limit(None, STALE)
    if market_item.closes is None or market_item.closes - now <= CLOSE_MARGIN:
        return Limit(None, CLOSING)
    if abs(placed_bid.money - float(buy.get("amount") or 0.0)) > 0.5:
        return Limit(None, CHANGED)
    to, walk = float(buy["to"]), buy.get("walk_away")
    if not to > placed_bid.money:
        return Limit(None, NOT_ABOVE)
    if math.floor(to if walk is None else min(to, walk)) <= placed_bid.money:
        return Limit(None, NO_ROOM)
    left = cash_room.left(funded_room(buy.get("funding") or {}))
    if not left > 0:
        return Limit(None, NO_CASH)
    amount = math.floor(min(to, math.inf if walk is None else walk, placed_bid.money + left))
    return Limit(None, NO_CASH) if amount <= placed_bid.money else Limit(amount, None)


def _read_back(app: App, market: str, money: int) -> Bid | None:
    """The bid of yours on the auction as the market shows it, read again (READS times, READ_WAIT apart) until it is `money`."""
    got = None
    for i in range(READS):
        if i:
            app.nap(READ_WAIT)
        held = next((h for h in on_market(app.get(API_MARKET_URL)).values() if h.item.market == market), None)
        if (got := held.bid if held else None) is not None and got.money == money:
            break
    return got


def _taken(app: App, market: str, money: int, why: str | None, reply: Any) -> Outcome:
    """What a place or raise to `money` did, from what the app said: its own reply (pending, at `money`) is the bid; else the market is read back."""
    if why:
        return Outcome(None, why)
    sent = bid_of(reply)
    if sent is not None and sent.money == money and sent.status == "pending":
        return Outcome(sent, None)
    got = _read_back(app, market, money)
    return Outcome(got, None) if got is not None and got.money == money else Outcome(None, "sent, but the market shows %s" % (got.money if got else None))


def place(app: App, market: str, money: float) -> Outcome:
    """A first bid of `money` (whole euros, up) on the auction `market`; a bid of yours already there at that money is done and nothing is sent, one at
    another money is refused (that is raise_to's)."""
    to = math.ceil(money)
    held = next((h for h in on_market(app.get(API_MARKET_URL)).values() if h.item.market == market), None)
    if held is not None and held.bid is not None:
        return Outcome(held.bid, None) if held.bid.money == to else Outcome(None, "a bid of yours is already on it, at %d" % held.bid.money)
    why, reply = app.change("POST", BID_URL, {"money": to}, market=market)
    return _taken(app, market, to, why, reply)


def raise_to(app: App, market: str, bid: Bid, money: float) -> Outcome:
    """Your `bid` on the auction `market` raised to `money` (whole euros, up). Already at that money: done, nothing sent; below it: refused, never lowered."""
    to = math.ceil(money)
    if to == bid.money:
        return Outcome(bid, None)
    if to < bid.money:
        return Outcome(None, "never lowered: the bid is %d, not %d" % (bid.money, to))
    why, reply = app.change("PUT", REBID_URL, {"money": to}, market=market, bid=bid.id)
    return _taken(app, market, to, why, reply)


def withdraw(app: App, market: str, bid: Bid) -> str | None:
    """Your `bid` on the auction `market` taken back: None if the app took it, else what it said."""
    return app.send("DELETE", CANCEL_URL, market=market, bid=bid.id)


def send_raise(app: App, board_buy: BoardBuy, now: datetime, cash_room: Spend, target: float | None = None) -> Outcome:
    """The board's raise on `board_buy`, as the app holds the bid now (the market is read, not trusted from the caller), to `target` whole euros up (the
    most bid_limit allows if None). A bid already at the target is done and nothing is sent (a second call does nothing); a refusal sends nothing.
    The only way a bid is changed from a board line; it needs an App, which only a caller builds."""
    held = on_market(app.get(API_MARKET_URL)).get(str(board_buy.line.get("key")))
    if held is None or held.bid is None:
        return Outcome(None, NO_BID)
    if target is not None and held.bid.money == math.ceil(target):
        return Outcome(held.bid, None)
    limit = bid_limit(board_buy, held.bid, held.item, now, cash_room)
    if limit.amount is None:
        return Outcome(None, limit.why)
    money = limit.amount if target is None else math.ceil(target)
    if money <= held.bid.money:
        return Outcome(None, NOT_ABOVE)
    if money > limit.amount:
        return Outcome(None, ABOVE_LIMIT)
    return raise_to(app, held.item.market, held.bid, money)


def raise_mode(state: Path) -> str:
    """off, dry or live from state/RAISE_MODE; a missing or garbled file is off."""
    try:
        word = (state / "RAISE_MODE").read_text(encoding="utf-8").strip().lower()
    except OSError:
        return "off"
    return word if word in ("dry", "live") else "off"


def latest_look() -> str | None:
    """The stamp (2026-11-27T2135Z) of the newest raw snapshot, the last look at the market, or None."""
    return ingest.latest_stamp()


def _stamp(text: str | None) -> str:
    """A board time (2026-11-27T19:52Z) or snapshot stamp (2026-11-27T1952Z) in the stamp form; "" if None."""
    return (text or "").replace(":", "")


def _utc(text: str) -> datetime:
    """A time as UTC: ISO (2026-11-27T19:52Z, with or without seconds or an offset)."""
    t = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


class RaisePass(NamedTuple):
    """What one pass did: the mode it ran in, why it did nothing at all (None when it ran), and a row for each line it weighed."""
    mode: str
    stopped: str | None
    rows: list[rec.PlaceDry]


def _done(path: Path) -> list[list[Any]]:
    try:
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except OSError:
        return []


def raise_bids(app: App | None, board: dict[str, Any], now: datetime, state: Path, mode: str, look: str | None = None,
               market: list[dict[str, Any]] | None = None) -> RaisePass:
    """Weigh each buy line of the board whose move is raise, in the design's order (~/.cache/place-design/DESIGN.md), and write what
    raising it would be. DRY ONLY: no bid call of this module is made, mode live is refused, and the app is read (GET the market, as
    ensure_listed does), never changed. The market may be given (a parsed snapshot) instead of read with app.
    `would_raise` is bid_limit's answer, the same function send_raise asks, so a row predicts what a tap would send (a stale board is refused by it, the
    row marked stale with the board's age, also when the board is older than the last look). The board decides the line's `to` and `amount`, its
    `walk_away` and its funding; nothing here re-derives a raise. The per-evening count (PER_NIGHT) is the raiser's own pacing. A pass that stops (kill switch, mode, clock) or finds no raise line writes nothing. A line weighed in an earlier pass
    of the same look is not written again (state/raise.dry.done.jsonl, [market id, evening, pass, raised], appended before the rows are returned), so a repeat is a no-op."""
    if (state / "NO_RAISE").exists():
        return RaisePass(mode, "kill switch: NO_RAISE", [])
    if mode == "live":
        return RaisePass(mode, "live is refused: a bid is sent only by a caller that passes an App (send_raise), never by this raiser", [])
    if mode != "dry":
        return RaisePass(mode, "mode is off", [])
    local = now.astimezone(MADRID)
    since_midnight = timedelta(hours=local.hour, minutes=local.minute, seconds=local.second)
    if not WINDOW[0] <= since_midnight < WINDOW[1]:
        return RaisePass(mode, "outside the window (Madrid %s)" % local.strftime("%H:%M:%S"), [])
    try:
        made, read = _utc(board["generated_at"]), board.get("market_at")
    except (KeyError, ValueError):
        return RaisePass(mode, "the board has no readable time", [])
    age = (now - made).total_seconds() / 60
    stale = now - made > BOARD_MAX_AGE or bool(look and _stamp(read) < _stamp(look))
    lines = sorted((b for b in board_buys(board) if b.line.get("move") == "raise" and b.line.get("to") is not None),
                   key=lambda b: (-(b.line.get("net") or 0.0), str(b.line.get("key"))))
    if not lines:
        return RaisePass(mode, None, [])
    if market is None and app is not None:
        got = app.get(API_MARKET_URL)
        market = got if isinstance(got, list) else None
    held = None if market is None else on_market(market)
    date, number = local.strftime("%Y-%m-%d"), 2 if since_midnight >= SECOND_PASS else 1
    done_path = state / "raise.dry.done.jsonl"
    past = _done(done_path)
    cash, rows, fresh = Spend(floor=float(board.get("can_bid") or 0.0)), [], []
    for b in lines:
        line = b.line
        amount, on = float(line.get("amount") or 0.0), None if held is None else held.get(str(line.get("key")))
        mid = on.item.market if on else None
        key = [mid or str(line.get("key")), date, number]
        if key in [k[:3] for k in past]:
            continue                                    # this look's line, written before
        target, skip = None, None
        if held is None:
            skip = "market not readable"
        elif on is None:
            skip = NO_BID
        else:
            limit = bid_limit(b, on.bid, on.item, now, cash)
            if limit.amount is None or on.bid is None:
                skip = limit.why or NO_BID
            elif sum(1 for k in past if k[:2] == key[:2] and k[3]) >= PER_NIGHT:
                skip = "already raised %d times this evening" % PER_NIGHT
            else:
                target = limit.amount
                cash = cash.after(target - on.bid.money, funded_room(line["funding"]))
        rows.append(rec.PlaceDry(board["generated_at"], now.strftime("%Y-%m-%dT%H:%M:%SZ"), date, number, line["name"], mid, amount,
                                 float(line["to"]), target, None if target is None else target - amount, skip is None, skip, stale, round(age, 1)))
        fresh.append([*key, skip is None])
    if fresh:
        done_path.parent.mkdir(parents=True, exist_ok=True)
        with open(done_path, "a", encoding="utf-8") as f:
            f.writelines(json.dumps(k) + "\n" for k in fresh)
    return RaisePass(mode, None, rows)


def append_place_dry(path: Path, rows: list[rec.PlaceDry]) -> None:
    """The rows appended to the file (a header first when it is new), in the run records' line format."""
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = not path.exists()
    with open(path, "a", encoding="utf-8") as f:
        if fresh:
            f.write(rec.header("place_dry"))
        f.writelines(rec.encode(r) for r in rows)


def read_place_dry(path: Path) -> list[rec.PlaceDry]:
    """Every row of the file (empty if absent), through the versioned reader."""
    if not path.exists():
        return []
    lines = path.read_bytes().splitlines(keepends=True)
    version = rec.parse_header(lines[0], "place_dry")
    return [rec.decode("place_dry", version, line) for line in lines[1:]]


def raise_run(board: dict[str, Any], dry_flag: bool, make_call: Callable[[], Call] | None = None, now: datetime | None = None,
              state: Path = STATE) -> dict[str, Any]:
    """One pass of the raiser as lfg-raise runs it, the mode from state/RAISE_MODE (--dry holds live down to dry), rows appended to
    state/place_dry.jsonl. The app (make_call() builds the login) is read, for home and the market, only when the mode is dry. Returns a JSON-able summary."""
    mode = raise_mode(state)
    if dry_flag and mode == "live":
        mode = "dry"
    now = now or datetime.now(timezone.utc)
    app = None
    if mode == "dry" and make_call is not None:
        call = make_call()
        h = home(call, API_BASE)
        if isinstance(h, str):
            return {"mode": mode, "stopped": h[1:], "rows": []}
        app = App(call, API_BASE, h[0])
    got = raise_bids(app, board, now, state, mode, latest_look())
    append_place_dry(state / "place_dry.jsonl", got.rows)
    return {"mode": got.mode, "stopped": got.stopped, "rows": [r._asdict() for r in got.rows]}


def http_call() -> Call:
    """The app, with your league login (ffcore.auth)."""
    import httpx
    bearer = TokenStore().bearer()
    client = httpx.Client(headers={**HEADERS, "Accept": "application/json",
                                   "Authorization": "Bearer %s" % bearer}, timeout=TIMEOUT)

    def call(method: str, url: str, body: dict[str, Any] | None) -> tuple[int, Any]:
        r = client.request(method, url, json=body)
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, r.text
    return call


def _selftest_ensure() -> None:
    base, me = "https://api", "9"
    squad = {"1": ("Ana", 5e6), "2": ("Beto", 2e6), "3": ("Cai", 3e6), "4": ("Dan", 4e6)}

    def world(listed: set[str], bids: frozenset[str] = frozenset(), refuse: frozenset[str] = frozenset(),
              already: frozenset[str] = frozenset(), now: float = 0.0) -> tuple[Call, list[dict[str, Any]]]:
        market = [{"id": "m" + p, "discr": TEAM_SELLER, "playerMaster": {"id": p}} for p in listed | {"6"}]
        market += [{"id": "b" + p, "discr": "marketPlayerLeague", "bid": {"id": "x"}, "playerMaster": {"id": p}} for p in bids]
        sent: list[dict[str, Any]] = []
        mine = [{"playerTeamId": str(100 + int(p)), "playerMaster": {"id": p, "nickname": n, "marketValue": v}}
                for p, (n, v) in squad.items()] + [{"playerMaster": {"id": "5", "nickname": "Eli", "marketValue": 1e6}}]
        teams = [{"id": me, "players": mine},
                 {"id": "8", "players": [{"playerTeamId": "106", "playerMaster": {"id": "6", "nickname": "Rival"}}]}]

        def call(method: str, url: str, body: dict[str, Any] | None) -> tuple[int, Any]:
            if "/leagues?" in url:
                return 200, [{"id": 77, "team": {"id": me}}]
            if url.endswith("/teams?x-lang=es"):
                return 200, teams
            if url.endswith("/market?x-lang=es"):
                return 200, market
            if method == "GET":
                return 200, {"playerMaster": {"marketValue": now}}
            assert body is not None
            who = str(body["playerId"] - 100)
            sent.append(body)
            if who in already:
                return 409, {"errorCode": ALREADY_LISTED}
            if who in refuse:
                return 400, {"message": "no"}
            market.append({"id": "m" + who, "discr": TEAM_SELLER, "playerMaster": {"id": who}})
            return 200, {}
        return call, sent

    call, sent = world({"1"}, bids=frozenset({"2"}))
    got = ensure(call, base)
    assert sorted(got.listed) == ["Cai", "Dan"] and not got.refused and got.already == 2, got
    assert sorted(b["playerId"] for b in sent) == [103, 104], "exactly the unlisted, not the bid-pending, not the one not yet in the squad"
    again = ensure(call, base)
    assert not again.listed and not again.refused and again.already == 4 and len(sent) == 2, ("idempotent", again)
    call, sent = world(set(), refuse=frozenset({"2"}), already=frozenset({"3"}))
    got = ensure(call, base)
    assert sorted(got.listed) == ["Ana", "Cai", "Dan"] and [n for n, _ in got.refused] == ["Beto"] and len(sent) == 4, \
        ("already listed counts as listed; a refusal is reported and the others go on", got)
    assert "the app said 400" in got.refused[0][1]
    call, sent = world(set(squad))
    assert ensure(call, base) == Ensured([], [], 4) and sent == [], "all listed: no change"
    for now, want in ((9e6, [9000000] * 4), (1.0, [2000000, 3000000, 4000000, 5000000])):
        call, sent = world(set(), now=now)
        ensure(call, base)
        assert sorted(b["salePrice"] for b in sent) == want, ("the price is the greater of the value and the app's now", sent)

    def down(method: str, url: str, body: dict[str, Any] | None) -> tuple[int, Any]:
        raise OSError("down")
    deads: list[Call] = [down, lambda m, u, b: (500, {})]
    for dead in deads:
        got = ensure(dead, base)
        assert not got.listed and got.refused and got.refused[0][0] == "the app", "never raises"
    got = ensure_listed(App(lambda m, u, b: (200, {}), base, "77"), me)
    assert not got.listed and got.refused, "an unreadable squad lists nothing"


def _selftest_raise() -> None:
    import random
    import tempfile
    from unittest import mock

    now = datetime(2026, 11, 27, 21, 6, 0, tzinfo=timezone.utc)       # 22:06 Madrid (winter, UTC+1)
    close = "2026-11-27T21:24:00Z"
    after = now + timedelta(minutes=14)                               # the 22:20 pass

    def buy(key: str, amount: float, to: float, net: float = 1.0, margin: float | None = 1e9, walk: float | None = 1e9,
            move: str = "raise") -> dict[str, Any]:
        return {"name": "P" + key, "key": key, "amount": amount, "to": to, "net": net, "walk_away": walk, "move": move,
                "funding": {"feasible": True, "margin": 1e12, "lock_margin": margin}}

    def board(*buys: dict[str, Any], can_bid: float = 1e9) -> dict[str, Any]:
        return {"generated_at": "2026-11-27T21:00Z", "market_at": "2026-11-27T21:04Z", "can_bid": can_bid, "buys": list(buys)}

    def item(key: str, money: float | None, ends: str = close) -> dict[str, Any]:
        return {"id": "m" + key, "discr": "marketPlayerLeague", "salePrice": 1, "expirationDate": ends, "playerMaster": {"id": key},
                "bid": None if money is None else {"id": "b" + key, "money": money, "status": "pending"}}

    def run(b: dict[str, Any], market: list[dict[str, Any]], state: Path, mode: str = "dry", at: datetime = now,
            look: str | None = "2026-11-27T2104Z") -> RaisePass:
        me = sys.modules[__name__]
        with mock.patch.multiple(me, **{f: mock.DEFAULT for f in ("place", "raise_to", "withdraw", "send_raise")}) as sends:
            got = raise_bids(None, b, at, state, mode, look, market)
            assert not any(m.called for m in sends.values()), "no bid call is made by the raiser, in any mode"
        return got

    def one(b: dict[str, Any], money: float | None, can_bid: float = 1e9, ends: str = close) -> rec.PlaceDry:
        with tempfile.TemporaryDirectory() as t:
            (got,) = run(board(b, can_bid=can_bid), [item(b["key"], money, ends)], Path(t)).rows
            return got

    market = [item("1", 10e6), item("2", 20e6), item("3", 5e6)]
    two = board(buy("1", 10e6, 12e6, net=3.0), buy("2", 20e6, 21e6, net=2.0), buy("3", 5e6, 5e6 + 100.5, net=1.0))
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        got = run(two, market, d)
        assert got.stopped is None and [(r.player, r.target, r.delta, r.would_raise, r.pass_no) for r in got.rows] == [
            ("P1", 12e6, 2e6, True, 1), ("P2", 21e6, 1e6, True, 1), ("P3", 5e6 + 100, 100.0, True, 1)], got
        assert run(two, market, d).rows == [], "a repeat of the same look is a no-op"
        assert [r.pass_no for r in run(two, market, d, at=after).rows] == [2, 2, 2], "the second look is its own"
        assert run(two, market, d, at=after).rows == [], "and a repeat of it too"
        # one raise per look, and at most PER_NIGHT raises of an auction in an evening (a third look is refused)
        (d / "raise.dry.done.jsonl").write_text(json.dumps(["m1", "2026-11-27", 7, True]) + "\n" + json.dumps(["m1", "2026-11-27", 8, True]) + "\n")
        got = run(board(buy("1", 10e6, 12e6)), [item("1", 10e6)], d)
        assert [(r.would_raise, r.skip) for r in got.rows] == [(False, "already raised 2 times this evening")]
        (d / "raise.dry.done.jsonl").write_text(json.dumps(["m1", "2026-11-27", 7, False]) + "\n" + json.dumps(["m1", "2026-11-27", 8, True]) + "\n")
        assert run(board(buy("1", 10e6, 12e6)), [item("1", 10e6)], d).rows[0].would_raise, "a skipped look does not count as a raise"

    # mode file, kill switch, live refused
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        assert raise_mode(d) == "off", "the default is off"
        for word, want in (("dry\n", "dry"), ("live", "live"), ("off", "off"), ("", "off"), ("garbage", "off"), ("DRY", "dry")):
            (d / "RAISE_MODE").write_text(word)
            assert raise_mode(d) == want, word
        for mode in ("off", "garbage"):
            got = run(two, market, d, mode=mode)
            assert got.rows == [] and got.stopped, "off does nothing"
        got = run(two, market, d, mode="live")
        assert got.rows == [] and "refused" in (got.stopped or ""), "live is refused in this build"
        (d / "RAISE_MODE").write_text("live")
        with mock.patch.object(sys.modules[__name__], "latest_look", return_value=None):
            for flag in (False, True):
                r = raise_run(two, flag, lambda: (_ for _ in ()).throw(AssertionError("no login for live")), now, d) if not flag else \
                    raise_run(two, flag, None, now, d)
                assert (r["mode"] == "live") == (not flag) and (flag or "refused" in r["stopped"]), r
        (d / "NO_RAISE").touch()
        got = run(two, market, d)
        assert got.rows == [] and "NO_RAISE" in (got.stopped or ""), "the kill switch beats dry"

    # clock window, board age, the last look
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        for at in (datetime(2026, 11, 27, 20, 59, 59, tzinfo=timezone.utc), datetime(2026, 11, 27, 21, 22, 30, tzinfo=timezone.utc),
                   datetime(2026, 11, 27, 22, 0, 0, tzinfo=timezone.utc)):
            got = run(two, market, d, at=at)
            assert got.rows == [] and "window" in (got.stopped or ""), at
        assert run(two, market, d, at=datetime(2026, 11, 27, 21, 22, 29, tzinfo=timezone.utc)).rows, "just inside the window"
        old = {**two, "generated_at": "2026-11-27T20:40Z"}
        got = run(old, market, d)
        assert got.stopped is None and [(r.would_raise, r.skip) for r in got.rows] == [(False, STALE)] * 3 and all(r.stale and r.age_min == 26.0 for r in got.rows), \
            "dry weighs a board over 20 min old as a tap would, refused, each row stale with its age"
        got = run(two, market, Path(tempfile.mkdtemp()))
        assert got.rows and not any(r.stale for r in got.rows) and all(r.age_min == 6.0 for r in got.rows), "a fresh board: stale false"
        got = run(two, market, Path(tempfile.mkdtemp()), look="2026-11-27T2105Z")
        assert got.rows and all(r.stale for r in got.rows), "a board whose market is older than the last look is weighed, stale"
        got = run(old, market, d, mode="live")
        assert got.rows == [] and "refused" in (got.stopped or ""), "live is refused, stale or not"
        assert run({**two, "market_at": None}, market, Path(tempfile.mkdtemp())).rows[0].stale, "no market time: stale"
        assert run({}, market, d).stopped, "no board"

    # no raise line: nothing written, no file
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        (d / "RAISE_MODE").write_text("dry")
        for none in (board(buy("1", 10e6, 12e6, move="bid"), buy("2", 20e6, 21e6, move="hold")), board()):
            with mock.patch.object(sys.modules[__name__], "latest_look", return_value=None):
                r = raise_run(none, False, None, now, d)
            assert r["rows"] == [] and sorted(p.name for p in d.iterdir()) == ["RAISE_MODE"], "nothing written"

    # raise only: never lower, withdraw or open; never above to, walk-away or the room
    assert not one(buy("1", 10e6, 9e6), 10e6).would_raise, "to below the bid: no lowering"
    assert not one(buy("1", 10e6, 10e6), 10e6).would_raise, "to equal: nothing"
    seen = one(buy("1", 10e6, 12e6), None)
    assert not seen.would_raise and seen.target is None and seen.skip == NO_BID, "no bid held: no new bid"
    assert not one(buy("1", 10e6, 12e6), 11e6).would_raise, "the owner changed it"
    assert not one(buy("1", 10e6, 12e6), 10e6, ends="2026-11-27T21:07:00Z").would_raise, "closing within 90 s"
    for to, walk, can_bid in ((12e6, 11e6, 1e9), (12e6, 1e9, 0.5e6), (12e6, None, 1e9), (12.7e6, 1e9, 1e9), (12e6, 1e9, 1e9)):
        seen = one(buy("1", 10e6, to, walk=walk), 10e6, can_bid)
        assert seen.target is not None and 10e6 < seen.target <= min(to, walk or to, can_bid + 10e6) and seen.target == int(seen.target), seen
        assert seen.would_raise and seen.delta == seen.target - 10e6
    assert one(buy("1", 10e6, 12e6, walk=10e6), 10e6).skip == NO_ROOM
    assert one(buy("1", 10e6, 12e6), 10e6, 0.0).skip == NO_CASH

    # cash at the lock: the cumulative delta stays within each raised line's margin and the bid limit, whatever the order
    rng = random.Random(5)
    for _ in range(40):
        buys = [buy(str(i), 10e6, 10e6 + rng.randint(1, 9) * 1e5, net=rng.random(), margin=rng.choice([0.2e6, 0.5e6, 0.9e6, 2e6]))
                for i in range(1, 6)]
        rng.shuffle(buys)
        with tempfile.TemporaryDirectory() as t:
            rows_ = run(board(*buys, can_bid=1.5e6), [item(str(i), 10e6) for i in range(1, 6)], Path(t)).rows
        margins, total, lowest = {b["name"]: b["funding"]["lock_margin"] for b in buys}, 0.0, float("inf")
        assert len(rows_) == 5 and all(w.skip for w in rows_ if not w.would_raise)
        for w in rows_:
            if w.would_raise:
                assert w.delta is not None
                total += w.delta
                lowest = min(lowest, margins[w.player])
                assert total <= lowest + 1e-6 and total <= 1.5e6, "cumulative delta within the smallest margin so far and the limit"
        order = sorted(buys, key=lambda b: (-b["net"], b["key"]))
        assert [r.player for r in rows_] == [b["name"] for b in order], "the best net first"
    # a later line with a roomy margin does not lift the cap an earlier tighter one set, in either order
    for first, second in ((("1", 0.4e6, 0.5e6), ("2", 0.2e6, 9e6)), (("2", 0.2e6, 9e6), ("1", 0.4e6, 0.5e6))):
        pair = [buy(k, 10e6, 10e6 + d, net=5.0 - i, margin=m) for i, (k, d, m) in enumerate((first, second))]
        with tempfile.TemporaryDirectory() as t:
            rows_ = run(board(*pair), [item("1", 10e6), item("2", 10e6)], Path(t)).rows
        assert sum(r.delta or 0 for r in rows_ if r.would_raise) <= 0.5e6 + 1e-6 and len(rows_) == 2, rows_
    seen = one(buy("1", 10e6, 12e6, margin=1e6), 10e6)
    assert seen.would_raise and seen.target == 11e6, "a raise the cash at the lock does not allow is cut back to the room, not sent whole"
    assert one(buy("1", 10e6, 12e6, margin=0.0), 10e6).skip == NO_CASH
    assert not one(buy("1", 10e6, 12e6, margin=None), 10e6).would_raise, "no margin stated: not raised"

    # records: appended in the run records' format, read back through the versioned reader
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        rows = [rec.PlaceDry("c", "a", "2026-11-27", 1, "Ñ", "m", 1.5, 2.5, 2.0, 0.5, True, None),
                rec.PlaceDry("c", "a", "2026-11-27", 2, "B", None, 1.0, 2.0, None, None, False, "no bid")]
        append_place_dry(d / "p.jsonl", rows[:1])
        append_place_dry(d / "p.jsonl", rows[1:])
        append_place_dry(d / "p.jsonl", [])
        assert read_place_dry(d / "p.jsonl") == rows and read_place_dry(d / "none") == []
        assert (d / "p.jsonl").read_text().splitlines()[0] == '{"format": "place_dry", "v": 2}'
        v1 = {k: v for k, v in rows[0]._asdict().items() if k not in ("stale", "age_min")}
        (d / "v1.jsonl").write_text('{"format": "place_dry", "v": 1}\n' + json.dumps(v1) + "\n")
        assert read_place_dry(d / "v1.jsonl") == rows[:1], "a version 1 file reads, stale false and no age"
        (d / "q.jsonl").write_text('{"format": "place_dry", "v": 9}\n')
        try:
            read_place_dry(d / "q.jsonl")
        except rec.StoreError:
            pass
        else:
            raise AssertionError("an unknown version is an error")
        (d / "RAISE_MODE").write_text("dry")
        with mock.patch.object(sys.modules[__name__], "latest_look", return_value=None):
            r = raise_run(two, False, None, now, d)
        assert r["stopped"] is None and [x["skip"] for x in r["rows"]] == ["market not readable"] * 3, "an unreadable market raises nothing"
        assert read_place_dry(d / "place_dry.jsonl") == [rec.PlaceDry(**x) for x in r["rows"]]

        # through the app: the login is made only for dry, the market is a GET, nothing else is asked
        calls: list[tuple[str, str]] = []

        def call(method: str, url: str, body: dict[str, Any] | None) -> tuple[int, Any]:
            calls.append((method, url.split("/api")[-1]))
            return (200, [{"id": 77, "team": {"id": 9}}]) if "/leagues?" in url else (200, market)
        (d / "raise.dry.done.jsonl").unlink()
        with mock.patch.object(sys.modules[__name__], "latest_look", return_value=None):
            r = raise_run(two, False, lambda: call, now, d)
        assert [x["would_raise"] for x in r["rows"]] == [True] * 3 and {m for m, _ in calls} == {"GET"}, (r, calls)


def _selftest_bid() -> None:
    import inspect
    import random

    base, league, now = "https://api", "77", datetime(2026, 11, 29, 21, 6, 0, tzinfo=timezone.utc)
    moment = "2026-11-29T21:00Z"
    reasons = {v for k, v in globals().items() if k.isupper() and isinstance(v, str) and k in (
        "NOT_ADVISED", "WRONG_ITEM", "NO_BID", "NOT_PENDING", "NO_TIME", "STALE", "CLOSING", "CHANGED", "NOT_ABOVE", "NO_ROOM", "NO_CASH")}

    class FakeApp:
        """The app: a market of {market id: [player, bid or None, close]}, every call recorded, a change shown on the market `lag` reads late."""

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
            if method == "DELETE":
                self.market[market][1] = None
                return 204, None
            old = self.market[market][1]
            self.market[market][1] = got = Bid(old.id if old else "900", int((body or {})["money"]), "pending")
            self.hidden = self.lag
            return 201, {"id": got.id, "money": got.money, "status": "pending"} if self.echo else {}

        def app(self) -> App:
            return App(self.call, base, league, self.naps.append)

        def changes(self) -> list[tuple[str, str, Any]]:
            return [c for c in self.calls if c[0] != "GET"]

    def fake(placed: int | None = 10, lag: int = 0, **kw: Any) -> FakeApp:
        return FakeApp({"m1": ["p1", None if placed is None else Bid("b1", placed, "pending"), "2026-11-29T22:24:00+01:00"]}, lag, **kw)

    def line(key: str = "p1", amount: float = 10.0, to: float = 12.0, walk: float | None = 100.0, lock: float = 100.0, margin: float = 100.0,
             move: str = "raise") -> dict[str, Any]:
        return {"key": key, "name": "P", "amount": amount, "to": to, "walk_away": walk, "move": move, "net": 1.0,
                "funding": {"feasible": True, "margin": margin, "lock_margin": lock}}

    def buy(ln: dict[str, Any], made: str = moment) -> BoardBuy:
        return BoardBuy(ln, _utc(made))

    item = Item("m1", "p1", datetime(2026, 11, 29, 21, 24, tzinfo=timezone.utc))
    free = Spend(floor=1e9)

    # the field shapes, as the stored market snapshot states them (data/raw dt=2026-11-28T2138Z, api_market)
    shown = {"discr": "marketPlayerLeague", "id": "760541116", "salePrice": 41356956, "expirationDate": "2026-11-29T22:24:00+01:00", "status": "on_sale",
             "numberOfBids": 2, "playerMaster": {"id": "2713", "marketValue": 41356956},
             "bid": {"id": "63722946", "money": 41356956, "status": "pending", "createdAt": "2026-11-28T22:25:13+01:00"}}
    assert on_market([shown, {**shown, "id": "7", "playerMaster": {"id": "5"}, "bid": None}, "junk"]) == {
        "2713": OnMarket(Item("760541116", "2713", datetime(2026, 11, 29, 21, 24, tzinfo=timezone.utc)), Bid("63722946", 41356956, "pending")),
        "5": OnMarket(Item("7", "5", datetime(2026, 11, 29, 21, 24, tzinfo=timezone.utc)), None)}
    assert on_market(None) == {} and bid_of({"money": 3}) is None and bid_of({"id": 1, "money": 3.0}) == Bid("1", 3, "")

    # the calls: URL, method, body, reply, whole euros up, read back, already bid
    f = fake(None)
    got = place(f.app(), "m1", 12.2)
    assert got == Outcome(Bid("900", 13, "pending"), None) and f.changes() == [
        ("POST", base + "/v1/competition/1/league/77/market/m1/bid?x-lang=es", {"money": 13})], f.calls
    assert place(f.app(), "m1", 13).why is None and len(f.changes()) == 1, "already bid 13: done, nothing sent"
    assert "already on it" in (place(f.app(), "m1", 14).why or "") and len(f.changes()) == 1, "another money is raise_to's"
    f = fake(10)
    assert raise_to(f.app(), "m1", Bid("b1", 10, "pending"), 11.5) == Outcome(Bid("b1", 12, "pending"), None) and f.changes() == [
        ("PUT", base + "/v1/competition/1/league/77/market/m1/bid/b1?x-lang=es", {"money": 12})]
    assert withdraw(f.app(), "m1", Bid("b1", 12, "pending")) is None and f.changes()[-1] == (
        "DELETE", base + "/v1/competition/1/league/77/market/m1/bid/b1/cancel?x-lang=es", None)
    f = fake(10, lag=2, echo=False)
    assert raise_to(f.app(), "m1", Bid("b1", 10, "pending"), 12).bid == Bid("b1", 12, "pending") and f.naps == [READ_WAIT] * 2, \
        "the market shows it late: read again before calling it lost"
    f = fake(10, lag=READS + 3, echo=False)
    got = raise_to(f.app(), "m1", Bid("b1", 10, "pending"), 12)
    assert got.bid is None and "sent, but" in (got.why or "") and len(f.changes()) == 1 and len(f.naps) == READS - 1
    f = fake(10, answer=409)
    assert "the app said 409" in (raise_to(f.app(), "m1", Bid("b1", 10, "pending"), 12).why or "") and place(fake(None, answer=500).app(), "m1", 1).bid is None
    f = fake(10)
    assert raise_to(f.app(), "m1", Bid("b1", 10, "pending"), 10) == Outcome(Bid("b1", 10, "pending"), None) and f.calls == [], "already bid 10: nothing at all"
    assert "never lowered" in (raise_to(f.app(), "m1", Bid("b1", 10, "pending"), 9).why or "") and f.calls == []

    # the limit: each refusal named, and the edges
    pend = Bid("b1", 10, "pending")
    for what, args, why in (
            ("move", (buy(line(move="hold")), pend, item, now, free), NOT_ADVISED),
            ("no to", (buy({**line(), "to": None}), pend, item, now, free), NOT_ADVISED),
            ("other player", (buy(line(key="p2")), pend, item, now, free), WRONG_ITEM),
            ("no bid", (buy(line()), None, item, now, free), NO_BID),
            ("won or lost", (buy(line()), Bid("b1", 10, "accepted"), item, now, free), NOT_PENDING),
            ("no board time", (BoardBuy(line(), None), pend, item, now, free), NO_TIME),
            ("old board", (buy(line(), "2026-11-29T20:45Z"), pend, item, now, free), STALE),
            ("closing", (buy(line()), pend, item._replace(closes=now + CLOSE_MARGIN), now, free), CLOSING),
            ("no close", (buy(line()), pend, item._replace(closes=None), now, free), CLOSING),
            ("owner moved it", (buy(line()), Bid("b1", 11, "pending"), item, now, free), CHANGED),
            ("lower", (buy(line(to=9.0)), pend, item, now, free), NOT_ABOVE),
            ("equal", (buy(line(to=10.0)), pend, item, now, free), NOT_ABOVE),
            ("walk-away", (buy(line(walk=10.9)), pend, item, now, free), NO_ROOM),
            ("no lock room", (buy(line(lock=0.0)), pend, item, now, free), NO_CASH),
            ("unfunded", (buy({**line(), "funding": {"feasible": False}}), pend, item, now, free), NO_CASH),
            ("no bid limit", (buy(line()), pend, item, now, Spend(floor=0.0)), NO_CASH),
            ("spent already", (buy(line(lock=5.0)), pend, item, now, Spend(total=5.0)), NO_CASH)):
        lim = bid_limit(*args)
        assert lim == Limit(None, why) and why in reasons, (what, lim)
    assert bid_limit(buy(line()), pend, item._replace(closes=now + CLOSE_MARGIN + timedelta(seconds=1)), now, free) == Limit(12, None)
    assert bid_limit(buy(line(), "2026-11-29T20:46Z"), pend, item, now, free) == Limit(12, None), "a board 20 min old is fresh"
    assert bid_limit(buy(line(to=12.9, walk=None)), pend, item, now, free) == Limit(12, None), "whole euros down: never above what was cleared"
    assert bid_limit(buy(line(walk=11.5)), pend, item, now, free) == Limit(11, None)
    assert bid_limit(buy(line(lock=1.5)), pend, item, now, free) == Limit(11, None), "cut back to the cash room, not refused"

    # over random boards and markets: never above any limit, never lowers, named refusals, scale, cumulative room
    rng, allowed = random.Random(158), 0
    for _ in range(600):
        placed = rng.randint(1, 50)
        ln = line(amount=float(placed), to=float(placed + rng.randint(-5, 30)) + rng.choice([0.0, 0.0, 0.5]),
                 walk=rng.choice([None, float(placed + rng.randint(-3, 30))]), lock=float(rng.randint(-2, 40)), margin=float(rng.randint(0, 40)))
        made = now - timedelta(minutes=rng.randint(0, 30))
        closes = now + timedelta(seconds=rng.randint(-10, 300))
        room = Spend(total=float(rng.randint(0, 20)), floor=rng.choice([math.inf, float(rng.randint(0, 60))]))
        bid = Bid("b", placed, "pending")
        lim = bid_limit(BoardBuy(ln, made), bid, item._replace(closes=closes), now, room)
        if lim.amount is None:
            assert lim.why in reasons, lim
        else:
            allowed += 1
            assert lim.why is None and isinstance(lim.amount, int) and lim.amount > placed, "raise only, never lowers"
            assert lim.amount <= ln["to"] and (ln["walk_away"] is None or lim.amount <= ln["walk_away"]), "never above what was cleared or the walk-away"
            assert lim.amount - placed <= room.left(min(ln["funding"]["margin"], ln["funding"]["lock_margin"])) + 1e-9, "within the cash room"
            assert now - made <= BOARD_MAX_AGE and closes - now > CLOSE_MARGIN, "fresh board, auction open"
        k = rng.choice([2, 3, 10])
        scaled = {**ln, "amount": ln["amount"] * k, "to": math.floor(ln["to"]) * k, "walk_away": None if ln["walk_away"] is None else math.floor(ln["walk_away"]) * k,
                  "funding": {"feasible": True, "margin": ln["funding"]["margin"] * k, "lock_margin": ln["funding"]["lock_margin"] * k}}
        base_l = {**ln, "to": math.floor(ln["to"]), "walk_away": None if ln["walk_away"] is None else math.floor(ln["walk_away"])}
        small = bid_limit(BoardBuy(base_l, made), bid, item._replace(closes=closes), now, Spend(room.total, room.floor))
        big = bid_limit(BoardBuy(scaled, made), Bid("b", placed * k, "pending"), item._replace(closes=closes), now, Spend(room.total * k, room.floor * k))
        assert big == Limit(None if small.amount is None else small.amount * k, small.why), ("scale invariance", k, small, big)
        assert bid_limit(BoardBuy(ln, made), bid, item._replace(closes=closes), now, room) == lim, "pure"
    assert 60 < allowed < 540, "the random boards reach both the allowed and the refused"
    for _ in range(100):
        olds = [rng.randint(1, 20) for _ in range(4)]
        cap, margins = float(rng.randint(1, 40)), [float(rng.randint(1, 30)) for _ in olds]
        room, total, lowest = Spend(floor=cap), 0.0, math.inf
        for i, (p, m) in enumerate(zip(olds, margins)):
            lim = bid_limit(buy(line(key="p%d" % i, amount=float(p), to=p + 15.0, lock=m, margin=m)), Bid("b", p, "pending"), item._replace(player="p%d" % i), now, room)
            if lim.amount is not None:
                room, total, lowest = room.after(lim.amount - p, m), total + lim.amount - p, min(lowest, m)
                assert total <= min(cap, lowest) + 1e-9, "the raises of one pass share the cash room: the least margin and the bid limit"

    # send_raise: nothing is sent when refused, one change when allowed, a second call does nothing
    for ln, at in ((line(move="hold"), now), (line(to=10.0), now), (line(), now + timedelta(minutes=30)), (line(lock=0.0), now), (line(key="p9"), now)):
        f = fake(10)
        got = send_raise(f.app(), buy(ln), at, free)
        assert got.bid is None and got.why and f.changes() == [], ("refused: no change recorded", ln, got)
    f = fake(None)
    assert send_raise(f.app(), buy(line()), now, free) == Outcome(None, NO_BID) and f.changes() == [], "no bid of yours: never opens one"
    f = fake(10)
    assert send_raise(f.app(), buy(line()), now, free) == Outcome(Bid("b1", 12, "pending"), None)
    again = send_raise(f.app(), buy(line()), now, free, 12.0)
    assert again == Outcome(Bid("b1", 12, "pending"), None) and len(f.changes()) == 1, "the same target twice: one send"
    assert send_raise(f.app(), buy(line()), now, free).why == CHANGED and len(f.changes()) == 1, "the board's bid is no longer the app's: refused"
    f = fake(10)
    assert send_raise(f.app(), buy(line()), now, free, 11.2).bid == Bid("b1", 12, "pending") and len(f.changes()) == 1, "a target is whole euros up"
    f = fake(10)
    assert send_raise(f.app(), buy(line()), now, free, 13.0).why == ABOVE_LIMIT and f.changes() == [], "a target above the limit is not sent"
    assert send_raise(f.app(), buy(line()), now, free, 9.0).why == NOT_ABOVE and f.changes() == [], "a target below the bid is not a lowering"
    for _ in range(100):
        placed = rng.randint(1, 30)
        ln = line(amount=float(placed), to=float(placed + rng.randint(-3, 20)), lock=float(rng.randint(0, 25)))
        f = fake(placed)
        got = send_raise(f.app(), buy(ln), now, free)
        sent = f.changes()
        assert len(sent) <= 1 and all(m == "PUT" for m, _u, _b in sent), "at most one send, never a withdraw or a first bid"
        assert all(b["money"] > placed and b["money"] <= ln["to"] for _m, _u, b in sent), "never lowers, never above the advised amount"
        assert (got.why is None) == (len(sent) == 1) and not (got.why and sent)

    # nothing builds a client or a call: the functions take what they are given, and no module-level entry point reaches them
    for fn in (bid_limit, place, raise_to, withdraw, send_raise):
        assert "http_call" not in inspect.getsource(fn) and "httpx" not in inspect.getsource(fn), fn.__name__
    src = Path(__file__).read_text()
    main = src[src.rindex('if __name__ == "__main__":'):]
    assert not any(n in main for n in ("send_raise", "place(", "raise_to", "withdraw")), "no CLI or entry point reaches a bid call"


def _selftest() -> None:
    base = "https://api"
    lines: list[dict[str, Any]] = [
        {"what": "list", "label": "list Bil Nsongo, Manu Bueno", "amount": None, "accepts": [None], "act": [
            {"player_team": "108468054", "player": "2973", "market": None, "bid": None, "pos": "DEL", "value": 9697829.0},
            {"player_team": "108468059", "player": "2687", "market": None, "bid": None, "pos": "MED", "value": 592909.0}]},
        {"what": "sell", "step": "take offer", "label": "sell Pablo Fornals", "amount": 44133958.0, "accepts": [],
         "act": [{"player_team": "32308191", "player": "3099", "market": "50121357", "bid": None, "pos": "MED",
                  "value": 40916093.0}]}]
    board: dict[str, Any] = {"generated_at": "2026-10-30T18:09Z", "do": lines[:1], "sells": lines[1:]}

    def ask(label: str, amount: float | None = None, **more: Any) -> dict[str, Any]:
        return {"requested_at": "t", "generated_at": board["generated_at"], "label": label, "amount": amount, **more}

    def app(answer: int = 200, refusal: Any = None) -> tuple[Call, list[tuple[str, str, Any]]]:
        sent: list[tuple[str, str, Any]] = []

        def call(method: str, url: str, body: dict[str, Any] | None) -> tuple[int, Any]:
            sent.append((method, url, body))
            if "/leagues?" in url:
                return 200, [{"id": 77, "name": "five guys", "team": {"id": 9}}]
            if method == "GET":
                return 200, {"playerMaster": {"marketValue": 600000 if "/player/2687/" in url else None}}
            return answer, refusal or {}
        return call, sent

    def changes(sent: list[tuple[str, str, Any]]) -> list[tuple[str, str, Any]]:
        return [(m, u, b) for m, u, b in sent if m != "GET"]

    call, sent = app()
    got = accept(ask("list Bil Nsongo, Manu Bueno"), board, call, base)
    assert got["state"] == "placed" and changes(sent) == [
        ("POST", base + "/v1/competition/1/league/77/market/sell?x-lang=es", {"playerId": 108468054, "salePrice": 9697829}),
        ("POST", base + "/v1/competition/1/league/77/market/sell?x-lang=es", {"playerId": 108468059, "salePrice": 600000})], \
        ("each at his value, the app's now if it has risen since the board (Lemar, 2026-10-30)", sent)
    call, sent = app(409, {"code": 409, "message": "Player already added to the market", "errorCode": ALREADY_LISTED})
    got = accept(ask("list Bil Nsongo, Manu Bueno"), board, call, base)
    assert got["state"] == "placed" and len(changes(sent)) == 2, \
        ("already on the market is listed, not a failure: every one is still tried", got)
    call, sent = app(400)
    got = accept(ask("list Bil Nsongo, Manu Bueno"), board, call, base)
    assert got["state"] == "failed" and got["message"].startswith("listed 0 of 2; the app refused 2: the app said 400"), \
        ("a real refusal says how many and why once, not each player's", got)
    call, sent = app()
    for bad, why in ((ask("list Bil Nsongo, Manu Bueno", 5.0), "a list line takes no amount"),
                     (ask("sell Pablo Fornals", 44133958.0), "an offer is not taken from the phone"),
                     (ask("list nobody"), "no such line")):
        assert accept(bad, board, call, base)["state"] == "failed", why
    assert sent == [], "refused before any call to the app"
    got = accept(ask("list nobody"), board, call, base)
    assert got["message"] == "that line is no longer on the board: refresh", got
    call, sent = app()
    got = accept(ask("list Bil Nsongo, Manu Bueno", generated_at="an older board"), board, call, base)
    assert got["state"] == "placed" and len(changes(sent)) == 2, \
        ("a tap made on an older board is done while its line is still on the board as it stands", got)
    _selftest_ensure()
    _selftest_raise()
    _selftest_bid()
    print("act self-test OK")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
    elif sys.argv[1:2] == ["accept"]:
        asked = json.loads(Path(sys.argv[2]).read_text())
        board, call = json.loads(REPORT.read_text()), http_call()
        print(json.dumps([accept(r, board, call, API_BASE) for r in (asked if isinstance(asked, list) else [asked])]))
    elif sys.argv[1:2] == ["raise"]:
        board = json.loads(REPORT.read_text())
        print(json.dumps(raise_run(board, "--dry" in sys.argv, http_call)))
    elif sys.argv[1:2] == ["ensure"]:
        done = ensure(http_call(), API_BASE)
        print(json.dumps({"listed": done.listed, "refused": [{"name": n, "why": w} for n, w in done.refused],
                          "already": done.already}))
    else:
        print(__doc__)
        raise SystemExit(2)
