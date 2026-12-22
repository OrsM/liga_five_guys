"""The test of the engine: play real squads forward through the season, one plan a night, and count the points. An account is any of the five managers' squads as it stood on one of the first STARTS
evenings, EVERY few days apart, that have WARM days of log behind them, with the owner's cash or none if he owed; it is played to the last finished jornada. Everything is decided on the log as it stood
that evening. A bid wins if it reaches what the auction really went for (or nobody bought), only free players are bought, a sale takes the offer that stood, or for a player who had none one drawn from
the real offers over value (by rank, so the same for every engine that evening, and nearly so when the log gains or loses a few), from the second evening after he was bought (his first offer comes at the next close), each round fields the eleven the forecast
picks at the last close before its lock, a lock in debt scores 0, and every point pays 100,000.

    python tools/replay.py TREE LOG CACHE OUT         # plays TREE's engine and standing still from every start and account; a line each, kept in OUT
    python tools/replay.py TREE LOG CACHE OUT end     # the same, the engine told that the season ends with the last finished jornada
    python tools/replay.py OLD_OUT NEW_OUT            # what each engine gains over standing still, and the new one over the old, by jornada and over the season

TREE is any checkout, so two engines are compared by running it on each, both ways: the points of a season that ends are the whole account, those of one that goes on leave out what the millions held
will still buy. Standard errors are between squads: the starts overlap, so they add no independent plays."""
import contextlib
import datetime as dt
import functools
import itertools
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

CLOSE, WARM, EVERY, STARTS = "2124", 21, 3, 5
Plays = dict[tuple[str, str], dict[int, Any]]


def main(log: str, cache: str, out: str, season: str = "") -> None:
    d = data.load(log, state.TABLES, cache)
    hist = forecast.rounds(d)
    points = {b[0]: {k: p - a[2].get(k, (0.0, 0.0))[0] for k, (p, _) in b[2].items()} for a, b in zip(hist, hist[1:])}
    evening = {s[:10]: s for s in data.fetches(d, "api_market") if s[11:15] <= CLOSE and s >= data.fetches(d, "api_players_all")[0]}
    sold_for = {(p, at[:10]): float(m) for k, p, at, m in zip(*(d["api_activity"][c] for c in ("kind", "player_id", "at", "amount"))) if k == "buy"}
    ours = {(m.player, m.end[:10]) for m in clearing.closed(d["api_market"], d["api_activity"], data.fetches(d, "api_activity")[-1]) if m.over == 0}
    sold_for = {k: m for k, m in sold_for.items() if k not in ours}
    real_account, tonight = state.account, dict[Any, Any]()
    last = max(points) if season == "end" else max(d["calendario"]["jornada"])

    for f, name in ((forecast, "history"), (forecast, "rounds"), (forecast, "expected"), (forecast, "values"), (ids, "registry"), (clearing, "closed"), (forecast, "trends"), (clearing, "rivals")):
        if hasattr(f, name):
            setattr(f, name, _once(getattr(f, name), tonight))
    ratios = sorted(m / v for t in data.fetches(d, "api_offer") for q in [data.at(d, "api_teams", t)] for v_of in [dict(zip(q["player_team_id"], q["market_value"].tolist()))]
              for o in [data.at(d, "api_offer", t)] for p, m in zip(o["player_team_id"], o["money"].tolist()) for v in [v_of.get(p, 0.0)] if v > 0 and m > 0)

    @functools.lru_cache(1)
    def past(day: str) -> dict[str, Any]:
        """The log as it stood that evening, its calendar without the jornadas after the `last`."""
        q = data.upto(d, evening[day])
        return dict(q, calendario={c: v[q["calendario"]["jornada"] <= last] for c, v in q["calendario"].items()})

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

    def night(x: dict[str, Any], day: str, a: dict[str, Any], v: dict[str, float]) -> dict[str, Any]:
        """The engine's plan of the evening for the account x, which is left as the plan makes it."""
        mine = x["mine"]
        team = {r["player_team_id"]: r["player_id"] for r in a["squad"]}
        stood = {team[o["player_team_id"]]: o["money"] for o in a["offers"]}
        offer = {p: stood.get(p, v.get(p, 0.0) * ratios[int(random.Random(p + day).random() * len(ratios))]) for p in mine if p not in x["fresh"]}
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
        return p

    def know(day: str) -> dict[str, Any]:
        """What the evening holds whatever the account: the next `jornada` to lock after its close and, when that one's points are known, the `field` ({player_id: (ff_id, position, points forecast for it)}))
        and all else the engine works out (`kept`, by `_once`'s keys)."""
        q = past(day)
        jornada = state.lock(data.upto(d, evening[day]), dt.datetime.fromisoformat(day + "T" + CLOSE + "Z"))[0]
        if jornada > max(points):
            return dict(jornada=jornada)
        tonight.clear()
        p = night(dict(mine=squads(day)[state.ME], cash=0.0, fresh=set()), day, real_account(q), value(day))
        pos = {k: plan.POS.get(x, "") for k, x in zip(q["market"]["ff_id"], q["market"]["position"])}
        field, kept = {a: (k, pos[k], float(p["e"][k][0])) for a, k in ids.registry(q)[0].items() if k in p["e"]}, dict[Any, bytes]()
        for k, x in tonight.items():
            with contextlib.suppress(AttributeError, TypeError, pickle.PicklingError):
                kept[k] = pickle.dumps(x)
        return dict(jornada=jornada, field=field, kept=kept)

    days = [x for x in sorted(evening) if (dt.date.fromisoformat(x) - dt.date.fromisoformat(min(evening))).days >= WARM]
    known = dict(zip(days, _each(know, days)))
    accounts = list(itertools.product(days[::EVERY][:STARTS], sorted(set(data.at(d, "api_teams")["manager"]))))
    cores = os.cpu_count() or 1

    def play(part: int) -> list[dict[str, Any]]:
        """One core's part of the accounts, each played with and without the engine (`act`): a row each, its `trace` the (jornada, points, millions held after it) of every jornada, its `elevens` their ff_ids."""
        live = list[dict[str, Any]]()
        for day, tomorrow in itertools.pairwise(days):
            now = known[day]
            if now["jornada"] > max(points):
                break
            tonight.clear()
            tonight.update({k: pickle.loads(x) for k, x in now["kept"].items()})
            a, v = real_account(past(day)), value(day)
            live += [dict(start=day, who=m, act=act, mine=dict(squads(day).get(m, {})), cash=max(a["cash"], 0.0), fresh=set[str](), trace=[], elevens=[])
                     for start, m in accounts[part::cores] if start == day for act in (False, True)]
            for x in live:
                if x["act"]:
                    night(x, day, a, v)
                if known[tomorrow]["jornada"] != now["jornada"]:
                    men = [now["field"][p] for p in x["mine"] if p in now["field"]]
                    plays = lineup.best(np.array([r[1] for r in men]), np.array([[r[2]] for r in men]), np.ones((1, len(men)), bool), False)[1][0] if men and x["cash"] >= 0 else ()
                    eleven = [r[0] for r, on in zip(men, plays) if on]
                    got = sum(points[now["jornada"]].get(k, 0.0) for k in eleven)
                    x["cash"] += 1e5 * got
                    x["elevens"].append(eleven)
                    x["trace"].append((int(now["jornada"]), got, (x["cash"] + sum(v.get(p, 0.0) for p in x["mine"])) / 1e6))
        return [{c: x[c] for c in ("start", "who", "act", "trace", "elevens")} for x in live if x["trace"]]

    rows = sorted((x for part in _each(play, range(cores)) for x in part), key=lambda x: (x["who"], x["start"]))
    Path(out).write_text("".join(json.dumps(x) + "\n" for x in rows))


def _each(work: Callable[[Any], Any], xs: Any) -> list[Any]:
    """work(x) of each x, shared among the cores by processes forked now, which see all that is known here."""
    setattr(sys.modules[__name__], "_work", work)
    with multiprocessing.get_context("fork").Pool() as pool:
        return pool.map(_do, xs, 1)


def _do(x: Any) -> Any:
    """What `_each` left to do, by name, since a pool cannot send a closure."""
    return getattr(sys.modules[__name__], "_work")(x)


def report(name: str, old: Plays, new: Plays) -> None:
    """Prints what the plays `new` ({(start, squad): {jornada: (points, millions)}}) gain on `old`: the mean points and millions of each jornada, then the points of a play and the millions
    it ends with, with the standard error between squads."""
    gain = {k: {j: np.subtract(new[k][j], old[k][j]) for j in sorted(new[k].keys() & old[k].keys())} for k in new.keys() & old.keys()}
    jornadas = sorted({j for g in gain.values() for j in g})
    means = np.array([np.mean([g[j] for g in gain.values() if j in g], 0) for j in jornadas])
    print("%s\n  %-9s" % (name, "jornada") + "".join("%7d" % j for j in jornadas))
    for label, xs in zip(("points", "millions"), means.T):
        print("  %-9s" % label + "".join("%+7.1f" % x for x in xs))
    for label, of in (("points a play", {k: sum(points for points, _ in g.values()) for k, g in gain.items()}), ("millions at the end", {k: g[max(g)][1] for k, g in gain.items()})):
        squads = [np.mean([x for (_, who), x in of.items() if who == w]) for w in sorted({who for _, who in of})]
        print("  %s %+.1f (se %.1f)" % (label, np.mean(squads), np.std(squads, ddof=1) / len(squads) ** 0.5))


def compare(old: str, new: str) -> None:
    """Reports each output against standing still and the new against the old, on the starts and accounts they share."""
    was, now = ([json.loads(x) for x in Path(p).read_text().splitlines()] for p in (old, new))

    def plays(rows: list[dict[str, Any]], act: bool) -> Plays:
        return {(x["start"], x["who"]): {j: (points, millions) for j, points, millions in x["trace"]} for x in rows if x["act"] == act}

    report("old over standing still", plays(was, False), plays(was, True))
    report("new over standing still", plays(now, False), plays(now, True))
    report("new over old", plays(was, True), plays(now, True))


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
        main(*sys.argv[2:])
    elif len(sys.argv) == 3:
        compare(*sys.argv[1:])
