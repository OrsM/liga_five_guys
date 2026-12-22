"""The publish stage: the board to the phone's page (~/.local/bin/lfg-publish), and the one message of the service (LFG_NOTIFY=1): what is
still open before the next deadline. LFG_NO_PUBLISH=1 sends nothing. A message never fails a run. Standard library only, so that
`/usr/bin/python3 src/publish.py due` (exit 0 when a lock is near and no run was started for it) and `... failed` (tell that lfg.service failed)
work when the environment does not."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.request
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo


__all__ = ["due", "failure", "main", "message", "notify"]

PUBLISH = Path.home() / ".local/bin/lfg-publish"
ACCESS_ENV = Path.home() / ".config/lemonworlds-capture.env"
MADRID = ZoneInfo("Europe/Madrid")
LEAD = timedelta(hours=3)  # how long before a deadline the message is always sent
ELEVEN = 11

Post = Callable[[str, dict[str, str], bytes | None], str]
Board = dict[str, Any]


def _access(env: Path) -> dict[str, str]:
    """Headers for the notes host: Access's service token (KEY=VALUE file)."""
    got = {}
    if env.is_file():
        for line in env.read_text(encoding="utf-8").splitlines():
            k, eq, v = line.strip().partition("=")
            if eq and not k.startswith("#"):
                got[k] = v.strip().strip("'\"")
    return {"CF-Access-Client-Id": got.get("CF_ACCESS_CLIENT_ID", ""),
            "CF-Access-Client-Secret": got.get("CF_ACCESS_CLIENT_SECRET", ""),
            # Cloudflare refuses Python's own User-Agent (error 1010: 403 before Access)
            "User-Agent": "liga_five_guys/lfg-run"}


def _post(url: str, headers: dict[str, str], body: bytes | None) -> str:
    req = urllib.request.Request(url, data=body if body is not None else b"", headers=headers,
                                 method="POST")
    with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310 -- a fixed https host
        return str(r.read().decode("utf-8", "replace"))


def notify(text: str, env: Path = ACCESS_ENV, post: Post = _post) -> bool:
    """Send text; True only on {"sent": true}."""
    if os.environ.get("LFG_NO_PUBLISH") == "1":
        print("  (no message: LFG_NO_PUBLISH=1)")
        return False
    host = os.environ.get("LFG_NOTES_HOST", "notes.lemonworlds.com")
    headers = {**_access(env), "Content-Type": "application/json"}
    try:
        answer = post("https://%s/api/fantasy-notify" % host, headers, json.dumps({"text": text}).encode())
        sent = json.loads(answer).get("sent") is True
    except (OSError, ValueError, AttributeError) as e:
        print("  notify failed: %s (the report is still live, just no message)" % e)
        return False
    print("  message sent" if sent else "  notify failed: %s" % answer[:200])
    return sent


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


def _percent(chance: float) -> int:
    return round(100 * chance)


def _todo(row: Board, bids: bool) -> str:
    """One thing to do, with the points lost without it; a sale the plan is not allowed without pays for its `bids`, or a debt."""
    if row["what"] == "withdraw":
        return "Withdraw %.2fM %s" % (row["amount"] / 1e6, row["name"])
    lost = ("pays for the bids" if bids else "pays the debt") if row["gain"] is None else ("%.0f" if abs(row["gain"]) >= 9.95 else "%.1f") % row["gain"]
    if row["what"] == "sell":
        return "Accept %s %s (%s)" % (_money(row["amount"]), row["name"], lost)
    yours = ", yours %d%%" % _percent(row["placed_win"]) if row["placed"] else ""
    return "%s %.2fM %s (%s, wins %d%%%s)" % ("Raise to" if row["placed"] else "Bid", row["amount"] / 1e6, row["name"], lost, _percent(row["win"]), yours)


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
    """What the round needs before the lock: no debt, and the best eleven."""
    when, cash = _day(_at(board["lock"])), board["cash"]
    swaps = ["Field %s%s." % (r["name"], " for " + r["out"] if r["out"] else "") for r in _open(board, "field", now)]
    if _scores(board):
        return ["Jornada %d locks %s. Cash %s, eleven set." % (board["jornada"], when, _money(cash)), *(swaps or ["Nothing to do."])]
    sales = _open(board, "sell", now)
    after = cash + sum(r["amount"] for r in sales)
    pay = ": accept " + ", ".join("%s for %s" % (_money(r["amount"]), r["name"]) for r in sales) if sales else ""
    debt = ["Cash is %s%s%s." % (_money(cash), pay, "" if after >= 0 else "; that leaves " + _money(after) if sales else " and no offer covers it")]
    return ["Jornada %d scores 0 as it stands. It locks %s." % (board["jornada"], when), *(debt if cash < 0 else []), *_short(board), *swaps]


def message(board: Board, now: datetime) -> str:
    """What is still open before the next deadline, the close of the market or the lock, whichever is first; "" is silence. Within LEAD of it there is
    always a message, even with nothing to do. Earlier only when no close is left before the lock and the round would score 0, or may
    (pages of the app not read: then no advice is given, only that)."""
    when, lock = _deadline(board, now)
    if when - now > LEAD and not (lock and (board["unread"] or not _scores(board))):
        return ""
    if board["unread"]:
        return "Could not read %s in the app: no advice from old data. Look in the app before %s." % (", ".join(board["unread"]), _before(board, now))
    both = timedelta(0) < _at(board["lock"]) - now <= LEAD
    return "\n".join(_at_lock(board, now) if lock else _at_close(board, now) + (_short(board) if both else []))


def due(board: Board, now: datetime, started: datetime | None) -> bool:
    """Whether the lock is within LEAD and the last run of the service was `started` before that: one run a lock, whatever comes of it."""
    lock = _at(board["lock"])
    return lock - LEAD <= now < lock and (started is None or started < lock - LEAD)


def failure(board: Board | None, now: datetime, started: datetime) -> str:
    """The message of a run that failed; `board` is the last one made, if any."""
    look = "Look in the app before %s." % _before(board, now) if board else "Look in the app."
    return "The %s run failed: no advice from it. %s" % (started.astimezone(MADRID).strftime("%H:%M"), look)


def _board_path() -> Path:
    """The board that corestage writes."""
    return Path(os.environ.get("FF_ROOT") or Path(__file__).resolve().parents[1] / "data").parent / "reports/decisions.json"


def _last_board() -> Board | None:
    """The last board made, None when there is none that gives its deadlines."""
    try:
        got = json.loads(_board_path().read_text(encoding="utf-8"))
        return got if {"close", "lock"} <= got.keys() else None
    except (OSError, ValueError, AttributeError):
        return None


def _last_start() -> datetime | None:
    """When lfg.service was last started, None if not since the box did."""
    got = subprocess.run(["systemctl", "--user", "show", "lfg.service", "-p", "ExecMainStartTimestamp", "--value", "--timestamp=unix"],
                         capture_output=True, text=True, check=False).stdout.strip()
    return datetime.fromtimestamp(int(got[1:]), timezone.utc) if got.startswith("@") and got != "@0" else None


def _say(text: str, post: Post) -> int:
    """Send text when this run is asked to (LFG_NOTIFY=1) and there is one: how many were sent."""
    return int(notify(text, post=post)) if text and os.environ.get("LFG_NOTIFY") == "1" else 0


def _copy() -> None:
    if subprocess.run([str(PUBLISH)], check=False).returncode != 0:
        raise SystemExit("publish failed: the report is still in the repo")


def main(copy: Callable[[], None] = _copy, post: Post = _post) -> dict[str, int]:
    """Publish the board, then send its message, whether or not the copy worked."""
    if os.environ.get("LFG_NO_PUBLISH") == "1":
        print("  (skipped: LFG_NO_PUBLISH=1)")
        return {"published": 0}
    try:
        copy()
    finally:
        sent = _say(message(json.loads(_board_path().read_text(encoding="utf-8")), datetime.now(timezone.utc)), post)
    return {"published": 1, "messages": sent}


def _failed(post: Post = _post) -> None:
    """Tell that the service's run failed."""
    now = datetime.now(timezone.utc)
    _say(failure(_last_board(), now, _last_start() or now), post)


def _selftest_message() -> None:
    """Every text, on boards made by hand: silence, the close, the lock, pages not read, a failed run."""
    def at(text: str) -> datetime:
        return datetime.fromisoformat(text).replace(tzinfo=MADRID)

    def lines(*text: str) -> str:
        return "\n".join(text)

    def bid(name: str, amount: float, win: float, gain: float | None, placed: float = 0.0, placed_win: float | None = None, settled: bool = False) -> Board:
        return dict(what="bid", name=name, amount=amount, until="2026-12-22T21:24Z", win=win, gain=gain, placed=placed, placed_win=placed_win, settled=settled, plan=True)

    def sale(name: str, amount: float, gain: float | None, until: str = "2026-12-22T21:24Z") -> Board:
        return dict(what="sell", name=name, amount=amount, until=until, gain=gain, plan=True)

    best = [*"ABCDEFGHI", "Andrés Castrín", "Dean Huijsen"]

    def board(**but: Any) -> Board:
        """Nothing to do, 12.8M, the best eleven set, tonight's close far before the lock."""
        return {"close": "2026-12-22T21:24Z", "lock": "2027-01-02T13:00Z", "jornada": 18, "unread": [], "cash": 12.8e6, "do": [],
                "lineup": {"set": best}, **but}

    sales = [sale("Dean Huijsen", 71.99e6, 3.87), sale("Ville Koski", 32.08e6, 7.21)]
    bids = [bid("Pedro González López", 98510000, 0.879, 28.13), bid("Antonio Rüdiger", 16200000, 0.903, 6.45), bid("Jon Moncayola", 3650000, 0.998, 1.42)]
    night = at("2026-12-22 21:47")
    assert message(board(do=[*sales, *bids]), night) == lines(
        "5 to do before 22:24 (points lost if skipped)",
        "Accept 72.0M Dean Huijsen (3.9)",
        "Accept 32.1M Ville Koski (7.2)",
        "Bid 98.51M Pedro González López (28, wins 88%)",
        "Bid 16.20M Antonio Rüdiger (6.5, wins 90%)",
        "Bid 3.65M Jon Moncayola (1.4, wins 100%)",
        "Cash 12.8M, -1.5M if every bid wins; 0 or more by Sat 2 Jan 14:00"), "the whole plan, and the debt that winning everything leaves"
    assert message(board(do=[sales[0], bids[1]]), night).endswith("\nCash 12.8M, 68.6M if every bid wins"), "no debt, no word of the lock"
    assert message(board(do=[sale("Ville Koski", 32.08e6, None), bids[0]]), night).splitlines()[1] == "Accept 32.1M Ville Koski (pays for the bids)", "a sale the bids need has no points"
    assert message(board(cash=-40e6, do=[sale("Ville Koski", 32.08e6, None)]), night) == lines(
        "1 to do before 22:24 (points lost if skipped)",
        "Accept 32.1M Ville Koski (pays the debt)",
        "Cash -40.0M, -7.9M after the sales; 0 or more by Sat 2 Jan 14:00")

    stand = [bid("Pedro González López", 98510000, 0.879, 28.13, 98510000, 0.879, True), bid("Antonio Rüdiger", 16200000, 0.903, 6.45, 16.05e6, 0.896, True)]
    assert message(board(cash=112e6, do=stand), night) == lines(
        "Nothing more to do before 22:24.",
        "Placed: Pedro González López 98.51M, Antonio Rüdiger 16.05M",
        "Cash 112.0M, -2.6M if every bid wins; 0 or more by Sat 2 Jan 14:00"), "a settled bid is not asked for, and counts at what was bid"
    low = bid("Pedro González López", 98510000, 0.879, 28.13, 90e6, 0.61)
    off = dict(what="withdraw", name="Carlos Soler", amount=41.93e6, until="2026-12-22T21:24Z")
    assert message(board(cash=116.8e6, do=[low, stand[1], off]), night) == lines(
        "2 to do before 22:24 (points lost if skipped)",
        "Withdraw 41.93M Carlos Soler",
        "Raise to 98.51M Pedro González López (28, wins 88%, yours 61%)",
        "Placed: Antonio Rüdiger 16.05M",
        "Cash 116.8M, 2.2M if every bid wins"), "what takes money back comes before the bids, a raise counts at the new amount"
    assert "Raise to 98.51M" in message(board(do=[dict(stand[0], settled=False)]), night), "whether a bid stands is the board's to say, not the chances'"

    nothing = "Nothing to do before 22:24.\nCash 12.8M"
    assert message(board(), night) == nothing, "always a message near the close"
    assert message(board(), at("2026-12-22 19:24")) == nothing and message(board(), at("2026-12-22 19:23:59")) == "", "from LEAD before, to the second"
    assert message(board(cash=-5e6, do=sales, lineup={"set": best[:9]}), at("2026-12-22 10:03")) == "", "in debt with closes left before the lock: silence"
    assert message(board(), at("2026-12-22 22:24")) == "", "a close that has come is not announced; the next is a day away"
    assert message(board(do=sales), at("2026-12-23 21:47")) == nothing, "on a board of yesterday, tonight's close and no lapsed offer"
    assert message(board(cash=20000.0), night).endswith("Cash 0.02M") and message(board(cash=0.0), night).endswith("Cash 0.0M")

    late = dict(close="2027-01-02T21:24Z", lock="2027-01-02T13:00Z")
    legal = "Jornada 18 locks Sat 2 Jan 14:00. Cash 3.2M, eleven set."
    assert message(board(**late, cash=3.2e6), at("2027-01-02 11:00")) == legal + "\nNothing to do.", "always a message near the lock"
    assert message(board(**late, cash=3.2e6), at("2027-01-02 10:59")) == "" == message(board(**late, cash=3.2e6), at("2027-01-01 22:37")), "earlier only at risk"
    ten = {"set": [*best[:-2], "Martín Satriano"]}
    swaps = [dict(what="field", name="Dean Huijsen", out="Martín Satriano", until=late["lock"]), dict(what="field", name="Andrés Castrín", out=None, until=late["lock"])]
    assert message(board(**late, cash=3.2e6, do=swaps[:1]), at("2027-01-02 11:01")) == legal + "\nField Dean Huijsen for Martín Satriano.", "a legal eleven that is not the best"
    koski = sale("Ville Koski", 32.08e6, None, "2027-01-02T21:24Z")
    for now in ("2027-01-01 22:37", "2027-01-02 10:03", "2027-01-02 11:01"):
        assert message(board(**late, cash=-5e6, do=[koski, *swaps], lineup=ten), at(now)) == lines(
        "Jornada 18 scores 0 as it stands. It locks Sat 2 Jan 14:00.",
        "Cash is -5.0M: accept 32.1M for Ville Koski.",
        "Only 10 of 11 set.",
        "Field Dean Huijsen for Martín Satriano.",
        "Field Andrés Castrín."), "no close left before the lock: whatever the hour"
    assert message(board(**late, lineup=ten), at("2027-01-02 10:03")).splitlines()[1] == "Only 10 of 11 set.", "no word of cash that is not owed"
    assert message(board(**late, cash=-5e6), at("2027-01-02 10:03")).splitlines()[1:] == ["Cash is -5.0M and no offer covers it."]
    assert message(board(**late, cash=-40e6, do=[koski]), at("2027-01-02 10:03")).splitlines()[1:] == ["Cash is -40.0M: accept 32.1M for Ville Koski; that leaves -7.9M."]
    assert message(board(**late, cash=-5e6, do=[bids[0], koski, *swaps]), at("2027-01-02 14:00")) == "", "a lock that has come is past, and the close is far"
    after = message(board(**late, cash=-5e6, do=[koski, *swaps, dict(bids[0], until="2027-01-02T21:24Z")]), at("2027-01-02 21:47"))
    assert after.splitlines()[-1] == "Cash -5.0M, -71.4M if every bid wins" and "14:00" not in after, "a lock already past is not named"
    soon = board(close="2026-08-21T20:24Z", lock="2026-08-21T20:30Z", lineup=ten)
    assert message(soon, at("2026-08-21 21:47")) == nothing + "\nOnly 10 of 11 set.", "a close just before the lock: men missing are said too"

    assert message(board(unread=["api_market"], do=bids), night) == "Could not read api_market in the app: no advice from old data. Look in the app before 22:24."
    assert message(board(unread=["api_market"]), at("2026-12-22 10:03")) == "", "nothing is urgent yet"
    assert message(board(**late, unread=["api_teams", "api_offer"]), at("2027-01-01 22:37")) == \
        "Could not read api_teams, api_offer in the app: no advice from old data. Look in the app before Sat 2 Jan 14:00.", "the round may score 0: said while it can be mended"

    assert failure(board(), at("2026-12-22 21:49"), at("2026-12-22 21:45")) == "The 21:45 run failed: no advice from it. Look in the app before 22:24."
    assert failure(board(**late), at("2027-01-02 11:03"), at("2027-01-02 11:00")).endswith("Look in the app before Sat 2 Jan 14:00.")
    assert failure(None, night, at("2026-12-22 21:45")) == "The 21:45 run failed: no advice from it. Look in the app."

    lock = board(**late)
    assert [due(lock, at("2027-01-02 " + t), at("2027-01-02 10:03")) for t in ("10:59", "11:00", "13:59", "14:00")] == [False, True, True, False]
    assert not due(lock, at("2027-01-02 11:02"), at("2027-01-02 11:00")), "one run a lock, even one that failed"
    assert due(lock, at("2027-01-02 13:00"), None), "none since the box started"


def _selftest() -> None:
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        env = Path(tmp) / "a.env"
        env.write_text("# a comment\nCF_ACCESS_CLIENT_ID='abc'\nCF_ACCESS_CLIENT_SECRET=\"xyz\"\nOTHER=1\n")
        assert _access(env) == {"CF-Access-Client-Id": "abc", "CF-Access-Client-Secret": "xyz",
                                "User-Agent": "liga_five_guys/lfg-run"}, "Python's own User-Agent is refused"
        assert _access(Path(tmp) / "none")["CF-Access-Client-Id"] == ""
        seen: list[tuple[str, dict[str, str], bytes | None]] = []

        def answer(said: str) -> Callable[[str, dict[str, str], bytes | None], str]:
            def post(url: str, headers: dict[str, str], body: bytes | None) -> str:
                seen.append((url, headers, body))
                return said
            return post
        assert notify("hi", env, answer('{"sent": true}'))
        url, headers, body = seen[-1]
        assert url.endswith("/api/fantasy-notify") and headers["CF-Access-Client-Id"] == "abc"
        assert body is not None and json.loads(body) == {"text": "hi"}
        assert not notify("hi", env, answer('{"sent": false}')), "a 200 that did not send"
        assert not notify("hi", env, answer("<html>login</html>")), "Access's login page"

        def down(url: str, headers: dict[str, str], body: bytes | None) -> str:
            raise OSError("no route")
        assert not notify("hi", env, down), "a network failure is no message, never a crash"
        _selftest_main(Path(tmp), answer('{"sent": true}'), seen)
    _selftest_message()
    print("publish self-test OK")


def _selftest_main(tmp: Path, post: Post, seen: list[tuple[str, dict[str, str], bytes | None]]) -> None:
    """The message goes out whether the copy worked or not, once, and only when asked for."""
    saved = {k: os.environ.pop(k, None) for k in ("FF_ROOT", "LFG_NOTIFY", "LFG_NO_PUBLISH")}
    soon = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()

    def broken() -> None:
        raise SystemExit("publish failed")
    try:
        os.environ["FF_ROOT"] = str(tmp / "data")
        assert _last_board() is None
        (tmp / "reports").mkdir()
        _board_path().write_text("{}")
        assert _last_board() is None, "a board of another shape gives no deadline"
        _board_path().write_text(json.dumps({"close": soon, "lock": "2000-01-01T00:00Z", "unread": [], "cash": 1e6, "do": [], "lineup": {"set": []}}))
        seen.clear()
        assert main(lambda: None, post) == {"published": 1, "messages": 0} and not seen, "not asked to: silence"
        os.environ["LFG_NOTIFY"] = "1"
        assert main(lambda: None, post) == {"published": 1, "messages": 1} and len(seen) == 1
        try:
            main(broken, post)
            raise AssertionError("a failed copy fails the stage")
        except SystemExit as e:
            assert e.code == "publish failed"
        assert len(seen) == 2 and seen[0][2] == seen[1][2] and b"Nothing to do" in (seen[1][2] or b""), "the same message without the copy"
        _failed(post)
        assert b"run failed: no advice from it. Look in the app before" in (seen[2][2] or b"")
        os.environ["LFG_NO_PUBLISH"] = "1"
        assert main(broken, post) == {"published": 0} and len(seen) == 3
        _failed(post)
        assert len(seen) == 3, "LFG_NO_PUBLISH=1 sends nothing"
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v


if __name__ == "__main__":
    if sys.argv[1:] == ["due"]:
        last = _last_board()
        raise SystemExit(0 if last and due(last, datetime.now(timezone.utc), _last_start()) else 1)
    if sys.argv[1:] == ["failed"]:
        _failed()
    else:
        _selftest()
