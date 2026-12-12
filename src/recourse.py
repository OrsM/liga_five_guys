"""Recourse: what covering a need of cash at the lock costs in points, and which sales cover it.

The contract of the concept, in the order it is built:
  Side      the points of a squad over a window and what selling a set of its players costs (None when no legal eleven is left).
  covers    the `keep` best sets of a pool to sell that raise a need of money, best first by points less credits; `cover` the best.
  recourse  the Recourse (expected points lost, money raised, gain, sells, worst case, chance uncovered) of covering a need, over which
            of the covers exist (`first_available`); the one price of covering a need, read by the funding, the audit and the replay.
Nothing here reads a Club, a plan or a board: a Side, a pool, its prices and a need go in; a Recourse comes out."""
from __future__ import annotations

import random
import sys
from collections.abc import Iterable, Mapping, Sequence
from functools import reduce
from itertools import combinations
from operator import or_
from typing import NamedTuple

import eleven
import valuation
from ffcore.rules import RELIABILITY

__all__ = ["Side", "Round", "per_unit", "Covered", "covers", "cover", "Recourse", "Outcome", "first_available", "recourse", "COVERS", "UNCOVERED"]

COVERS = 6
UNCOVERED = 0.01


class Round:
    """The best eleven's points of the squad that is left when a set of its players (a bitmask over the squad, `bit`) is
    sold, in one jornada of forecast `value`, memoised on the set; None when no legal eleven is left. Only the first
    `eleven.DEPTH` survivors of each position can field, so sets that leave the same ones share a value."""

    def __init__(self, squad: frozenset[str], pos: Mapping[str, str], value: Mapping[str, float], bit: Mapping[str, int]):
        self.pos, self.value, self.bit = pos, value, bit
        self.points = eleven.points(squad, pos, value) or 0.0
        ranked = eleven.rank(squad, pos, value)
        self.lanes = tuple((p, reduce(or_, (bit[k] for k in ranked[p]), 0), ranked[p]) for p in eleven.POSITIONS)
        self.lane_id: tuple[dict[int, int], ...] = tuple({} for _ in self.lanes)
        self.depths: dict[tuple[str, tuple[float, ...]], int] = {}
        self.lane_values: list[tuple[float, ...]] = []
        self.shared: dict[tuple[int, ...], float | None] = {}

    def survivors(self, i: int, mask: int) -> int:
        """The id of the values of the first `eleven.DEPTH` players of position `i` (POSITIONS order) that `mask` leaves, memoised on
        the part of `mask` inside the position's lane."""
        position, lane, ranked = self.lanes[i]
        fielding = tuple(k for k in ranked if not mask & self.bit[k])[:eleven.DEPTH[position]]
        values = tuple(self.value.get(k, 0.0) for k in fielding)
        got = self.lane_id[i][mask & lane] = self.depths.setdefault((position, values), len(self.lane_values))
        if got == len(self.lane_values):
            self.lane_values.append(values)
        return got

    def left_of(self, mask: int) -> float | None:
        # four positions: eleven.points_of_lanes asserts it at import
        (_, por, _), (_, defs, _), (_, med, _), (_, dels, _) = self.lanes
        i_por, i_defs, i_med, i_dels = self.lane_id
        key: tuple[int, ...]
        try:
            key = (i_por[mask & por], i_defs[mask & defs], i_med[mask & med], i_dels[mask & dels])
        except KeyError:     # slow path: some lane has not seen this part of the mask yet
            key = tuple([ids[mask & lane] if mask & lane in ids else self.survivors(i, mask)
                         for i, ((_, lane, _), ids) in enumerate(zip(self.lanes, self.lane_id))])
        if key not in self.shared:
            self.shared[key] = eleven.points_of_lanes([self.lane_values[i] for i in key])
        return self.shared[key]


class Side:
    """The points of a squad over a window (V_j of each jornada summed, the eleven picked afresh in each) and what it
    costs to sell a set of its players, memoised on the set. A set of players is a bitmask over the squad (`bit`); `cost`
    takes the players, `cost_of` the mask, both None when no legal eleven remains (in every jornada alike). The cost is the
    points of the squad less those of what is left, summed over the window, nothing else."""

    def __init__(self, squad: frozenset[str], pos: Mapping[str, str], cells: valuation.Cells, window: Iterable[int]):
        self.fields = eleven.points(squad, pos, {}) is not None
        self.bit = {k: 1 << i for i, k in enumerate(sorted(squad))}
        self.rounds = [Round(squad, pos, cells[j], self.bit) for j in window]
        self.points = sum(r.points for r in self.rounds) if self.fields else 0.0
        self.memo: dict[int, float | None] = {}
        self.masks: dict[frozenset[str], int] = {}

    def mask(self, players: Iterable[str]) -> int:
        """The bitmask of a set of players, memoised on the set."""
        key = players if isinstance(players, frozenset) else frozenset(players)
        got = self.masks.get(key)
        if got is None:
            got = self.masks[key] = reduce(or_, (self.bit[k] for k in key), 0)
        return got

    def players(self, mask: int) -> frozenset[str]:
        return frozenset(k for k, b in self.bit.items() if mask & b)

    def cost_of(self, mask: int) -> float | None:
        if mask in self.memo:
            return self.memo[mask]
        left = [r.left_of(mask) for r in self.rounds]
        got = self.memo[mask] = None if None in left else self.points - sum(x for x in left if x is not None)
        return got

    def cost(self, gone: frozenset[str]) -> float | None:
        return self.cost_of(self.mask(gone))

    def lapse(self, gone: frozenset[str]) -> float:
        """The points the first jornada of the window scores for what is left when `gone` is sold: lost when cash is below 0 at its lock (the
        jornada scores nothing). 0 when no eleven is left."""
        return x if self.rounds and (x := self.rounds[0].left_of(self.mask(gone))) is not None else 0.0

    def forgone(self, gone: frozenset[str]) -> float:
        """The points the sale of `gone` costs when a jornada with no legal eleven left scores nothing: the points of the squad
        less those of what is left, a jornada with no eleven left counting 0. Equals `cost` where every jornada keeps one."""
        mask = self.mask(gone)
        return self.points - sum(x for r in self.rounds if (x := r.left_of(mask)) is not None)


def per_unit(cost: float | None, price: float) -> tuple[bool, float]:
    """The sort key of a cost per unit of price: ascending by it puts every cost before a None (no eleven remaining)."""
    return cost is None, 0.0 if cost is None else cost / price


class Covered(NamedTuple):
    """A set of players to sell (`sells`), the points it loses with those already sold (`cost`) and the `credit` (points) of its members that the
    search was given for the members of `sells` (0 with none): its net is cost less credit."""
    cost: float
    sells: frozenset[str]
    credit: float = 0.0

    @property
    def net(self) -> float:
        return self.cost - self.credit


class Branch(NamedTuple):
    """A step of the search of `covers`: the players from index `i` of the order are still to decide, `gone` (a bitmask) are sold, raise `got`
    and are credited `credit` points."""
    i: int
    gone: int
    got: float
    credit: float


class Chosen(NamedTuple):
    """A set `covers` has found: its `net`, the cost in points less the credit of its members, its `cost` and who is sold (`gone`, a bitmask)."""
    net: float
    cost: float
    gone: int


def covers(side: Side, fixed: frozenset[str], pool: frozenset[str], price: Mapping[str, float], need: float,
           gain: Mapping[str, float] | None = None, keep: int = 1, proper: bool = False, budget: int | None = None) -> list[Covered]:
    """The `keep` best sets of `pool` to sell, on top of `fixed`, raising at least `need` at `price`, best first: cheapest in points less the
    `gain` (points credited, by player; none: 0) of its members. With `proper` only a cover none of whose members is superfluous (without any
    of them it raises less than `need`) counts. Covered.cost is the cost of `fixed` and the set together. Fewer than `keep` (none) when the pool
    has no more such covers, or no eleven remains. With a `budget` the search once it has a cover (the greedy one: the first the depth-first search reaches takes the
    members in order of cost per unit), takes at most that many more steps and gives the best found, so a cover that exists is never
    lost to the budget, its cost is never more than the greedy cover's, and the same input gives the same answer."""
    held = side.mask(fixed)
    if need <= 1e-6:
        free = side.cost_of(held)
        return [] if free is None else [Covered(free, frozenset())]
    credit = gain or {}
    cost_of, memo = side.cost_of, side.memo
    alone = {k: cost_of(held | side.bit[k]) for k in pool if price[k] > 0}
    order = sorted(alone, key=lambda k: (per_unit(alone[k], price[k]), k))
    bits = [side.bit[k] for k in order]
    worth = [price[k] for k in order]
    credits = [credit.get(k, 0.0) for k in order]
    left = [sum(worth[i:]) for i in range(len(order) + 1)]
    ahead = [sum(max(0.0, x) for x in credits[i:]) for i in range(len(order) + 1)]
    best: list[Chosen] = []
    stack = [Branch(0, 0, 0.0, 0.0)]
    steps = 0
    while stack and (budget is None or not best or steps < budget):
        steps += bool(best)
        step = stack.pop()
        m = held | step.gone
        c = memo[m] if m in memo else cost_of(m)
        if c is None or len(best) == keep and c - step.credit - ahead[step.i] >= best[-1].net - 1e-12:
            continue
        if step.got >= need - 1e-6:
            if not proper or all(step.got - w < need - 1e-6 for b, w in zip(bits, worth) if step.gone & b):
                best = sorted([*best, Chosen(c - step.credit, c, step.gone)])[:keep]
            continue
        if step.i == len(order) or step.got + left[step.i] < need - 1e-6:
            continue
        stack.append(Branch(step.i + 1, step.gone, step.got, step.credit))
        stack.append(Branch(step.i + 1, step.gone | bits[step.i], step.got + worth[step.i], step.credit + credits[step.i]))
    return [Covered(x.cost, side.players(x.gone), x.cost - x.net) for x in best]


def cover(side: Side, fixed: frozenset[str], pool: frozenset[str], price: Mapping[str, float], need: float,
          gain: Mapping[str, float] | None = None, proper: bool = False, budget: int | None = None) -> Covered | None:
    """The best of `covers` (the cheapest set of `pool` to sell on top of `fixed`, raising at least `need` at `price`, in points less the `gain`
    of its members, `proper` or not); None when there is none."""
    got = covers(side, fixed, pool, price, need, gain, 1, proper, budget)
    return got[0] if got else None


class Recourse(NamedTuple):
    """What covering a need of cash at the lock costs, in expectation over which covering moves exist (recourse): the `points` lost, the money
    `raised`, the `gain` (points the prices above the players' worth are worth), the players sold when all have one (`sells`: the moves the
    result depends on), the most points it can lose (`worst`) and the chance of that (`p_worst`), and the chance `uncovered` that no set kept
    is available (1.0 when no set covers the need at all). When the cap on the sets kept binds (recourse), the points already carry that chance in the
    last cover kept (not the lapse), so `uncovered` reports the chance `missing` while the cost does not price it."""
    points: float
    raised: float
    gain: float
    sells: frozenset[str]
    worst: float
    p_worst: float
    uncovered: float = 0.0


def first_available(sets: Sequence[frozenset[str]], exists: float) -> list[float]:
    """The chance that each of `sets` (in order of preference) is the first all of whose players have an offer, each player having one
    independently with probability `exists`: the inclusion-exclusion of the earlier sets. They sum to at most 1."""
    out = []
    for i, one in enumerate(sets):
        out.append(sum((-1) ** len(t) * exists ** len(one.union(*(sets[j] for j in t))) for r in range(i + 1) for t in combinations(range(i), r)))
    return out


class Outcome(NamedTuple):
    """One way a gap can close: chance `p`, points `cost`, money `raised`, `gain`."""
    p: float
    cost: float
    raised: float
    gain: float


def recourse(side: Side, fixed: frozenset[str], pool: frozenset[str], price: Mapping[str, float], need: float, gain: Mapping[str, float] | None = None, *,
             exists: float = 1.0, keep: int = 1, proper: bool = True, budget: int | None = None, lapses: bool = True, reliability: float = RELIABILITY) -> Recourse | None:
    """The one price of covering `need` of money at the lock, on top of `fixed` (sold), by selling players of `pool` at `price` (what the sales
    `covers` chooses by points less `gain`, by player, search as `covers` takes `proper` and `budget`). The `keep` best sets are the covers in order of
    preference (with no need, the one that sells nothing); each player's offer exists with probability `exists` x `reliability` (rules.RELIABILITY unless the caller says), and the first
    cover all of whose players have one is made (first_available). The points of the case where none is lose the first jornada of the window
    (Side.lapse) on top of the cost of `fixed`: the chance of it is `uncovered`; with `keep` sets that is exact when fewer exist (the cap otherwise
    gives the last kept set the chance beyond UNCOVERED, optimistic at low existence). The sets kept are the shortest prefix of the covers that leaves
    at most UNCOVERED chance of none. With `lapses` False the need is a constraint, not a price: None where no set covers it. A smaller need never costs more points.
    None when no eleven is left. Only the expectation over the `keep` sets reads `exists` and `reliability`: a caller with keep=1 prices the first cover as
    made whatever they are (it is reliability-blind: the lapse is not weighed against it); with `lapses` False and a cover found at reliability under 1,
    `uncovered` is the chance beyond the sets kept, not 1 less the chance of a cover, and the cost does not carry the lapse of it (S3 decides what these callers mean)."""
    asked = keep if need > 1e-6 else 1
    got = covers(side, fixed, pool, price, need, gain, asked, proper, budget)
    reach = exists * reliability
    credit = gain or {}
    if got and reach >= 1.0:
        first = got[0]
        return Recourse(first.cost, sum(price[k] for k in first.sells), sum(credit.get(k, 0.0) for k in first.sells), first.sells, first.cost, 1.0)
    exhausted = len(got) < asked or need <= 1e-6
    while len(got) > 1 and 1.0 - sum(first_available([x.sells for x in got[:-1]], reach)) <= UNCOVERED:
        got = got[:-1]
    chance = first_available([x.sells for x in got], reach)
    missing = 1.0 - sum(chance)
    if not got and not lapses:
        return None
    lapsed = None
    if exhausted or not got:
        lost = side.cost(fixed)
        lapsed = None if lost is None else lost + side.lapse(fixed)
    if not got:
        return None if lapsed is None else Recourse(lapsed, 0.0, 0.0, frozenset(), lapsed, 1.0, 1.0)
    if not exhausted:
        chance[-1] += missing
    outcomes = [Outcome(w, x.cost, sum(price[k] for k in x.sells), sum(credit.get(k, 0.0) for k in x.sells)) for x, w in zip(got, chance)]
    if exhausted:
        outcomes.append(Outcome(missing, lapsed if lapsed is not None else 0.0, 0.0, 0.0))
    seen = [o for o in outcomes if o.p > 1e-12]
    worst = max(o.cost for o in seen)
    return Recourse(sum(o.p * o.cost for o in seen), sum(o.p * o.raised for o in seen), sum(o.p * o.gain for o in seen), got[0].sells, worst,
                    sum(o.p for o in seen if o.cost > worst - 1e-9), missing)


def _total(sq: frozenset[str], pos: Mapping[str, str], cells: valuation.Cells, window: Iterable[int]) -> float | None:
    seen = [eleven.best_total(sq, pos, cells[j]) for j in window]
    return None if None in seen else sum(x for x in seen if x is not None)


def _selftest_cover() -> None:
    """The properties of Side, Round, covers and first_available over random squads and windows."""
    from approach import _cells
    rng = random.Random(9)

    for _ in range(40):
        own = {"m%02d" % i: p for i, p in enumerate(["POR"] * 2 + ["DEF"] * 5 + ["MED"] * 5 + ["DEL"] * 3)}
        cells = _cells(rng, own, (1, 2, 3, 4), [0, 1, 2, 3, 5])
        window = tuple(j for j in cells if rng.random() < 0.6) or (2,)
        squad = frozenset(rng.sample(sorted(own), rng.randint(11, len(own))))
        side = Side(squad, own, cells, window)
        base = _total(squad, own, cells, window)
        assert side.fields == (base is not None) and (base is None or abs(side.points - base) < 1e-9)
        if base is None:
            continue
        for _ in range(12):
            gone = frozenset(rng.sample(sorted(squad), rng.randint(0, 5)))
            left = _total(squad - gone, own, cells, window)
            paid = side.cost(gone)
            assert (paid is None) if left is None else paid is not None and abs(paid - (base - left)) < 1e-9
            mask = side.mask(gone)
            for j, rnd in zip(window, side.rounds):
                want = eleven.points(squad - gone, own, cells[j])
                assert rnd.left_of(mask) == want == Round(squad, own, cells[j], side.bit).left_of(mask), "a Round's memo gives what a fresh one and V give, bit for bit"
            kept = eleven.points(squad - gone, own, {})
            assert (paid is None) == (kept is None), "the cost is None exactly when no legal eleven is left"
        price = {k: rng.choice([1.0, 2.0, 3.0]) for k in squad}
        fixed = frozenset(rng.sample(sorted(squad), rng.randint(0, 2)))
        pool, need = squad - fixed, rng.choice([0.0, 2.0, 5.0, 9.0])
        covered = cover(side, fixed, pool, price, need)
        rest = sorted(pool)
        direct = [(side.points - left, set(b)) for m in range(len(rest) + 1) for b in combinations(rest, m)
                  if sum(price[k] for k in b) >= need - 1e-6
                  and (left := _total(squad - fixed - frozenset(b), own, cells, window)) is not None]
        assert (covered is None) == (not direct), "a cover exists exactly when some set of the pool raises the need and keeps an eleven"
        if covered is not None:
            assert abs(covered.cost - min(c for c, _ in direct)) < 1e-9, "the cover is the cheapest set"
            kept = side.cost(fixed | covered.sells)
            assert covered.sells <= pool and sum(price[k] for k in covered.sells) >= need - 1e-6 and kept is not None and abs(kept - covered.cost) < 1e-9
        if need > 1e-6:
            bonus = {k: rng.choice([-1.0, 0.0, 0.5, 2.0]) for k in pool}
            ranked = covers(side, fixed, pool, price, need, bonus, 3, True)
            minimal = sorted(side.points - left - sum(bonus[k] for k in b) for m in range(len(rest) + 1) for b in combinations(rest, m)
                             if sum(price[k] for k in b) >= need - 1e-6 and all(sum(price[j] for j in b if j != k) < need - 1e-6 for k in b)
                             and (left := _total(squad - fixed - frozenset(b), own, cells, window)) is not None)
            assert len(ranked) == min(3, len(minimal)) and all(abs(x.cost - sum(bonus[k] for k in x.sells) - y) < 1e-9 for x, y in zip(ranked, minimal)), \
                "covers are the best minimal covers by cost less the credit of their members, best first"
            assert all(sum(price[j] for j in x.sells if j != k) < need - 1e-6 for x in ranked for k in x.sells), "no member of a cover is superfluous"
    hands = random.Random(4)
    for _ in range(40):
        names = [chr(97 + i) for i in range(6)]
        groups = [frozenset(hands.sample(names, hands.randint(1, 3))) for _ in range(hands.randint(1, 4))]
        chance = hands.choice([0.0, 0.5, 0.9, 1.0])
        firsts = first_available(groups, chance)
        expect = [0.0] * len(groups)
        for has in range(1 << len(names)):
            here = frozenset(k for i, k in enumerate(names) if has >> i & 1)
            weight = chance ** len(here) * (1 - chance) ** (len(names) - len(here))
            winner = next((i for i, one in enumerate(groups) if one <= here), None)
            if winner is not None:
                expect[winner] += weight
        assert all(abs(x - y) < 1e-9 for x, y in zip(firsts, expect)) and sum(firsts) <= 1.0 + 1e-9, "the chance each set is the first whose players all have an offer"


def _selftest_recourse() -> None:
    """The properties of recourse over random squads: with every sale made it is `cover` (cost and sells) or the lapse where none covers; a smaller
    need and more cash never cost more; a surer move never leaves more uncovered; at reliability 0 no cover exists, so the cost is the
    lapsed one and the whole chance is uncovered; reliability 1 is the existence alone; keep=1 is blind to both."""
    from approach import Club, Money, _cells, gains, prices
    import hurdle
    rng = random.Random(21)
    town = {"m%02d" % i: p for i, p in enumerate(["POR"] * 2 + ["DEF"] * 5 + ["MED"] * 5 + ["DEL"] * 3)}
    seen = lapsed = 0
    for _ in range(60):
        cells = _cells(rng, town, (1, 2, 3), [0, 0, 1, 3, 5])
        worths = {k: rng.choice([2e6, 4e6, 6e6]) for k in town}
        club = Club(frozenset(town), town, worths, {}, rng.choice([-1e9, -30e6, -9e6, -5e6, -1e6, 2e6]), 5e7)
        side = Side(club.squad, town, cells, valuation.Window((1, 2, 3)))
        price = prices(club, False)
        pay = gains(club, Money(hurdle.FALLBACK_LAMBDA, len(side.rounds)), price)
        free = side.cost(frozenset())
        assert free is not None
        need = -club.lock_cash()
        every = recourse(side, frozenset(), club.squad, price, need, pay)
        exact = cover(side, frozenset(), club.squad, price, need, pay, True)
        if exact is None:
            assert every is not None and every.uncovered == 1.0 and every.points == free + side.lapse(frozenset()) and not every.sells, "no sale covers it: the lapse"
            assert recourse(side, frozenset(), club.squad, price, need, pay, lapses=False) is None, "a need that is a constraint, not a price: none where no set covers it"
            lapsed += 1
            continue
        assert every is not None and every.points == exact.cost and every.sells == exact.sells and every.uncovered == 0.0, "every sale made: the cover itself"
        assert abs(every.raised - sum(price[k] for k in exact.sells)) < 1e-6 and abs(every.gain - sum(pay[k] for k in exact.sells)) < 1e-9
        more = recourse(side, frozenset(), club.squad, price, need - rng.uniform(0.0, 4e6), pay)
        assert more is not None and more.points <= every.points + 1e-9, "more cash never raises the points lost"
        group = frozenset(rng.sample(sorted(town), 3))
        short = rng.uniform(0.3, 0.9) * sum(price[k] for k in group)
        at = {r: recourse(side, frozenset(), group, price, short, pay, exists=0.93, keep=COVERS, reliability=r) for r in (1.0, 0.5, 0.0)}
        none, half, full = at[0.0], at[0.5], at[1.0]
        assert none is not None and half is not None and full is not None
        assert none.uncovered == 1.0 and abs(none.points - (free + side.lapse(frozenset()))) < 1e-9, "reliability 0: no cover is made, the chance short is 1 and the cost the lapse"
        assert full.uncovered <= half.uncovered <= none.uncovered, "a surer move never leaves more uncovered"
        blind = recourse(side, frozenset(), group, price, short, pay, exists=0.5, reliability=0.0)
        sure = recourse(side, frozenset(), group, price, short, pay)
        assert blind is not None and sure is not None and blind.points == sure.points and blind.sells == sure.sells, \
            "keep=1 is reliability-blind: the first cover is priced as made whatever the existence and reliability say (S3 decides)"
        wide = [recourse(side, frozenset(), club.squad, price, n, pay, exists=0.93, keep=COVERS) for n in (need, need - rng.uniform(0.0, 4e6))]
        assert wide[0] is not None and wide[1] is not None and wide[1].points <= wide[0].points + 1e-9, "more cash never raises the points lost, at existence .93 over COVERS sets"
        seen += 1
    assert seen >= 20 and lapsed >= 1, (seen, lapsed)


def _selftest() -> None:
    _selftest_cover()
    _selftest_recourse()
    print("recourse OK")


if __name__ == "__main__" and "--selftest" in sys.argv:
    _selftest()
