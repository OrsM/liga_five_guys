"""The test of the engine: play real squads forward through the season, one plan for each close of the market, and count the points. An account is any of the five managers' squads as it stood before one of the
first STARTS closes, EVERY few closes apart, that have WARM closes of log behind them, with the owner's cash or none if he owed; it is played to the last finished jornada. The plan is the service's own, `plan.make` of
the log as it stood at the last look before the close and of the account, and what it says holds here: the close and the lock ahead, the prices bid, the sales made. Only what the log cannot say of a played account is
made up here: a player who had no offer gets one drawn from the real offers over value (by rank, so the same for every engine that evening, and nearly so when the log gains or loses a few), from the second evening
after he was bought (his first offer comes at the next close). Then the world answers: a bid wins if it reaches what the auction really went for, each round fields the best eleven of the men held at its lock, a lock
in debt scores 0, and every point pays 100,000. The same elevens are also counted `fair`: each man who played gets his mean points a game over the season
instead of that match's, which leaves out most of the luck of a single match and none of the choice of men. Standing still is the same play with nothing on sale and no offers.
The engine works out what an evening says of the league once, for the first account asked, and every other finds it.

    python tools/replay.py TREE LOG OUT         # plays TREE's engine and standing still from every start and account; a line each, kept in OUT
    python tools/replay.py TREE LOG OUT end     # the same, the engine told that the season ends with the last finished jornada
    python tools/replay.py OLD_OUT NEW_OUT            # what each engine gains over standing still, and the new one over the old, by jornada and over the season

LOG is the store ingest.parse keeps. TREE is any checkout whose engine is asked in this way, so two engines are compared by running it on each, both ways: the points of a season that ends are the whole account, those of one that goes on leave out what
the millions held will still buy. Standard errors are between squads: the starts overlap, so they add no independent plays."""
import datetime as dt
import functools
import itertools
import json
import multiprocessing
import os
import random
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path[:0] = [sys.argv[1]] if len(sys.argv) > 3 and Path(sys.argv[1]).is_dir() else [str(Path(__file__).resolve().parents[1])]
import numpy as np  # noqa: E402
from core import clearing, data, forecast, lineup, plan, state  # noqa: E402

WARM, EVERY, STARTS = 21, 3, 5
Plays = dict[tuple[str, str], dict[int, Any]]


def main(log: str, out: str, season: str = "") -> None:
    d = data.load(log)
    s = forecast.Season(d)
    hist, sales = s.rounds(np.inf), clearing.Auctions(d, s.apps).known(np.inf)
    shown = np.nan_to_num(s.points.at([t for _, t in hist])[:, :-1])
    fair = np.diff(shown[..., 1], axis=0) * shown[-1, :, 0] / np.maximum(1.0, shown[-1, :, 1])
    points = {j: dict(zip(s.men.names, zip(got.tolist(), even.tolist()))) for (j, _), got, even in zip(hist[1:], np.diff(shown[..., 0], axis=0), fair)}
    paid, last = {(s.apps.names[p], end): over for p, end, over in zip(sales.player.tolist(), sales.end.tolist(), sales.over.tolist())}, max(points) if season == "end" else s.calendar.rounds
    ratios = sorted(m / v for t in data.fetches(d, "api_offer") for q in [data.at(d, "api_teams", t)] for v_of in [dict(zip(q["player_team_id"], q["market_value"].tolist()))]
                    for o in [data.at(d, "api_offer", t)] for p, m in zip(o["player_team_id"], o["money"].tolist()) for v in [v_of.get(p, 0.0)] if v > 0 and m > 0)
    ends = np.unique(sales.end)
    evenings = [(dt.datetime.fromtimestamp(ends[i] * 60, dt.UTC).date().isoformat(), t) for t in plan.looks(d) for i in [np.searchsorted(ends, data.minute(t))] if i < len(ends)]
    warm = [(day, look) for day, look in evenings if (dt.date.fromisoformat(day) - dt.date.fromisoformat(evenings[0][0])).days >= WARM]
    accounts = list(itertools.product([day for day, _ in warm[::EVERY][:STARTS]], sorted(set(data.at(d, "api_teams")["manager"].tolist()))))
    live = list[dict[str, Any]]()

    def night(x: dict[str, Any], day: str, known: dict[str, Any], real: dict[str, Any], value: dict[str, float], following: str) -> dict[str, Any]:
        """The account x played from this evening, `known`, where the owner's account is `real`, to the look `following`."""
        stood = {r["player_id"]: o["money"] for o in real["offers"] for r in real["squad"] if r["player_team_id"] == o["player_team_id"]}
        def offer(p: str) -> float:
            return float(stood.get(p) or value.get(p, 0.0) * ratios[int(random.Random(p + day).random() * len(ratios))])
        squad = [dict(r, market_value=value.get(r["player_id"], 0.0)) for r in x["squad"]]
        offers = [dict(player_team_id=r["player_team_id"], money=offer(r["player_id"]), expires_at="") for r in squad if r["player_id"] not in x["fresh"] and r["market_value"]]
        p = plan.make(known, dict(real, cash=x["cash"], squad=squad, offers=offers if x["act"] else [], market=[dict(m, bid_money=0.0) for m in real["market"]] if x["act"] else []))
        sold, bids = p["chosen"][1]
        men, cash = [r for r in p["squad"] if r["name"] not in sold], x["cash"] + sum(o["money"] for o in p["offers"] if o["name"] in sold)
        won = [m for m in p["market"] if m["name"] in bids and clearing.chance((np.array([paid[m["app"], data.minute(m["expires_at"])]]), np.ones(1)), m["price"] / m["ask"])]
        rows = {r["player_id"]: r for r in [*(dict(m, player_team_id=m["player_id"]) for m in real["market"]), *squad]}
        x.update(cash=cash - sum(m["price"] for m in won), squad=[rows[r["app"]] for r in men + won], fresh={m["app"] for m in won})
        if stamp(p["lock"]) <= following and p["jornada"] in points:
            held, money = (men + won, x["cash"]) if p["close"] < p["lock"] else (men, cash)
            plays = lineup.best(np.array([r["pos"] for r in held]), np.array([r["e"] for r in held]), np.array([[bool(r["pos"]) for r in held]]), False)[1][0] if money >= 0 else [False] * len(held)
            eleven = [r["ff"] for r, on in zip(held, plays) if on]
            got, fair = (sum(points[p["jornada"]].get(k, (0.0, 0.0))[i] for k in eleven) for i in (0, 1))
            x["cash"] += 1e5 * got
            x["elevens"].append(eleven)
            x["trace"].append((int(p["jornada"]), got, (x["cash"] + sum(value.get(r["player_id"], 0.0) for r in x["squad"])) / 1e6, fair))
        return x

    played = [((day, look), after) for (day, look), (_, after) in itertools.pairwise(warm) if data.minute(look) < hist[-1][1]]
    if season == "end":
        s = forecast.Season(data.Log(d.stamps, {**d, "calendario": d["calendario"].take(d["calendario"]["jornada"] <= last)}))
    for ((day, look), following), known in zip(played, plan.walk(s, [look for (_, look), _ in played])):
        real, prices = state.account(d, look), data.at(d, "api_players_all", look)
        live += [dict(start=day, who=m, act=act, squad=state.account(d, look, m)["squad"], cash=max(real["cash"], 0.0), fresh=set[str](), trace=[], elevens=[]) for start, m in accounts if start == day for act in (False, True)]
        live = _each(functools.partial(night, day=day, known=known, real=real, value=dict(zip(prices["player_id"], prices["market_value"].tolist())), following=following), live)
    rows = sorted((x for x in live if x["trace"]), key=lambda x: (x["who"], x["start"], x["act"]))
    Path(out).write_text("".join(json.dumps({c: x[c] for c in ("start", "who", "act", "trace", "elevens")}) + "\n" for x in rows))


def _each(work: Callable[[Any], Any], xs: list[Any]) -> list[Any]:
    """work(x) of each x, in no order, shared among the cores by processes forked now, which find all that is worked out here."""
    fork, cores = multiprocessing.get_context("fork"), os.cpu_count() or 1
    def part(n: int, result: Any) -> None:
        result.send([work(x) for x in xs[n::cores]])
    ends = list[Any]()
    for n in range(cores):
        mine, its = fork.Pipe(False)
        fork.Process(target=part, args=(n, its)).start()
        its.close()
        ends.append(mine)
    return [x for end in ends for x in end.recv()]


def stamp(t: dt.datetime) -> str:
    """A moment as the log writes it."""
    return t.astimezone(dt.UTC).strftime("%Y-%m-%dT%H%MZ")


def report(name: str, old: Plays, new: Plays) -> None:
    """Prints what the plays `new` ({(start, squad): {jornada: (points, millions, fair)}}) gain on `old`: the mean of each in every jornada, then the points of a play, drawn and `fair`,
    and the millions it ends with, with the standard error between squads."""
    gain = {k: {j: np.subtract(new[k][j], old[k][j]) for j in sorted(new[k].keys() & old[k].keys())} for k in new.keys() & old.keys()}
    jornadas = sorted({j for g in gain.values() for j in g})
    means = np.array([np.mean([g[j] for g in gain.values() if j in g], 0) for j in jornadas])
    print("%s\n  %-9s" % (name, "jornada") + "".join("%7d" % j for j in jornadas))
    for label, xs in zip(("points", "millions", "fair"), means.T):
        print("  %-9s" % label + "".join("%+7.1f" % x for x in xs))
    for label, of in (("points a play", {k: sum(x[0] for x in g.values()) for k, g in gain.items()}), ("fair points a play", {k: sum(x[2] for x in g.values()) for k, g in gain.items()}), ("millions at the end", {k: g[max(g)][1] for k, g in gain.items()})):
        squads = [np.mean([x for (_, who), x in of.items() if who == w]) for w in sorted({who for _, who in of})]
        print("  %s %+.1f (se %.1f)" % (label, np.mean(squads), np.std(squads, ddof=1) / len(squads) ** 0.5))


def compare(old: str, new: str) -> None:
    """Reports each output against standing still and the new against the old, on the starts and accounts they share."""
    was, now = ([json.loads(x) for x in Path(p).read_text().splitlines()] for p in (old, new))

    def plays(rows: list[dict[str, Any]], act: bool) -> Plays:
        return {(x["start"], x["who"]): {j: tuple(rest) for j, *rest in x["trace"]} for x in rows if x["act"] == act}

    report("old over standing still", plays(was, False), plays(was, True))
    report("new over standing still", plays(now, False), plays(now, True))
    report("new over old", plays(was, True), plays(now, True))


if __name__ == "__main__":
    if len(sys.argv) > 3 and Path(sys.argv[1]).is_dir():
        main(*sys.argv[2:])
    elif len(sys.argv) == 3:
        compare(*sys.argv[1:])
