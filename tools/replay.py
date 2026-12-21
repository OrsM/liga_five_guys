"""The test of the engine: play the real account forward from a past evening, one plan a night, and count the points. Everything is decided on the log as it stood that evening. A bid wins if it
reaches what the auction really went for (or nobody bought), only free players are bought, a sale takes the offer that stood or the player's value from the second evening after he was bought (his first offer comes at the next close), each round fields the eleven the forecast picks at the last close
before its lock, a lock in debt scores 0, and every point pays 100,000.

    python tools/replay.py TREE LOG CACHE [START...]     # the points and wealth of following TREE's engine against standing still, a line a start

TREE is any checkout, so two engines are compared by running it on each."""
import datetime as dt
import functools
import inspect
import sys
from pathlib import Path
from typing import Any

sys.path[:0] = [sys.argv[1]] if len(sys.argv) > 3 else [str(Path(__file__).resolve().parents[1])]
from core import clearing, data, forecast, ids, lineup, plan, state  # noqa: E402

CLOSE = "2124"
STARTS = ("2026-11-06", "2026-11-12", "2026-11-18", "2026-11-23", "2026-11-27", "2026-12-01", "2026-12-04", "2026-12-08")


def main(log: str, cache: str, starts: list[str]) -> None:
    d = data.load(log, state.TABLES, cache)
    hist = forecast.rounds(d)
    points = {b[0]: {k: p - a[2].get(k, (0.0, 0.0))[0] for k, (p, _) in b[2].items()} for a, b in zip(hist, hist[1:])}
    evening = {s[:10]: s for s in data.fetches(d, "api_market") if s[11:15] <= CLOSE}
    sold_for = {(p, at[:10]): float(m) for k, p, at, m in zip(*(d["api_activity"][c] for c in ("kind", "player_id", "at", "amount"))) if k == "buy"}
    real_account, tonight = state.account, [""]
    for f, name in ((forecast, "expected"), (forecast, "values"), (ids, "registry"), (clearing, "premiums")):
        setattr(f, name, _remembered(getattr(f, name), tonight))
    past = functools.lru_cache(2)(lambda day: data.upto(d, evening[day]))
    take = inspect.signature(plan.make).parameters

    @functools.cache
    def lock_round(day: str) -> Any:
        """The next jornada to lock after the evening's close."""
        return state.lock(past(day), dt.datetime.strptime(day + "T2124+0000", "%Y-%m-%dT%H%M%z"))[0]

    last: Any = max(points)

    def play(start: str, act: bool) -> tuple[float, float, list[int]]:
        days = [x for x in sorted(evening) if x >= start]
        a = real_account(past(start))
        cash, mine, total, count = a["cash"], {r["player_id"]: r["player_name_full"] for r in a["squad"] if r["player_id"]}, 0.0, [0, 0, 0]
        fresh: set[str] = set()
        for day, tomorrow in zip(days, days[1:]):
            q, r = past(day), lock_round(day)
            if r > last:
                break
            tonight[0] = day
            a = real_account(q)
            team = {x["player_team_id"]: x["player_id"] for x in a["squad"]}
            stood = {team[o["player_team_id"]]: o["money"] for o in a["offers"]}
            v = data.at(q, "api_players_all")
            value = dict(zip(v["player_id"], v["market_value"].tolist()))
            offer = {p: stood.get(p, value.get(p, 0.0)) for p in mine if p not in fresh}
            sim = dict(a, cash=cash, market=[m for m in a["market"] if m["seller"] == "marketPlayerLeague"], squad=[dict(manager=state.ME, player_id=p, player_name_full=n, market_value=value.get(p, 0.0), player_team_id=p) for p, n in mine.items()],
                       offers=[dict(player_team_id=p, money=m) for p, m in offer.items() if m])
            if act:
                setattr(state, "account", lambda _d, sim=sim: sim)
                p = plan.make(q, a["rounds_left"]) if "left" not in take and "horizon" in take and take["horizon"].default is inspect.Parameter.empty else plan.make(q)
                sold, bids = p["chosen"][1]
                rows = {m["name"]: m for m in p["market"]}
                for x in [x for x, n in mine.items() if n in sold]:
                    cash += offer[x]
                    del mine[x]
                won = [n for n in bids if rows[n]["price"] >= sold_for.get((rows[n]["app"], day), 0.0)]
                for n in won:
                    cash -= rows[n]["price"]
                    mine[rows[n]["app"]] = n
                fresh = {rows[n]["app"] for n in won}
                count = [c + len(x) for c, x in zip(count, (sold, bids, won))]
            if lock_round(tomorrow) != r:
                by, slug = ids.registry(q)
                pos = {k: plan.POS.get(x, "") for k, x in zip(q["market"]["ff_id"], q["market"]["position"])}
                e = forecast.expected(q, pos, slug, a["rounds_left"])
                e = e[0] if isinstance(e, tuple) else e
                ahead = int(r - forecast.rounds(q)[-1][0] - 1)
                squad = [(by[x], pos[by[x]], float(e[by[x]][ahead])) for x in mine if by.get(x) in e]
                got = sum(points[r].get(x[0], 0.0) for x in lineup.best(squad)[1]) if cash >= 0 else 0.0
                total, cash = total + got, cash + 1e5 * got
        setattr(state, "account", real_account)
        end = dict(zip(d["api_players_all"]["player_id"], d["api_players_all"]["market_value"].tolist()))
        return total, (cash + sum(end.get(x, 0.0) for x in mine)) / 1e6, count
    gains = []
    for start in starts:
        still, new = play(start, False), play(start, True)
        gains.append((new[0] - still[0], new[1] - still[1]))
        print(start, "standing still %.0f points %.0fM | engine %+.0f points %+.1fM" % (still[0], still[1], *gains[-1]), "| sold, bid, won", new[2], flush=True)
    print("mean of %d starts: %+.1f points %+.1fM" % (len(gains), *(sum(x) / len(gains) for x in zip(*gains))))


def _remembered(f: Any, tonight: list[str]) -> Any:
    """f with its results kept by the evening and its plain arguments: every start sees the same log on an evening."""
    seen: dict[Any, Any] = {}

    def g(d: Any, *a: Any) -> Any:
        key = (tonight[0], *(x for x in a if isinstance(x, (int, float))))
        if key not in seen:
            seen[key] = f(d, *a)
        return seen[key]
    return g


if __name__ == "__main__":
    if len(sys.argv) > 3:
        main(sys.argv[2], sys.argv[3], sys.argv[4:] or list(STARTS))
