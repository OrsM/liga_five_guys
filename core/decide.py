"""Recommendations as a search. A plan is a set of offers to accept and a set of market players to bid on; its worth is the expected points of what it leads to, over every way its bids can win or
lose: the best eleven of each round up to the horizon, plus `beta` points a million of the wealth held there (cash and the forecast value `ends` of each player kept), which is what buys the rounds
after it. The sales stand whether or not the bids win, since an offer lapses at the close that decides the bids. The only limits are the game's: the squad size, a legal eleven, and money: bids may
run into debt by `credit`, and what is owed is paid before the lock by selling the players it costs least to lose at their value `worths`; with no close left for that, debt loses the round."""
from collections.abc import Iterable
from typing import Any
import itertools
import numpy as np
from . import lineup

SQUAD, DEBT, STEP = 24, 0.2, 0.01
Plan = tuple[frozenset[str], frozenset[str]]

class Search:
    """The plans open to `squad` (rows of name, pos, points a round) with `cash`, given the `offers` on it and the `market` (rows with the price bid and its win chance). A group of players is a number
    with a bit for each of `names`: the search meets a great many."""

    def __init__(self, squad: list[Any], offers: list[dict[str, Any]], market: list[dict[str, Any]], cash: float, ends: dict[str, float], beta: float, worths: dict[str, float], credit: float) -> None:
        self.squad, self.cash, self.beta, self.credit = squad, cash, beta, credit
        self.offers, self.market = {o["name"]: o["money"] for o in offers}, {m["name"]: m for m in market}
        self.rows = squad + [(m["name"], m["pos"], m["e"]) for m in market]
        self.names = {x[0]: 1 << i for i, x in enumerate(self.rows)}
        self.ends, self.worths, self.bids = ({b: w.get(n, 0.0) for n, b in self.names.items()} for w in (ends, worths, self.offers))
        self.at = {p: self.group(x[0] for x in self.rows if x[1] == p) for p in lineup.MOST}
        self.seen, self.lines = dict[int, float](), dict[tuple[str, int], Any]()

    def group(self, names: Iterable[str]) -> int:
        return sum(self.names[n] for n in set(names))

    def allowed(self, plan: Plan) -> bool:
        """Every bid can be paid with the sales made, and the squad and the bids fit the squad size."""
        sold, bids = plan
        return self.cash + self.credit + sum(self.offers[n] for n in sold) >= sum(self.market[n]["price"] for n in bids) and len(self.squad) - len(sold) + len(bids) <= max(SQUAD, len(self.squad))

    def outcome(self, sold: frozenset[str], won: frozenset[str]) -> float:
        """The worth of having sold `sold` and won `won`."""
        key = self.group(sold | won)
        if key not in self.seen:
            left, cash = self.group(x[0] for x in self.squad) ^ key, self.cash + sum(self.offers[n] for n in sold) - sum(self.market[n]["price"] for n in won)
            self.seen[key] = self.total(*(self.settle(left, cash, self.worths) if self.credit else (left, cash)))
        return self.seen[key]

    def line(self, p: str, group: int) -> Any:
        """`lineup.line` of the group's players in position p."""
        key = p, group & self.at[p]
        if key not in self.lines:
            self.lines[key] = lineup.line([x[2] for x in self.rows if self.names[x[0]] & key[1]], lineup.MOST[p], len(self.rows[0][2]))
        return self.lines[key]

    def total(self, group: int, cash: float) -> float:
        """The points of the group up to the horizon and what the wealth buys after it; owing money at the lock loses the first round."""
        points = float(lineup.join(*(self.line(p, group) for p in lineup.MOST))[int(cash < 0):].sum())
        return points + self.beta * (cash + sum(v for b, v in self.ends.items() if b & group)) / 1e6

    def settle(self, group: int, cash: float, prices: dict[int, float]) -> tuple[int, float]:
        """(group, cash) once what is owed is paid at `prices`, by the sales it costs least to make among those that still let the debt be cleared with eleven players left; as they were if none do."""
        start = group, cash
        while cash < 0:
            dear = sorted(((prices[b], b) for b in self.names.values() if b & group), reverse=True)
            spare = len(dear) - 12
            ways = [(group ^ b, cash + v) for v, b in dear if spare >= 0 and v > 0 and cash + v + sum([w for w, a in dear[:spare + 1] if a != b][:spare]) >= 0]
            if not ways:
                return start
            group, cash = max(ways, key=lambda w: self.total(w[0], max(w[1], 0.0)) + self.beta * min(w[1], 0.0) / 1e6)
        return group, cash

    def worth(self, plan: Plan) -> float:
        """The expected worth of the plan over which of its bids win."""
        ways = [(1.0, frozenset[str]())]
        for n in plan[1]:
            ways = [(p * q, won | more) for p, won in ways for q, more in ((self.market[n]["win"], {n}), (1 - self.market[n]["win"], set[str]())) if q > 0]
        return sum(p * self.outcome(plan[0], won) for p, won in ways)

    def best(self, beam: int = 5) -> list[tuple[float, Plan]]:
        """The plans seen, best first, each (worth, plan): one action is added or a sale and a bid at once, from the best `beam` plans, until no step adds more than the share STEP of the plan's gain; a bid that
        helps no way at the start (alone or with one sale) is not looked at again. Owing money at the last close before the lock, it starts from the sales that pay it."""
        whole = self.group(x[0] for x in self.squad)
        kept_on = whole if self.credit else self.settle(whole, self.cash, self.bids)[0]
        start = frozenset(x[0] for x in self.squad if not self.names[x[0]] & kept_on), frozenset[str]()
        found = {p: self.worth(p) for p in {(frozenset[str](), frozenset[str]()), start}}
        still, kept, useful, kept_first = found[frozenset(), frozenset()], [start], set(self.market), True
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
