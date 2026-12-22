"""The service's one decision, from the log as it stood at a cut: account -> forecasts (points, values, auction prices) -> the plan. `corestage` serves it and `tools/replay.py`
plays it forward on what happened next, so the test tests exactly the code that serves."""
from typing import Any
import datetime as dt
import numpy as np
from . import clearing, data, decide, forecast, ids, lineup, state

POS = {"portero": "POR", "defensa": "DEF", "mediocampista": "MED", "delantero": "DEL"}

def make(d: dict[str, Any], horizon: int = forecast.H) -> dict[str, Any]:
    """A dict of everything the plan rests on: the account `acc`, my `squad`, standing `offers`, the `market` free to buy (rows of name, pos, e, ff, app; `placed` is our bid, 0 if none, and `placed_win` its chance; `value` is his market value, the bid the app proposes, and `value_win` its chance), the forecasts
    `e` from the next lock on (`skip` rounds are already locked), `end` (value at the horizon), the points a million `beta` (the slope, over the league, of the points after the horizon on market value), the next `close` of the market and `lock` (of `jornada`), the `search` and the plan `chosen`."""
    acc = state.account(d)
    jornada, lock = state.lock(d, acc["cut"])
    pos = {k: POS.get(p, "") for k, p in zip(d["market"]["ff_id"], d["market"]["position"])}
    by_id, slug = ids.registry(d)
    left, skip = max(1, int(max(d["calendario"]["jornada"]) - jornada + 1)), int(jornada - forecast.rounds(d)[-1][0] - 1)
    horizon = min(horizon, left)
    e = {k: v[skip:] for k, v in forecast.expected(d, pos, slug, skip + left).items()}
    now, due, ends = forecast.values(d, (0, max(0, (lock - acc["cut"]).days), 7 * horizon))
    rivals = clearing.rivals(clearing.closed(d["api_market"], d["api_activity"], data.fetches(d, "api_activity")[-1]), forecast.trends(d))
    app = {k: a for a, k in by_id.items()}
    league = [k for k in e if app.get(k) in now]
    beta = max(0.0, float(np.polyfit([now[app[k]] / 1e6 for k in league], [float(e[k][horizon:].sum()) for k in league], 1)[0]))
    def row(r: dict[str, Any]) -> dict[str, Any]:
        k = by_id.get(r["player_id"], "")
        return dict(name=r["player_name_full"], pos=pos.get(k, ""), e=e.get(k, np.zeros(horizon))[:horizon], ff=k, app=r["player_id"])
    squad = [row(r) for r in acc["squad"]]
    offers = [dict(name=r["player_name_full"], money=o["money"], expires_at=o.get("expires_at", "")) for o in acc["offers"] for r in acc["squad"] if r["player_team_id"] == o["player_team_id"]]
    market = [dict(row(m), ask=min(m["sale_price"], m["market_value"]), value=m["market_value"], placed=m["bid_money"] if m["bid_money"] > 0 else 0.0, expires_at=m["expires_at"], closes=dt.datetime.fromisoformat(m["expires_at"])) for m in acc["market"] if m["player_id"] not in {r["player_id"] for r in acc["squad"]}]
    market = [m if m["closes"] < lock else dict(m, e=m["e"] * (np.arange(horizon) > 0)) for m in market if m["pos"]]
    close = min((m["closes"] for m in market), default=lock)
    later = decide.closes(close, lock) > 1
    end = {r["name"]: ends.get(r["app"], 0.0) for r in squad + market}
    sq = [(r["name"], r["pos"], r["e"]) for r in squad if r["pos"]]
    men, held, own = sq + [(m["name"], m["pos"], m["e"]) for m in market], np.array([True] * len(sq) + [m["placed"] > 0 for m in market]), np.eye(len(sq) + len(market), dtype=bool)[len(sq):]
    having, without = lineup.best(np.array([x[1] for x in men]), np.array([x[2] for x in men]), np.concatenate([held | own, held & ~own]), later)[0].sum(1).reshape(2, -1).tolist()
    for m, more, less in zip(market, having, without):
        gain, others = more - less + beta * end[m["name"]] / 1e6, rivals(m["app"], m["expires_at"][:10])
        m["placed_win"], m["value_win"] = (clearing.chance(others, m[x] / m["ask"]) if m[x] else None for x in ("placed", "value"))
        m["bid"], m["win"] = clearing.best_bid(others, lambda q: gain - beta * m["ask"] * q / 1e6)
        m["price"] = m["ask"] * m["bid"]
    search = decide.Search(sq, offers, market, acc["cash"], end, beta, {r["name"]: due.get(r["app"], 0.0) for r in squad + market}, decide.DEBT * sum(r["market_value"] for r in acc["squad"]), later)
    if [r for r in squad if not r["ff"]]:
        raise SystemExit("players not linked across the sources: %s" % [r["name"] for r in squad if not r["ff"]])
    return dict(acc=acc, squad=squad, offers=offers, market=market, e=e, end=end, beta=beta, skip=skip, jornada=jornada, close=close, lock=lock, search=search, chosen=search.best()[0])
