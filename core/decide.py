"""Recommendations as a search. A plan is a set of offers to accept and a set of market players to bid on; its worth is the expected points of what it leads to, over the ways its bids can win or lose: the best eleven of each round up to the horizon, plus `beta` points a million of the wealth held there (cash and the forecast value `ends` of each player kept), which is what buys the rounds
after it. The sales stand whether or not the bids win, since an offer lapses at the close that decides the bids. The only limits are the game's: the squad size, a legal eleven, and money: bids may
run into `debt` when a close comes `later` than this one and before the lock, and what is owed is paid by then by selling the players it costs least to lose at `worths`, their value by then; with none later, debt loses the round. A place left empty costs its points when a later close can fill it, else the round."""
from typing import Any
import itertools
import numpy as np
from . import lineup

SQUAD, DEBT, SHOWN, TRIED = 24, 0.2, 0.05, 3
Plan = tuple[frozenset[str], frozenset[str]]

class Search:
    """The plans open to `squad` (rows of name, pos, points a round) with `cash`, `offers` and the `market` (rows with price and win chance). A plan is also a `row`, true for the men it moves, and a squad a row of `has`, true for the men in it; the last man is nobody."""

    def __init__(self, squad: list[Any], offers: list[dict[str, Any]], market: list[dict[str, Any]], cash: float, ends: dict[str, float], beta: float, worths: dict[str, float], debt: float, later: bool) -> None:
        self.squad, self.room, self.cash, self.beta, self.later, self.credit, self.rest = squad, max(SQUAD, len(squad)), cash, beta / 1e6, later, debt * later, (cash, ends, beta, worths, debt, later)
        self.offers, self.market, rows = {o["name"]: o["money"] for o in offers}, {m["name"]: m for m in market}, [*squad, *((m["name"], m["pos"], m["e"]) for m in market), ("", "", [lineup.NONE] * len(squad[0][2]))]
        self.names, self.pos, self.e = [x[0] for x in rows], np.array([x[1] for x in rows]), np.array([x[2] for x in rows], np.float32)
        self.at, self.mine, self.win = lineup.places(self.pos), np.arange(len(rows)) < len(squad), np.array([1.0] * len(squad) + [m["win"] for m in market] + [1.0])
        self.ends, self.now, self.bids, asked = (np.array([w.get(n, 0.0) for n in self.names]) for w in (ends, worths, self.offers, {m["name"]: m["price"] for m in market}))
        self.moves, self.free = self.bids - asked, np.array([n in self.offers or n in self.market or not n for n in self.names])

    def row(self, plan: Plan) -> Any:
        return np.array([n in plan[not mine] for n, mine in zip(self.names, self.mine)], bool)

    def allowed(self, plan: Plan) -> bool:
        """Every bid can be paid with the sales made, and the squad and the bids fit the squad size."""
        return bool(self.cash + self.credit + self.row(plan) @ self.moves >= 0 and len(self.squad) - len(plan[0]) + len(plan[1]) <= self.room)

    def losses(self, has: Any, top: Any, points: Any) -> Any:
        """What each man is worth to each squad, given its `lineup.tops`: the points that go with him, and his value at the horizon."""
        gone = points[:, :, None] + lineup.less(top, self.at, np.where(has[:, None], self.e.T, lineup.NONE))
        return (np.maximum(0, points.max(2))[..., None] - np.maximum(0, gone.max(3))).sum(1) + self.beta * self.ends

    def settle(self, has: Any, cash: Any, prices: Any) -> tuple[Any, Any]:
        """(has, cash) of each squad once its debt is paid at `prices`, by the sales it costs least to make among those that still let it be cleared with eleven players left; unchanged if none do."""
        dear = np.argsort(prices, kind="stable")[::-1]
        has, cash, v, owing = has.copy(), cash.copy(), prices[dear], np.flatnonzero(cash < 0)
        while len(owing):
            own = has[owing][:, dear]
            rank, spare = own.cumsum(1), own.sum(1, keepdims=True) - 12
            most, more = ((own & (rank <= n)) @ v for n in (spare, spare + 1))
            can = own & (spare >= 0) & (v > 0) & (cash[owing, None] + v + np.where(rank <= spare + 1, more[:, None] - v, most[:, None]) >= 0)
            sale, owing = np.where(can, self.losses(has[owing], *lineup.tops(self.pos, self.e, has[owing], self.later))[:, dear] - self.beta * v, np.inf).argmin(1)[can.any(1)], owing[can.any(1)]
            has[owing, dear[sale]] = False
            cash[owing] += v[sale]
            owing = owing[cash[owing] < 0]
        return has, cash

    def owed(self) -> frozenset[str]:
        """The sales, at the offers standing, that pay a debt when no close is left before the lock to pay it later; none when nothing is owed or the offers do not cover it."""
        return frozenset() if self.later else frozenset(x[0] for x, kept in zip(self.squad, self.settle(self.mine[None], np.array([self.cash]), self.bids)[0][0]) if not kept)

    def worths(self, plans: list[Plan]) -> list[float]:
        """The expected worth of each plan over which of its bids win, valued together: that of winning them all, and what losing each alone would change, as often as it is lost. One that owes money at the lock loses the first round."""
        rows = np.array([self.row(p) for p in plans], bool).reshape(-1, len(self.names))
        plan, lost = np.nonzero(rows * (self.win < 1))
        moved = np.append(rows, rows[plan] & (np.arange(len(self.win)) != lost[:, None]), 0)
        has, cash = self.mine ^ moved, self.cash + moved @ self.moves
        has, cash = self.settle(has, cash, self.now) if self.later else (has, cash)
        points = np.maximum(0, lineup.tops(self.pos, self.e, has, self.later)[1].max(2))
        won, less = np.split(points.sum(1) - points[:, 0] * (cash < 0) + self.beta * (cash + has @ self.ends), [len(plans)])
        return list((won + np.bincount(plan, (1 - self.win[lost]) * (less - won[plan]), len(plans))).tolist())

    def steps(self, plan: Plan) -> list[tuple[float, Plan]]:
        """(gain, plan) of each step from `plan` that promises more than any part of it: a man out (sold, or bid on no more), one in (bid on, or sold no more), or both. Every bid but the one coming in is
        taken as won, and a debt paid later as costing the men it costs least to lose until it is paid, each as if he left alone."""
        has, at, e, amount, nobody = self.mine ^ self.row(plan), self.at, self.e.T, np.abs(self.moves), np.arange(len(self.names)) == len(self.names) - 1
        (top, points), (out, new) = lineup.tops(self.pos, self.e, has[None], self.later), (np.flatnonzero(self.free & (x | nobody)) for x in (has, ~has))
        last, then = (top[0][:, None, lineup.LAST[at[new]] + x] for x in (0, 1))
        last = np.where((at[out, None] == at[new])[..., None] & (e[:, out, None, None] >= last), then, last)
        gone = points[0][:, None] + lineup.less(top, at[out], e[None, :, out])[0]
        left = self.cash + self.row(plan) @ self.moves + amount[out, None] - amount[new]
        v, cost = self.now * has, self.losses(has[None], top, points)[0] - self.beta * self.now
        order = np.argsort(np.where(v > 0, cost, np.inf))[:(v > 0).sum()]
        paid, costs = (np.append(0, x[order].cumsum()) for x in (v, cost))
        worth = np.maximum(0, (gone[:, :, None] + np.maximum(0, e[:, None, new, None] - last)).max(3)).sum(0, dtype=float) + self.beta * (left - self.ends[out, None] + self.ends[new]) - costs[np.minimum(np.searchsorted(paid, -left), len(order))]
        can = (left + self.credit >= 0) & (has.sum() - ~nobody[out, None] + ~nobody[new] <= self.room)
        gain = np.where(can, worth * self.win[new] + worth[:, -1:] * (1 - self.win[new]) - worth[-1, -1], -np.inf)
        parts = np.maximum(0, np.maximum(gain[:, -1:], gain[-1:]))
        parts[-1] = parts[:, -1] = 0
        return [(g, (plan[0] ^ (men & self.offers.keys()), plan[1] ^ (men & self.market.keys()))) for i, j in zip(*np.nonzero(gain > parts + SHOWN)) for g, men in [(float(gain[i, j]), frozenset((self.names[out[i]], self.names[new[j]])))]]

    def best(self, beam: int = 5) -> list[tuple[float, Plan]]:
        """The plans seen, best first, each (worth, plan): a man is taken out, in, or one of each at once, from the best `beam` plans, while the plan is better for it than for any part of the step by what the board can show, a tenth of a point; of the `steps` that promise it, the best are valued. It starts from the squad as it is, less the sales that pay a debt at the last close before the lock (`owed`), with, when no later close can, each smallest set of bids that makes it eleven, since no one of them gains alone; and from the bids that stand, so that one is only withdrawn when the plan is better without it."""
        none, sold = frozenset[str](), self.owed()
        paid = ([p for men in itertools.combinations(self.market, k) for p in [(sold, frozenset(men))] if self.allowed(p)] for k in range(0 if self.later else 12))
        full = ([p for p, plays in zip(ps, lineup.best(self.pos, self.e[:, :1], self.mine ^ np.array([self.row(p) for p in ps]), False)[1]) if plays.any()] for ps in paid if ps)
        starts = [*next(filter(None, full), [(sold, none)]), *(p for p in [(sold, frozenset(n for n, m in self.market.items() if m.get("placed")))] if self.allowed(p))]
        found = dict(zip([(none, none), *starts], self.worths([(none, none), *starts])))
        kept = sorted(dict.fromkeys(starts), key=lambda p: -found[p])[:beam]
        while kept:
            steps = sorted(((found[p] + gain, found[p], q) for p in kept for gain, q in self.steps(p) if q not in found), key=lambda t: -t[0])
            tried = dict(itertools.islice({q: w for _, w, q in steps}.items(), TRIED * beam))
            better = {p: w for (p, less), w in zip(tried.items(), self.worths(list(tried))) if w > less + SHOWN}
            kept = sorted(better, key=lambda p: -better[p])[:beam]
            found |= better
        return sorted(((w, p) for p, w in found.items()), key=lambda t: -t[0])
