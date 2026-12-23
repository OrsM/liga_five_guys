"""The service's one decision, from the log as it stood at a cut: account -> forecasts (points, values, auction prices) -> the plan. `corestage` serves it and `tools/replay.py` plays it forward on what happened next, so the test tests exactly the code that serves."""
from collections.abc import Iterable, Iterator
from typing import Any
import datetime as dt
import numpy as np
from . import clearing, data, decide, forecast, ids, lineup, state

def looks(d: data.Log) -> list[str]:
    """The stamps of the evenings of the log, in order: the last look at the market before each close, once the values of all players are read, and the end of the log."""
    ends, seen = np.unique([data.minute(t) for t in set(state.free(d)["expires_at"].tolist())]), data.fetches(d, "api_market")
    last = np.searchsorted([data.minute(t) for t in seen], ends[ends <= d.minutes[-1]], "right") - 1
    return sorted({seen[i] for i in last.tolist() if i >= 0 and seen[i] >= data.fetches(d, "api_players_all")[0]} | {d.stamps[-1]})

def walk(s: forecast.Season, looks: Iterable[str]) -> Iterator[dict[str, Any]]:
    """What the log of `s` said at each of `looks`, stamps in time order, whatever the account: the moment `when`, the next `lock` and its `jornada` (it locks at the first kickoff of its main block; once the last has locked, the one after it, at that lock), the forecasts `e` ({ff_id: points in each round from that one on}), the values `due` at the lock and `ends` at the `horizon`, the points a million `beta` (the slope, over the
    `league`'s market values in millions, of the points after the horizon, each round's as many times more as money in the managers' hands has `grown` by then, a week a round), what the `rivals` pay, the `prices` to come (`Prices.values`), and each player's position `pos` and ff_id `by`."""
    auctions, prices, by, men, done, w = clearing.Auctions(s.log, s.apps), forecast.Prices(s), s.by, s.men.names, list[Any](), None
    for when in looks:
        now, before = data.minute(when), done
        block, done = s.calendar.blocks(now), s.rounds(now)
        jornada, lock = min(((j, ks[0]) for j, ks in block.items() if ks[0] > now), key=lambda x: x[1], default=(max(block) + 1, max(ks[0] for ks in block.values())))
        left, skip = max(1, int(s.calendar.round[s.calendar.seen <= now].max() - jornada + 1)), int(jornada - done[-1][0] - 1)
        horizon = min(forecast.H, left)
        ks, points, w = s.expected(now, done, block, skip + left, w if done == before else None)
        row, paid = ids.latest(ks, np.arange(len(ks)), len(men) + 1), data.at(s.log, "api_players_all", when)
        for k, weeks in zip(row[by[s.apps.of(paid, "player_id")]].tolist(), paid["weeks"].tolist()):
            for j, got in (x.split(":") for x in weeks.split() if k >= 0):
                if 0 <= (n := int(j) - done[-1][0] - 1) < skip + left:
                    points[k, n] = float(got)
        worth, due, ends = prices.values(now, (0, max(0, int((lock - now) // data.DAY)), 7 * horizon))
        mine, (was, came) = np.flatnonzero((row[by] >= 0) & np.isfinite(worth)), prices.grown[prices.at(now)[0] - 1]
        e, slope = points[:, skip:], np.polyfit(worth[mine] / 1e6, points[row[by[mine]], skip + horizon:] @ (came / was) ** np.arange(1, left - horizon + 1), 1)[0]
        yield dict(when=when, prices=lambda days, now=now: prices.values(now, days), jornada=jornada, lock=dt.datetime.fromtimestamp(lock * 60, dt.UTC), e=dict(zip([men[k] for k in ks], e)), horizon=horizon, beta=max(0.0, float(slope)),
                   **{k: {s.apps.names[a]: float(v[a]) for a in np.flatnonzero(np.isfinite(worth)).tolist()} for k, v in (("due", due), ("ends", ends))}, league={men[by[a]]: float(worth[a]) / 1e6 for a in mine.tolist()},
                   rivals=clearing.rivals(auctions.known(now), prices, now, s.apps), pos=dict(zip(men, s.pos.tolist())), by={s.apps.names[a]: men[k] for a, k in enumerate(by.tolist()) if k >= 0})

def make(known: dict[str, Any], accounts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The plan of the evening `known` (from `walk`) for each of `accounts` (as `state.account` gives them), and all it rests on: what `walk` says, my `squad`, standing `offers`, the `market` free to buy (rows of name, pos, e, ff, app, `end`, his value at the horizon, and `due`, at the lock; `price` is the bid to make, the lowest taken or one over it rounded up to 0.01 million, and `win` its chance; `placed` is our bid, 0 if none, and `placed_win` its chance; `value` is his market value, the bid the app
    proposes, and `value_win` its chance), the next `close` of the market, what `decide.Table` asks for and the plan `chosen`. A bid is priced at `beta` or, when it is more, at what a million `saved` for a later close adds to our own elevens up to the horizon."""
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
        market = [dict(r, e=r["e"] * ((np.arange(horizon) > 0) | (closes < lock)), ask=min(m[x] for x in state.LEAST), value=m["market_value"], placed=m["bid_money"] if m["bid_money"] > 0 else 0.0, expires_at=m["expires_at"], closes=closes)
                  for m in acc["market"] if m["player_id"] not in mine for r, closes in [(row(m), dt.datetime.fromisoformat(m["expires_at"]))] if r["pos"]]
        later = lock - (close := min((m["closes"] for m in market), default=lock)) > dt.timedelta(days=1)
        made.append(dict(known, acc=acc, squad=squad, offers=offers, market=market, close=close, cash=acc["cash"], later=later, credit=decide.DEBT * later * sum(r["market_value"] for r in acc["squad"])))
    table, who, there = decide.Table(made), np.arange(len(made)), [np.array([pos[k] == q for k in league]) for q in lineup.PLACES]
    ours = lineup.changed(table.tops(who, table.mine), [(np.array([e[k][:horizon] for k in league]).T * (np.arange(horizon) >= ~table.later[:, None])[..., None])[:, :, at] for at in there], True)
    saved = np.maximum(beta, np.polyfit(np.concatenate([np.array(list(league.values()))[at] for at in there]), ours.T, 1)[0]).tolist()
    others = {x: known["rivals"](*x) for x in {(m["app"], m["expires_at"]) for p in made for m in p["market"]}}
    adds = np.where(table.placed, *(table.change(who, table.mine | table.placed, more) for more in (False, True))).tolist()
    for p, million, more in zip(made, saved, map(dict, map(zip, table.names, adds))):
        for m in p["market"]:
            rivals, gain, ask = others[m["app"], m["expires_at"]], more[m["name"]] + beta * m["end"] / 1e6, m["ask"]
            m["placed_win"], m["value_win"] = (clearing.chance(rivals, m[x] / ask) if m[x] else None for x in ("placed", "value"))
            over = clearing.best_bid(rivals, lambda q: gain - million * ask * q / 1e6)
            m["price"] = ask if over == 1.0 else -(-round(ask * over) // 10000) * 1e4
            m["win"] = clearing.chance(rivals, m["price"] / ask)
    return [dict(p, chosen=chosen) for p, chosen in zip(made, decide.Table(made).best())]
