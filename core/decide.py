"""Recommendations as a search. A plan is a set of offers to accept and a set of market players to buy; its worth is the points of the best eleven of each round over the
rounds left, from the per-round forecasts, plus `beta` points a million of the wealth it ends with (cash and the forecast value `ends` of each player kept). A beam search adds one
action at a time and keeps the best plans that cash and squad size allow."""
from typing import Any
import numpy as np
from . import lineup

def apply(plan: tuple[Any, Any], squad: list[Any], offers: list[dict[str, Any]], market: list[dict[str, Any]], cash: float) -> tuple[list[Any], float] | None:
    """(squad, cash) after the plan, or None if it overspends or outgrows the squad."""
    sold, bought = plan
    sq = [x for x in squad if x[0] not in sold] + [(m["name"], m["pos"], m["e"]) for m in market if m["name"] in bought]
    c = cash + sum(o["money"] for o in offers if o["name"] in sold) - sum(m["price"] for m in market if m["name"] in bought)
    return (sq, c) if c >= 0 and len(sq) <= len(squad) else None

def worth(sq: list[Any], c: float, weights: list[int], ends: dict[str, float], beta: float) -> float:
    return lineup.value(sq, weights) + beta * (c + sum(ends.get(x[0], 0.0) for x in sq)) / 1e6

def search(squad: list[Any], offers: list[dict[str, Any]], market: list[dict[str, Any]], cash: float, weights: list[int], ends: dict[str, float] | None = None, beta: float = 0.0, beam: int = 20, steps: int = 8) -> list[tuple[float, tuple[Any, Any]]]:
    """The plans seen, best first, each (worth, (sold, bought)); plans with no valid eleven are worth -inf and drop out."""
    start: tuple[Any, Any] = (frozenset(), frozenset())
    ends = ends or {}
    best = {start: worth(squad, cash, weights, ends, beta)}
    kept = dict(best)
    for _ in range(steps):
        grown = {}
        for (sold, bought) in kept:
            for p in [(sold | {o["name"]}, bought) for o in offers if o["name"] not in sold] + [(sold, bought | {m["name"]}) for m in market if m["name"] not in bought]:
                got = apply(p, squad, offers, market, cash)
                if got and p not in best and lineup.value(got[0], weights) > float("-inf"):
                    w = worth(*got, weights, ends, beta)
                    grown[p] = best[p] = w
        if not grown:
            break
        kept = dict(sorted(grown.items(), key=lambda kv: -kv[1])[:beam])
    return sorted(((w, p) for p, w in best.items()), key=lambda t: -t[0])

Z = 1.0

def pick(plans: list[tuple[float, tuple[Any, Any]]], stand: float, spread: dict[str, float], win: dict[str, float]) -> tuple[float, tuple[Any, Any]]:
    """The best plan whose expected gain over standing still (its gain times the chance that every bid in it wins) is at least its own standard error (the quadrature sum of the errors of every
    player it moves); standing still if none is."""
    for w, (sold, bought) in plans:
        p = 1.0
        for n in bought:
            p *= win.get(n, 1.0)
        if (w - stand) * p >= Z * sum(spread.get(n, 0.0) ** 2 for n in sold | bought) ** 0.5:
            return w, (sold, bought)
    return stand, (frozenset(), frozenset())

def rate(value: list[float], points: list[float]) -> float:
    """Points a million: the slope of forecast points on market value across every player in the league (given as parallel lists), never below zero."""
    return max(0.0, float(np.polyfit(np.array(value) / 1e6, points, 1)[0]))
