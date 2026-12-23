"""The service's one decision, from the log as it stood at a cut: account -> forecasts (points, values, auction prices) -> the plan. `corestage` serves it and `tools/replay.py`
plays it forward on what happened next, so the test tests exactly the code that serves."""
from typing import Any
import datetime as dt
import functools
import numpy as np
from . import clearing, data, decide, forecast, ids, lineup, state

@functools.lru_cache(1)
def evening(d: data.Log) -> dict[str, Any]:
    """What the log says when it ends, whatever the account: the next `lock` and its `jornada`, the forecasts `e` ({ff_id: points in each round from that one on}), the values `due` at the lock and `ends` at the `horizon`, the points a million `beta` (the slope, over the
    `league`'s market values in millions, of the points after the horizon), what the `rivals` pay, and each player's position `pos` and ff_id `by`."""
    cut = dt.datetime.fromisoformat(max(d["fetch"]["observed_at"]))
    (jornada, lock), (by, slug), rounds = state.lock(d, cut), ids.registry(d), forecast.rounds(d)
    pos = {k: {"portero": "POR", "defensa": "DEF", "mediocampista": "MED", "delantero": "DEL"}.get(p, "") for k, p in zip(d["market"]["ff_id"], d["market"]["position"])}
    left, skip = max(1, int(max(d["calendario"]["jornada"]) - jornada + 1)), int(jornada - rounds[-1][0] - 1)
    horizon, known = min(forecast.H, left), forecast.history(d, by, slug)
    e = {k: v[skip:] for k, v in forecast.expected(d, rounds, pos, by, slug, skip + left).items()}
    now, due, ends = forecast.values(known, (0, max(0, (lock - cut).days), 7 * horizon))
    league = {k: now[a] / 1e6 for a, k in by.items() if k in e and a in now}
    beta = max(0.0, float(np.polyfit(list(league.values()), [e[k][horizon:].sum() for k in league], 1)[0]))
    return dict(jornada=jornada, lock=lock, e=e, due=due, ends=ends, horizon=horizon, beta=beta, league=league, rivals=clearing.rivals(clearing.closed(d), forecast.trends(known)), pos=pos, by=by)

def make(d: data.Log, acc: dict[str, Any]) -> dict[str, Any]:
    """The plan of the evening for the account `acc` (as `state.account` gives it), and all it rests on: what `evening` says, my `squad`, standing `offers`, the `market` free to buy (rows of name, pos, e, ff, app, `end`, his value at the horizon, and `due`, at the lock; `price` is the bid to make, the lowest taken or one over it rounded up to 0.01 million, and `win` its chance; `placed` is our bid, 0 if none, and `placed_win` its chance; `value` is his market value, the bid the app
    proposes, and `value_win` its chance), the next `close` of the market, the `search` and the plan `chosen`. A bid is priced at `beta` or, when it is more, at what a million `saved` for a later close adds to our own elevens up to the horizon."""
    known = evening(d)
    e, pos, horizon, lock, beta, league, rivals = (known[x] for x in ("e", "pos", "horizon", "lock", "beta", "league", "rivals"))
    def row(r: dict[str, Any]) -> dict[str, Any]:
        k = known["by"].get(r["player_id"], "")
        return dict(name=r["player_name_full"], pos=pos.get(k, ""), e=e.get(k, np.zeros(horizon))[:horizon], ff=k, app=r["player_id"], end=known["ends"].get(r["player_id"], 0.0), due=known["due"].get(r["player_id"], 0.0))
    squad = [row(r) for r in acc["squad"]]
    offers = [dict(name=r["player_name_full"], money=o["money"], expires_at=o["expires_at"]) for o in acc["offers"] for r in acc["squad"] if r["player_team_id"] == o["player_team_id"]]
    market = [dict(row(m), ask=min(m[x] for x in state.LEAST), value=m["market_value"], placed=m["bid_money"] if m["bid_money"] > 0 else 0.0, expires_at=m["expires_at"], closes=dt.datetime.fromisoformat(m["expires_at"])) for m in acc["market"] if m["player_id"] not in {r["player_id"] for r in acc["squad"]}]
    market = [m if m["closes"] < lock else dict(m, e=m["e"] * (np.arange(horizon) > 0)) for m in market if m["pos"]]
    close = min((m["closes"] for m in market), default=lock)
    later = lock - close > dt.timedelta(days=1)
    sq = [(r["name"], r["pos"], r["e"]) for r in squad if r["pos"]]
    men, held, own = sq + [(m["name"], m["pos"], m["e"]) for m in market], np.array([True] * len(sq) + [m["placed"] > 0 for m in market]), np.eye(len(sq) + len(market), dtype=bool)[len(sq):]
    having, without = lineup.best(np.array([x[1] for x in men]), np.array([x[2] for x in men]), np.concatenate([held | own, held & ~own]), later)[0].sum(1).reshape(2, -1).tolist()
    ours, there = [*sq, *((k, pos[k], e[k][:horizon] * (np.arange(horizon) >= (not later))) for k in league)], np.eye(len(sq) + len(league), dtype=bool)[len(sq):] | (np.arange(len(sq) + len(league)) < len(sq))
    saved = max(beta, float(np.polyfit(list(league.values()), lineup.best(np.array([x[1] for x in ours]), np.array([x[2] for x in ours]), there, later)[0].sum(1), 1)[0]))
    for m, more, less in zip(market, having, without):
        gain, others = more - less + beta * m["end"] / 1e6, rivals(m["app"], m["expires_at"][:10])
        m["placed_win"], m["value_win"] = (clearing.chance(others, m[x] / m["ask"]) if m[x] else None for x in ("placed", "value"))
        over = clearing.best_bid(others, lambda q: gain - saved * m["ask"] * q / 1e6)
        m["price"] = m["ask"] if over == 1.0 else -(-round(m["ask"] * over) // 10000) * 1e4
        m["win"] = clearing.chance(others, m["price"] / m["ask"])
    search = decide.Search(sq, offers, market, acc["cash"], {r["name"]: r["end"] for r in squad + market}, beta, {r["name"]: r["due"] for r in squad + market}, decide.DEBT * sum(r["market_value"] for r in acc["squad"]), later)
    if lost := [r["name"] for r in squad if not r["ff"]]:
        raise SystemExit("players not linked across the sources: %s" % lost)
    return dict(known, acc=acc, squad=squad, offers=offers, market=market, close=close, search=search, chosen=search.best()[0])
