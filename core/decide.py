"""Recommendations as a search. A plan is a set of offers to accept and a set of market players to bid on; its worth is the expected points of what it leads to, over every way its bids can win or
lose: the best eleven of each round up to the horizon, plus `beta` points a million of the wealth held there (cash and the forecast value `ends` of each player kept), which is what buys the rounds
after it. The sales stand whether or not the bids win, since an offer lapses at the close that decides the bids. The only limits are the game's: the squad size, a legal eleven, and money: bids may
run into `debt` when a close comes `later` than this one and before the lock, and what is owed is paid by then by selling the players it costs least to lose at `worths`, their value by then; with none later, debt loses the round. A place left empty costs its points when a later close can fill it, else the round."""
from typing import Any
import datetime as dt
import itertools
import math
import numpy as np
from . import lineup

SQUAD, DEBT, STEP = 24, 0.2, 0.01
Plan = tuple[frozenset[str], frozenset[str]]

def closes(close: dt.datetime, lock: dt.datetime) -> int:
    """How many closes of the market are left before the lock: there is one a day, the next at `close`."""
    return max(0, math.ceil((lock - close) / dt.timedelta(days=1)))

class Search:
    """The plans open to `squad` (rows of name, pos, points a round) with `cash`, `offers` and the `market` (rows with price and win chance). A group of players is a number, a bit for each name."""

    def __init__(self, squad: list[Any], offers: list[dict[str, Any]], market: list[dict[str, Any]], cash: float, ends: dict[str, float], beta: float, worths: dict[str, float], debt: float, later: bool) -> None:
        self.squad, self.cash, self.beta, self.later, self.credit, self.rest = squad, cash, beta, later, debt * later, (cash, ends, beta, worths, debt, later)
        self.offers, self.market = {o["name"]: o["money"] for o in offers}, {m["name"]: m for m in market}
        rows = squad + [(m["name"], m["pos"], m["e"]) for m in market]
        self.names, self.pos, self.e = {x[0]: 1 << i for i, x in enumerate(rows)}, np.array([x[1] for x in rows]), np.array([x[2] for x in rows])
        self.ends, self.now, self.bids, asked = (np.array([w.get(n, 0.0) for n in self.names]) for w in (ends, worths, self.offers, {m["name"]: m["price"] for m in market}))
        self.mine, self.moves = np.arange(len(rows)) < len(squad), self.bids - asked
        self.seen, self.wins = dict[int, float](), dict[frozenset[str], list[tuple[float, int]]]()

    def allowed(self, plan: Plan) -> bool:
        """Every bid can be paid with the sales made, and the squad and the bids fit the squad size."""
        sold, bids = plan
        return self.cash + self.credit + sum(self.offers[n] for n in sold) >= sum(self.market[n]["price"] for n in bids) and len(self.squad) - len(sold) + len(bids) <= max(SQUAD, len(self.squad))

    def among(self, moved: list[int]) -> Any:
        """A row for each of the groups `moved`, true for the players in it."""
        return np.unpackbits(np.frombuffer(b"".join(g.to_bytes(len(self.names) // 8 + 1, "little") for g in moved), np.uint8).reshape(len(moved), -1), 1, len(self.names), "little").astype(bool)

    def outcomes(self, moved: list[int]) -> list[float]:
        """The worth of having sold or won each of the groups `moved`; those not met before are valued together."""
        if new := list({g for g in moved if g not in self.seen}):
            move = self.among(new)
            has, cash = self.mine ^ move, self.cash + move @ self.moves
            has, cash = self.settle(has, cash, self.now) if self.later else (has, cash)
            self.seen.update(zip(new, self.total(has, cash, cash < 0).tolist()))
        return [self.seen[g] for g in moved]

    def total(self, has: Any, cash: Any, owing: Any) -> Any:
        """The points up to the horizon of each group (a row of `has`, true for the players in it) and what its wealth buys after it; one `owing` money at the lock loses the first round."""
        points, _ = lineup.best(self.pos, self.e, has, self.later)
        return points.sum(1) - points[:, 0] * owing + self.beta * (cash + has @ self.ends) / 1e6

    def settle(self, has: Any, cash: Any, prices: Any) -> tuple[Any, Any]:
        """(has, cash) of each group once its debt is paid at `prices`, by the sales it costs least to make among those that still let it be cleared with eleven players left; unchanged if none do."""
        dear = np.argsort(prices, kind="stable")[::-1]
        has, cash, v, owing = has.copy(), cash.copy(), prices[dear], np.flatnonzero(cash < 0)
        while len(owing):
            own = has[owing][:, dear]
            spare, rank = own.sum(1, keepdims=True) - 12, own.cumsum(1)
            most, more = (((own & (rank <= n)) @ v)[:, None] for n in (spare, spare + 1))
            i, j = np.nonzero(own & (spare >= 0) & (v > 0) & (cash[owing, None] + v + np.where(rank <= spare + 1, more - v, most) >= 0))
            worth = np.full(own.shape, -np.inf)
            worth[i, j] = self.total(has[owing[i]] & (dear[j, None] != np.arange(len(v))), cash[owing[i]] + v[j], False)
            owing, sale = owing[np.unique(i)], worth.argmax(1)[np.unique(i)]
            has[owing, dear[sale]] = False
            cash[owing] += v[sale]
            owing = owing[cash[owing] < 0]
        return has, cash

    def owed(self) -> frozenset[str]:
        """The sales, at the offers standing, that pay a debt when no close is left before the lock to pay it later; none when nothing is owed or the offers do not cover it."""
        return frozenset() if self.later else frozenset(x[0] for x, kept in zip(self.squad, self.settle(self.mine[None], np.array([self.cash]), self.bids)[0][0]) if not kept)

    def worths(self, plans: list[Plan]) -> list[float]:
        """The expected worth of each plan over which of its bids win; the plans are valued together."""
        for bids in {b: 0 for _, b in plans if b not in self.wins}:
            ways = itertools.product(*(((self.market[n]["win"], self.names[n]), (1 - self.market[n]["win"], 0)) for n in sorted(bids)))
            self.wins[bids] = [(p, sum(g for _, g in way)) for way in ways for p in [math.prod(q for q, _ in way)] if p > 0]
        worth = iter(self.outcomes([gone | won for sold, bids in plans for gone in [sum(self.names[n] for n in sold)] for _, won in self.wins[bids]]))
        return [sum(p * w for (p, _), w in zip(self.wins[bids], worth)) for _, bids in plans]

    def best(self, beam: int = 5) -> list[tuple[float, Plan]]:
        """The plans seen, best first, each (worth, plan): one action is added or a sale and a bid at once, from the best `beam` plans, while a step adds more than the share STEP of the plan's gain on the start, or one is dropped, while the plan is better without it. It starts from the squad as it is, less the sales that pay a debt at the last close before the lock (`owed`), with, when no later close can, each smallest set of bids that makes it eleven, since no one of them gains alone; and from the bids that stand, so that one is only withdrawn when the plan is better without it."""
        none, sold = frozenset[str](), self.owed()
        paid = ([p for men in itertools.combinations(self.market, k) for p in [(sold, frozenset(men))] if self.allowed(p)] for k in range(0 if self.later else 12))
        full = ([p for p, plays in zip(ps, lineup.best(self.pos, self.e[:, :1], self.mine ^ self.among([sum(self.names[n] for n in s | b) for s, b in ps]), False)[1]) if plays.any()] for ps in paid if ps)
        starts = next(filter(None, full), [(sold, none)])
        held = [p for p in [(sold, frozenset(n for n, m in self.market.items() if m.get("placed")))] if p[1] and self.allowed(p)]
        found = dict(zip([(none, none), *starts, *held], self.worths([(none, none), *starts, *held])))
        kept, least = sorted(dict.fromkeys(starts + held), key=lambda p: -found[p])[:beam], max(found[p] for p in starts)
        while kept:
            grown: dict[Plan, float] = {}
            steps: list[tuple[Plan, ...]] = [((sold, bids), (sold | s, bids), (sold, bids | b), (sold | s, bids | b)) for sold, bids in kept
                     for s, b in itertools.product([none] + [frozenset({n}) for n in self.offers if n not in sold], [none] + [frozenset({n}) for n in self.market if n not in bids])]
            steps += [((sold, bids), (sold - {n}, bids - {n})) for sold, bids in kept for n in sorted(sold | bids)]
            plans = [p for p in dict.fromkeys(p for *_, p in steps) if p not in found and self.allowed(p)]
            new = dict(zip(plans, self.worths(plans)))
            for *parts, plan in steps:
                if plan in new and plan not in grown and new[plan] - max(found.get(q, grown.get(q, -np.inf)) for q in parts if q != plan) > (len(parts) > 1) * STEP * max(new[plan] - least, 0.0):
                    grown[plan] = new[plan]
            kept = sorted(grown, key=lambda p: -grown[p])[:beam]
            found |= grown
        return sorted(((w, p) for p, w in found.items()), key=lambda t: -t[0])
