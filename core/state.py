"""The account as the log shows it, its rows as plain dicts, and the next lock. TABLES are the columns the engine reads, NUMBERS those that are numbers, ME is the owner, GAME who sells the free players, LEAST the two figures of a listing the lower of which is the lowest bid taken."""
from typing import Any
import datetime as dt
from . import data, forecast

ME, GAME, LEAST = "miguel_autentico", "marketPlayerLeague", ("sale_price", "market_value")
TABLES = {"api_teams": ("manager", "player_id", "player_name", "player_name_full", "market_value", "player_team_id"), "api_leagues": ("money", "team_value"), "api_lineup": ("player_id",),
          "api_offer": ("player_team_id", "money", "status", "expires_at"), "api_activity": ("kind", "player_id", "at", "amount"), "api_players_all": ("player_id", "team_id", "market_value", "weeks"),
          "api_market": ("market_id", "player_id", "player_name", "player_name_full", "market_value", "sale_price", "seller", "status", "expires_at", "bids", "bid_money"), "market": ("ff_id", "name", "position", "value", "club"),
          "points": ("ff_id", "points", "games", "season", "player_name_full"), "team": ("team_slug", "player_slug", "player_name", "role", "start_pct", "status"), "calendario": ("match_id", "jornada", "home", "away", "score", "kickoff")}

NUMBERS = frozenset({"market_value", "money", "team_value", "amount", "sale_price", "bids", "bid_money", "value", "points", "games", "start_pct", "jornada"})

def rows(t: data.Table) -> list[dict[str, Any]]:
    return [dict(zip(t, r)) for r in zip(*(v.tolist() for v in t.values()))]

def account(d: data.Log, who: str = ME) -> dict[str, Any]:
    """The `squad` of the manager `who`, and what only the owner's pages show: the highest standing offer for each of its players, the `eleven` set in the app (names), the cash and the `market`: the free players
    the game sells, since a manager lists a player to sell him back to the game and not to another."""
    squad = [r for r in rows(data.at(d, "api_teams")) if r["manager"] == who and r["player_id"]]
    offers = {r["player_team_id"]: r for r in sorted(rows(data.at(d, "api_offer")), key=lambda r: float(r["money"])) if r["status"] == "pending"}
    return dict(cash=float(data.at(d, "api_leagues")["money"][0]), squad=squad, eleven=[r["player_name_full"] for r in squad if r["player_id"] in data.at(d, "api_lineup")["player_id"]],
                offers=[o for t, o in offers.items() if t in [r["player_team_id"] for r in squad]], market=[r for r in rows(data.at(d, "api_market")) if r["seller"] == GAME])

def lock(d: data.Log, now: dt.datetime) -> tuple[Any, dt.datetime]:
    """(jornada, moment) of the next lock after `now`: a jornada locks at the first kickoff of its main block. Once the last one has locked, the jornada after it, at that lock."""
    locks = {j: ks[0] for j, ks in forecast.blocks(d).items()}
    return min(((j, t) for j, t in locks.items() if t > now), key=lambda x: x[1], default=(max(locks) + 1, max(locks.values())))
