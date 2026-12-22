"""The best eleven of a squad by formation."""
from typing import Any
import functools
import numpy as np

FORMATIONS = ((3, 4, 3), (3, 5, 2), (4, 3, 3), (4, 4, 2), (4, 5, 1), (5, 3, 2), (5, 4, 1))

def best(squad: list[Any]) -> tuple[float, list[Any]]:
    """(points per round, eleven names) of the best formation; squad is a list of (name, pos, e)."""
    top = {p: sorted((x for x in squad if x[1] == p), key=lambda x: -x[2]) for p in ("POR", "DEF", "MED", "DEL")}
    elevens = [top["POR"][:1] + top["DEF"][:a] + top["MED"][:b] + top["DEL"][:c] for a, b, c in FORMATIONS]
    return max(((sum(x[2] for x in xi), xi) for xi in elevens if len(xi) == 11), key=lambda t: t[0], default=(0.0, []))

MOST = {"POR": 1, "DEF": 5, "MED": 5, "DEL": 3}

def line(points: Any, most: int, later: bool) -> Any:
    """Row n - 1 is the points a round of the best n of one position (each player a row of `points`, whose last axis is the rounds; an axis between is one of squads, with -inf for who is not in one),
    for n up to `most`; a man missing scores 0 where one can still be bought in time, in every round but the first and, if a close comes `later` than this one and before its lock, there too; -inf where not."""
    return -np.sort(-np.concatenate([points, np.broadcast_to(np.where((np.arange(points.shape[-1]) > 0) | later, 0.0, -np.inf), (most, *points.shape[1:]))]), 0)[:most].cumsum(0)

def join(keeper: Any, back: Any, middle: Any, front: Any) -> Any:
    """The best eleven's points in each round, from the `line` of each position; a round with no legal eleven scores 0, as the game pays it."""
    return np.maximum(0.0, functools.reduce(np.maximum, (back[a - 1] + middle[b - 1] + front[c - 1] for a, b, c in FORMATIONS)) + keeper[0])

def value(squad: list[Any], later: bool) -> float:
    """Points over the rounds: the best eleven of each round's forecasts, summed; squad is a list of (name, pos, array of points a round), `later` as in `line`."""
    return float(join(*(line(np.array([x[2] for x in squad if x[1] == p]).reshape(-1, len(squad[0][2])), n, later) for p, n in MOST.items())).sum())
