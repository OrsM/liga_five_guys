"""The latest picture of the account from the log: my squad, cash, lineup, standing offers and the market, as plain dicts. A market row has `by_opponent` when another manager owns him: he is only on show, since an opponent lists a player to sell him back to the game and not to us."""
from typing import Any

ME = "miguel_autentico"
TABLES = {"api_teams": ("manager", "player_id", "player_name_full", "market_value", "player_team_id"), "api_leagues": ("money",),
          "api_offer": ("player_team_id", "money", "status", "expires_at"),
          "api_market": ("market_id", "player_id", "player_name_full", "market_value", "sale_price", "seller", "status", "expires_at"),
          "api_activity": ("kind", "player_id", "at", "amount"),
          "api_lineup": ("slot", "player_id"), "points": ("ff_id", "points", "games", "season", "player_name_full"),
          "market": ("ff_id", "name", "position", "value", "club"), "team": ("team_slug", "player_slug", "player_name", "role", "start_pct", "status"), "calendario": ("match_id", "jornada", "home", "away", "score"), "api_players_all": ("player_id", "team_id", "market_value")}

def latest(t: dict[str, Any]) -> dict[str, Any]:
    o = t["observed_at"]
    m = o == max(o)
    return {k: v[m] for k, v in t.items()}

def rows(t: dict[str, Any], *cols: str) -> list[dict[str, Any]]:
    return [dict(zip(cols, r)) for r in zip(*(t[c].tolist() for c in cols))]

def account(d: dict[str, Any]) -> dict[str, Any]:
    teams, lg = latest(d["api_teams"]), latest(d["api_leagues"])
    squad = [r for r in rows(teams, "manager", "player_id", "player_name_full", "market_value", "player_team_id") if r["manager"] == ME]
    own = {r["player_team_id"] for r in squad}
    off = latest(d["api_offer"])
    offers = [r for r in rows(off, "player_team_id", "money", "status", "expires_at") if r["status"] == "pending" and r["player_team_id"] in own]
    owner = dict(zip(teams["player_id"].tolist(), teams["manager"].tolist()))
    mk = latest(d["api_market"])
    market = [dict(r, by_opponent=owner.get(r["player_id"], ME) != ME) for r in rows(mk, "player_id", "player_name_full", "market_value", "sale_price", "seller", "status", "expires_at") if r["status"] == "on_sale"]
    lu = latest(d["api_lineup"])
    return dict(cut=max(d["api_teams"]["observed_at"]), cash=float(lg["money"][0]), squad=squad, offers=offers, market=market,
                lineup=rows(lu, "slot", "player_id"), rounds_left=rounds_left(d["calendario"]))

def rounds_left(c: dict[str, Any]) -> int:
    k = c["observed_at"] == max(c["observed_at"])
    return len({j for j, s in zip(c["jornada"][k], c["score"][k]) if s == ""})
