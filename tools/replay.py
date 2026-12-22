"""The test of the engine: play real squads forward from past evenings, one plan a night, and count the points. An account is any of the five managers' squads as it stood on one of the evenings EVERY few
days apart, with the owner's cash or none if he owed; it is played for as many jornadas as the engine plans ahead. Everything is decided on the log as it stood that evening. A bid wins if it reaches what the
auction really went for (or nobody bought, or we did), only free players are bought, a sale takes the offer that stood, or for a player who had none one drawn from the real offers over value (the same for every
engine that evening), from the second evening after he was bought (his first offer comes at the next close), each round fields the eleven the forecast picks at the last close before its lock, a lock in debt scores 0, and every point pays 100,000.

    python tools/replay.py TREE LOG CACHE OUT      # plays TREE's engine and standing still from every start and account; a line each, kept in OUT
    python tools/replay.py OUT OUT                 # the second engine less the first, on the same starts and accounts, with its standard error

TREE is any checkout, so two engines are compared by running it on each."""
import contextlib
import datetime as dt
import functools
import json
import multiprocessing
import os
import pickle
import random
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path[:0] = [sys.argv[1]] if len(sys.argv) > 4 else [str(Path(__file__).resolve().parents[1])]
import numpy as np  # noqa: E402
from core import clearing, data, forecast, ids, lineup, plan, state  # noqa: E402

CLOSE, EVERY = "2124", 3


def main(log: str, cache: str, out: str) -> None:
    d = data.load(log, state.TABLES, cache)
    hist = forecast.rounds(d)
    points = {b[0]: {k: p - a[2].get(k, (0.0, 0.0))[0] for k, (p, _) in b[2].items()} for a, b in zip(hist, hist[1:])}
    evening = {s[:10]: s for s in data.fetches(d, "api_market") if s[11:15] <= CLOSE and s >= data.fetches(d, "api_players_all")[0]}
    sold_for = {(p, at[:10]): float(m) for k, p, at, m in zip(*(d["api_activity"][c] for c in ("kind", "player_id", "at", "amount"))) if k == "buy"}
    ours = {(m.player, m.end[:10]) for m in clearing.closed(d["api_market"], d["api_activity"], data.fetches(d, "api_activity")[-1]) if m.over == 0}
    sold_for = {k: m for k, m in sold_for.items() if k not in ours}
    real_account, tonight = state.account, dict[Any, Any]()
    for f, name in ((forecast, "history"), (forecast, "rounds"), (forecast, "expected"), (forecast, "values"), (ids, "registry"), (clearing, "closed"), (forecast, "trends"), (clearing, "rivals")):
        if hasattr(f, name):
            setattr(f, name, _once(getattr(f, name), tonight))
    ratios = [m / v for t in data.fetches(d, "api_offer") for q in [data.at(d, "api_teams", t)] for v_of in [dict(zip(q["player_team_id"], q["market_value"].tolist()))]
              for o in [data.at(d, "api_offer", t)] for p, m in zip(o["player_team_id"], o["money"].tolist()) for v in [v_of.get(p, 0.0)] if v > 0 and m > 0]
    past = functools.lru_cache(1)(lambda day: data.upto(d, evening[day]))

    def value(day: str) -> dict[str, float]:
        v = data.at(past(day), "api_players_all")
        return dict(zip(v["player_id"], v["market_value"].tolist()))

    def squads(day: str) -> dict[str, dict[str, str]]:
        """{manager: {player_id: name}} of the evening."""
        t, out = data.at(past(day), "api_teams"), dict[str, dict[str, str]]()
        for m, p, n in zip(t["manager"], t["player_id"], t["player_name_full"]):
            if p:
                out.setdefault(m, {})[p] = n
        return out

    def night(x: dict[str, Any], day: str, a: dict[str, Any], v: dict[str, float]) -> None:
        """The account x after the engine's plan of the evening."""
        mine = x["mine"]
        team = {r["player_team_id"]: r["player_id"] for r in a["squad"]}
        stood = {team[o["player_team_id"]]: o["money"] for o in a["offers"]}
        offer = {p: stood.get(p, v.get(p, 0.0) * random.Random(p + day).choice(ratios)) for p in mine if p not in x["fresh"]}
        sim = dict(a, cash=x["cash"], market=[m for m in a["market"] if m["seller"] == "marketPlayerLeague"], offers=[dict(player_team_id=p, money=m) for p, m in offer.items() if m],
                   squad=[dict(manager=state.ME, player_id=p, player_name_full=n, market_value=v.get(p, 0.0), player_team_id=p) for p, n in mine.items()])
        setattr(state, "account", lambda _: sim)
        p = plan.make(past(day))
        setattr(state, "account", real_account)
        sold, bids = p["chosen"][1]
        rows = {m["name"]: m for m in p["market"]}
        for k in [k for k, n in mine.items() if n in sold]:
            x["cash"] += offer[k]
            del mine[k]
        won = [n for n in bids if rows[n]["price"] >= sold_for.get((rows[n]["app"], day), 0.0)]
        for n in won:
            x["cash"] -= rows[n]["price"]
            mine[rows[n]["app"]] = n
        x["fresh"] = {rows[n]["app"] for n in won}

    def score(x: dict[str, Any], day: str, r: Any, left: int) -> None:
        """The account x after the jornada r, fielded on the evening's forecast."""
        q = past(day)
        by, slug = ids.registry(q)
        pos = {k: plan.POS.get(p, "") for k, p in dict(zip(q["market"]["ff_id"], q["market"]["position"])).items()}
        e = forecast.expected(q, pos, slug, left)
        ahead = int(r - forecast.rounds(q)[-1][0] - 1)
        squad = [(by[p], pos[by[p]], float(e[by[p]][ahead])) for p in x["mine"] if by.get(p) in e]
        got = sum(points[r].get(p[0], 0.0) for p in lineup.best(squad)[1]) if x["cash"] >= 0 else 0.0
        x.update(points=x["points"] + got, cash=x["cash"] + 1e5 * got, rounds=x["rounds"] + 1)

    first = min(evening)
    days = [x for x in sorted(evening) if (dt.date.fromisoformat(x) - dt.date.fromisoformat(first)).days >= 7 * (forecast.H + 2)]

    def know(day: str) -> tuple[Any, dict[Any, bytes]]:
        """(the next jornada to lock after the evening's close, all the engine works out that evening whatever the account, by `_once`'s keys; nothing when the jornada's points are not known)"""
        r = state.lock(past(day), dt.datetime.strptime(day + "T2124+0000", "%Y-%m-%dT%H%M%z"))[0]
        tonight.clear()
        if r <= max(points):
            night(dict(mine=squads(day)[state.ME], cash=0.0, fresh=set()), day, real_account(past(day)), value(day))
        kept = dict[Any, bytes]()
        for k, x in tonight.items():
            with contextlib.suppress(AttributeError, TypeError, pickle.PicklingError):
                kept[k] = pickle.dumps(x)
        return r, kept

    known = dict(zip(days, _each(know, days)))
    who, cores = sorted(set(data.at(d, "api_teams")["manager"])), os.cpu_count() or 1

    def play(part: int) -> list[dict[str, Any]]:
        """One core's part of the accounts (a manager's squad from a start), each played with and without the engine: a row of the engine's gain for each."""
        live, done = list[dict[str, Any]](), list[dict[str, Any]]()
        for i, (day, tomorrow) in enumerate(zip(days, days[1:])):
            (r, kept), then = known[day], known[tomorrow][0]
            if r > max(points):
                break
            tonight.clear()
            tonight.update({k: pickle.loads(x) for k, x in kept.items()})
            a, v = real_account(past(day)), value(day)
            if i % EVERY == 0:
                live += [dict(start=day, who=m, act=act, mine=dict(squads(day).get(m, {})), cash=max(a["cash"], 0.0), points=0.0, rounds=0, fresh=set[str]())
                         for k, m in enumerate(who) if (i // EVERY * len(who) + k) % cores == part for act in (False, True)]
            for x in live:
                if x["act"]:
                    night(x, day, a, v)
                if then != r:
                    score(x, day, r, a["rounds_left"])
            ended = [x for x in live if x["rounds"] == forecast.H or tomorrow == days[-1] or then > max(points)]
            for x in ended:
                x["wealth"] = (x["cash"] + sum(v.get(p, 0.0) for p in x["mine"])) / 1e6
            done += [x for x in ended if x["rounds"]]
            live = [x for x in live if x not in ended]
        still = {(x["start"], x["who"]): x for x in done if not x["act"]}
        return [dict(start=x["start"], who=x["who"], rounds=x["rounds"], points=x["points"] - s["points"], wealth=x["wealth"] - s["wealth"])
                for x in done if x["act"] for s in [still[x["start"], x["who"]]]]

    rows = sorted((x for part in _each(play, range(cores)) for x in part), key=lambda x: (x["who"], x["start"]))
    Path(out).write_text("".join(json.dumps(x) + "\n" for x in rows))
    report({(x["start"], x["who"]): (x["rounds"], x["points"], x["wealth"]) for x in rows})


def _each(work: Callable[[Any], Any], xs: Any) -> list[Any]:
    """work(x) of each x, shared among the cores by processes forked now, which see all that is known here."""
    setattr(sys.modules[__name__], "_work", work)
    with multiprocessing.get_context("fork").Pool() as pool:
        return pool.map(_do, xs, 1)


def _do(x: Any) -> Any:
    """What `_each` left to do, by name, since a pool cannot send a closure."""
    return getattr(sys.modules[__name__], "_work")(x)


def report(gains: dict[tuple[str, str], tuple[int, float, float]]) -> None:
    """Prints the gain in points a jornada and millions a jornada, by start and overall, each start or account weighing by its jornadas. Two standard errors: of the starts' means and of the
    accounts' means; starts whose jornadas overlap are not independent, so believe the larger."""
    def means(part: int) -> dict[str, Any]:
        """{start or account: (points, millions) a jornada}"""
        groups = sorted({k[part] for k in gains})
        return {u: np.sum([g[1:] for k, g in gains.items() if k[part] == u], 0) / sum(g[0] for k, g in gains.items() if k[part] == u) for u in groups}

    starts, accounts = means(0), means(1)
    for u, (p, w) in (starts | accounts).items():
        print("%-18s %+.2f points %+.2fM a jornada" % (u, p, w))
    whole = np.sum([g[1:] for g in gains.values()], 0) / sum(g[0] for g in gains.values())
    se = [[float(np.std([x[c] for x in m.values()], ddof=1) / len(m) ** 0.5) for m in (starts, accounts)] for c in (0, 1)]
    print("%d starts, %d accounts: %+.2f points (se %.2f, %.2f) %+.2fM (se %.2f, %.2f) a jornada" % (len(starts), len(accounts), whole[0], *se[0], whole[1], *se[1]))


def compare(old: str, new: str) -> None:
    a, b = ({(x["start"], x["who"]): x for x in map(json.loads, Path(p).read_text().splitlines())} for p in (old, new))
    report({k: (b[k]["rounds"], b[k]["points"] - a[k]["points"], b[k]["wealth"] - a[k]["wealth"]) for k in a.keys() & b.keys()})


def _once(f: Any, tonight: dict[Any, Any]) -> Any:
    """f with its results kept in `tonight`, by its name and plain arguments, until that is emptied for the next evening: every account sees the same log."""
    def g(d: Any, *a: Any) -> Any:
        key = (f.__module__, f.__name__, *(x for x in a if isinstance(x, (int, float, str, tuple))))
        if key not in tonight:
            tonight[key] = f(d, *a)
        return tonight[key]
    return g


if __name__ == "__main__":
    if len(sys.argv) > 4:
        main(*sys.argv[2:5])
    elif len(sys.argv) == 3:
        compare(*sys.argv[1:])
