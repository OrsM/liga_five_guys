"""The latest picture of the account from the log: my squad, the `eleven` set in the app (names), cash, the highest standing offer for each player and the market, as plain dicts. A player another manager owns is not on the market: he is only on show, since an opponent lists a player to sell him back to the game and not to us."""
from typing import Any
import datetime as dt
from . import data, forecast

ME = "miguel_autentico"
TABLES = {"api_teams": ("manager", "player_id", "player_name", "player_name_full", "market_value", "player_team_id"), "api_leagues": ("money",), "api_lineup": ("player_id",),
          "api_offer": ("player_team_id", "money", "status", "expires_at"), "api_activity": ("kind", "player_id", "at", "amount"), "api_players_all": ("player_id", "team_id", "market_value", "weeks"),
          "api_market": ("market_id", "player_id", "player_name", "player_name_full", "market_value", "sale_price", "seller", "status", "expires_at", "bids", "bid_money"), "market": ("ff_id", "name", "position", "value", "club"),
          "points": ("ff_id", "points", "games", "season", "player_name_full"), "team": ("team_slug", "player_slug", "player_name", "role", "start_pct", "status"), "calendario": ("match_id", "jornada", "home", "away", "score", "kickoff")}

def rows(t: dict[str, Any], *cols: str) -> list[dict[str, Any]]:
    return [dict(zip(cols, r)) for r in zip(*(t[c].tolist() for c in cols))]

def account(d: dict[str, Any]) -> dict[str, Any]:
    teams = data.at(d, "api_teams")
    squad = [r for r in rows(teams, "manager", "player_id", "player_name", "player_name_full", "market_value", "player_team_id") if r["manager"] == ME and r["player_id"]]
    pending = (r for r in rows(data.at(d, "api_offer"), "player_team_id", "money", "status", "expires_at") if r["status"] == "pending" and r["player_team_id"] in {x["player_team_id"] for x in squad})
    offers = list({r["player_team_id"]: r for r in sorted(pending, key=lambda r: float(r["money"]))}.values())
    owner = dict(zip(teams["player_id"].tolist(), teams["manager"].tolist()))
    market = [r for r in rows(data.at(d, "api_market"), "player_id", "player_name", "player_name_full", "market_value", "sale_price", "seller", "status", "expires_at", "bid_money") if r["status"] == "on_sale" and owner.get(r["player_id"], ME) == ME]
    eleven = [r["player_name_full"] for r in squad if r["player_id"] in data.at(d, "api_lineup")["player_id"]]
    return dict(cut=dt.datetime.strptime(data.fetches(d, "api_teams")[-1] + "+0000", "%Y-%m-%dT%H%MZ%z"), cash=float(data.at(d, "api_leagues")["money"][0]), squad=squad, eleven=eleven, offers=offers, market=market)

def lock(d: dict[str, Any], now: dt.datetime) -> tuple[Any, dt.datetime]:
    """(jornada, moment) of the next lock after `now`: a jornada locks at the first kickoff of its main block. Once the last one has locked, the jornada after it, at that lock."""
    locks = {j: ks[0] for j, ks in forecast.blocks(d).items()}
    return min(((j, t) for j, t in locks.items() if t > now), key=lambda x: x[1], default=(max(locks) + 1, max(locks.values())))
