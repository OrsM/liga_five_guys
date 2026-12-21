"""Does the plan beat standing still? At each past round end: the account as it was, forecasts and a plan from the data up to then, scored on the points each player really scored in
each of the next `ahead` rounds (the best eleven of each, summed). `forecast_of(past, pos)` is the forecast under test."""
from typing import Any
import bisect
import datetime as dt
import numpy as np
from . import forecast, lineup, plan

def upto(d: dict[str, Any], t: str) -> dict[str, Any]:
    """The log as it stood at stamp t: every table cut to the rows seen by then, except `market`, the player list (positions), which is not a history."""
    return {n: cols if n == "market" else {c: v[cols["observed_at"] <= t] for c, v in cols.items()} for n, cols in d.items()}

def realised(hist: list[Any], i: int, ahead: int) -> dict[str, Any]:
    """{ff_id: array of his points in each of the next `ahead` rounds}, for the players present in every one of them."""
    if any(hist[i + r][0] - hist[i + r - 1][0] != 1 for r in range(1, ahead + 1)):
        return {}
    return {k: np.array([hist[i + r][2][k][0] - hist[i + r - 1][2][k][0] for r in range(1, ahead + 1)])
            for k in hist[i][2] if all(k in hist[i + r][2] for r in range(ahead + 1))}

def later(prices: dict[str, Any], ids: set[str], t: str, days: int) -> dict[str, float]:
    """{app player_id: his market value on the last snapshot at or before `days` days after stamp t}."""
    goal = (dt.date.fromisoformat(t[:10]) + dt.timedelta(days=days)).isoformat() + "Z"
    by: dict[str, list[tuple[str, float]]] = {}
    for s, k, v in zip(prices["observed_at"], prices["player_id"], prices["market_value"]):
        if k in ids:
            by.setdefault(k, []).append((s, v))
    return {k: v[max(bisect.bisect_right([s for s, _ in v], goal) - 1, 0)][1] for k, v in by.items()}

def run(d: dict[str, Any], cuts: list[int], ahead: int) -> list[tuple[Any, ...]]:
    """[(stamp, round, realised gain, sold, bought, predicted gain)] for the plan `plan.make` gives at each cut in `cuts`, scored on the points and market values that followed."""
    hist = forecast.rounds(d["points"], d["calendario"])
    out, zero = [], np.zeros(ahead)
    for i in cuts:
        t = hist[i][1]
        p = plan.make(upto(d, t), ahead)
        real = realised(hist, i, ahead)
        if p["stand"] == float("-inf"):
            continue
        best, (sold, bought) = p["chosen"]
        mine = [(r["name"], r["pos"], real.get(r["ff"], zero), r["app"]) for r in p["squad"] if r["pos"]]
        mk = {m["name"]: (m["name"], m["pos"], real.get(m["ff"], zero), m["app"]) for m in p["market"]}
        app = {n: a for n, _, _, a in mine} | {n: v[3] for n, v in mk.items()}
        real_end = later(d["api_players_all"], set(app.values()), t, 7 * ahead)
        def wealth(names: list[str], c: float) -> float:
            return c + sum(real_end.get(app[n], 0.0) for n in names)
        keep = [m[0] for m in mine if m[0] not in sold] + [n for n in mk if n in bought]
        cash = p["acc"]["cash"] + sum(o["money"] for o in p["offers"] if o["name"] in sold) - sum(m["price"] for m in p["market"] if m["name"] in bought)
        w = [1] * ahead
        gain = lineup.value([m[:3] for m in mine if m[0] not in sold] + [v[:3] for n, v in mk.items() if n in bought], w) - lineup.value([m[:3] for m in mine], w) \
            + p["beta"] * (wealth(keep, cash) - wealth([m[0] for m in mine], p["acc"]["cash"])) / 1e6
        out.append((t, hist[i][0], gain, len(sold), len(bought), best - p["stand"]))
    return out
