"""The best eleven of a squad by formation, and what leaving a player out costs it."""
from typing import Any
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

def cost_of_leaving(squad: list[Any], name: str) -> float:
    return best(squad)[0] - best([x for x in squad if x[0] != name])[0]


def value(squad: list[Any], weights: list[int]) -> float:
    """Points over the rounds: the best eleven of each round's forecasts, each round counted `weight` times; squad is a list of (name, pos, [e per round])."""
    return sum(w * best([(n, p, e[r]) for n, p, e in squad])[0] for r, w in enumerate(weights))
