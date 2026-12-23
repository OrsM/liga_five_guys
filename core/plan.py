"""The service's one decision, from the log as it stood at a cut: account -> forecasts (points, values, auction prices) -> the plan. `corestage` serves it and `tools/replay.py`
plays it forward on what happened next, so the test tests exactly the code that serves."""
from bisect import bisect_right
from collections.abc import Iterable, Iterator
from typing import Any
import datetime as dt
import functools
import numpy as np
from . import clearing, data, decide, forecast, ids, state

def looks(d: data.Log) -> list[str]:
    """The stamps of the evenings of the log, in order: the last look at the market before each close, once the values of all players are read, and the end of the log."""
    ends, seen = np.unique([data.minute(t) for t in set(state.free(d)["expires_at"].tolist())]), data.fetches(d, "api_market")
    last = np.searchsorted([data.minute(t) for t in seen], ends[ends <= d.minutes[-1]], "right") - 1
    return sorted({seen[i] for i in last.tolist() if i >= 0 and seen[i] >= data.fetches(d, "api_players_all")[0]} | {d.stamps[-1]})

def walk(s: forecast.Season, looks: Iterable[str]) -> Iterator[dict[str, Any]]:
    """What the log of `s` said at each of `looks`, stamps in time order, whatever the account: the moment `when`, the next `lock` and its `jornada` (it locks at the first kickoff of its main block; once the last has locked, the one after it, at that lock), the forecasts `e` ({ff_id: points in each round from that one on}), the values `due` at the lock and `ends` at the `horizon`, the points a million `beta` (the slope, over the
    `league`'s market values in millions, of the points after the horizon), what the `rivals` pay, the `prices` to come (`Prices.values`), and each player's position `pos` and ff_id `by`."""
    d = s.log
    links, auctions, market = ids.registry(s), clearing.Auctions(d, s.apps), d["market"]
    places, of = np.array([forecast.POSITIONS.get(p, "") for p in market["position"]], object), s.men.of(market, "ff_id")
    prices, done, w = forecast.Prices(s), list[Any](), None
    for when in looks:
        now, i = data.minute(when), bisect_right(d.stamps, when) - 1
        (by, slug), block, before, done, rows = links(now), s.calendar.blocks(now), done, s.rounds(now), slice(int(np.searchsorted(market.held["observed_at"], i, "right")))
        jornada, lock = min(((j, ks[0]) for j, ks in block.items() if ks[0] > now), key=lambda x: x[1], default=(max(block) + 1, max(ks[0] for ks in block.values())))
        pos = ids.latest(of[rows], places[rows], len(s.men), "")
        left, skip = max(1, int(s.calendar.round[s.calendar.seen <= now].max() - jornada + 1)), int(jornada - done[-1][0] - 1)
        horizon = min(forecast.H, left)
        ks, points, w = s.expected(now, done, block, pos, slug, skip + left, w if done == before else None)
        row, paid = ids.latest(ks, np.arange(len(ks)), len(s.men) + 1), data.at(d, "api_players_all", when)
        said = [" " + x for x in paid["weeks"].tolist()]
        everything = "".join(said)
        for n, tag in ((n, tag) for n in range(skip + left) for tag in [" %d:" % (done[-1][0] + 1 + n)] if tag in everything):
            for k, x in zip(row[by[s.apps.of(paid, "player_id")]].tolist(), said):
                if k >= 0 and tag in x:
                    points[k, n] = float(x.split(tag)[1].split()[0])
        worth, due, ends = prices.values(now, (0, max(0, int((lock - now) // data.DAY)), 7 * horizon))
        mine = np.flatnonzero((row[by] >= 0) & np.isfinite(worth))
        e, slope = points[:, skip:], np.polyfit(worth[mine] / 1e6, points[row[by[mine]], skip + horizon:].sum(1), 1)[0]
        yield dict(when=when, prices=functools.partial(prices.values, now), jornada=jornada, lock=dt.datetime.fromtimestamp(lock * 60, dt.UTC), e=dict(zip([s.men.names[k] for k in ks], e)), horizon=horizon, beta=max(0.0, float(slope)),
                   **{k: {s.apps.names[a]: float(v[a]) for a in np.flatnonzero(np.isfinite(worth)).tolist()} for k, v in (("due", due), ("ends", ends))}, league={s.men.names[by[a]]: float(worth[a]) / 1e6 for a in mine.tolist()},
                   rivals=clearing.rivals(auctions.known(now), prices, now, s.apps), pos=dict(zip(s.men.names, pos.tolist())), by={s.apps.names[a]: s.men.names[k] for a, k in enumerate(by.tolist()) if k >= 0})

def make(known: dict[str, Any], accounts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The plan of the evening `known` (from `walk`) for each of `accounts` (as `state.account` gives them), and all it rests on: what `walk` says, my `squad`, standing `offers`, the `market` free to buy (rows of name, pos, e, ff, app, `end`, his value at the horizon, and `due`, at the lock; `price` is the bid to make, the lowest taken or one over it rounded up to 0.01 million, and `win` its chance; `placed` is our bid, 0 if none, and `placed_win` its chance; `value` is his market value, the bid the app
    proposes, and `value_win` its chance), the next `close` of the market, the `search` and the plan `chosen`. A bid is priced at `beta` or, when it is more, at what a million `saved` for a later close adds to our own elevens up to the horizon."""
    e, pos, horizon, lock, beta, league = (known[x] for x in ("e", "pos", "horizon", "lock", "beta", "league"))
    def row(r: dict[str, Any]) -> dict[str, Any]:
        k = known["by"].get(r["player_id"], "")
        return dict(name=r["player_name_full"], pos=pos.get(k, ""), e=e.get(k, np.zeros(horizon))[:horizon], ff=k, app=r["player_id"], end=known["ends"].get(r["player_id"], 0.0), due=known["due"].get(r["player_id"], 0.0))
    made = []
    for acc in accounts:
        mine, squad = {r["player_id"] for r in acc["squad"]}, [row(r) for r in acc["squad"]]
        if lost := [r["name"] for r in squad if not r["ff"]]:
            raise SystemExit("players not linked across the sources: %s" % lost)
        offers = [dict(name=r["player_name_full"], money=o["money"], expires_at=o["expires_at"]) for o in acc["offers"] for r in acc["squad"] if r["player_team_id"] == o["player_team_id"]]
        market = [dict(row(m), ask=min(m[x] for x in state.LEAST), value=m["market_value"], placed=m["bid_money"] if m["bid_money"] > 0 else 0.0, expires_at=m["expires_at"], closes=dt.datetime.fromisoformat(m["expires_at"])) for m in acc["market"] if m["player_id"] not in mine]
        market = [m if m["closes"] < lock else dict(m, e=m["e"] * (np.arange(horizon) > 0)) for m in market if m["pos"]]
        close = min((m["closes"] for m in market), default=lock)
        search = decide.Search([(r["name"], r["pos"], r["e"]) for r in squad if r["pos"]], offers, market, acc["cash"], {r["name"]: r["end"] for r in squad + market}, beta,
                               {r["name"]: r["due"] for r in squad + market}, decide.DEBT * sum(r["market_value"] for r in acc["squad"]), lock - close > dt.timedelta(days=1))
        made.append(dict(known, acc=acc, squad=squad, offers=offers, market=market, close=close, search=search))
    table, rich = decide.Table([p["search"] for p in made]), np.array(list(league.values()))
    gains, ours = table.gains(np.array([pos[k] for k in league]), np.array([e[k][:horizon] for k in league]))
    saved = np.maximum(beta, (ours - ours.mean(1, keepdims=True)) @ (rich - rich.mean()) / ((rich - rich.mean()) ** 2).sum())
    sale = dict[tuple[str, str], list[Any]]()
    for p, points, million in zip(made, gains, saved.tolist()):
        for m, more in zip(p["market"], points):
            sale.setdefault((m["app"], m["expires_at"]), []).append((m, more + beta * m["end"] / 1e6, million))
    for listing, asked in sale.items():
        others, ask = known["rivals"](*listing), asked[0][0]["ask"]
        over = clearing.best_bid(others, lambda q: np.array([[x[1]] for x in asked]) - np.array([[x[2]] for x in asked]) * ask * q / 1e6)
        for (m, _, _), bid in zip(asked, over.tolist()):
            m["placed_win"], m["value_win"] = (clearing.chance(others, m[x] / ask) if m[x] else None for x in ("placed", "value"))
            m["price"] = ask if bid == 1.0 else -(-round(ask * bid) // 10000) * 1e4
            m["win"] = clearing.chance(others, m["price"] / ask)
    table.price()
    return [dict(p, chosen=chosen) for p, chosen in zip(made, table.best())]
