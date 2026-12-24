"""Recommendations as a search. A plan is a set of offers to accept and a set of market players to bid on; its worth is the expected points of what it leads to, over which of its bids win: the best eleven of each round up to the horizon, plus `beta` points a million of the wealth held there (cash and the forecast value of each player kept), which is what buys the rounds after it.
The sales stand whether or not the bids win, since an offer lapses at the close that decides the bids. The only limits are the game's: the squad size, a legal eleven, and money: bids may run into debt (`credit`) when a close comes `later` than this one and before the lock, and what is owed is paid by then by selling the players it costs least to lose at `due`, their value by then; with none later, debt loses the round. A place left empty costs its points when a later close can fill it, else the round."""
from typing import Any
import numpy as np
from . import lineup

SQUAD, DEBT, SHOWN, BEAM, TRIED = 24, 0.2, 0.05, 3, 15
Plan = tuple[frozenset[str], frozenset[str]]

def worth(p: dict[str, Any], plan: Plan) -> float | None:
    """The expected worth of `plan` for the account `p` (as `Table` takes them) over which of its bids win; None when the bids cannot be paid with the sales made or do not fit the squad size."""
    table, who = Table([p]), np.zeros(1, int)
    has = table.mine ^ np.isin(table.names, [*plan[0], *plan[1]])
    return float(table.worths(who, has)[0]) if table.left(who, has)[1][0] else None

def first(who: Any, score: Any, n: int) -> Any:
    """Where the `n` best scores of each of `who` are, best first."""
    order = np.lexsort((-score, who))
    return order[np.arange(len(order)) - np.searchsorted(who[order], who[order]) < n]

class Table:
    """The searches of many accounts at once: a row each, their men side by side, those of a place together and last nobody. An account has its `squad` and the `market` (rows of name, pos, e, end, due, and for the market price, win and placed), the standing `offers`, `cash`, `credit`, `beta` and whether a close comes `later`. A plan is the account it is of, in `who`, and the men it leaves in the squad when all its bids win, in `has`."""
    def __init__(self, accounts: list[dict[str, Any]]) -> None:
        nobody = dict(name="", e=np.full(len(accounts[0]["squad"][0]["e"]), lineup.NONE), end=0.0, due=0.0, moves=0.0, win=1.0, mine=False, placed=False, free=False)
        men = [[dict(r, moves=offers.get(r["name"], 0.0), win=1.0, mine=True, placed=False, free=r["name"] in offers) for r in p["squad"]]
               + [dict(r, moves=-r.get("price", 0.0), win=r.get("win", 1.0), mine=False, placed=r.get("placed", 0) > 0, free=True) for r in p["market"]] for p in accounts for offers in [{o["name"]: o["money"] for o in p["offers"]}]]
        at = [[[r for r in rows if r["pos"] == q] for q in lineup.PLACES] for rows in men]
        many = [max(most + 1, *(len(rows[q]) for rows in at)) + (q == 3) for q, most in enumerate(lineup.MOST.tolist())]
        grid = [[r for some, n in zip(rows, many) for r in some + [nobody] * (n - len(some))] for rows in at]
        self.names, e, self.ends, self.now, self.moves, self.win, self.mine, self.placed, self.free = (np.array([[r[x] for r in rows] for rows in grid]) for x in ("name", "e", "end", "due", "moves", "win", "mine", "placed", "free"))
        self.cash, self.credit, self.beta, self.later = (np.array([p[x] for p in accounts]) for x in ("cash", "credit", "beta", "later"))
        self.e, self.blocks, self.room = e.transpose(0, 2, 1).astype(np.float32), [slice(b - n, b) for n, b in zip(many, np.cumsum(many).tolist())], np.maximum(SQUAD, self.mine.sum(1))
    def left(self, who: Any, has: Any) -> tuple[Any, Any]:
        """The cash once all the bids of each plan win, and whether it can be paid and leaves no more men than the squad size."""
        cash = self.cash[who] + ((self.mine[who] ^ has) * self.moves[who]).sum(1)
        return cash, (cash + self.credit[who] >= 0) & (has.sum(1) <= self.room[who])
    def tops(self, who: Any, has: Any) -> Any:
        """The points of the best men of each squad for each place, best first, one more than an eleven fields: [squad, round, man]. A man missing scores 0 where one can still be bought in time: in every round but the first and, if a close comes `later` than this one and before its lock, there too. Elsewhere he scores NONE, more than an eleven can make up for."""
        gap = np.where((np.arange(self.e.shape[1]) > 0) | self.later[who, None], 0, np.float32(lineup.NONE))[..., None]
        men = -np.where(has[:, None], self.e[who], gap)
        return np.concatenate([-np.sort(men[:, :, b], 2)[:, :, :most + 1] for b, most in zip(self.blocks, lineup.MOST)], 2)
    def change(self, who: Any, has: Any, more: bool) -> Any:
        """The points that come with each man one `more` to each squad, or that go with him."""
        return abs(lineup.changed(self.tops(who, has), [self.e[who][:, :, b] for b in self.blocks], more))
    def settle(self, who: Any, has: Any, cash: Any, prices: Any) -> tuple[Any, Any]:
        """(has, cash) of each squad once its debt is paid at `prices`, by the sales it costs least to make among those that still let it be cleared with eleven men left; unchanged when none do."""
        has, cash, owing = has.copy(), cash.copy(), np.flatnonzero(cash < 0)
        while len(owing):
            w, own, v = who[owing], has[owing], prices[owing]
            dear, spare = np.append(np.zeros((len(w), 1)), -np.sort(own * -v, 1).cumsum(1), 1), own.sum(1, keepdims=True) - 12
            most, more = (np.take_along_axis(dear, np.maximum(0, n), 1) for n in (spare, spare + 1))
            can = own & (v > 0) & (spare >= 0) & (np.minimum(v + most, more) + cash[owing, None] >= 0)
            sale, some = np.where(can, self.change(w, own, False) + self.beta[w, None] * (self.ends[w] - v) / 1e6, np.inf).argmin(1), can.any(1)
            has[owing[some], sale[some]] = False
            cash[owing[some]] += v[some, sale[some]]
            owing = owing[some & (cash[owing] < 0)]
        return has, cash
    def owed(self) -> Any:
        """The men each account sells at the offers standing to pay a debt when no close is left before the lock to pay it later; none when they do not cover it."""
        kept, left = self.settle(np.arange(len(self.mine)), self.mine, np.where(self.later, 0, self.cash), self.moves * self.mine)
        return (self.mine ^ kept) & (left >= 0)[:, None]
    def worths(self, who: Any, has: Any) -> Any:
        """The expected worth of each plan over which of its bids win: that of winning them all, and what losing each alone would change, as often as it is lost. One that owes money at the lock loses the first round."""
        plan, lost = np.nonzero(has & (self.win[who] < 1))
        w, has = np.append(who, who[plan]), np.append(has, has[plan] & (np.arange(has.shape[1]) != lost[:, None]), 0)
        cash, _ = self.left(w, has)
        has, left = self.settle(w, has, np.where(self.later[w], cash, 0), self.now[w])
        cash, points = np.where(self.later[w], left, cash), lineup.paid(lineup.elevens(self.tops(w, has)))
        won, less = np.split(points.sum(1) - points[:, 0] * (cash < 0) + self.beta[w] * (cash + (has * self.ends[w]).sum(1)) / 1e6, [len(who)])
        return won + np.bincount(plan, (1 - self.win[who[plan], lost]) * (less - won[plan]), len(who))
    def steps(self, who: Any, has: Any) -> tuple[Any, ...]:
        """(plan, the men it then leaves, gain) of each step that promises more than any part of it, SHOWN charged for each move it asks for and given back for each it takes back: one man or two sold, bid on, or neither any more. Every bid but those that come in is taken as won, each man as if he moved alone, and a debt as paid by the men it costs least to lose."""
        cash, beta, row, one = self.left(who, has)[0], self.beta[who, None] / 1e6, np.arange(len(who)), np.eye(has.shape[1], dtype=bool) & (np.arange(has.shape[1]) < has.shape[1] - 1)
        loss, more = (self.change(who, has, x) for x in (False, True))
        free, flow, size = self.free[who] | ~one.any(0), np.where(has, 1, -1) * np.abs(self.moves[who]), np.where(has, -1, 1) * one.any(0)
        alone, v, cost = np.where(has, -loss + beta * (flow - self.ends[who]), self.win[who] * (more + beta * (flow + self.ends[who]))) - SHOWN * np.where(has == (self.mine | self.placed)[who], 1, -1) * one.any(0), has * self.now[who], loss + beta * (self.ends[who] - self.now[who])
        paid, costs = (np.append(np.zeros((len(who), 1)), np.take_along_axis(x, np.where(v > 0, cost, np.inf).argsort(1), 1).cumsum(1), 1) for x in (v, cost * (v > 0)))
        g, i, j = np.nonzero(free[:, :, None] & free[:, None] & np.triu(np.ones((has.shape[1],) * 2, bool), 1) & (cash[:, None, None] + flow[:, :, None] + flow[:, None] + self.credit[who, None, None] >= 0)
                             & (has.sum(1)[:, None, None] + size[:, :, None] + size[:, None] <= self.room[who, None, None]))
        then, now = (costs[n, np.minimum(np.searchsorted((paid + 1e12 * row[:, None]).ravel(), np.maximum(0, -left) + 1e12 * n) - n * paid.shape[1], has.shape[1])] for n, left in ((g, cash[g] + flow[g, i] + flow[g, j]), (row, cash)))
        gain, single, part = alone[g, i] + alone[g, j] + now[g] - then, j == has.shape[1] - 1, np.zeros(has.shape)
        part[g[single], i[single]] = gain[single]
        good = gain > np.where(single, 0, np.maximum(0, np.maximum(part[g, i], part[g, j])))
        return g[good], has[g[good]] ^ one[i[good]] ^ one[j[good]], gain[good]
    def best(self) -> list[tuple[float, Plan]]:
        """(worth, plan) of the best plan found for each account. It starts from no bid and from the bids that stand, so that one is only withdrawn when the plan is better without it, both with the sales that are `owed`. From the BEAM best plans it takes the `steps` that promise more, values the best TRIED of them, and goes on from those that are better, each move being charged what the board can show, so that none stays in a plan it no longer helps."""
        who, kept, stands = np.arange(len(self.mine)), self.mine ^ self.owed(), self.mine | self.placed
        who, has = np.append(who, who), np.append(kept, np.where(self.left(who, kept | self.placed)[1][:, None], kept | self.placed, kept), 0)
        was, seen = self.worths(who, has) - SHOWN * (has != stands[who]).sum(1), list[Any]()
        while len(who):
            seen.append((who, has, was))
            top = first(who, was, BEAM)
            g, after, gain = self.steps(who[top], has[top])
            of, before = who[top][g], was[top][g]
            once = np.unique(np.column_stack([of, np.packbits(after, 1)]), axis=0, return_index=True)[1]
            once = once[first(of[once], (before + gain)[once], TRIED)]
            who, has, was = of[once], after[once], self.worths(of[once], after[once]) - SHOWN * (after[once] != stands[of[once]]).sum(1)
            who, has, was = (x[was > before[once] + 1e-9] for x in (who, has, was))
        who, has, was = (np.concatenate(x) for x in zip(*seen))
        return [(float(self.worths(who[n:n + 1], has[n:n + 1])[0]), (frozenset(names[mine & ~has[n]].tolist()), frozenset(names[has[n] & ~mine].tolist()))) for n in first(who, was, 1) for names, mine in [(self.names[who[n]], self.mine[who[n]])]]
