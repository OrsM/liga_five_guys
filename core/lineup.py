"""The best eleven of a squad by formation."""
from typing import Any
import numpy as np

FORMATIONS = ((3, 4, 3), (3, 5, 2), (4, 3, 3), (4, 4, 2), (4, 5, 1), (5, 3, 2), (5, 4, 1))

def best(squad: list[Any]) -> tuple[float, list[Any]]:
    """(points per round, eleven names) of the best formation; squad is a list of (name, pos, e)."""
    top = {p: sorted((x for x in squad if x[1] == p), key=lambda x: -x[2]) for p in ("POR", "DEF", "MED", "DEL")}
    elevens = [top["POR"][:1] + top["DEF"][:a] + top["MED"][:b] + top["DEL"][:c] for a, b, c in FORMATIONS]
    return max(((sum(x[2] for x in xi), xi) for xi in elevens if len(xi) == 11), key=lambda t: t[0], default=(0.0, []))

MOST = {"POR": 1, "DEF": 5, "MED": 5, "DEL": 3}
SHAPES = np.array(FORMATIONS).T - 1

def line(rows: list[Any], most: int, rounds: int) -> Any:
    """Row n - 1 is the points a round of the best n of one position's players (each an array of points a round), for n up to `most`; -inf when there are fewer than n."""
    top = -np.sort(-np.array(rows), 0)[:most] if rows else np.zeros((0, rounds))
    return np.vstack([top.cumsum(0), np.full((most - len(top), rounds), -np.inf)])

def join(keeper: Any, back: Any, middle: Any, front: Any) -> Any:
    """The best eleven's points in each round, from the `line` of each position; a round with no legal eleven scores 0, as the game pays it."""
    return np.maximum(0.0, keeper[0] + (back[SHAPES[0]] + middle[SHAPES[1]] + front[SHAPES[2]]).max(0))

def value(squad: list[Any]) -> float:
    """Points over the rounds: the best eleven of each round's forecasts, summed; squad is a list of (name, pos, array of points a round)."""
    return float(join(*(line([x[2] for x in squad if x[1] == p], n, len(squad[0][2])) for p, n in MOST.items())).sum())
