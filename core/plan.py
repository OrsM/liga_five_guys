"""The service's one decision, from the log as it stood at a cut: account -> forecasts (points, values, auction prices) -> what is buyable -> the plan. `corestage` serves it and `tools/replay.py`
plays it forward on what happened next, so the test tests exactly the code that serves."""
from typing import Any
import datetime as dt
import numpy as np
from . import available, clearing, data, decide, forecast, ids, lineup, state

POS = {"portero": "POR", "defensa": "DEF", "mediocampista": "MED", "delantero": "DEL"}

def closes(m: dict[str, Any]) -> dt.datetime:
    return dt.datetime.fromisoformat(m["expires_at"])

def make(d: dict[str, Any], horizon: int = forecast.H) -> dict[str, Any]:
    """A dict of everything the plan rests on: the account `acc`, my `squad`, standing `offers`, buyable `market` and on-show `shown` (rows of name, pos, e, ff, app), the forecasts
    `e` from the next lock on (`skip` rounds are already locked), `end` (value at the horizon), the exchange rate `beta`, and the plan: `top` (all plans seen), `stand` (standing still) and `chosen`."""
    acc = state.account(d)
    jornada, lock = state.lock(d, dt.datetime.strptime(acc["cut"] + "+0000", "%Y-%m-%dT%H%MZ%z"))
    pos = {k: POS.get(p, "") for k, p in zip(d["market"]["ff_id"], d["market"]["position"])}
    by_id, slug = ids.registry(d)
    left, skip = acc["rounds_left"], int(jornada - forecast.rounds(d)[-1][0] - 1)
    horizon = min(horizon, left - skip)
    e = {k: v[skip:] for k, v in forecast.expected(d, pos, slug, left).items()}
    ends, now = forecast.values(d, 7 * horizon)
    prem = clearing.premiums(d["api_market"], d["api_activity"])
    app = {k: a for a, k in by_id.items()}
    league = [k for k in e if app.get(k) in now]
    beta = decide.rate([now[app[k]] for k in league], [float(e[k][horizon:].sum()) for k in league])
    def row(r: dict[str, Any]) -> dict[str, Any]:
        k = by_id.get(r["player_id"], "")
        return dict(name=r["player_name_full"], pos=pos.get(k, ""), e=e.get(k, np.zeros(left))[:horizon], ff=k, app=r["player_id"])
    squad = [row(r) for r in acc["squad"]]
    byname = {r["player_team_id"]: r["player_name_full"] for r in acc["squad"]}
    offers = [dict(name=byname[o["player_team_id"]], money=o["money"], expires_at=o.get("expires_at", "")) for o in acc["offers"]]
    open_, shown = available.buyable(acc["market"], [r["player_name_full"] for r in acc["squad"]])
    market = [dict(row(m), ask=m["sale_price"], expires_at=m["expires_at"]) for m in open_]
    market = [m if closes(m) < lock else dict(m, e=m["e"] * (np.arange(horizon) > 0)) for m in market if m["pos"]]
    credit = decide.DEBT * sum(r["market_value"] for r in acc["squad"]) if min(map(closes, market), default=lock) + dt.timedelta(days=1) < lock else 0.0
    end = {r["name"]: ends.get(r["app"], 0.0) for r in squad + market}
    sq = [(r["name"], r["pos"], r["e"]) for r in squad if r["pos"]]
    base = lineup.value(sq)
    for m in market:
        m["bid"], m["win"] = clearing.best_bid(prem, lambda q: lineup.value(sq + [(m["name"], m["pos"], m["e"])]) - base + beta * (end[m["name"]] - m["ask"] * q) / 1e6)
        m["price"] = m["ask"] * m["bid"]
    search = decide.Search(sq, offers, market, acc["cash"], end, beta, {r["name"]: now.get(r["app"], 0.0) for r in squad + market}, credit)
    top = search.best()
    stand, chosen = search.worth((frozenset(), frozenset())), top[0]
    if [r for r in squad if not r["ff"]]:
        raise SystemExit("players not linked across the sources: %s" % [r["name"] for r in squad if not r["ff"]])
    return dict(acc=acc, squad=squad, offers=offers, market=market, shown=[row(m) for m in shown], e=e, end=end, beta=beta, skip=skip, lock=lock, top=top, search=search, stand=stand, chosen=chosen, seen={t: data.fetches(d, t)[-1] for t in d if t != "fetch"})
