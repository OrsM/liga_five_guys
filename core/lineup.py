"""The best eleven of a squad by formation."""
from typing import Any
import numpy as np

FORMATIONS = {"3-4-3": (3, 4, 3), "3-5-2": (3, 5, 2), "4-3-3": (4, 3, 3), "4-4-2": (4, 4, 2), "4-5-1": (4, 5, 1), "5-3-2": (5, 3, 2), "5-4-1": (5, 4, 1)}

def best(squad: list[Any]) -> tuple[float, list[Any]]:
    """(points per round, eleven names) of the best formation; squad is a list of (name, pos, e)."""
    top = {p: sorted((x for x in squad if x[1] == p), key=lambda x: -x[2]) for p in ("POR", "DEF", "MED", "DEL")}
    if not top["POR"]:
        return float("-inf"), []
    def pick(f: tuple[int, int, int]) -> list[Any]:
        return top["POR"][:1] + top["DEF"][:f[0]] + top["MED"][:f[1]] + top["DEL"][:f[2]]
    ok = [(sum(x[2] for x in pick(f)), pick(f)) for f in FORMATIONS.values() if len(top["DEF"]) >= f[0] and len(top["MED"]) >= f[1] and len(top["DEL"]) >= f[2]]
    return max(ok, key=lambda t: t[0]) if ok else (float("-inf"), [])

def value(squad: list[Any]) -> float:
    """Points over the rounds: the best eleven of each round's forecasts, summed, -inf with no legal eleven; squad is a list of (name, pos, array of points a round)."""
    best_of = {}
    for p, most in (("POR", 1), ("DEF", 5), ("MED", 5), ("DEL", 3)):
        rows = [x[2] for x in squad if x[1] == p]
        top = -np.sort(-np.array(rows), 0)[:most] if rows else np.zeros((0, len(squad[0][2])))
        best_of[p] = np.vstack([np.cumsum(top, 0), np.full((most - len(top), top.shape[1]), -np.inf)])
    return float((best_of["POR"][0] + np.max([best_of["DEF"][f[0] - 1] + best_of["MED"][f[1] - 1] + best_of["DEL"][f[2] - 1] for f in FORMATIONS.values()], 0)).sum())
