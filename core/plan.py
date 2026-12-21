"""The service's one decision, from the log as it stood at a cut: account -> forecasts (points, values, auction prices) -> what is buyable -> the plan. `run` prints it and `backtest` scores it
on what happened next, so the backtest tests exactly the code that serves."""
import numpy as np
from . import available, clearing, decide, forecast, ids, lineup, state

POS = {"portero": "POR", "defensa": "DEF", "mediocampista": "MED", "delantero": "DEL"}

def make(d, registry, horizon=forecast.H, left=None):
    """A dict of everything the plan rests on: the account `acc`, my `squad`, standing `offers`, buyable `market` and on-show `shown` (rows of name, pos, e, sd, ff, app), the forecasts
    `e`, `end` (value at the horizon), the exchange rate `beta`, and the plan: `top` (all plans seen), `stand` (standing still) and `chosen`."""
    acc = state.account(d)
    pts = d["points"]
    names = {}
    for ks, ns in ((pts["ff_id"], pts["player_name_full"]), (d["market"]["ff_id"], d["market"]["name"])):
        for k, n in zip(ks, ns):
            names.setdefault(k, set()).add(n)
    pos = {k: POS.get(p, "") for k, p in zip(d["market"]["ff_id"], d["market"]["position"])}
    by_name = ids.link([r["player_name_full"] for r in acc["squad"] + acc["market"]], {k: list(v) for k, v in names.items()})
    by_id, slug = ids.crosswalk(registry), {r[0]: r[3] for r in registry}
    e, sd = forecast.expected(pts, d["calendario"], pos, d["team"], slug, horizon)
    ends, now, rel = forecast.values(d["api_players_all"], 7 * horizon)
    prem = clearing.premiums(d["api_market"], d["api_activity"])
    weights = [1] * horizon
    weights[-1] += max((left or horizon) - horizon, 0)
    app = {k: a for a, k in by_id.items()}
    league = [k for k in e if app.get(k) in now]
    beta = decide.rate([now[app[k]] for k in league], [sum(w * x for w, x in zip(weights, e[k])) for k in league])
    def row(r):
        k = by_id.get(r["player_id"]) or by_name.get(r["player_name_full"])
        err = np.hypot(np.sqrt((sd.get(k, np.zeros(1)) ** 2).sum()), beta * rel.get(r["player_id"], 0.0) * now.get(r["player_id"], 0.0) / 1e6)
        return dict(name=r["player_name_full"], pos=pos.get(k, ""), e=e.get(k, np.zeros(horizon)), sd=float(err), ff=k, app=r["player_id"])
    squad = [row(r) for r in acc["squad"] if r["player_id"]]
    byname = {r["player_team_id"]: r["player_name_full"] for r in acc["squad"]}
    offers = [dict(name=byname[o["player_team_id"]], money=o["money"]) for o in acc["offers"]]
    open_, shown = available.buyable(acc["market"], [r["player_name_full"] for r in acc["squad"]])
    market = [dict(row(m), ask=m["sale_price"]) for m in open_]
    market = [m for m in market if m["pos"]]
    end = {r["name"]: ends.get(r["app"], 0.0) for r in squad + market}
    sq = [(r["name"], r["pos"], r["e"]) for r in squad if r["pos"]]
    base = lineup.value(sq, weights)
    for m in market:
        m["bid"], m["win"] = clearing.best_bid(clearing.recent(prem), lambda q: lineup.value(sq + [(m["name"], m["pos"], m["e"])], weights) - base + beta * (end[m["name"]] - m["ask"] * q) / 1e6)
        m["price"] = m["ask"] * m["bid"]
    top = decide.search(sq, offers, market, acc["cash"], weights, end, beta)
    stand = decide.worth(sq, acc["cash"], weights, end, beta)
    chosen = decide.pick(top, stand, {m["name"]: m["sd"] for m in squad + market}, {m["name"]: m["win"] for m in market})
    return dict(acc=acc, squad=squad, offers=offers, market=market, shown=[row(m) for m in shown], e=e, end=end, beta=beta, weights=weights, top=top, stand=stand, chosen=chosen)
