"""The test of the engine and of every idea for it, on one walk through the season (`plan.walk`). First the forecasts of each evening are held against what came: the points of the men, the prices of all players, what auctions
went for. An idea that forecasts worse, or otherwise but no better, is left out there; the others play the season beside the engine: the squads of the five managers as they stood before one of the first
STARTS closes, EVERY few closes apart, that have WARM days of log behind them, with the owner's cash or none if he owed, played to the last finished jornada by the service's own `plan.make`, whose word holds: the close and the lock ahead, the prices bid, the sales made.

    python tools/replay.py LOG... [DAYS] [end] [IDEA...]        # the ideas of tools/ideas.py, or those named; another checkout may be named, and is always played

LOG is the store ingest.parse keeps, or one of tools/past.py; the plays of several are taken together, each squad of each log a play of its own. DAYS of log before the first play, instead of WARM: 105 of a past season is mid December. With `end` the engine is told that the season ends with the last finished jornada: its points are then the whole account, while a season that goes on leaves out what the millions held will still buy.
Only the offer for a player who had none is made up here: drawn from the real offers over value (by rank, so the same for every engine that evening), from the second evening after he was bought. Then the world answers: a bid wins if it reaches what the
auction really went for, each round fields the best eleven of the men held at its lock, a lock in debt scores 0, and every point pays 100,000. `fair` points give each man who played his mean a game over the season instead of that match's, which leaves out
most of the luck of a match and none of the choice of men. The number of an idea is what it gains on the engine, on the same evenings and accounts, with the standard error between rounds, weeks or squads.
Last, what the engine makes a jornada from the owner's squad against what each manager really made in the same ones: the squad held at the lock, given the engine's own choice of eleven."""
import datetime as dt
import importlib
import itertools
import multiprocessing
import os
import random
import shutil
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
import numpy as np  # noqa: E402
from ideas import IDEAS  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ME = "miguel_autentico"  # as core.state has it, which is not loaded here: each idea loads its own core
WARM, EVERY, STARTS, DAY = 21, 3, 5, 1440
GRID = np.array([1, 1.02, 1.05, 1.1, 1.2, 1.35, 1.5, 2, 3])
AHEAD = {"next": range(1), "2-3": range(1, 3), "4-6": range(3, 6)}
WEEKS = (7, 14, 28, 42)
Scores = dict[str, dict[Any, float]]


def tree(name: str, folder: Path) -> Path:
    """The checkout an idea is: this one with its changes made, in `folder`, or the one it names."""
    if name not in IDEAS and name != "engine":
        return Path(name).resolve(strict=True)
    shutil.copytree(ROOT / "core", folder / "core", ignore=shutil.ignore_patterns("__pycache__"))
    for file, old, new in IDEAS.get(name, []):
        text = (folder / "core" / file).read_text()
        if text.count(old) != 1:
            raise SystemExit("%s: %s does not say this once: %s" % (name, file, old))
        (folder / "core" / file).write_text(text.replace(old, new))
    return folder


def apart(work: Callable[[Any], Any], xs: list[Any], most: int) -> list[Any]:
    """work(x) of each x, each in a process forked now, which finds all that is worked out here, `most` at a time."""
    fork, out = multiprocessing.get_context("fork"), list[Any]()
    for some in itertools.batched(xs, most):
        ends = [fork.Pipe(False) for _ in some]
        for x, (_, its) in zip(some, ends):
            fork.Process(target=lambda x, its: its.send(work(x)), args=(x, its)).start()
            its.close()
        out += [mine.recv() for mine, _ in ends]
    return out


class World:
    """The season as it came, for the engine of the checkout `at`, which is loaded here: the evenings (look, the next one) from WARM days on to the last finished jornada, the `walk` through them, the `points` ({jornada: (points, fair points) of each man, nan
    where he was not listed}) and the sales: who was `sold`, when it `ends`, the price another paid `over` the lowest."""

    def __init__(self, at: Path, log: str, end: bool, warm: int) -> None:
        sys.path.insert(0, str(at))
        self.data, self.plan, self.lineup, self.state, clearing, forecast = (importlib.import_module("core." + m) for m in ("data", "plan", "lineup", "state", "clearing", "forecast"))
        d = self.log = self.data.load(log)
        s = self.season = forecast.Season(d)
        rounds, sales = s.rounds(np.inf), clearing.Auctions(d, s.apps).known(np.inf)
        self.sold, self.ends, _, self.over = sales[:4]
        held = s.points.at([t for _, t in rounds])[:, :-1]
        got, games = np.moveaxis(np.diff(np.nan_to_num(held), axis=0), 2, 0)
        points, played = np.nan_to_num(held[-1]).T
        self.points = {j: (np.where(np.isfinite(held[n:n + 2, :, 0]).all(0), got[n], np.nan), games[n] * points / np.maximum(1.0, played)) for n, (j, _) in enumerate(rounds[1:])}
        looks = self.plan.looks(d)
        first = self.close(looks[0]) // DAY + warm
        self.evenings = [(t, after) for t, after in itertools.pairwise(looks) if self.close(t) // DAY >= first and self.data.minute(t) < rounds[-1][1]]
        if end:
            s = forecast.Season(self.data.Log(d.stamps, {**d, "calendario": d["calendario"].take(d["calendario"]["jornada"] <= rounds[-1][0])}))
        self.walk = self.plan.walk(s, [t for t, _ in self.evenings])

    def close(self, look: str) -> float:
        """The minute of the first close after a look."""
        return float(self.ends[self.ends >= self.data.minute(look)].min())


def score(at: Path, log: str, end: bool, warm: int) -> Scores:
    """{forecast: {round or week: its error}}: of points, squared, by the rounds ahead and for the dearer 40% of the men; of prices, squared, as a share of the squared change that came;
    of auctions, squared, of the chance to win with a bid of each of GRID times the lowest."""
    w = World(at, log, end, warm)
    said = dict[tuple[str, Any], list[float]]()
    s = w.season
    places = {k: i for i, k in enumerate(s.men.names)}
    for (look, after), k in zip(w.evenings, w.walk):
        now = w.data.minute(look)
        day, men, e = int(now // DAY), np.array([places[x] for x in k["e"]]), np.array(list(k["e"].values()))
        value, worth = s.market.at(now)[men, 0], s.prices.at(now)[:-1, 0]
        dear = value >= np.nanquantile(value, 0.6)
        for n in range(min(6, e.shape[1])):
            if k["jornada"] + n in w.points:
                off = (e[:, n] - w.points[k["jornada"] + n][0][men]) ** 2
                said.setdefault(("points " + next(x for x, r in AHEAD.items() if n in r), k["jornada"] + n), []).append(float(np.nanmean(off)))
                said.setdefault(("points dear", k["jornada"] + n), []).append(float(np.nanmean(off[dear])))
        for days, then in zip(WEEKS, k["prices"](WEEKS)):
            if day + days <= s.prices.seen[-1] // DAY:
                came = s.prices.at((day + days + 1) * DAY - 1)[:-1, 0]
                ok = np.isfinite(worth) & np.isfinite(came)
                said.setdefault(("prices %dd" % days, day // 7), []).append(float(((then - came)[ok] ** 2).sum() / ((worth - came)[ok] ** 2).sum()))
        for i in np.flatnonzero((w.ends > now) & (w.ends <= w.data.minute(after)) & np.isfinite(w.over)).tolist():
            bids, wins = k["rivals"](s.apps.names[w.sold[i]], dt.datetime.fromtimestamp(w.ends[i] * 60, dt.UTC).isoformat())
            said.setdefault(("auctions", day // 7), []).append(float(((wins[np.searchsorted(bids, GRID, "right") - 1] - (w.over[i] <= GRID)) ** 2).mean()))
    out: Scores = {}
    for (name, group), xs in said.items():
        out.setdefault(name, {})[group] = float(np.mean(xs))
    return out


def play(at: Path, log: str, end: bool, warm: int) -> tuple[dict[tuple[str, str], tuple[float, float, float]], dict[str, dict[int, Any]]]:
    """{(start, manager): (fair points, points, millions at the end)} of each account, played by the engine; and {name: {jornada: (fair points, points)}}: of `engine`, the mean of the accounts that start as the owner's, and of what each manager really held."""
    w = World(at, log, end, warm)
    assert w.state.ME == ME
    d, places = w.log, {k: i for i, k in enumerate(w.season.men.names)}
    paid = {(w.season.apps.names[p], t): over for p, t, over in zip(w.sold.tolist(), w.ends.tolist(), w.over.tolist())}
    ratios = sorted(m / v for t in w.data.fetches(d, "api_offer") for q in [w.data.at(d, "api_teams", t)] for v_of in [dict(zip(q["player_team_id"], q["market_value"].tolist()))]
                    for o in [w.data.at(d, "api_offer", t)] for p, m in zip(o["player_team_id"], o["money"].tolist()) for v in [v_of.get(p, 0.0)] if v > 0 and m > 0)
    managers = sorted(set(w.data.at(d, "api_teams")["manager"].tolist()))

    def scored(jornada: int, pos: list[str], e: list[float], men: list[str]) -> tuple[float, float]:
        """(fair points, points) in the jornada of the eleven the engine picks by `e` among the men (ff_ids)."""
        plays = w.lineup.best(np.array(pos), np.array(e))[1]
        fair, got = (float(np.nansum(of[[places[k] for k, on in zip(men, plays) if on]])) if any(plays) else 0.0 for of in reversed(w.points[jornada]))
        return fair, got

    def asked(x: dict[str, Any], day: str, real: dict[str, Any], value: dict[str, float]) -> dict[str, Any]:
        """The account x as the engine sees it on `day`, where the owner's account is `real`."""
        stood = {r["player_id"]: o["money"] for o in real["offers"] for r in real["squad"] if r["player_team_id"] == o["player_team_id"]}
        squad = [dict(r, market_value=value.get(r["player_id"], 0.0)) for r in x["squad"]]
        offers = [dict(player_team_id=r["player_team_id"], money=float(stood.get(r["player_id"]) or r["market_value"] * ratios[int(random.Random(r["player_id"] + day).random() * len(ratios))]), expires_at="")
                  for r in squad if r["player_id"] not in x["fresh"] and r["market_value"]]
        return dict(real, cash=x["cash"], squad=squad, offers=offers, market=[dict(m, bid_money=0.0) for m in real["market"]])

    def night(x: dict[str, Any], p: dict[str, Any], value: dict[str, float], after: str) -> None:
        """Plays the plan `p` of the account x to the look `after`."""
        sold, bids = p["chosen"][1]
        men, cash = [r for r in p["squad"] if r["name"] not in sold], x["cash"] + sum(o["money"] for o in p["offers"] if o["name"] in sold)
        won = [m for m in p["market"] if m["name"] in bids and paid[m["app"], w.data.minute(m["expires_at"])] <= m["price"] / m["ask"]]
        rows = {r["player_id"]: r for r in [*(dict(m, player_team_id=m["player_id"]) for m in p["acc"]["market"]), *p["acc"]["squad"]]}
        x.update(cash=cash - sum(m["price"] for m in won), squad=[rows[r["app"]] for r in men + won], fresh={m["app"] for m in won})
        if p["lock"].timestamp() / 60 <= w.data.minute(after) and p["jornada"] in w.points:
            held, money = (men + won, x["cash"]) if p["close"] < p["lock"] else (men, cash)
            fair, got = scored(p["jornada"], [r["pos"] for r in held], [r["e"][0] for r in held], [r["ff"] for r in held]) if money >= 0 else (0.0, 0.0)
            x["made"][p["jornada"]] = fair, got
            x.update(cash=x["cash"] + 1e5 * got, got=x["got"] + got, fair=x["fair"] + fair)
            x["worth"] = (x["cash"] + sum(value.get(r["player_id"], 0.0) for r in x["squad"])) / 1e6

    really: dict[str, dict[int, Any]] = {m: {} for m in managers}
    live, starts = list[dict[str, Any]](), [look for look, _ in w.evenings[::EVERY][:STARTS]]
    for (look, after), known in zip(w.evenings, w.walk):
        real, prices = w.state.account(d, look), w.data.at(d, "api_players_all", look)
        live += [dict(key=(look, m), squad=w.state.account(d, look, m)["squad"], cash=max(real["cash"], 0.0), fresh=set[str](), made=dict[int, Any](), got=0.0, fair=0.0, worth=0.0) for m in managers if look in starts]
        value, day = dict(zip(prices["player_id"], prices["market_value"].tolist())), dt.datetime.fromtimestamp(w.close(look) * 60, dt.UTC).date().isoformat()
        for x, p in zip(live, w.plan.make(known, [asked(x, day, real, value) for x in live])):
            night(x, p, value, after)
        if known["lock"].timestamp() / 60 <= w.data.minute(after) and known["jornada"] in w.points:
            for m in managers:
                there = w.state.account(d, max(t for t in w.data.fetches(d, "api_teams") if w.data.minute(t) <= known["lock"].timestamp() / 60), m)
                men = [k for r in there["squad"] if (k := known["by"].get(r["player_id"])) in known["e"]]
                really[m][known["jornada"]] = scored(known["jornada"], [known["pos"][k] for k in men], [known["e"][k][0] for k in men], men)
    mine = [x["made"] for x in live if x["key"][1] == w.state.ME]
    engine = {j: tuple(np.mean([made[j] for made in mine if j in made], 0)) for j in set().union(*mine)}
    return {x["key"]: (x["fair"], x["got"], x["worth"]) for x in live}, {"engine": engine, **really}


def gain(new: dict[Any, Any], old: dict[Any, Any], by: Callable[[Any], Any] = lambda k: k) -> tuple[Any, Any]:
    """What `new` has more than `old`, the mean over what both have, and its standard error between the groups `by`."""
    of = dict[Any, list[Any]]()
    for k in new.keys() & old.keys():
        of.setdefault(by(k), []).append(np.subtract(new[k], old[k]))
    means = np.array([np.mean(x, 0) for x in of.values()])
    return means.mean(0), means.std(0, ddof=1) / len(means) ** 0.5


def show(name: str, cells: list[str], width: int) -> None:
    print(name.ljust(width) + "".join(x.rjust(15) for x in cells), flush=True)


def main(*args: str) -> None:
    """Prints what the engine scores and what each idea gains on it."""
    logs, warm, end = [a for a in args if a.endswith(".bin")], next((int(a) for a in args if a.isdigit()), WARM), "end" in args
    asked = ["engine", *([a for a in args if a not in logs and a != "end" and not a.isdigit()] or IDEAS)]
    width = max(map(len, asked)) + 1
    with tempfile.TemporaryDirectory() as tmp:
        trees = {name: tree(name, Path(tmp) / str(n)) for n, name in enumerate(asked)}

        def each(work: Callable[..., Any], names: list[str]) -> dict[str, list[Any]]:
            """What the work says of each name on each log."""
            said = iter(apart(lambda x: work(trees[x[0]], x[1], end, warm), [(name, log) for name in names for log in logs], os.cpu_count() or 1))
            return {name: [next(said) for _ in logs] for name in names}

        def joined(parts: list[dict[Any, Any]]) -> dict[Any, Any]:
            """One of what several logs say, each key with the log's place."""
            return {(n, k): x for n, part in enumerate(parts) for k, x in part.items()}
        scores = {name: {k: joined([part[k] for part in parts]) for k in parts[0]} for name, parts in each(score, asked).items()}
        live, left = scores["engine"], ["engine"]
        print("The forecasts: the error of the engine, and by how many percent of it each idea makes it smaller (standard error)")
        show("", list(live), width)
        show("engine", ["%.4f" % np.mean(list(x.values())) for x in live.values()], width)
        for name in asked[1:]:
            less = [tuple(100 * x / np.mean(list(of.values())) for x in gain(of, scores[name][k])) for k, of in live.items()]
            same, better, worse = all(abs(x) < 1e-6 for x, _ in less), any(x > 2 * se for x, se in less), any(x < -2 * se for x, se in less)
            left += [name] if same or better and not worse or name not in IDEAS else []
            show(name, ["same" if abs(x) < 1e-6 else "%+.2f (%.2f)" % (x, se) for x, se in less] + ([] if name in left else ["left out"]), width)
        print("\nThe season%s: what the engine makes of a play, and what each idea makes more (standard error between squads)" % (", told that it ends" if end else ""))
        show("", ["fair points", "points", "millions"], width)
        said = each(play, left)
        plays = {name: joined([x for x, _ in parts]) for name, parts in said.items()}
        for name in left:
            show(name, ["%.1f" % x for x in np.mean(list(plays[name].values()), 0)] if name == "engine" else ["%+.1f (%.1f)" % x for x in zip(*gain(plays[name], plays["engine"], lambda k: (k[0], k[1][1])))], width)
        print("\nThe race when all play as the engine does: what a play from the owner's squad makes more than one from each other's, with the owner's cash (standard error between logs and starts)")
        show("", ["fair points", "points", "millions"], width)
        by = {m: {(n, look): x for (n, (look, who)), x in plays["engine"].items() if who == m} for m in {who for _, (_, who) in plays["engine"]}}
        for name in by.keys() - {ME}:
            show(name, ["%+.1f (%.1f)" % x for x in zip(*gain(by[ME], by[name]))], width)
        made = {name: joined([x[name] for _, x in said["engine"]]) for name in said["engine"][0][1]}
        print("\nThe engine from the owner's squad: its points a jornada, and what it makes more than each manager really did (standard error between the %d jornadas)" % len(made["engine"]))
        show("", ["fair points", "points"], width)
        show("engine", ["%.1f" % x for x in np.mean(list(made["engine"].values()), 0)], width)
        for name in made.keys() - {"engine"}:
            show(name, ["%+.1f (%.1f)" % x for x in zip(*gain(made["engine"], made[name]))], width)


if __name__ == "__main__":
    main(*sys.argv[1:])
