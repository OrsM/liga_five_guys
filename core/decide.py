"""Recommendations as a search. A plan is a set of offers to accept and a set of market players to bid on; its worth is the expected points of what it leads to, over every way its bids can win or
lose: the best eleven of each round up to the horizon, plus `beta` points a million of the wealth held there (cash and the forecast value `ends` of each player kept), which is what buys the rounds
after it. The sales stand whether or not the bids win, since an offer lapses at the close that decides the bids. The only limits are the game's: the squad size, a legal eleven, and money: bids may
run into debt by `credit`, and what is owed is paid before the lock by selling the players it costs least to lose at their value `worths`; with no close left for that, debt loses the round."""
from typing import Any
import itertools
import numpy as np
from . import lineup

SQUAD, DEBT, STEP = 24, 0.2, 0.01
Plan = tuple[frozenset[str], frozenset[str]]

class Search:
    """The plans open to `squad` (rows of name, pos, points a round) with `cash`, given the `offers` on it and the `market` (rows with the price bid and its win chance)."""

    def __init__(self, squad: list[Any], offers: list[dict[str, Any]], market: list[dict[str, Any]], cash: float, ends: dict[str, float], beta: float, worths: dict[str, float], credit: float) -> None:
        self.squad, self.cash, self.ends, self.beta, self.worths, self.credit = squad, cash, ends, beta, worths, credit
        self.offers, self.market = {o["name"]: o["money"] for o in offers}, {m["name"]: m for m in market}
        self.seen, self.points = dict[Plan, float](), dict[Any, float]()

    def allowed(self, plan: Plan) -> bool:
        """Every bid can be paid with the sales made, and the squad and the bids fit the squad size."""
        sold, bids = plan
        return self.cash + self.credit + sum(self.offers[n] for n in sold) >= sum(self.market[n]["price"] for n in bids) and len(self.squad) - len(sold) + len(bids) <= max(SQUAD, len(self.squad))

    def outcome(self, sold: frozenset[str], won: frozenset[str]) -> float:
        """The worth of having sold `sold` and won `won`."""
        if (sold, won) not in self.seen:
            sq = [x for x in self.squad if x[0] not in sold] + [(n, self.market[n]["pos"], self.market[n]["e"]) for n in won]
            cash = self.cash + sum(self.offers[n] for n in sold) - sum(self.market[n]["price"] for n in won)
            self.seen[(sold, won)] = self.total(*(self.settle(sq, cash, self.worths) if self.credit else (sq, cash)))
        return self.seen[(sold, won)]

    def total(self, sq: list[Any], cash: float) -> float:
        """The points of `sq` up to the horizon and what the wealth buys after it; owing money at the lock loses the first round."""
        key = (frozenset(x[0] for x in sq), cash < 0)
        if key not in self.points:
            self.points[key] = lineup.value([(n, p, e[int(cash < 0):]) for n, p, e in sq]) if sq else -np.inf
        return self.points[key] + self.beta * (cash + sum(self.ends.get(x[0], 0.0) for x in sq)) / 1e6

    def settle(self, sq: list[Any], cash: float, prices: dict[str, float]) -> tuple[list[Any], float]:
        """(squad, cash) once what is owed is paid at `prices`, by the sales it costs least to make among those that still let the debt be cleared with eleven players left; as they were if none do."""
        def clears(left: list[Any], c: float) -> bool:
            return c + sum(sorted((prices.get(x[0], 0.0) for x in left), reverse=True)[:max(len(left) - 11, 0)]) >= 0
        start = sq, cash
        while cash < 0:
            ways = [(left, c) for x in sq for left, c in [([y for y in sq if y is not x], cash + prices.get(x[0], 0.0))] if len(left) >= 11 and c > cash and clears(left, c)]
            if not ways:
                return start
            sq, cash = max(ways, key=lambda w: self.total(w[0], max(w[1], 0.0)) + self.beta * min(w[1], 0.0) / 1e6)
        return sq, cash

    def worth(self, plan: Plan) -> float:
        """The expected worth of the plan over which of its bids win."""
        sold, bids = plan
        total = 0.0
        for lost in itertools.chain.from_iterable(itertools.combinations(bids, k) for k in range(len(bids) + 1)):
            p = float(np.prod([1 - self.market[n]["win"] if n in lost else self.market[n]["win"] for n in bids]))
            total += p * self.outcome(sold, bids - set(lost)) if p > 0 else 0.0
        return total

    def best(self, beam: int = 5) -> list[tuple[float, Plan]]:
        """The plans seen, best first, each (worth, plan): one action is added or a sale and a bid at once, from the best `beam` plans, until no step adds more than the share STEP of the plan's gain; a bid that
        helps no way at the start (alone or with one sale) is not looked at again. Owing money at the last close before the lock, it starts from the sales that pay it."""
        kept_on = {x[0] for x in (self.squad if self.credit else self.settle(self.squad, self.cash, self.offers)[0])}
        start = frozenset(x[0] for x in self.squad if x[0] not in kept_on), frozenset[str]()
        found = {p: self.worth(p) for p in {(frozenset[str](), frozenset[str]()), start}}
        still = w if (w := found[frozenset(), frozenset()]) > -np.inf else np.inf
        kept, useful, kept_first = [start], set(self.market), True
        while kept:
            grown: dict[Plan, float] = {}
            for sold, bids in kept:
                sales, buys = [frozenset({n}) for n in self.offers if n not in sold], [frozenset({n}) for n in useful - bids]
                for s, b in [(s, frozenset[str]()) for s in sales] + [(frozenset[str](), b) for b in buys] + list(itertools.product(sales, buys)):
                    plan = (sold | s, bids | b)
                    if plan not in found and plan not in grown and self.allowed(plan):
                        w = self.worth(plan)
                        without = max(found.get(q, grown.get(q, -np.inf)) for q in ((sold, bids), (sold | s, bids), (sold, bids | b)) if q != plan)
                        if w - without > STEP * max(w - still, 0.0):
                            grown[plan] = w
            kept = sorted(grown, key=lambda p: -grown[p])[:beam]
            useful, kept_first = {n for _, bids in grown for n in bids} if kept_first else useful, False
            found |= grown
        return sorted(((w, p) for p, w in found.items()), key=lambda t: -t[0])

def rate(value: list[float], points: list[float]) -> float:
    """Points a million: the slope of forecast points on market value across every player in the league (given as parallel lists), never below zero."""
    return max(0.0, float(np.polyfit(np.array(value) / 1e6, points, 1)[0]))
