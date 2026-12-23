"""The account in the app: the one thing the tool does there is to list your players for sale at their value; it also reads which daily bonuses are left.

It reads the squad and the market from the app as they stand, never the board or the store. The calls are the app's own
(fantasy-api.llt-services.com, as LaLigaApp makes them).

    python src/act.py ensure    # what lfg-list runs: the squad's unlisted players listed; one JSON line, none when there was nothing to do

This module sends no bid and accepts no offer.
"""
from __future__ import annotations

import json
import sys
from collections.abc import Callable
from typing import Any, NamedTuple

import publish
from ffcore.auth import API_BASE, TokenStore
from ffcore.laliga_api import API_LEAGUES_URL, API_MARKET_URL, API_TEAMS_URL, parse_api_leagues, parse_api_market, parse_api_teams
from ingest import HEADERS, TIMEOUT

TEAM_SELLER = "marketPlayerTeam"

# One call to the app: (method, url, JSON body or None) to (status, JSON reply).
Call = Callable[[str, str, dict[str, Any] | None], tuple[int, Any]]

LEAGUE = "{base}/v1/competition/1/league/{league}"
SELL_URL = LEAGUE + "/market/sell?x-lang=es"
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


def bonuses_left(login: Callable[[], Call], base: str) -> int:
    """How many of today's bonuses, each for an advert watched in the app, are still to be claimed there. This only reads: the claim is the owner's."""
    call = login()
    league, team = home(call, base)
    app = App(call, base, league)
    status, said = call("GET", app.url(CLAIMED_URL, team=team), None)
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


def tell() -> None:
    """The message of the run (publish.tell), with how many of today's bonuses are left; when the app does not say, the run's log says why."""
    try:
        left = bonuses_left(http_call, API_BASE)
    except Exception as e:
        left = 0
        print("daily bonus not read: %s: %s" % (type(e).__name__, e))
    publish.tell(bonuses=left)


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
        return bonuses_left(lambda: call, base)
    assert (left(200, {"dailyRewardsRedeemed": 0}), left(200, {"dailyRewardsRedeemed": 1}), left(400, {"errorCode": ALL_CLAIMED})) == (2, 1, 0)
    print("act self-test OK")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
    elif sys.argv[1:2] == ["ensure"]:
        done = ensure(http_call, API_BASE)
        if done.listed or done.refused:
            print(json.dumps({"listed": done.listed, "refused": [{"name": n, "why": w} for n, w in done.refused],
                              "already": done.already}))
    else:
        print(__doc__)
        raise SystemExit(2)
