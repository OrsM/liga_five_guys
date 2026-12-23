"""Recommendations as a search. A plan is a set of offers to accept and a set of market players to bid on; its worth is the expected points of what it leads to, over the ways its bids can win or lose: the best eleven of each round up to the horizon, plus `beta` points a million of the wealth held there (cash and the forecast value `ends` of each player kept), which is what buys the rounds
after it. The sales stand whether or not the bids win, since an offer lapses at the close that decides the bids. The only limits are the game's: the squad size, a legal eleven, and money: bids may
run into `debt` when a close comes `later` than this one and before the lock, and what is owed is paid by then by selling the players it costs least to lose at `worths`, their value by then; with none later, debt loses the round. A place left empty costs its points when a later close can fill it, else the round."""
from typing import Any
import itertools
import numpy as np
from . import lineup

SQUAD, DEBT, SHOWN, BEAM, TRIED = 24, 0.2, 0.05, 3, 8
Plan = tuple[frozenset[str], frozenset[str]]

class Search:
    """The plans open to `squad` (rows of name, pos, points a round) with `cash`, `offers` and the `market` (rows with price and win chance)."""

    def __init__(self, squad: list[Any], offers: list[dict[str, Any]], market: list[dict[str, Any]], cash: float, ends: dict[str, float], beta: float, worths: dict[str, float], debt: float, later: bool) -> None:
        self.squad, self.room, self.cash, self.beta, self.later, self.credit, self.rest = squad, max(SQUAD, len(squad)), cash, beta / 1e6, later, debt * later, (cash, ends, beta, worths, debt, later)
        self.offers, self.market, rows = {o["name"]: o["money"] for o in offers}, {m["name"]: m for m in market}, [*squad, *((m["name"], m["pos"], m["e"]) for m in market)]
        self.names, self.pos, self.e, self.mine = [x[0] for x in rows], np.array([x[1] for x in rows]), np.array([x[2] for x in rows], np.float32).T, np.arange(len(rows)) < len(squad)
        self.ends, self.now, self.bids = (np.array([w.get(n, 0.0) for n in self.names]) for w in (ends, worths, self.offers))
        self.free, self.placed = np.array([n in self.offers or n in self.market for n in self.names]), np.array([False] * len(squad) + [m.get("placed", 0) > 0 for m in market])

    def allowed(self, plan: Plan) -> bool:
        """Every bid can be paid with the sales made, and the squad and the bids fit the squad size."""
        return bool(self.cash + self.credit + sum(self.offers[n] for n in plan[0]) >= sum(self.market[n]["price"] for n in plan[1]) and len(self.squad) - len(plan[0]) + len(plan[1]) <= self.room)

    def owed(self) -> frozenset[str]:
        """The sales, at the offers standing, that pay a debt when no close is left before the lock to pay it later; none when nothing is owed or the offers do not cover it."""
        if self.later or self.cash >= 0:
            return frozenset()
        table = Table([self])
        return table.plan(0, table.mine[0] ^ table.settle(np.zeros(1, int), table.mine, table.cash, table.bids)[0][0])[0]

    def worths(self, plans: list[Plan]) -> list[float]:
        """The expected worth of each plan over which of its bids win."""
        table = Table([self])
        return list(table.worths(np.zeros(len(plans), int), np.array([table.key(0, p) for p in plans], np.uint64)).tolist())

    def best(self) -> tuple[float, Plan]:
        """(worth, plan) of the best plan found."""
        return Table([self]).best()[0]

    def starts(self) -> list[Plan]:
        """Where the search starts: the squad as it is, less the sales that pay a debt at the last close before the lock (`owed`), with, when no later close can, each smallest set of bids that makes it eleven, since no one of them gains alone; and the bids that stand, so that one is only withdrawn when the plan is better without it."""
        sold = self.owed()
        paid = ([p for bids in itertools.combinations(self.market, k) for p in [(sold, frozenset(bids))] if self.allowed(p)] for k in range(0 if self.later else 12))
        full = ([p for p, plays in zip(ps, lineup.best(self.pos, self.e[:1].T, np.array([[(n in p[1]) if n in self.market else n not in sold for n in self.names] for p in ps]), False)[1]) if plays.any()] for ps in paid if ps)
        return [*next(filter(None, full), [(sold, frozenset[str]())]), *(p for p in [(sold, frozenset(n for n, m in self.market.items() if m.get("placed")))] if self.allowed(p))]

def first(who: Any, score: Any, n: int) -> Any:
    """Where the `n` best scores of each of `who` are, best first."""
    order = np.lexsort((-score, who))
    return order[np.arange(len(order)) - np.searchsorted(who[order], who[order]) < n]

class Table:
    """The searches of many accounts at once: a row each, their men side by side, those of a place together and last nobody. A plan is the account it is of, in `who`, and its key: a bit for each man it moves."""

    def __init__(self, searches: list[Search]) -> None:
        self.searches, many = searches, [max(most + 1, *((s.pos == q).sum() for s in searches)) for q, most in zip(lineup.PLACES, lineup.MOST)]
        starts = np.cumsum([0, *many])
        self.at, self.blocks, n = np.repeat(np.arange(5), [*many, 1]), [slice(a, b) for a, b in itertools.pairwise(starts.tolist())], int(starts[-1]) + 1
        self.men = [np.concatenate([a + np.arange((s.pos == q).sum()) for q, a in zip(lineup.PLACES, starts)])[np.argsort(np.argsort(lineup.places(s.pos), kind="stable"), kind="stable")].astype(int) for s in searches]
        def line(of: str, none: Any) -> Any:
            out = np.full((len(searches), *getattr(searches[0], of).shape[:-1], n), none, getattr(searches[0], of).dtype)
            for x, s, men in zip(out, searches, self.men):
                x[..., men] = getattr(s, of)
            return out
        self.e, self.ends, self.now, self.bids, self.mine, self.placed, self.free = (line(of, none) for of, none in (("e", lineup.NONE), ("ends", 0), ("now", 0), ("bids", 0), ("mine", False), ("placed", False), ("free", False)))
        self.cash, self.credit, self.room, self.beta, self.later = (np.array([getattr(s, x) for s in searches]) for x in ("cash", "credit", "room", "beta", "later"))
        self.gap = np.where((np.arange(self.e.shape[1]) > 0) | self.later[:, None], 0, np.float32(lineup.NONE))[..., None]
        self.bits, self.free[:, -1] = np.append(np.uint64(1) << np.arange(n - 1, dtype=np.uint64), np.uint64(0)), True
        self.price()

    def price(self) -> None:
        """Takes the prices and win chances of the market as its rows now have them."""
        self.moves, self.win = self.bids.copy(), np.ones(self.bids.shape)
        for i, (s, men) in enumerate(zip(self.searches, self.men)):
            for at, m in zip(men[len(s.squad):], s.market.values()):
                self.moves[i, at], self.win[i, at] = -m.get("price", 0.0), m.get("win", 1.0)
        self.amount = np.abs(self.moves)

    def key(self, i: int, plan: Plan) -> int:
        return sum(1 << int(at) for at, n in zip(self.men[i], self.searches[i].names) if n in plan[0] | plan[1])

    def plan(self, i: int, moved: Any) -> Plan:
        men = [n for at, n in zip(self.men[i], self.searches[i].names) if moved[at]]
        return frozenset(n for n in men if n not in self.searches[i].market), frozenset(n for n in men if n in self.searches[i].market)

    def tops(self, who: Any, has: Any) -> tuple[Any, Any]:
        men = np.where(has[:, None], self.e[who], self.gap[who])
        return lineup.tops([men[:, :, b] for b in self.blocks])

    def losses(self, who: Any, has: Any, top: Any, points: Any) -> Any:
        """The points that go with each man of each squad, given its `tops`."""
        gone = lineup.changed(top, points, [self.e[who][:, :, b] for b in self.blocks], False)
        return np.append((np.maximum(0, points.max(2))[..., None] - np.maximum(0, gone)).sum(1), np.zeros((len(who), 1)), 1) * has

    def more(self, who: Any, top: Any, points: Any) -> Any:
        """The points that come with each man more to each squad, given its `tops`."""
        after = lineup.changed(top, points, [self.e[who][:, :, b] for b in self.blocks], True)
        return np.append((np.maximum(0, after) - np.maximum(0, points.max(2))[..., None]).sum(1), np.zeros((len(who), 1)), 1)

    def gains(self, pos: Any, e: Any) -> tuple[list[Any], Any]:
        """The points each man of the market adds to each account's squad and its other bids placed; and the points of each squad with each of other men, of place `pos` and points a round `e`, more."""
        who = np.arange(len(self.searches))
        top, points = self.tops(who, self.mine | self.placed)
        added = np.where(self.placed, self.losses(who, self.mine | self.placed, top, points), self.more(who, top, points))
        order, late = np.argsort(np.argsort(lineup.places(pos), kind="stable")), (np.arange(e.shape[1]) >= ~self.later[:, None])[..., None]
        ours = np.maximum(0, lineup.changed(*self.tops(who, self.mine), [e[pos == q].T * late for q in lineup.PLACES], True)).sum(1, dtype=float)
        return [x[men[len(s.squad):]].tolist() for x, men, s in zip(added, self.men, self.searches)], ours[:, order]

    def costs(self, who: Any, has: Any, loss: Any, row: Any, debts: Any) -> Any:
        """What paying each of `debts`, of the squad `row` of each, costs: the men it costs least to lose, by their points `loss`, go, each as if he left alone, until it is paid."""
        v = self.now[who] * has
        cost = np.where(v > 0, loss + self.beta[who, None] * (self.ends[who] - v), np.inf)
        order, far, zero = cost.argsort(1), np.arange(len(who)) * 1e11, np.zeros((len(who), 1))
        paid, costs = (np.append(zero, np.take_along_axis(x, order, 1).cumsum(1), 1) for x in (v, np.where(v > 0, cost, 0)))
        at = np.searchsorted((paid + far[:, None]).ravel(), np.maximum(0, debts) + far[row]) - row * paid.shape[1]
        return costs[row, np.minimum(at, v.shape[1])]

    def settle(self, who: Any, has: Any, cash: Any, prices: Any) -> tuple[Any, Any]:
        """(has, cash) of each squad once its debt is paid at `prices`, by the sales it costs least to make among those that still let it be cleared with eleven players left; unchanged if none do."""
        has, cash, owing = has.copy(), cash.copy(), np.flatnonzero(cash < 0)
        dear = np.argsort(-prices, 1, kind="stable")
        while len(owing):
            w, d, v = who[owing], dear[owing], np.take_along_axis(prices[owing], dear[owing], 1)
            own = np.take_along_axis(has[owing], d, 1)
            rank, spare = own.cumsum(1), own.sum(1, keepdims=True) - 12
            most, more = ((own * (rank <= n) * v).sum(1, keepdims=True) for n in (spare, spare + 1))
            can = own & (spare >= 0) & (v > 0) & (cash[owing, None] + v + np.where(rank <= spare + 1, more - v, most) >= 0)
            loss = self.losses(w, has[owing], *self.tops(w, has[owing])) + self.beta[w, None] * self.ends[w]
            cost = np.where(can, np.take_along_axis(loss, d, 1) - self.beta[w, None] * v, np.inf)
            sale, some = cost.argmin(1)[:, None], can.any(1)
            owing, sale, v = owing[some], np.take_along_axis(d, sale, 1)[some, 0], np.take_along_axis(v, sale, 1)[some, 0]
            has[owing, sale] = False
            cash[owing] += v
            owing = owing[cash[owing] < 0]
        return has, cash

    def rows(self, who: Any, keys: Any) -> tuple[Any, Any]:
        """The men each plan leaves in the squad when all its bids win, and the cash."""
        moved = (keys[:, None] & self.bits) > 0
        return self.mine[who] ^ moved, self.cash[who] + (moved * self.moves[who]).sum(1)

    def worths(self, who: Any, keys: Any) -> Any:
        """The expected worth of each plan over which of its bids win: that of winning them all, and what losing each alone would change, as often as it is lost. One that owes money at the lock loses the first round."""
        (has, cash), beta, later = self.rows(who, keys), self.beta[who], self.later[who]
        loss = self.losses(who, has, *self.tops(who, has))
        row, bid = np.nonzero(has & ~self.mine[who])
        saved = self.costs(who, has, loss, np.arange(len(who)), -cash * later)[row] - self.costs(who, has, loss, row, (-cash[row] + self.moves[who[row], bid]) * later[row])
        lost = loss[row, bid] + beta[row] * (self.ends + self.moves)[who[row], bid] - saved
        less = np.bincount(row, lost * (1 - self.win[who[row], bid]), len(who))
        kept, left = self.settle(who, has, np.where(later, cash, 0), self.now[who])
        left = np.where(later, left, cash)
        points = np.maximum(0, self.tops(who, kept)[1].max(2))
        return points.sum(1) - points[:, 0] * (left < 0) + beta * (left + (kept * self.ends[who]).sum(1)) - less

    def steps(self, who: Any, keys: Any) -> tuple[Any, ...]:
        """(plan, out, in, gain) of each step that promises more than any part of it: one man less, one more or both. Out goes who is sold or bid on no more, in comes who is bid on or sold no more. Every bid but the one coming in is taken as won."""
        (has, cash), free, amount, ends, win, beta = self.rows(who, keys), self.free[who], self.amount[who], self.ends[who], self.win[who], self.beta[who]
        top, points = self.tops(who, has)
        loss, was = self.losses(who, has, top, points), np.maximum(0, points.max(2))
        more = self.more(who, top, points)
        nobody = np.arange(has.shape[1]) == has.shape[1] - 1
        can = (free & (has | nobody))[:, :, None] & (free & ~has)[:, None]
        can &= (cash[:, None, None] + amount[:, :, None] - amount[:, None] + self.credit[who, None, None] >= 0) & (has.sum(1)[:, None, None] - ~nobody[:, None] + ~nobody <= self.room[who, None, None])
        can[:, -1, -1] = True
        g, i, j = np.nonzero(can)
        left = cash[g] + amount[g, i] - amount[g, j]
        money = beta[g] * (left - ends[g, i] + ends[g, j]) - self.costs(who, has, loss, g, -left)
        worth, single = np.full(can.shape, -np.inf), nobody[i] | nobody[j]
        def gains(value: Any) -> Any:
            """The gain of each step, a bid that is lost bringing nothing, less what counts as the gain of a part of it."""
            worth[g, i, j] = value
            gain = value * win[g, j] + worth[g, i, -1] * (1 - win[g, j]) - worth[g, -1, -1]
            worth[g, i, j] = gain
            return gain, np.where(single, 0, np.maximum(0, np.maximum(worth[g, i, -1], worth[g, -1, j])))
        gain, parts = gains(money + np.where(nobody[j], -loss[g, i], more[g, j]))
        some = np.flatnonzero((gain > parts + SHOWN) & ~single)
        a, b, c = g[some], i[some], j[some]
        out, new = self.e[who[a], :, b][..., None], self.e[who[a], :, c][..., None]
        lines, (last, then) = top[a], (np.take_along_axis(top[a], (lineup.LAST[self.at[c]] + n)[:, None], 2) for n in (0, 1))
        gone = points[a] + np.minimum(0, np.take_along_axis(lines, lineup.LAST[self.at[b]][:, None] + 1, 2) - out)
        seat = np.where((self.at[b] == self.at[c])[:, None, None] & (out >= last), then, last)
        both = (np.maximum(0, (gone + np.maximum(0, new - seat)).max(2)) - was[a]).sum(1)
        gain[some] += (both - more[a, c]) * win[a, c]
        good = gain > parts + SHOWN
        return g[good], i[good], j[good], gain[good]

    def best(self) -> list[tuple[float, Plan]]:
        """(worth, plan) of the best plan found for each account. A man is taken out, in, or one of each at once, from its best BEAM plans, while the plan is better for it than for any part of the step by what the board can show, a tenth of a point; of the `steps` that promise it, the best TRIED are valued."""
        begun = [(i, self.key(i, p), n > 0) for i, s in enumerate(self.searches) for n, p in enumerate([(frozenset[str](), frozenset[str]()), *s.starts()])]
        who, keys = np.array([x[0] for x in begun]), np.array([x[1] for x in begun], np.uint64)
        seen = [(who, keys, self.worths(who, keys))]
        starts = np.flatnonzero([x[2] for x in begun])
        who, keys, was = (x[starts] for x in seen[0])
        while len(who):
            top = first(who, was, BEAM)
            who, keys, was = who[top], keys[top], was[top]
            g, i, j, gain = self.steps(who, keys)
            order = np.argsort(-was[g] - gain, kind="stable")
            g, after, hope = g[order], (keys[g] ^ self.bits[i] ^ self.bits[j])[order], (was[g] + gain)[order]
            met = [np.concatenate([*(x[n] for x in seen), new]) for n, new in ((0, who[g]), (1, after))]
            fresh = np.unique(np.stack([met[0].astype(np.uint64), met[1]], 1), axis=0, return_index=True)[1] - len(met[0]) + len(g)
            fresh = fresh[fresh >= 0]
            tried = fresh[first(who[g[fresh]], hope[fresh], TRIED)]
            who, keys, less = who[g[tried]], after[tried], was[g[tried]]
            was = self.worths(who, keys) if len(who) else less
            better = was > less + SHOWN
            who, keys, was = who[better], keys[better], was[better]
            seen.append((who, keys, was))
        who, keys, was = (np.concatenate(x) for x in zip(*seen))
        return [(float(was[n]), self.plan(int(who[n]), (keys[n] & self.bits) > 0)) for n in first(who, was, 1)]
