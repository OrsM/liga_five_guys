"""The account as the log shows it at a moment, its rows as plain dicts. TABLES are the columns the engine reads, NUMBERS those that are numbers, ME is the owner, GAME who sells the free players, LEAST the figure of a listing that is the lowest bid the app takes: his value, though the sale price shown may be lower."""
from typing import Any
import numpy as np
from . import data

ME, GAME, LEAST = "miguel_autentico", "marketPlayerLeague", "market_value"
TABLES = {"api_teams": ("manager", "player_id", "player_name", "player_name_full", "market_value", "player_team_id"), "api_leagues": ("money", "team_value"), "api_lineup": ("player_id",),
          "api_offer": ("player_team_id", "money", "status", "expires_at"), "api_activity": ("kind", "player_id", "at", "amount"), "api_players_all": ("player_id", "team_id", "market_value", "weeks"),
          "api_market": ("market_id", "player_id", "player_name", "player_name_full", "market_value", "sale_price", "seller", "status", "expires_at", "bids", "bid_money"), "market": ("ff_id", "name", "position", "value", "club"),
          "points": ("ff_id", "points", "games", "season", "player_name_full"), "team": ("team_slug", "player_slug", "player_name", "role", "start_pct", "status"), "calendario": ("match_id", "jornada", "home", "away", "score", "kickoff")}
NUMBERS = frozenset({"market_value", "money", "team_value", "amount", "sale_price", "bids", "bid_money", "value", "points", "games", "start_pct", "jornada"})

def rows(t: data.Table) -> list[dict[str, Any]]:
    return [dict(zip(t, r)) for r in zip(*(t[c].tolist() for c in t))]

def free(d: data.Log) -> data.Table:
    """Every look at a free player on sale, the ones the game sells."""
    x = d["api_market"]
    return x.take(np.flatnonzero((x["seller"] == GAME) & (x["sale_price"] > 0)))

def account(d: data.Log, when: str = data.OPEN, who: str = ME) -> dict[str, Any]:
    """At the stamp `when` the `squad` of the manager `who`, and what only the owner's pages show: the highest standing offer for each of its players, the `eleven` set in the app (names), the cash and the `market`: the free players the game sells, since a manager lists a player to sell him back to the game and not to another."""
    teams, bids, sales = (data.at(d, t, when) for t in ("api_teams", "api_offer", "api_market"))
    squad, offers = rows(teams.take((teams["manager"] == who) & (teams["player_id"] != ""))), {r["player_team_id"]: r for r in sorted(rows(bids.take(bids["status"] == "pending")), key=lambda r: float(r["money"]))}
    return dict(cash=float(data.at(d, "api_leagues", when)["money"][0]), squad=squad, eleven=[r["player_name_full"] for r in squad if r["player_id"] in data.at(d, "api_lineup", when)["player_id"]],
                offers=[o for t, o in offers.items() if t in [r["player_team_id"] for r in squad]], market=rows(sales.take(sales["seller"] == GAME)))
