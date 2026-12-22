"""The latest picture of the account from the log: my squad, the `eleven` set in the app (names), cash, standing offers and the market, as plain dicts. A market row has `by_opponent` when another manager owns him: he is only on show, since an opponent lists a player to sell him back to the game and not to us."""
from typing import Any
import datetime as dt
from . import data

ME = "miguel_autentico"
TABLES = {"api_teams": ("manager", "player_id", "player_name_full", "market_value", "player_team_id"), "api_leagues": ("money",), "api_offer": ("player_team_id", "money", "status", "expires_at"), "api_lineup": ("player_id",),
          "api_market": ("market_id", "player_id", "player_name_full", "market_value", "sale_price", "seller", "status", "expires_at", "bids", "bid_money"), "api_activity": ("kind", "player_id", "at", "amount"), "api_players_all": ("player_id", "team_id", "market_value"),
          "points": ("ff_id", "points", "games", "season", "player_name_full"), "market": ("ff_id", "name", "position", "value", "club"), "team": ("team_slug", "player_slug", "player_name", "role", "start_pct", "status"), "calendario": ("match_id", "jornada", "home", "away", "score", "kickoff")}

def rows(t: dict[str, Any], *cols: str) -> list[dict[str, Any]]:
    return [dict(zip(cols, r)) for r in zip(*(t[c].tolist() for c in cols))]

def account(d: dict[str, Any]) -> dict[str, Any]:
    teams, lg = data.at(d, "api_teams"), data.at(d, "api_leagues")
    squad = [r for r in rows(teams, "manager", "player_id", "player_name_full", "market_value", "player_team_id") if r["manager"] == ME and r["player_id"]]
    own = {r["player_team_id"] for r in squad}
    offers = [r for r in rows(data.at(d, "api_offer"), "player_team_id", "money", "status", "expires_at") if r["status"] == "pending" and r["player_team_id"] in own]
    owner = dict(zip(teams["player_id"].tolist(), teams["manager"].tolist()))
    market = [dict(r, by_opponent=owner.get(r["player_id"], ME) != ME) for r in rows(data.at(d, "api_market"), "player_id", "player_name_full", "market_value", "sale_price", "seller", "status", "expires_at", "bid_money") if r["status"] == "on_sale"]
    return dict(cut=data.fetches(d, "api_teams")[-1], cash=float(lg["money"][0]), squad=squad, eleven=[r["player_name_full"] for r in squad if r["player_id"] in data.at(d, "api_lineup")["player_id"]], offers=offers, market=market, rounds_left=len({r["jornada"] for r in rows(data.at(d, "calendario"), "jornada", "score") if r["score"] == ""}))

def lock(d: dict[str, Any], now: dt.datetime) -> tuple[Any, dt.datetime]:
    """(jornada, moment) of the next lock after `now`: a jornada locks at the first kickoff of its main block, its largest run of kickoffs no more than four days apart (the app's rule: a match
    moved further away does not count for it)."""
    c, kick, locks = d["calendario"], {}, {}
    for m, j, k in zip(c["match_id"], c["jornada"], c["kickoff"]):
        if k:
            kick[m] = (j, dt.datetime.fromisoformat(k))
    for j in {j for j, _ in kick.values()}:
        ks = sorted(k for i, k in kick.values() if i == j)
        cuts = [0, *(i for i in range(1, len(ks)) if ks[i] - ks[i - 1] > dt.timedelta(days=4)), len(ks)]
        locks[j] = max((ks[a:b] for a, b in zip(cuts, cuts[1:])), key=len)[0]
    return min(((j, t) for j, t in locks.items() if t > now), key=lambda x: x[1])
