"""The two stages after the board is made: `main` copies it to the page (destination()), and `tell` sends the one message of the
service (LFG_NOTIFY=1), what is still open before the next deadline, through the site's API on this machine. LFG_NO_PUBLISH=1 does neither.
Standard library only, so that src/runstatus.py can tell of a failed run when the environment is broken."""
from __future__ import annotations

import html
import json
import os
import subprocess
import tempfile
import time
import urllib.request
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from typing import Any

from ffcore.auth import TokenStore
from ffcore.parse import MADRID
from ffcore.tidy import root

__all__ = ["PAGES", "board_before", "board_path", "destination", "due", "failure", "last_board", "main", "message", "put", "say", "speaks", "tell"]

NOTIFY = "http://127.0.0.1:3000/api/fantasy-notify"
APP = "https://fantasylaliga.onelink.me/k6nG"  # opens the game on the phone; it takes no link to a player
HOST = "notes.lemonworlds.com"  # the site answers /api/ for this name only
LEAD = timedelta(hours=3)  # how long before a deadline the message is always sent
TRIES = 5  # a minute apart: the site restarts in seconds, Telegram's silences last minutes
ELEVEN = 11
# the account's tables on the board, in words
PAGES = {"api_leagues": "your cash", "api_market": "the market", "api_teams": "your squad", "api_lineup": "your eleven", "api_offer": "your offers"}
NEWS = {"team": "the line-ups", "points": "the points", "market": "the prices", "calendario": "the fixtures", "api_activity": "the league's sales", "api_players_all": "the players' values"}

Post = Callable[[str], str]
Board = dict[str, Any]


def _post(text: str, url: str = NOTIFY, links: str = "") -> str:
    """The site's answer to the message, with its `links` in html; it waits for Telegram, so the wait is long: a message given up on may still have gone."""
    request = urllib.request.Request(url, data=json.dumps({"text": text, "html": links}).encode(), headers={"Host": HOST, "Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=60) as answer:  # noqa: S310 -- a fixed http address on this machine
        return str(answer.read().decode("utf-8", "replace"))


def speaks() -> bool:
    """Whether this run sends messages: LFG_NOTIFY=1, as the service's do and a refresh of the page does not, and not LFG_NO_PUBLISH=1."""
    return os.environ.get("LFG_NOTIFY") == "1" and os.environ.get("LFG_NO_PUBLISH") != "1"


def say(text: str, post: Post = _post, wait: Callable[[float], None] = time.sleep) -> None:
    """Send text, when there is one and this run is to send (LFG_NOTIFY=1, not LFG_NO_PUBLISH=1). One the site says did not go is tried again,
    TRIES times in all; one that may have gone (no answer in time) is not. A message not sent fails the stage."""
    if not text or not speaks():
        print("  (no message)")
        return
    for left in reversed(range(TRIES)):
        try:
            answer = post(text)
            if json.loads(answer).get("sent") is True:
                print("  message sent")
                return
            why = answer[:200]
        except TimeoutError as e:
            raise SystemExit("message not sent: %s" % e) from e
        except (OSError, ValueError, AttributeError) as e:
            why = str(e)
        print("  message not sent: %s" % why)
        if left:
            wait(60)
    raise SystemExit("message not sent: %s" % why)


def _at(stamp: str) -> datetime:
    """The moment a board's stamp names, in Madrid."""
    return datetime.fromisoformat(stamp).astimezone(MADRID)


def _deadline(board: Board, now: datetime) -> tuple[datetime, bool]:
    """(the first deadline after now, whether it is the lock): the market closes every day at the time the board gives, so a close already
    past stands for the next day's; a lock already past is none."""
    close, lock = _at(board["close"]), _at(board["lock"])
    while close <= now:
        close += timedelta(days=1)
    return (lock, True) if now < lock <= close else (close, False)


def _before(board: Board, now: datetime) -> str:
    """The next deadline in words: tonight's close by its time, the lock by its day too."""
    when, lock = _deadline(board, now)
    return _day(when) if lock else when.strftime("%H:%M")


def _day(when: datetime) -> str:
    return "%s %d %s" % (when.strftime("%a"), when.day, when.strftime("%b %H:%M"))


def _money(x: float) -> str:
    """Millions, to a tenth, to a hundredth when a tenth would hide it."""
    return ("%.2fM" if 0 < abs(x) < 1e5 else "%.1fM") % (x / 1e6)


def _points(x: float) -> str:
    """Points as the page shows them, never minus zero."""
    return "%.0f" % x if abs(x) >= 9.95 else "%.1f" % (round(x, 1) + 0.0)


def _typed(x: float) -> str:
    """An amount digit by digit, as the app's field takes it."""
    return "{:,.0f}".format(x).replace(",", ".")


def _percent(chance: float) -> int:
    return round(100 * chance)


def _todo(row: Board, bids: bool) -> str:
    """One thing to do, with the points lost without it; a move the plan is not allowed without makes way for its `bids`, or pays a debt. A bid is
    said to the euro, with the chance of what stands or would without typing it (our bid as placed, else his value, which the app proposes); one
    his value does as well as is that."""
    lost = ("needed for the bids" if bids else "pays the debt") if row["gain"] is None else _points(row["gain"])
    if row["what"] != "bid":
        return "%s %s %s (%s)" % ("Accept" if row["what"] == "sell" else "Withdraw the bid of", _money(row["amount"]), row["name"], lost)
    wins = "%s, wins %d%%%s" % (lost, _percent(row["win"]), ", %d other bid%s" % (row["others"], "s" * (row["others"] > 1)) if row.get("others") else "")
    if row["placed"]:
        return "Raise to %s %s (%s, yours %d%%)" % (_typed(row["amount"]), row["name"], wins, _percent(row["placed_win"]))
    if row["value"] > row["amount"]:
        return "Bid %s %s (%s)" % (_typed(row["amount"]), row["name"], wins)
    if row["at_value"]:
        return "Bid his value, %.2fM, %s (%s)" % (row["value"] / 1e6, row["name"], wins)
    return "Bid %s %s (%s, at his value %d%%)" % (_typed(row["amount"]), row["name"], wins, _percent(row["value_win"]))


def _short(board: Board) -> list[str]:
    """That men are missing in the eleven set in the app, if so."""
    men = len(board["lineup"]["set"])
    return ["Only %d of %d set." % (men, ELEVEN)] if men < ELEVEN else []


def _open(board: Board, what: str, now: datetime) -> list[Board]:
    """The plan's moves of one kind that can still be made."""
    return [r for r in board["do"] if r["what"] == what and _at(r["until"]) > now]


def _at_close(board: Board, now: datetime) -> list[str]:
    """The plan's moves not made yet, the bids that stand as advised, and the cash it all leads to."""
    sales, off, bids = (_open(board, what, now) for what in ("sell", "withdraw", "bid"))
    placed = [r for r in bids if r["settled"]]
    todo = [*sales, *off, *(r for r in bids if not r["settled"])]
    after = board["cash"] + sum(r["amount"] for r in sales) - sum(r["placed"] if r["settled"] else r["amount"] for r in bids)
    cash, lock = "Cash " + _money(board["cash"]), _at(board["lock"])
    if sales or bids:
        cash += ", %s %s" % (_money(after), "if every bid wins" if bids else "after the sales")
    cash += "; 0 or more by " + _day(lock) if after < 0 and lock > now else ""
    return [("%d to do before %s (points lost if skipped)" % (len(todo), _before(board, now))) if todo
            else "Nothing %sto do before %s." % ("more " if placed else "", _before(board, now)),
            *(_todo(r, bool(bids)) for r in todo),
            *(["Placed: " + ", ".join("%s %.2fM" % (r["name"], r["placed"] / 1e6) for r in placed)] if placed else []),
            cash]


def _scores(board: Board) -> bool:
    """Whether the round pays as things stand: no debt and eleven men set."""
    return bool(board["cash"] >= 0 and not _short(board))


def _at_lock(board: Board, now: datetime) -> list[str]:
    """What the round needs before the lock: no debt, paid by the sales that cost least, and the best eleven."""
    when, cash = _day(_at(board["lock"])), board["cash"]
    swaps = ["Field %s%s." % (r["name"], " for " + r["out"] if r["out"] else "") for r in _open(board, "field", now)]
    lineup = board["lineup"]
    if swaps and lineup["formation"] != lineup["set_formation"]:
        swaps = ["Formation %s." % lineup["formation"], *swaps]
    if _scores(board):
        more = _points(lineup["points"] - sum(r["next"] for r in board["squad"] if r["name"] in lineup["set"]))
        return ["Jornada %d locks %s. Cash %s, eleven set%s" % (board["jornada"], when, _money(cash), ", %s more points with:" % more if swaps else "."), *(swaps or ["Nothing to do."])]
    pay = ", ".join("%s for %s" % (_money(r["amount"]), r["name"]) for r in _open(board, "sell", now) if r["pays"])
    debt = ["Cash is %s%s." % (_money(cash), ": accept " + pay if pay else " and the offers do not cover it")]
    return ["Jornada %d scores 0 as it stands. It locks %s." % (board["jornada"], when), *(debt if cash < 0 else []), *_short(board), *swaps]


def _and(names: list[str]) -> str:
    return " and ".join([", ".join(names[:-1])] * (len(names) > 1) + names[-1:])


def _old(board: Board) -> list[str]:
    """That the advice may be wrong, when a source other than the account's was not read or does not look like itself."""
    old = [NEWS.get(s["src"], s["src"]) for s in board["sources"] if s["status"] == "stale" and s["src"] not in PAGES]
    return ["Careful: %s look old or wrong, so this may be wrong too." % _and(old)] if old else []


def _login(ends: datetime | None, now: datetime) -> list[str]:
    """That the league login has to be made again, when it is no longer renewed and `ends` or ended then."""
    if ends is None:
        return []
    state = "is not being renewed and ends" if ends > now else "ended"
    return ["The app login %s %s: log in again on the box (README, Where it runs)." % (state, _day(ends.astimezone(MADRID)))]


def _copied(at: datetime | None, now: datetime) -> list[str]:
    """That the reports no longer reach GitHub, the only other copy of the data, when the last one there was made over a day ago."""
    return ["The data was last copied to GitHub " + _day(at.astimezone(MADRID)) + "."] if at and now - at > timedelta(days=1) else []


def message(board: Board, now: datetime, ends: datetime | None = None, copied: datetime | None = None, bonuses: int = 0) -> str:
    """What is still open before the next deadline, the close of the market or the lock, whichever is first; "" is silence. Within LEAD of it there is
    always a message, even with nothing to do. Earlier only when no close is left before the lock and the round would score 0, or may
    (pages of the app not read: then no advice is given, only that), or, for that alone, when the login is about to end (`ends`, see _login). Always
    silent after the season: a board made after its own lock knows of no other. `bonuses` are those of the day not yet claimed."""
    if _at(board["lock"]) <= _at(board["generated_at"]):
        return ""
    when, lock = _deadline(board, now)
    if when - now > LEAD and not (lock and (board["unread"] or not _scores(board))):
        return "\n".join(_login(ends, now)) if ends and ends > now else ""
    return "\n".join([*_login(ends, now), _advice(board, now), *(["Daily bonus: %d left to claim in the app." % bonuses] if bonuses else []), *_copied(copied, now)])


def _advice(board: Board, now: datetime) -> str:
    """What is open before the next deadline, or that the board has no advice to give."""
    when, lock = _deadline(board, now)
    if board["unread"]:
        return "Could not read %s in the app: no advice from old data. Look in the app before %s." % (_and(board["unread"]), _before(board, now))
    both = timedelta(0) < _at(board["lock"]) - now <= LEAD
    return "\n".join([*_old(board), *(_at_lock(board, now) if lock else _at_close(board, now) + (_short(board) if both else []))])


def due(board: Board, now: datetime, started: datetime | None) -> bool:
    """Whether the lock is within LEAD and the last run of the service was `started` before that: one run a lock, whatever comes of it."""
    lock = _at(board["lock"])
    return lock - LEAD <= now < lock and (started is None or started < lock - LEAD)


def failure(board: Board | None, now: datetime, started: datetime) -> str:
    """The message of a run that failed; `board` is the last one made, if any."""
    look = "Look in the app before %s." % _before(board, now) if board else "Look in the app."
    return "The %s run failed: no advice from it. %s" % (started.astimezone(MADRID).strftime("%H:%M"), look)


def board_path() -> Path:
    """Where the board is: corestage writes it, `tell` and the page's copy read it."""
    return root().parent / "reports/decisions.json"


def last_board() -> Board | None:
    """The last board made, None when there is none that gives its deadlines."""
    try:
        got = json.loads(board_path().read_text(encoding="utf-8"))
        return got if {"close", "lock"} <= got.keys() else None
    except (OSError, ValueError, AttributeError):
        return None


def destination() -> Path:
    """The directory the page's API serves: LFG_PUBLISH_DEST, else $LIST_DATA_DIR/fantasy, else ~/list-data/fantasy."""
    return Path(os.environ.get("LFG_PUBLISH_DEST") or Path(os.environ.get("LIST_DATA_DIR") or Path.home() / "list-data") / "fantasy")


def put(name: str, text: str) -> None:
    """Write text to the file `name` of destination(), whole through a temporary name renamed over it; nothing under LFG_NO_PUBLISH=1."""
    if os.environ.get("LFG_NO_PUBLISH") == "1":
        return
    destination().mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=destination(), prefix=".%s." % name)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, destination() / name)


def main() -> None:
    """Copy the board just made to the page."""
    put("decisions.json", board_path().read_text(encoding="utf-8"))


def _login_ends(now: datetime) -> datetime | None:
    """When the league login ends or ended, if it is no longer renewed; now when there is none."""
    try:
        ends = TokenStore().ends(now.timestamp())
    except (OSError, ValueError):
        return now
    return None if ends is None else datetime.fromtimestamp(ends, timezone.utc)


def _last_copy() -> datetime | None:
    """When the newest report on GitHub was made, as the last push or pull left it; None where there is no such copy to speak of."""
    got = subprocess.run(["git", "-C", str(board_path().parent), "log", "-1", "--format=%ct", "--grep=^report: ", "origin/main"], capture_output=True, text=True, check=False).stdout.strip()
    return datetime.fromtimestamp(int(got), timezone.utc) if got else None


def asks(board: Board) -> set[tuple[Any, ...]]:
    """The moves the board asks for that are not done."""
    return {(m["what"], m["name"], m["amount"]) for m in board["do"] if not m.get("settled")}


def board_before() -> Board | None:
    """The board of the run before this one, as it was committed; None when there is none."""
    got = subprocess.run(["git", "-C", str(board_path().parent), "show", "HEAD:./" + board_path().name], capture_output=True, text=True, check=False).stdout
    try:
        return dict(json.loads(got))
    except ValueError:
        return None


def linked(text: str, board: Board) -> str:
    """The message in html, each move of the board in it a link that makes it: it opens the page, which places, changes or withdraws the bid or sets the eleven at once and asks once more before a sale."""
    out, bids = html.escape(text, quote=False), any(r["what"] == "bid" for r in board["do"])
    for r in board["do"]:
        if r["what"] == "field":
            line = html.escape("Field %s%s." % (r["name"], " for " + r["out"] if r["out"] else ""), quote=False)
            out = out.replace(line, '<a href="https://%s/fantasy?do=lineup.%d.0">%s</a>' % (HOST, board["jornada"], line))
        elif not r.get("settled"):
            line = html.escape(_todo(r, bids), quote=False)
            out = out.replace(line, '<a href="https://%s/fantasy?do=%s.%s.%s">%s</a>' % (HOST, r["what"], r["id"], repr(float(r["amount"])).removesuffix(".0"), line))
    return out


def outcome(came: list[Board]) -> str:
    """What came of the auctions just closed, in words; "" when there were none of ours."""
    got = ["%s for %s" % (r["name"], _money(r["amount"])) for r in came if r["got"]]
    lost = ["%s went to %s for %s." % (r["name"], r["who"], _money(r["amount"])) if r["who"] else "You did not get %s." % r["name"] for r in came if not r["got"]]
    return " ".join([*(["You got %s." % _and(got)] if got else []), *lost])


def tell(post: Post | None = None, bonuses: int = 0, came: Sequence[Board] = ()) -> None:
    """Send the message of the board just made, whether or not it was copied, with the `bonuses` of the day left to claim and a link that opens the game when there is something to do there. A look (LFG_TRIGGER=look), minutes after the evening's message, speaks only when it asks for what the board before did not. What `came` of the auctions (act.results) is said first, by whichever run learns it."""
    now, board = datetime.now(timezone.utc), json.loads(board_path().read_text(encoding="utf-8"))
    if os.environ.get("LFG_TRIGGER") == "look" and (before := board_before()) and asks(board) <= asks(before) and not came:
        print("  (nothing new to do)")
        return
    text = message(board, now, _login_ends(now), _last_copy(), bonuses)
    text = "\n".join(filter(None, [outcome(list(came)), text]))
    text += "\nOpen the app: " + APP if text and (asks(board) or bonuses) else ""
    say(text, post or partial(_post, links=linked(text, board)))


def _selftest_message() -> None:
    """Every text, on boards made by hand: silence, the close, the lock, pages not read, a failed run."""
    def at(text: str) -> datetime:
        return datetime.fromisoformat(text).replace(tzinfo=MADRID)

    def lines(*text: str) -> str:
        return "\n".join(text)

    def bid(name: str, amount: float, win: float, gain: float | None, placed: float = 0.0, placed_win: float | None = None, settled: bool = False, value: float = 0.0, value_win: float = 0.0, at_value: bool = False) -> Board:
        return dict(what="bid", name=name, amount=amount, value=value, value_win=value_win, until="2026-12-22T21:24Z", win=win, gain=gain, placed=placed, placed_win=placed_win, settled=settled, at_value=at_value, plan=True)

    def sale(name: str, amount: float, gain: float | None, until: str = "2026-12-22T21:24Z", pays: bool = False) -> Board:
        return dict(what="sell", name=name, amount=amount, until=until, gain=gain, plan=True, pays=pays)

    best = [*"ABCDEFGHI", "Andrés Castrín", "Dean Huijsen"]

    squad = [dict(name=n, pos=p, next=4.0, xi=n != "Martín Satriano") for n, p in zip([*best, "Martín Satriano"], ["POR", *["DEF"] * 2, *["MED"] * 4, *["DEL"] * 2, *["DEF"] * 2, "DEL"])]

    def board(**but: Any) -> Board:
        """Nothing to do, 12.8M, the best eleven set, tonight's close far before the lock."""
        return {"generated_at": "2026-08-01T09:00Z", "close": "2026-12-22T21:24Z", "lock": "2027-01-02T13:00Z", "jornada": 18, "unread": [], "sources": [], "cash": 12.8e6, "do": [],
                "lineup": {"set": best, "points": 40.0}, "squad": squad, **but}

    sales = [sale("Dean Huijsen", 71.99e6, 3.87), sale("Ville Koski", 32.08e6, 7.21)]
    bids = [bid("Pedri", 98510000, 0.879, 28.13, value=89346458.0, value_win=0.41), bid("Rüdiger", 16200000, 0.903, 6.45, value=16900000.0, value_win=0.95), bid("Moncayola", 3650000, 0.998, 1.42, value=3642259.0, value_win=0.996, at_value=True)]
    night = at("2026-12-22 21:47")
    assert message(board(do=[*sales, *bids]), night) == lines(
        "5 to do before 22:24 (points lost if skipped)",
        "Accept 72.0M Dean Huijsen (3.9)",
        "Accept 32.1M Ville Koski (7.2)",
        "Bid 98.510.000 Pedri (28, wins 88%, at his value 41%)",
        "Bid 16.200.000 Rüdiger (6.5, wins 90%)",
        "Bid his value, 3.64M, Moncayola (1.4, wins 100%)",
        "Cash 12.8M, -1.5M if every bid wins; 0 or more by Sat 2 Jan 14:00"), "the whole plan, and the debt that winning everything leaves; the amount to type only where his value, which the app proposes, wins less or costs more"
    assert message(board(do=[sales[0], bids[1]]), night).endswith("\nCash 12.8M, 68.6M if every bid wins"), "no debt, no word of the lock"
    assert message(board(do=[sale("Ville Koski", 32.08e6, None), bids[0]]), night).splitlines()[1] == "Accept 32.1M Ville Koski (needed for the bids)", "a sale the bids need has no points"
    assert message(board(cash=-40e6, do=[sale("Ville Koski", 32.08e6, None)]), night) == lines(
        "1 to do before 22:24 (points lost if skipped)",
        "Accept 32.1M Ville Koski (pays the debt)",
        "Cash -40.0M, -7.9M after the sales; 0 or more by Sat 2 Jan 14:00")

    stand = [bid("Pedri", 98510000, 0.879, 28.13, 98510000, 0.879, True), bid("Rüdiger", 16200000, 0.903, 6.45, 16.05e6, 0.896, True)]
    assert message(board(cash=112e6, do=stand), night) == lines(
        "Nothing more to do before 22:24.",
        "Placed: Pedri 98.51M, Rüdiger 16.05M",
        "Cash 112.0M, -2.6M if every bid wins; 0 or more by Sat 2 Jan 14:00"), "a settled bid is not asked for, and counts at what was bid"
    low = bid("Pedri", 98510000, 0.879, 28.13, 90e6, 0.61)
    off = dict(what="withdraw", name="C. Soler", amount=41.93e6, gain=None, until="2026-12-22T21:24Z")
    assert message(board(cash=116.8e6, do=[low, stand[1], off]), night) == lines(
        "2 to do before 22:24 (points lost if skipped)",
        "Withdraw the bid of 41.9M C. Soler (needed for the bids)",
        "Raise to 98.510.000 Pedri (28, wins 88%, yours 61%)",
        "Placed: Rüdiger 16.05M",
        "Cash 116.8M, 2.2M if every bid wins"), "what takes money back comes before the bids, a raise counts at the new amount"
    assert message(board(do=[bid("Risco", 710000, 1.0, -0.04, value=720000.0, value_win=1.0), dict(off, gain=4.2)]), night).splitlines()[1:3] == ["Withdraw the bid of 41.9M C. Soler (4.2)", "Bid 710.000 Risco (0.0, wins 100%)"], "never minus zero"
    assert "Raise to 98.510.000" in message(board(do=[dict(stand[0], settled=False)]), night), "whether a bid stands is the board's to say, not the chances'"

    nothing = "Nothing to do before 22:24.\nCash 12.8M"
    assert message(board(), night) == nothing, "always a message near the close"
    assert asks(board(do=[dict(bids[0], settled=True), bids[1]])) == {("bid", "Rüdiger", 16200000)} <= asks(board(do=bids)) and not asks(board(do=[bid("Pedri", 99e6, 0.9, 28.0)])) <= asks(board(do=bids)), "a bid done is not asked for; one that must be dearer is new"
    assert outcome([dict(name="Bryan", got=True, who="me", amount=8.39e6), dict(name="Pedri", got=True, who="me", amount=1e8), dict(name="Ciss", got=False, who="Albert", amount=14.6e6), dict(name="Gil", got=False, who="", amount=0.0)]) == "You got Bryan for 8.4M and Pedri for 100.0M. Ciss went to Albert for 14.6M. You did not get Gil."
    assert outcome([]) == ""
    assert "wins 90%, 2 other bids" in _todo(dict(bids[1], others=2), True) and "other" not in _todo(dict(bids[1], others=0), True)
    moves = board(do=[dict(sales[0], id="7"), dict(bids[1], id="8")])
    got = linked(message(moves, night), moves)
    assert '<a href="https://notes.lemonworlds.com/fantasy?do=sell.7.71990000">Accept 72.0M Dean Huijsen (3.9)</a>' in got and 'do=bid.8.16200000">Bid 16.200.000 Rüdiger' in got and got.count("<a ") == 2, got
    assert message(board(), night, bonuses=2) == nothing + "\nDaily bonus: 2 left to claim in the app." and message(board(), at("2026-12-22 10:03"), bonuses=2) == "", "said with the rest, never alone"
    assert message(board(), at("2026-12-22 19:24")) == nothing and message(board(), at("2026-12-22 19:23:59")) == "", "from LEAD before, to the second"
    assert message(board(cash=-5e6, do=sales, lineup={"set": best[:9]}), at("2026-12-22 10:03")) == "", "in debt with closes left before the lock: silence"
    assert message(board(), at("2026-12-22 22:24")) == "", "a close that has come is not announced; the next is a day away"
    assert message(board(do=sales), at("2026-12-23 21:47")) == nothing, "on a board of yesterday, tonight's close and no lapsed offer"
    assert message(board(cash=20000.0), night).endswith("Cash 0.02M") and message(board(cash=0.0), night).endswith("Cash 0.0M")

    late = dict(close="2027-01-02T21:24Z", lock="2027-01-02T13:00Z")
    legal = "Jornada 18 locks Sat 2 Jan 14:00. Cash 3.2M, eleven set."
    assert message(board(**late, cash=3.2e6), at("2027-01-02 11:00")) == legal + "\nNothing to do.", "always a message near the lock"
    assert message(board(**late, cash=3.2e6), at("2027-01-02 10:59")) == "" == message(board(**late, cash=3.2e6), at("2027-01-01 22:37")), "earlier only at risk"
    ten = {"set": [*best[:-2], "Martín Satriano"], "formation": "4-4-2", "set_formation": "2-4-3"}
    swaps = [dict(what="field", name="Dean Huijsen", out="Martín Satriano", until=late["lock"]), dict(what="field", name="Andrés Castrín", out=None, until=late["lock"])]
    assert message(board(**late, cash=3.2e6, do=swaps[:1], lineup={**ten, "set": [*best[:-1], "Martín Satriano"], "points": 45.26}), at("2027-01-02 11:01")) == legal[:-1] + ", 1.3 more points with:\nFormation 4-4-2.\nField Dean Huijsen for Martín Satriano.", "a legal eleven that is not the best: what the best adds, and its formation when it is another"
    koski, other = sale("Ville Koski", 32.08e6, None, late["close"], True), sale("Dean Huijsen", 72e6, 3.0, late["close"])
    for now in ("2027-01-01 22:37", "2027-01-02 10:03", "2027-01-02 11:01"):
        assert message(board(**late, cash=-5e6, do=[other, koski, *swaps], lineup=ten), at(now)) == lines(
        "Jornada 18 scores 0 as it stands. It locks Sat 2 Jan 14:00.",
        "Cash is -5.0M: accept 32.1M for Ville Koski.",
        "Only 10 of 11 set.",
        "Formation 4-4-2.",
        "Field Dean Huijsen for Martín Satriano.",
        "Field Andrés Castrín."), "no close left before the lock: whatever the hour, and only the sale that pays"
    assert message(board(**late, lineup=ten), at("2027-01-02 10:03")).splitlines()[1] == "Only 10 of 11 set.", "no word of cash that is not owed"
    assert message(board(**late, cash=-5e6), at("2027-01-02 10:03")).splitlines()[1:] == ["Cash is -5.0M and the offers do not cover it."]
    assert message(board(**late, cash=-5e6, do=[bids[0], koski, *swaps]), at("2027-01-02 14:00")) == "", "a lock that has come is past, and the close is far"
    after = message(board(**late, cash=-5e6, do=[koski, *swaps, dict(bids[0], until="2027-01-02T21:24Z")]), at("2027-01-02 21:47"))
    assert message(board(generated_at="2027-05-31T19:45Z", close="2027-05-31T20:24Z", lock="2027-05-30T19:00Z", cash=-5e6, do=bids, unread=["the market"]), at("2027-05-31 21:46")) == "", "the season is over"
    assert after.splitlines()[-1] == "Cash -5.0M, -71.4M if every bid wins" and "14:00" not in after, "a lock already past is not named"
    soon = board(close="2026-08-21T20:24Z", lock="2026-08-21T20:30Z", lineup=ten)
    assert message(soon, at("2026-08-21 21:47")) == nothing + "\nOnly 10 of 11 set.", "a close just before the lock: men missing are said too"

    assert message(board(cash=-5e6), night) == lines("Nothing to do before 22:24.", "Cash -5.0M; 0 or more by Sat 2 Jan 14:00"), "a debt with nothing to do about it tonight"
    assert message(board(unread=["the market"], do=bids), night) == "Could not read the market in the app: no advice from old data. Look in the app before 22:24."
    assert message(board(unread=["the market"]), at("2026-12-22 10:03")) == "", "nothing is urgent yet"
    assert message(board(**late, unread=["your squad", "your offers"]), at("2027-01-01 22:37")) == \
        "Could not read your squad and your offers in the app: no advice from old data. Look in the app before Sat 2 Jan 14:00.", "the round may score 0: said while it can be mended"

    stale = [dict(src=x, status=y) for x, y in (("team", "stale"), ("points", "ok"), ("api_teams", "stale"))]
    assert message(board(sources=stale), night) == "Careful: the line-ups look old or wrong, so this may be wrong too.\n" + nothing, "old news is said before the advice that rests on it"
    assert message(board(sources=stale), at("2026-12-22 10:03")) == ""
    assert "read your cash, the market and your squad in" in message(board(unread=["your cash", "the market", "your squad"]), night)
    dying, dead, mid = at("2026-12-23 08:20"), at("2026-12-22 20:16"), at("2026-12-22 10:03")
    said = "The app login is not being renewed and ends Wed 23 Dec 08:20: log in again on the box (README, Where it runs)."
    assert message(board(), night, dying) == said + "\n" + nothing, "the advice still holds"
    assert message(board(), mid, dying) == said and message(board(), at("2026-12-23 10:03"), dead) == "", "said ahead at any hour, afterwards with the evening's message"
    assert message(board(unread=["the market"]), night, dead) == "The app login ended Tue 22 Dec 20:16: log in again on the box (README, Where it runs).\n" + \
        "Could not read the market in the app: no advice from old data. Look in the app before 22:24."
    assert message(board(), night, None, at("2026-12-21 21:46")) == nothing + "\nThe data was last copied to GitHub Mon 21 Dec 21:46."
    assert message(board(), night, None, at("2026-12-21 22:36")) == nothing and message(board(), mid, None, at("2026-12-01 22:36")) == "", "a day without a copy, said once a day"
    assert failure(board(), at("2026-12-22 21:49"), at("2026-12-22 21:45")) == "The 21:45 run failed: no advice from it. Look in the app before 22:24."
    assert failure(board(**late), at("2027-01-02 11:03"), at("2027-01-02 11:00")).endswith("Look in the app before Sat 2 Jan 14:00.")
    assert failure(None, night, at("2026-12-22 21:45")) == "The 21:45 run failed: no advice from it. Look in the app."

    lock = board(**late)
    assert [due(lock, at("2027-01-02 " + t), at("2027-01-02 10:03")) for t in ("10:59", "11:00", "13:59", "14:00")] == [False, True, True, False]
    assert not due(lock, at("2027-01-02 11:02"), at("2027-01-02 11:00")), "one run a lock, even one that failed"
    assert due(lock, at("2027-01-02 13:00"), None), "none since the box started"


def _selftest_say(tmp: Path) -> None:
    """What is sent and to whom, on a server of the test's own; when nothing is; and that a message not sent fails."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from unittest import mock
    seen: list[tuple[str, str | None, Any]] = []
    reply: list[Any] = [200, b'{"sent": true}']
    waits: list[float] = []

    class Site(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            seen.append((self.path, self.headers["Host"], json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(reply[0])
            self.end_headers()
            self.wfile.write(reply[1])

        def log_message(self, *_: Any) -> None:
            pass

    def fails(act: Callable[[], None]) -> bool:
        try:
            act()
        except SystemExit as e:
            return str(e).startswith("message not sent")
        return False

    site = HTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    url = "http://127.0.0.1:%d/api/fantasy-notify" % site.server_port

    def post(text: str) -> str:
        return _post(text, url)
    with mock.patch.dict(os.environ):
        for k in ("LFG_NOTIFY", "LFG_NO_PUBLISH"):
            os.environ.pop(k, None)
        say("hi", post)
        assert not seen, "not asked to: silence"
        os.environ["LFG_NOTIFY"] = "1"
        say("", post)
        assert not seen, "nothing to say"
        say("ñ\nb", post)
        assert seen == [("/api/fantasy-notify", HOST, {"text": "ñ\nb", "html": ""})]
        for answer in ([502, b'{"sent": false}'], [200, b'{"sent": false}'], [200, b"<html>"], [404, b""]):
            reply[:] = answer
            seen.clear()
            assert fails(lambda: say("hi", post, waits.append)) and len(seen) == TRIES, "a message not sent is tried again, and fails: %r" % answer
        reply[:] = [502, b'{"sent": false}']

        def mended(_seconds: float) -> None:
            reply[:] = [200, b'{"sent": true}']
        seen.clear()
        say("hi", post, mended)
        assert len(seen) == 2, "sent once it can be, and no more"

        def slow(_text: str) -> str:
            seen.append(("", None, None))
            raise TimeoutError("slow")
        assert fails(lambda: say("hi", slow, waits.append)) and len(seen) == 3, "one that may have gone is not sent twice"
        os.environ["FF_ROOT"] = str(tmp / "data")
        assert last_board() is None
        (tmp / "reports").mkdir()
        board_path().write_text("{}")
        assert last_board() is None, "a board of another shape gives no deadline"
        soon = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        board_path().write_text(json.dumps({"generated_at": "1999-12-31T21:00Z", "close": soon, "lock": "2000-01-01T00:00Z", "unread": [], "sources": [], "cash": 1e6, "do": [], "lineup": {"set": []}}))
        seen.clear()
        tell(post)
        assert len(seen) == 1 and "Nothing to do" in seen[0][2]["text"], "the message of the board as it is on disk"
        os.environ["LFG_PUBLISH_DEST"] = str(tmp / "page")
        os.environ["LFG_NO_PUBLISH"] = "1"
        tell(post)
        main()
        assert len(seen) == 1 and not (tmp / "page").exists(), "LFG_NO_PUBLISH=1 sends and copies nothing"
        del os.environ["LFG_NO_PUBLISH"]
        main()
        assert [(p.name, p.read_text()) for p in (tmp / "page").iterdir()] == [("decisions.json", board_path().read_text())], "the page gets the board of this run's data, whole"
        site.shutdown()
        site.server_close()
        assert fails(lambda: say("hi", post, waits.append)), "no site"


def _selftest() -> None:
    import tempfile
    _selftest_message()
    with tempfile.TemporaryDirectory() as tmp:
        _selftest_say(Path(tmp))
    print("publish self-test OK")


if __name__ == "__main__":
    _selftest()
