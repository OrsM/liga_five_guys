"""The account in the app: what this tool does there. By itself it only lists your players for sale at their value and reads which daily bonuses are left.
A bid is placed, changed or withdrawn and an offer accepted only for a tap of the owner on the page or on a link of the message: `carry_out` does what one tap asked, if the board still advises it.

It reads the squad and the market from the app as they stand, never the store. The calls are the app's own
(fantasy-api.llt-services.com, as LaLigaApp makes them).

    python src/act.py ensure    # what lfg-list runs: the squad's unlisted players listed; one JSON line, none when there was nothing to do
    python src/act.py taps      # what lfg-act runs: the taps waiting in the page's folder, each done or refused, the answers put beside the board
"""
from __future__ import annotations

import json
import math
import sys
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any, NamedTuple

import publish
from ffcore.auth import API_BASE, TokenStore
from ffcore.laliga_api import API_ACTIVITY_URL, API_LEAGUES_URL, API_MARKET_URL, API_OFFER_URL, API_TEAMS_URL, parse_api_activity, parse_api_leagues, parse_api_market, parse_api_offer, parse_api_teams
from ingest import HEADERS, TIMEOUT

TEAM_SELLER, GAME_SELLER = "marketPlayerTeam", "marketPlayerLeague"

# One call to the app: (method, url, JSON body or None) to (status, JSON reply).
Call = Callable[[str, str, dict[str, Any] | None], tuple[int, Any]]

LEAGUE = "{base}/v1/competition/1/league/{league}"
SELL_URL = LEAGUE + "/market/sell?x-lang=es"
BID_URL = LEAGUE + "/market/{market}/bid?x-lang=es"
REBID_URL = LEAGUE + "/market/{market}/bid/{bid}?x-lang=es"
UNBID_URL = LEAGUE + "/market/{market}/bid/{bid}/cancel?x-lang=es"
LINEUP_URL = "{base}/v1/competition/1/teams/{team}/lineup?x-lang=es"
LINES = {"DEF": "defender", "MED": "midfield", "DEL": "striker"}
ACCEPT_URL = LEAGUE + "/market/{market}/offer/{offer}/accept?x-lang=es"
READS = 5  # the market shows a change some seconds late
LAG = timedelta(minutes=10)  # by when the league shows the sales of a close
KEPT = 30  # answers the page can still ask for
REWARDS_URL = "{base}/v1/competition/1/daily-reward?x-lang=es"
CLAIMED_URL = LEAGUE + "/team/{team}/check-daily-reward?x-lang=es"
ALL_CLAIMED = "050.01.04"
PLAYER_URL = "{base}/v1/competition/1/player/{player}/league/{league}?x-lang=es"
OK = (200, 201, 204)
ALREADY_LISTED = "030.01.52"


class App:
    """The app, as one request reads it and lists players in it: your league in it, and each call made through call."""

    def __init__(self, call: Call, base: str, league: str) -> None:
        self.call, self.base, self.league = call, base, league

    def url(self, template: str, **ids: Any) -> str:
        return template.format(base=self.base, league=self.league, **ids)

    def get(self, template: str, **ids: Any) -> Any:
        """A read, None unless the app answers it."""
        status, reply = self.call("GET", self.url(template, **ids), None)
        return reply if status == 200 else None

    def send(self, method: str, template: str, body: dict[str, Any] | None = None, **ids: Any) -> str | None:
        """A change, None if the app takes it, else what it said."""
        status, reply = self.call(method, self.url(template, **ids), body)
        return None if status in OK else "the app said %d: %s" % (status, json.dumps(reply)[:200])


def home(call: Call, base: str) -> tuple[str, str]:
    """Your league's id in the app and your team's in it."""
    status, leagues = call("GET", API_LEAGUES_URL.format(base=base), None)
    got = [(r["league_id"], r["team_id"]) for r in parse_api_leagues(json.dumps(leagues), "")] \
        if status == 200 else []
    if len(got) != 1:
        raise ValueError("the app's leagues: %s" % (status if status != 200 else "%d, not one" % len(got)))
    return got[0]


def race(app: App, team: str, now: datetime) -> dict[str, Any]:
    """The league as the page shows it: the `table` (name, points, place, value of the squad, whether it is yours), and `deals`, what each bought and sold since the close before last (id, name, who, what, amount, at), last first."""
    teams, news = app.get(API_TEAMS_URL), app.get(API_ACTIVITY_URL, n=0)
    if not isinstance(teams, list) or not isinstance(news, list):
        raise ValueError("the league could not be read")
    rows = parse_api_teams(json.dumps(teams), "")
    table = [r for r in rows if r["table"] == "api_standings"]
    who = {r["user_id"]: r for r in table}
    names = {r["player_id"]: r["player_name"] for r in [*rows, *parse_api_market(json.dumps(app.get(API_MARKET_URL) or []), "")] if r.get("player_id")}
    deals = [r for r in parse_api_activity(json.dumps(news), "") if r["kind"] in ("buy", "sell") and r["user_id"] in who and now - datetime.fromisoformat(r["at"]) < timedelta(hours=36)]
    for p in {r["player_id"] for r in deals} - names.keys():
        names[p] = ((app.get(PLAYER_URL, player=p) or {}).get("playerMaster") or {}).get("nickname") or "a player"
    return dict(table=[dict(name=r["manager"], points=int(r["team_points"] or 0), place=int(r["position"] or 0), value=float(r["team_value"] or 0), mine=r["team_id"] == team) for r in sorted(table, key=lambda r: int(r["position"] or 0))],
                deals=[dict(id=r["player_id"], name=names[r["player_id"]], who=who[r["user_id"]]["manager"], mine=who[r["user_id"]]["team_id"] == team, what=r["kind"], amount=float(r["amount"] or 0), at=r["at"]) for r in sorted(deals, key=lambda r: r["at"], reverse=True)])


def results(before: dict[str, Any] | None, deals: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]] | None:
    """What came of the auctions that closed since the board `before` was made: a man you got, or bid for and did not, with who paid what for him (nobody and 0 when the league does not say). None while it is too soon to
    tell: the league does not say yet who bought a man you bid for, and LAG has not gone by since the close."""
    if not before or not datetime.fromisoformat(before["generated_at"]) < (close := datetime.fromisoformat(before["close"])) <= now:
        return []
    sold = {d["id"]: d for d in deals if d["what"] == "buy" and abs(datetime.fromisoformat(d["at"]) - close) < timedelta(minutes=30)}
    lost = [dict(name=m["name"], got=False, who=sold.get(m["id"], {}).get("who", ""), amount=sold.get(m["id"], {}).get("amount", 0.0)) for m in before["buys"] if m["placed"] and not sold.get(m["id"], {}).get("mine")]
    if now - close < LAG and not all(r["who"] for r in lost):
        return None
    return [*(dict(name=d["name"], got=True, who=d["who"], amount=d["amount"]) for d in sold.values() if d["mine"]), *lost]


def bonuses_left(app: App, team: str) -> int:
    """How many of today's bonuses, each for an advert watched in the app, are still to be claimed there. This only reads: the claim is the owner's."""
    status, said = app.call("GET", app.url(CLAIMED_URL, team=team), None)
    if status == 400 and ALL_CLAIMED in json.dumps(said):
        return 0
    kinds = app.get(REWARDS_URL)
    if status != 200 or not kinds:
        raise ValueError("the daily bonus: the app said %d" % status)
    return max(0, next(int(k["dailyLimit"]) for k in kinds if k["leagueType"] == "private") - int(said["dailyRewardsRedeemed"]))


def list_player(app: App, player: dict[str, Any]) -> str | None:
    """A player of your squad (an api_teams row) put on the market at his value, or at the app's now if it has risen since
    the row (it refuses a price under it); None if he is on the market after it, else why the app refused. Offers on him
    are yours to take; a listed player still plays for you."""
    now = (app.get(PLAYER_URL, player=player["player_id"]) or {}).get("playerMaster") or {}
    why = app.send("POST", SELL_URL, {"playerId": int(player["player_team_id"]),
                                      "salePrice": int(round(max(float(player["market_value"] or 0), now.get("marketValue") or 0)))})
    return None if why is None or ALREADY_LISTED in why else "listed 0 of 1; the app refused 1: " + why


class Ensured(NamedTuple):
    """What ensure_listed did: the names listed, the (name, reason) pairs the app refused, how many were already listed."""
    listed: list[str]
    refused: list[tuple[str, str]]
    already: int


def ensure_listed(app: App, team: str) -> Ensured:
    """Every player of team's squad, as the app reads it now, that has no listing of the team in the league market and no
    bid placed on him is put on the market (list_player; a refusal does not stop the others). A player without a playerTeam
    id (not yet in the squad) is left alone, and one the app says is already listed counts as listed. A second run lists nothing."""
    teams, market = app.get(API_TEAMS_URL), app.get(API_MARKET_URL)
    if not isinstance(teams, list) or not isinstance(market, list):
        raise ValueError("squad or market not readable")
    rows = parse_api_market(json.dumps(market), "")
    listed = {r["player_id"] for r in rows if r["seller"] == TEAM_SELLER}
    bid_on = {r["player_id"] for r in rows if r["bid_id"]}
    squad = [r for r in parse_api_teams(json.dumps(teams), "")
             if r["table"] == "api_teams" and r["team_id"] == team and r["player_team_id"]]
    todo = [r for r in squad if r["player_id"] not in listed | bid_on]
    out = Ensured([], [], len(squad) - len(todo))
    for r in todo:
        why = list_player(app, r)
        if why is None:
            out.listed.append(r["player_name"])
        else:
            out.refused.append((r["player_name"], why))
    return out


def ensure(login: Callable[[], Call], base: str) -> Ensured:
    """ensure_listed for the one team and league the login holds. Never raises: no login, an unreadable app or an error is a refusal of "the app"."""
    try:
        call = login()
        league, team = home(call, base)
        return ensure_listed(App(call, base, league), team)
    except Exception as e:
        return Ensured([], [("the app", "%s: %s" % (type(e).__name__, e))], 0)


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


def set_eleven(tap: dict[str, Any], board: dict[str, Any], app: App, team: str, now: datetime) -> tuple[bool, str]:
    """Sets the board's best eleven for its jornada, `id`, in the app, if that has not locked and each man is still in the squad; read back before it is called done. It costs nothing and can be set again."""
    best = [r for r in board["squad"] if r["xi"]]
    if board["unread"] or tap["id"] != str(board["jornada"]) or len(best) != 11:
        return False, "the board has no eleven for this: open it again"
    if datetime.fromisoformat(board["lock"]) <= now:
        return False, "too late: the jornada is locked"
    teams = app.get(API_TEAMS_URL)
    if not isinstance(teams, list):
        raise ValueError("the squad could not be read")
    place = {r["player_id"]: r["player_team_id"] for r in parse_api_teams(json.dumps(teams), "") if r["table"] == "api_teams" and r["team_id"] == team}
    if gone := [r["name"] for r in best if not place.get(r["id"])]:
        return False, "%s is not in the squad any more: open the board again" % gone[0]
    want = {name: sorted(place[r["id"]] for r in best if r["pos"] == pos) for pos, name in LINES.items()}
    keeper = next(place[r["id"]] for r in best if r["pos"] == "POR")

    def stands() -> bool:
        form = (app.get(LINEUP_URL, team=team) or {}).get("formation") or {}
        return {name: sorted(str((p or {}).get("playerTeamId")) for p in form.get(name) or []) for name in ("goalkeeper", *want)} == {"goalkeeper": [keeper], **want}
    done = "the best eleven for jornada %s is set, %s" % (tap["id"], "-".join(str(len(x)) for x in want.values()))
    if stands():
        return True, done
    why = app.send("PUT", LINEUP_URL, {"goalkeeper": keeper, **want, "tactical_formation": [len(x) for x in want.values()]}, team=team)
    if why:
        return False, why
    return (True, done) if stands() else (False, "sent, but the app does not show it yet: look there")


def carry_out(tap: dict[str, Any], board: dict[str, Any], app: App, team: str, now: datetime, nap: Callable[[float], None] = time.sleep) -> tuple[bool, str]:
    """Does what a tap asked, (what, id, amount), and says what came of it. Only a move the board asks for now, at its amount or one of the `ways` to bid it gives, and before its deadline, on the auction or the offer as the app shows it at this
    moment; a move already made is done, and is not made twice. A bid or a withdrawal is read back from the market before it is called done."""
    if tap["what"] == "lineup":
        return set_eleven(tap, board, app, team, now)
    line = next((d for d in board["do"] if all(d.get(k) == tap.get(k) for k in ("what", "id")) and tap["amount"] in (d["amount"], *(w["amount"] for w in d.get("ways", ())))), None)
    if line is None or board["unread"]:
        return False, "the board no longer asks for this: open it again"
    if datetime.fromisoformat(line["until"]) <= now:
        return False, "too late: that closed"
    what, name, money = line["what"], line["name"], math.ceil(tap["amount"])

    def listing(seller: str) -> dict[str, Any] | None:
        market = app.get(API_MARKET_URL)
        if not isinstance(market, list):
            raise ValueError("the market could not be read")
        return next((r for r in parse_api_market(json.dumps(market), "") if r["seller"] == seller and r["player_id"] == line["id"]), None)

    if what == "sell":
        teams = app.get(API_TEAMS_URL)
        if not isinstance(teams, list):
            raise ValueError("the squad could not be read")
        mine = next((r["player_team_id"] for r in parse_api_teams(json.dumps(teams), "") if r["table"] == "api_teams" and r["team_id"] == team and r["player_id"] == line["id"]), None)
        if not mine:
            return True, "%s is sold already" % name
        offers = parse_api_offer(json.dumps(app.get(API_OFFER_URL, n=mine)), "", "api_offer_" + mine)
        offer = next((o["offer_id"] for o in offers if o["status"] == "pending" and float(o["money"] or 0) == line["amount"]), None)
        on = listing(TEAM_SELLER)
        if not offer or not on:
            return False, "that offer for %s is gone" % name
        why = app.send("POST", ACCEPT_URL, {"offerMoney": money}, market=on["market_id"], offer=offer)
        return (False, why) if why else (True, "%s sold for %.2fM" % (name, money / 1e6))
    on = listing(GAME_SELLER)
    if on is None:
        return False, "%s is not on sale any more" % name
    want = "" if what == "withdraw" else str(money)

    def stands(r: dict[str, Any] | None) -> bool:
        return r is not None and (not r["bid_id"] if not want else bool(r["bid_id"]) and float(r["bid_money"] or 0) == money)
    said = "the bid on %s is withdrawn" % name if not want else "bid of %.2fM on %s placed" % (money / 1e6, name)
    if stands(on):
        return True, said
    ids = dict(market=on["market_id"], bid=on["bid_id"])
    why = app.send("DELETE", UNBID_URL, None, **ids) if not want else app.send("PUT" if on["bid_id"] else "POST", REBID_URL if on["bid_id"] else BID_URL, {"money": money}, **ids)
    if why:
        return False, why
    for n in range(READS):
        if stands(listing(GAME_SELLER)):
            return True, said
        nap(n + 1.0)
    return False, "sent, but the app does not show it yet: look there"


def taps(login: Callable[[], Call], base: str) -> None:
    """The taps waiting in the folder `act` of the page (publish.destination()), oldest first: each taken out before it is tried, so none is made twice, and its answer put in acted.json."""
    for f in sorted((publish.destination() / "act").glob("*.json")):
        tap = json.loads(f.read_text(encoding="utf-8"))
        f.unlink()
        try:
            call = login()
            league, team = home(call, base)
            ok, said = carry_out(tap, publish.last_board() or {"do": [], "unread": []}, App(call, base, league), team, datetime.now(timezone.utc))
        except Exception as e:
            ok, said = False, "not known whether it was done, look in the app: %s: %s" % (type(e).__name__, e)
        kept = publish.destination() / "acted.json"
        before = json.loads(kept.read_text(encoding="utf-8")) if kept.exists() else []
        publish.put("acted.json", json.dumps([*before, {**tap, "ok": ok, "said": said}][-KEPT:], ensure_ascii=False))
        print(json.dumps({**tap, "ok": ok, "said": said}, ensure_ascii=False))


def tell() -> None:
    """The league for the page (`race`, with the `results` of the last close, the board that `waits` for them to be told, when it is too soon or this run sends no message, and how many of today's bonuses are left: league.json) and the message of the run (publish.tell); when the app does not say, the run's log says why and the page keeps what it had."""
    left, came = 0, list[dict[str, Any]]()
    try:
        call, now = http_call(), datetime.now(timezone.utc)
        league, team = home(call, API_BASE)
        app = App(call, API_BASE, league)
        left = bonuses_left(app, team)
        league_now, kept = race(app, team, now), publish.destination() / "league.json"
        import odds  # here alone: the listing every five minutes and a tap need none of the engine
        league_now["table"] = odds.title(league_now["table"])
        had = json.loads(kept.read_text(encoding="utf-8")) if kept.exists() else {}
        before = had.get("waits") or publish.board_before()
        told = results(before, league_now["deals"], now)
        came, waits = told or [], {k: before[k] for k in ("generated_at", "close", "buys")} if before and (told is None or told and not publish.speaks()) else None
        publish.put("league.json", json.dumps(dict(league_now, results=came or had.get("results") or [], waits=waits, bonuses=left, at=now.strftime("%Y-%m-%dT%H:%MZ")), ensure_ascii=False))
    except Exception as e:
        print("league or daily bonus not read: %s: %s" % (type(e).__name__, e))
    publish.tell(bonuses=left, came=came)


def _selftest() -> None:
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
            assert body is not None and (method, url) == ("POST", base + "/v1/competition/1/league/77/market/sell?x-lang=es")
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
    got = ensure(lambda: call, base)
    assert sorted(got.listed) == ["Cai", "Dan"] and not got.refused and got.already == 2, got
    assert sorted(b["playerId"] for b in sent) == [103, 104], "exactly the unlisted, not the bid-pending, not the one not yet in the squad"
    again = ensure(lambda: call, base)
    assert not again.listed and not again.refused and again.already == 4 and len(sent) == 2, ("idempotent", again)
    call, sent = world(set(), refuse=frozenset({"2"}), already=frozenset({"3"}))
    got = ensure(lambda: call, base)
    assert sorted(got.listed) == ["Ana", "Cai", "Dan"] and [n for n, _ in got.refused] == ["Beto"] and len(sent) == 4, \
        ("already listed counts as listed; a refusal is reported and the others go on", got)
    assert "the app said 400" in got.refused[0][1]
    call, sent = world(set(squad))
    assert ensure(lambda: call, base) == Ensured([], [], 4) and sent == [], "all listed: no change"
    for now, want in ((9e6, [9000000] * 4), (1.0, [2000000, 3000000, 4000000, 5000000])):
        call, sent = world(set(), now=now)
        ensure(lambda: call, base)
        assert sorted(b["salePrice"] for b in sent) == want, ("the price is the greater of the value and the app's now", sent)

    def down(method: str, url: str, body: dict[str, Any] | None) -> tuple[int, Any]:
        raise OSError("down")
    deads: list[Call] = [down, lambda m, u, b: (500, {}), lambda m, u, b: (200, [{"id": 77, "team": {"id": me}}] if "/leagues?" in u else {})]
    for dead in deads:
        got = ensure(lambda: dead, base)
        assert not got.listed and got.refused and got.refused[0][0] == "the app", "never raises"

    def no_login() -> Call:
        raise OSError("no token")
    assert ensure(no_login, base) == Ensured([], [("the app", "OSError: no token")], 0), "nor without a login"
    def left(status: int, said: Any) -> int:
        def call(method: str, url: str, body: dict[str, Any] | None) -> tuple[int, Any]:
            assert method == "GET", "the bonus is only read"
            return (200, [{"id": 77, "team": {"id": me}}]) if "/leagues?" in url else (200, [{"leagueType": "private", "dailyLimit": 2}]) if "/daily-reward" in url else (status, said)
        return bonuses_left(App(call, base, "77"), me)
    assert (left(200, {"dailyRewardsRedeemed": 0}), left(200, {"dailyRewardsRedeemed": 1}), left(400, {"errorCode": ALL_CLAIMED})) == (2, 1, 0)
    _selftest_taps()
    _selftest_told()
    print("act self-test OK")


def _selftest_told() -> None:
    """The night of 23 December: a refresh of the page, which sends nothing, saw the result first, and nobody was told."""
    import os
    import tempfile
    from unittest import mock

    now = datetime.now(timezone.utc)
    before = {"generated_at": (now - timedelta(minutes=30)).isoformat(), "close": (now - timedelta(minutes=20)).isoformat(), "buys": [dict(id="1", name="Bryan", placed=8e6)]}
    league = dict(table=[], deals=[dict(id="1", name="Bryan", who="Me", mine=True, what="buy", amount=8e6, at=before["close"])])
    said = list[list[str]]()
    with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"LFG_PUBLISH_DEST": tmp, "LFG_NOTIFY": "", "LFG_NO_PUBLISH": ""}), mock.patch.object(publish, "board_before", lambda: before), \
            mock.patch.object(publish, "tell", lambda bonuses, came: said.append([r["name"] for r in came] if publish.speaks() else [])), mock.patch.dict(sys.modules, {"odds": mock.Mock(title=lambda t: t)}), \
            mock.patch.multiple(sys.modules[__name__], http_call=lambda: None, home=lambda c, b: ("77", "9"), bonuses_left=lambda a, t: 0, race=lambda a, t, n: dict(league)):
        tell()
        assert [r["name"] for r in json.loads((publish.destination() / "league.json").read_text())["results"]] == ["Bryan"], "the page has it at once"
        os.environ["LFG_NOTIFY"] = "1"
        with mock.patch.object(publish, "board_before", lambda: {**before, "generated_at": now.isoformat(), "close": (now + timedelta(days=1)).isoformat()}):
            tell()
            tell()
    assert said == [[], ["Bryan"], []], said


def _selftest_taps() -> None:
    now = datetime(2026, 12, 23, 21, 0, tzinfo=timezone.utc)
    until = "2026-12-23T21:24Z"
    board = {"unread": [], "do": [dict(what="bid", id="1", name="Bryan", amount=7890000.0, until=until), dict(what="withdraw", id="2", name="Soler", amount=5e6, until=until), dict(what="sell", id="3", name="Koski", amount=32e6, until=until)]}

    def play(tap: dict[str, Any], bids: dict[str, float] | None = None, offer: float = 32e6, sale: bool = True, takes: bool = True, at: datetime = now, unread: tuple[str, ...] = ()) -> tuple[bool, str, list[tuple[str, str, Any]]]:
        held, sent = dict(bids or {}), list[tuple[str, str, Any]]()

        def call(method: str, url: str, body: dict[str, Any] | None) -> tuple[int, Any]:
            path = url.removeprefix("b/v1/competition/1/league/77").split("?")[0]
            if method == "GET":
                if path.endswith("/market"):
                    return 200, [{"id": "m" + p, "discr": GAME_SELLER, "playerMaster": {"id": p}, "bid": {"id": "x" + p, "money": held[p]} if p in held else None} for p in ("1", "2") if sale] + [{"id": "m3", "discr": TEAM_SELLER, "playerMaster": {"id": "3"}}]
                if path.endswith("/offer"):
                    return 200, [{"id": "o9", "money": offer, "status": "pending"}]
                return 200, [{"id": "9", "players": [{"playerTeamId": "103", "playerMaster": {"id": "3"}}]}]
            sent.append((method, path, body))
            who = path.split("/")[2][1:]
            if takes and method == "DELETE":
                held.pop(who)
            elif takes and body and "money" in body:
                held[who] = body["money"]
            return 200, {}
        return *carry_out(tap, {**board, "unread": list(unread)}, App(call, "b", "77"), "9", at, lambda _s: None), sent
    bid, off, sell = (dict(what=d["what"], id=d["id"], amount=d["amount"]) for d in board["do"])
    assert play(bid) == (True, "bid of 7.89M on Bryan placed", [("POST", "/market/m1/bid", {"money": 7890000})])
    assert play(bid, {"1": 7e6})[2] == [("PUT", "/market/m1/bid/x1", {"money": 7890000})], "a bid that stands is changed, not doubled"
    assert play(bid, {"1": 7890000.0}) == (True, "bid of 7.89M on Bryan placed", []), "the second tap sends nothing"
    assert play(off, {"2": 5e6}) == (True, "the bid on Soler is withdrawn", [("DELETE", "/market/m2/bid/x2/cancel", None)]) and play(off)[2] == []
    assert play(sell) == (True, "Koski sold for 32.00M", [("POST", "/market/m3/offer/o9/accept", {"offerMoney": 32000000})])
    board["do"][0]["ways"] = [dict(amount=8390000.0, win=0.9, gain=2.0)]
    assert play({**bid, "amount": 8390000})[2] == [("POST", "/market/m1/bid", {"money": 8390000})], "another price the board gives"
    late, gone = datetime(2026, 12, 23, 21, 24, tzinfo=timezone.utc), {**bid, "amount": 9e6}
    for got in (play(gone), play({**bid, "id": "7"}), play(bid, at=late), play(bid, unread=("the market",)), play(bid, sale=False), play(sell, offer=31e6)):
        assert not got[0] and got[2] == [], ("nothing is sent for what the board does not ask, too late, unread, not on sale or at another price", got)
    men = [("POR", 1), *(("DEF", n) for n in range(2, 6)), *(("MED", n) for n in range(6, 9)), *(("DEL", n) for n in range(9, 12)), ("DEL", 12)]
    xi: dict[str, Any] = {"unread": [], "do": [], "jornada": 18, "lock": "2027-01-02T13:00Z", "squad": [dict(name="P%d" % n, id=str(n), pos=pos, xi=n < 12) for pos, n in men]}
    kept: dict[str, Any] = {"goalkeeper": ["101"], "defender": ["102"]}
    puts = list[Any]()

    def team_app(method: str, url: str, body: dict[str, Any] | None) -> tuple[int, Any]:
        if method == "PUT":
            puts.append((url, body))
            kept.clear()
            kept.update({k: v if isinstance(v, list) else [v] for k, v in (body or {}).items()})
            return 200, {}
        if "/lineup?" in url:
            return 200, {"formation": {k: [{"playerTeamId": p} for p in v] for k, v in kept.items() if k != "tactical_formation"}}
        return 200, [{"id": "9", "players": [{"playerTeamId": str(100 + n), "playerMaster": {"id": str(n)}} for _, n in men]}]
    best = dict(what="lineup", id="18", amount=0)
    for _ in range(2):
        assert carry_out(best, xi, App(team_app, "b", "77"), "9", now) == (True, "the best eleven for jornada 18 is set, 4-3-3")
    assert puts == [("b/v1/competition/1/teams/9/lineup?x-lang=es", {"goalkeeper": "101", "defender": ["102", "103", "104", "105"], "midfield": ["106", "107", "108"], "striker": ["109", "110", "111"], "tactical_formation": [4, 3, 3]})], "set once, as the app takes it"
    for bad, when in (({**best, "id": "17"}, now), (best, datetime(2027, 1, 2, 13, 0, tzinfo=timezone.utc))):
        assert not carry_out(bad, xi, App(team_app, "b", "77"), "9", when)[0] and len(puts) == 1
    sold = {**xi, "squad": [*xi["squad"][1:], dict(name="Gone", id="99", pos="POR", xi=True)]}
    assert carry_out(best, sold, App(team_app, "b", "77"), "9", now) == (False, "Gone is not in the squad any more: open the board again") and len(puts) == 1
    news = [{"id": "1", "activityTypeId": 31, "user1Id": 5, "playerMasterId": 3, "amount": 9e6, "createdAt": "2026-12-22T22:24:07+01:00"}, {"id": "2", "activityTypeId": 33, "user1Id": 6, "playerMasterId": 8, "amount": 7e6, "createdAt": "2026-12-23T01:00:00+01:00"},
            {"id": "3", "activityTypeId": 31, "user1Id": 5, "playerMasterId": 3, "amount": 1e6, "createdAt": "2026-12-20T22:24:07+01:00"}]
    teams = [{"id": "9", "position": 2, "teamPoints": 953, "teamValue": 4e8, "manager": {"id": 5, "managerName": "Me"}, "players": [{"playerTeamId": "1", "playerMaster": {"id": "3", "nickname": "Pedri"}}]}, {"id": "8", "position": 1, "teamPoints": 965, "teamValue": 7e8, "manager": {"id": 6, "managerName": "B"}, "players": []}]
    league = race(App(lambda m, u, b: (200, teams if u.endswith("/teams?x-lang=es") else news if "/activity/" in u else {"playerMaster": {"nickname": "Fornals"}} if "/player/" in u else []), "b", "77"), "9", now)
    assert [(r["name"], r["points"], r["mine"]) for r in league["table"]] == [("B", 965, False), ("Me", 953, True)] and [(r["name"], r["who"], r["what"], r["mine"]) for r in league["deals"]] == [("Fornals", "B", "sell", False), ("Pedri", "Me", "buy", True)], league
    was: dict[str, Any] = {"generated_at": "2026-12-22T21:19Z", "close": "2026-12-22T21:24Z", "buys": [dict(id="3", name="Pedri", placed=9e6), dict(id="4", name="Soler", placed=4e6), dict(id="5", name="Ruiz", placed=1e6), dict(id="6", name="Gil", placed=0.0)]}
    deals = [*league["deals"], dict(id="4", name="Soler", who="B", mine=False, what="buy", amount=5e6, at="2026-12-22T22:24:08+01:00")]
    assert [(r["name"], r["got"], r["who"], r["amount"]) for r in results(was, deals, now) or []] == [("Pedri", True, "Me", 9e6), ("Soler", False, "B", 5e6), ("Ruiz", False, "", 0.0)]
    soon = datetime(2026, 12, 22, 21, 26, tzinfo=timezone.utc)
    assert results(was, [], soon) is None and results(was, deals, soon) is None, "a sale not shown yet is not a man lost"
    assert [r["name"] for r in results({**was, "buys": was["buys"][:2]}, deals, soon) or []] == ["Pedri", "Soler"], "told at once when the league says it all"
    assert results({**was, "generated_at": "2026-12-22T21:40Z", "close": "2026-12-23T21:24Z"}, deals, now) == [] == results(None, deals, now), "said once, by the first run after the close"
    assert play(bid, takes=False)[:2] == (False, "sent, but the app does not show it yet: look there")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
    elif sys.argv[1:2] == ["taps"]:
        taps(http_call, API_BASE)
    elif sys.argv[1:2] == ["ensure"]:
        done = ensure(http_call, API_BASE)
        if done.listed or done.refused:
            print(json.dumps({"listed": done.listed, "refused": [{"name": n, "why": w} for n, w in done.refused],
                              "already": done.already}))
    else:
        print(__doc__)
        raise SystemExit(2)
