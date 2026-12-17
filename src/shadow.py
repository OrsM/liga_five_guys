"""The shadow price of cash at the lock (#156), in shadow mode: computed and reported, acted on by nothing.

Every move is a `Move`: its `net` (points, the funded net of approach.approach, or the points a sale of one player costs or saves, both
against the plan with no buy) and its `uses` of the `Resource`s that are capped at a decision time: cash at the lock (euros, a bid priced
at its win chance times its amount, less what its sales raise; negative when it raises cash) and squad places. `Limits` caps them and every
search keeps every capped resource within its cap; `Prices` give a point value per unit of a resource and `weight` is the one valuation of
a move at prices. The one cutting plane (`dual`, exact in Fractions by `lp_min`) prices cash; `solve` reads it at one cash resource, the others hard (price 0):
the multiplier s of the constraint "the moves' needs total at most the capacity" (the base plan's cash at the lock), the slope between
the two moves-sets of the Lagrangian that straddle the capacity, i.e. the density (net per euro of need) of the break move. s = 0 when the
set that is best with cash free fits. Moves of one group (the rungs of a bid ladder) are alternatives; moves that claim the same player
(a sale, a kept sale, the place of the eleven a buy takes) do not combine; the squad places are a hard limit inside every search. The funded
set is the exact optimum within the capacity (branch and bound), not a prefix by density. Moves are additive: the points of two buys that
fill one place of the eleven are not summed, because they claim it together.

`price` reads the same `dual` at one cash resource per lock (`lock_cash`, each capped by the base plan's expected cash there) and the squad places,
and returns a `Pricing`: the same exact funded set and, per capped resource, a price in each reading (the multiplier the cutting plane lands on,
the middle of the dual-optimal face, the exact optimum's chord over the shortfall, and the two baselines of no cash price). `report` publishes `solve`'s
one-lock numbers as before and, as new keys, `prices_doc`: the per-lock prices of the Base's locks (a bid is charged to the locks after its close, `per_lock`) and the
squad place's, in every reading; `guarded` keeps a failing price from touching the rest.

Everything else reads `Shadow` or `Pricing`; nothing here changes a bid, a ranking, a walk-away or an advice."""
from __future__ import annotations

import contextlib
import io
import math
import random
import sys
import traceback
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from fractions import Fraction
from functools import partial
from itertools import product
from typing import Any, NamedTuple

import approach
import hurdle
import selftest_units
import valuation
from approach import Approach, Bidding, Club, Money, Offer, Plan
from recourse import Side
from worth import NO_OFFERS

__all__ = ["Resource", "CASH", "SLOTS", "Vector", "Move", "move", "Limits", "limits", "Shadow", "Pricing", "price", "lock_cash", "lock_limits", "twin_locks", "prices_doc", "guarded", "READINGS", "lp_min", "Ladder", "Base", "solve", "base_of", "buy_rungs", "toggles", "report", "walk_away_at", "BINDING", "DISPLACED"]

EPS = 1e-9
EURO = "euro"
STEPS = 200
NODES = 100_000
PRICE_WORK = 100_000
NEAR = 5
UNITS: dict[str, tuple[int, dict[str, str]]] = {"solver": (150, {}), "report": (150, {}), "total": (150, {}), "pricing": (150, {}), "laws": (150, {}), "prices": (150, {})}
BINDING = "cash_binding"
DISPLACED = "displaced"
PER_M = 1e6


class Resource(NamedTuple):
    """Something a move draws on that is capped at a decision time: a `name` and the `unit` its amounts are in."""
    name: str
    unit: str


CASH = Resource("cash", EURO)
SLOTS = Resource("slots", "place")
ALL_WON = Resource("cash_all_won", EURO)


class Vector(Mapping[Resource, float]):
    """An immutable, hashable amount per Resource: what a move uses, what the limits cap, what the prices charge. A resource it does not name
    is 0."""

    def __init__(self, amounts: Mapping[Resource, float] = {}) -> None:
        self._amounts = dict(amounts)

    def __getitem__(self, r: Resource) -> float:
        return self._amounts.get(r, 0.0)

    def __iter__(self) -> Iterator[Resource]:
        return iter(self._amounts)

    def __len__(self) -> int:
        return len(self._amounts)

    def __contains__(self, r: object) -> bool:
        return r in self._amounts

    def __hash__(self) -> int:
        return hash(frozenset(self._amounts.items()))

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Vector) and self._amounts == other._amounts

    def __repr__(self) -> str:
        return "Vector(%r)" % self._amounts


class Move(NamedTuple):
    """One alternative: `net` points against the plan with no buy, `uses` of each Resource it draws on (cash: euros of lock cash it takes,
    negative when it raises cash; slots: the squad places it uses, negative when it frees them; ALL_WON, never capped: the cash it takes if every
    bid is won, when that is not its cash), `claims` what it cannot share with another move, `group` the alternatives it is one of (at most one
    move of a group is made), `amount` the bid of a buy."""
    key: str
    kind: str
    group: str
    net: float
    uses: Vector
    claims: frozenset[str] = frozenset()
    amount: float | None = None

    @property
    def need(self) -> float:
        return self.uses[CASH]

    @property
    def slots(self) -> float:
        return self.uses[SLOTS]

    @property
    def hardest(self) -> float:
        """The lock cash it takes when every bid is won (its ALL_WON use; its cash for a move that has no bid)."""
        return self.uses[ALL_WON] if ALL_WON in self.uses else self.need


def move(key: str, kind: str, group: str, net: float, need: float, slots: int = 0, claims: frozenset[str] = frozenset(),
         amount: float | None = None, worst: float | None = None) -> Move:
    """The Move with `need` euros of lock cash, `slots` squad places and (if given) `worst` cash if every bid is won, as its uses."""
    uses = {CASH: need, SLOTS: float(slots)} | ({} if worst is None else {ALL_WON: worst})
    return Move(key, kind, group, net, Vector(uses), claims, amount)


class Limits(NamedTuple):
    """What the moves draw on: the `caps` of each Resource a search keeps within."""
    caps: Vector

    @property
    def cash(self) -> float:
        return self.caps[CASH]

    @property
    def slots(self) -> float:
        return self.caps[SLOTS]


def limits(cash: float, slots: float) -> Limits:
    """The Limits of `cash` lock cash the base plan leaves (euros, 0 or more) and the squad `slots` it leaves."""
    return Limits(Vector({CASH: cash, SLOTS: float(slots)}))


def lock_cash(lock: int) -> Resource:
    """The cash resource of lock number `lock`: euros the lock holds, capped by the base plan's expected cash there."""
    return Resource("cash@%d" % lock, EURO)


def locks_of(lim: Limits) -> tuple[Resource, ...]:
    """The capped cash resources of `lim` (every cap in euros), in the order of its caps: the next lock first."""
    return tuple(r for r in lim.caps if r.unit == EURO)


def hard(lim: Limits) -> Vector:
    """The caps of `lim` that are not cash: the places, which no search relaxes."""
    return Vector({r: c for r, c in lim.caps.items() if r.unit != EURO})


class Shadow(NamedTuple):
    """The price of cash at the lock. `s` points per euro (0 when cash does not bind), `high` the density of the least dense move funded above
    it (None when none), `funded` the exact optimum within the limits, `lean` the best set at s that takes more than the capacity (empty when
    s = 0) and `rich` the one within it: the break is what `lean` has and `rich` has not. `free` the best set with cash free, `limits` what it was
    solved over, `exact` whether every search ran to its end (else the numbers are the best found)."""
    s: float
    high: float | None
    funded: tuple[Move, ...]
    lean: tuple[Move, ...]
    rich: tuple[Move, ...]
    free: tuple[Move, ...]
    limits: Limits
    exact: bool = True

    @property
    def binding(self) -> bool:
        return self.s > 0.0

    @property
    def prices(self) -> Vector:
        """The Prices of every Resource: s points per euro of cash, 0 per squad place (a hard limit)."""
        return Vector({CASH: self.s, SLOTS: 0.0})

    @property
    def break_item(self) -> tuple[Move, ...]:
        """The moves the capacity refuses: those of `lean` that `rich` does not make."""
        return tuple(m for m in self.lean if m not in self.rich)

    @property
    def to_zero(self) -> float:
        """The euros of cash that would stop mattering: what the set that is best with cash free takes beyond the capacity (0 when it fits)."""
        return max(0.0, used(self.free) - self.limits.cash)


def priced(s: float) -> Vector:
    """The Prices that charge s points per euro of lock cash and nothing else."""
    return Vector({CASH: s})


def charge(m: Move, prices: Vector) -> float:
    """What a move's uses cost at `prices`: the sum over resources of price x use."""
    return sum(p * m.uses[r] for r, p in prices.items())


def weight(m: Move, prices: Vector) -> float:
    """A move's net at `prices`: net less its charge (the one valuation every reader of a price reads)."""
    return m.net - charge(m, prices)


def net_of(m: Move) -> float:
    return m.net


def used(moves: Iterable[Move]) -> float:
    return usage(moves, CASH)


def total(moves: Iterable[Move]) -> float:
    return sum(m.net for m in moves)


def clash(a: Move, b: Move) -> bool:
    """Whether two moves cannot both be made: one group, or a claim in common."""
    return a.group == b.group or bool(a.claims & b.claims)


def feasible(moves: Sequence[Move], lim: Limits | None, slots: float) -> bool:
    """Whether `moves` combine: no two clash, the places fit in `slots`, and (with `lim`) every other cap holds."""
    return (all(not clash(a, b) for i, a in enumerate(moves) for b in moves[i + 1:]) and sum(m.slots for m in moves) <= slots
            and (lim is None or all(sum(m.uses[r] for m in moves) <= c + EPS for r, c in lim.caps.items() if r != SLOTS)))


class Frame(NamedTuple):
    """A step of the branch and bound: groups from index `i` are still to decide, `picked` made, worth `value`, `claimed` taken, and `load` the
    amount used of each capped resource (in the order of the search's caps)."""
    i: int
    value: float
    picked: tuple[Move, ...]
    claimed: frozenset[str]
    load: tuple[float, ...]


class Work:
    """The branch and bound steps `left` that the searches of one call may still take between them (a shared budget): `take` spends one and says whether there was one to spend."""

    def __init__(self, nodes: int) -> None:
        self.left = nodes

    def take(self) -> bool:
        self.left -= 1
        return self.left >= 0


class Found(NamedTuple):
    """What `search` found: the `value` of the `picked` moves and whether the search ran to its end (`exact`) or stopped at NODES."""
    value: float
    picked: tuple[Move, ...]
    exact: bool = True


def search(groups: Sequence[Sequence[Move]], score: Callable[[Move], float], caps: Vector, prices: Vector,
           incumbent: tuple[Move, ...] = (), work: Work | None = None) -> Found:
    """The moves, at most one per group, that maximise the total of `score` and combine (no two clash, every resource of `caps` within its cap;
    with no `prices` a move of no score is made only to relieve a capped resource): branch and bound, groups in order of their best score, the bound the value so
    far plus the best of each group left (plus the `prices` times the capacity left: weak duality, valid at any prices >= 0). `incumbent`
    (feasible, scored by net) starts the bound. Deterministic: ties go to the earlier move. Stops after NODES steps (or when the `work` it shares with other searches is spent) with the best found so far
    (`exact` False)."""
    held = tuple(caps)
    room = [caps[r] for r in held]
    rated = Vector({r: p for r, p in prices.items() if r in caps})

    def load_of(m: Move) -> tuple[float, ...]:
        return tuple(m.uses[r] for r in held)

    def rate(m: Move) -> float:
        return charge(m, rated)

    ordered = sorted((sorted(g, key=lambda m: (-score(m), m.need, m.key, m.amount or 0.0)) for g in groups if g),
                     key=lambda g: (-(score(g[0]) - rate(g[0])), g[0].group))
    reach = [sum(max(0.0, max(score(m) - rate(m) for m in g)) for g in ordered[i:]) for i in range(len(ordered) + 1)]
    relief = [[sum(min(0.0, min(m.uses[r] for m in g)) for g in ordered[i:]) for r in held] for i in range(len(ordered) + 1)]
    best = Found(sum(score(m) for m in incumbent), incumbent) if incumbent else Found(0.0, ()) if all(c >= 0 for c in room) else Found(float("-inf"), ())
    stack = [Frame(0, 0.0, (), frozenset(), tuple(0.0 for _ in held))]
    steps = 0
    while stack:
        steps += 1
        if steps > NODES or (work is not None and not work.take()):
            return best._replace(exact=False)
        f = stack.pop()
        if all(x <= c + EPS for x, c in zip(f.load, room)) and f.value > best.value + EPS:
            best = Found(f.value, f.picked)
        if f.i == len(ordered) or any(x + y > c + EPS for x, y, c in zip(f.load, relief[f.i], room)):
            continue
        if f.value + reach[f.i] + sum(rated[r] * (c - x) for r, c, x in zip(held, room, f.load) if r in rated) <= best.value + EPS:
            continue
        stack.append(Frame(f.i + 1, f.value, f.picked, f.claimed, f.load))
        for m in reversed(ordered[f.i]):
            if (not rated and score(m) <= EPS and all(u >= 0 for u in load_of(m))) or f.claimed & m.claims:
                continue
            stack.append(Frame(f.i + 1, f.value + score(m), f.picked + (m,), f.claimed | m.claims, tuple(x + u for x, u in zip(f.load, load_of(m)))))
    return best


def solve(groups: Iterable[Sequence[Move]], lim: Limits) -> Shadow:
    """The Shadow of the moves over `lim` (cash 0 or more, the one cash resource CASH and the squad places): the reading of `dual` (the one cutting plane `price` also reads) at
    that one lock. The funded set is the exact optimum. When the best set with cash free fits, s is 0; else `lean` and `rich` are the latest sets the plane met that are best at the
    price (one over the capacity, its break is what `rich` has not; one within it; of several tied the latest), and s is the slope between them, the dual's price. With ties
    the sets, and so the break and the bracket's high end, are one of several equally good pairs. `exact` is the dual's. Total: it never raises on a well-formed input."""
    assert locks_of(lim) == (CASH,), "solve prices one cash resource: the one lock; price takes several"
    pool = [list(g) for g in groups if g]
    got = dual(pool, lim)
    s = got.cash["break"][CASH]
    if used(got.free) <= lim.cash + EPS:
        return Shadow(0.0, None, got.funded, (), got.free, got.free, lim, got.exact)
    here = [(), *got.sets]
    value = {id(x): total(x) - s * used(x) for x in here}
    best = max(value.values())
    tied = [x for x in here if value[id(x)] >= best - EPS * (1.0 + abs(best))]
    lean = next((x for x in reversed(tied) if used(x) > lim.cash + EPS), ())
    rich = next((x for x in reversed(tied) if used(x) <= lim.cash + EPS), ())
    if used(lean) - used(rich) > EPS and total(lean) >= total(rich):
        slope = (total(lean) - total(rich)) / (used(lean) - used(rich))
        s = slope if abs(slope - s) <= 1e-9 * (1.0 + s) else s
    above = [m.net / m.need for m in rich if m.need > EPS and m.net > 0 and weight(m, priced(s)) > EPS]
    return Shadow(s, min(above, default=None), got.funded, lean, rich, got.free, lim, got.exact)


class Pricing(NamedTuple):
    """The prices of every capped Resource of a program (`limits`): `funded` the exact optimum within them (one set, whichever reading is
    used), `readings` the Prices of each reading in READINGS, `faces` the (low, high) every cash price spans over the dual-optimal set (high None
    when unbounded), `bound` the LP (Dantzig) bound of the program with places hard, `free` the best set with cash free and `exact` whether
    every search and the cutting plane ran to their end."""
    funded: tuple[Move, ...]
    readings: Mapping[str, Vector]
    faces: Mapping[Resource, tuple[float, float | None]]
    bound: float
    free: tuple[Move, ...]
    limits: Limits
    exact: bool = True

    @property
    def prices(self) -> Vector:
        """The Prices of the break reading: the multiplier the cutting plane lands on."""
        return self.readings["break"]

    @property
    def binding(self) -> bool:
        return any(self.prices[r] > 0.0 for r in locks_of(self.limits))

    def to_zero(self, lock: Resource) -> float:
        """The euros of `lock` that would stop it mattering: what the set best with every cash free takes of it beyond its cap (0 when it fits)."""
        return max(0.0, usage(self.free, lock) - self.limits.caps[lock])


READINGS = ("none", "lambda", "break", "midpoint", "ipdiff")


def usage(moves: Iterable[Move], r: Resource) -> float:
    return sum(m.uses[r] for m in moves)


class Cut(NamedTuple):
    """A combinable set seen by the Lagrangian: its `net` and its `uses` of each lock, exact."""
    net: Fraction
    uses: tuple[Fraction, ...]


class Program(NamedTuple):
    """What the cutting plane works on: the `pool` of move groups, the cash `locks`, their capacities `caps` (exact) and the `places` caps that
    stay hard in every search, `work` the budget their searches share (None: each has NODES)."""
    pool: list[list[Move]]
    locks: tuple[Resource, ...]
    caps: tuple[Fraction, ...]
    places: Vector
    work: Work | None = None


Row = tuple[Sequence[Fraction], str, Fraction]


def cut_of(moves: Iterable[Move], locks: Sequence[Resource]) -> Cut:
    held = tuple(moves)
    return Cut(sum((Fraction(m.net) for m in held), Fraction(0)), tuple(sum((Fraction(m.uses[r]) for m in held), Fraction(0)) for r in locks))


def lp_min(cost: Sequence[Fraction], rows: Sequence[Row]) -> tuple[Fraction, list[Fraction]] | None:
    """The minimum of cost . x over x >= 0 meeting every row (coefficients, sense "<=", ">=" or "=", right side), in exact Fractions: two-phase
    simplex under Bland's rule, so it ends and the answer is a vertex, the same for the same input. (value, x), or None when the rows have no
    solution or the cost falls without bound. The contract stands in for scipy, which is not installed: the one LP solver of this module."""
    n = len(cost)
    spec = []
    for a, sense, b in rows:
        flip = b < 0
        spec.append(([-x for x in a] if flip else list(a), {"<=": ">=", ">=": "<=", "=": "="}[sense] if flip else sense, -b if flip else b))
    extra = sum(1 for _, sense, _ in spec if sense != "=")
    arts = sum(1 for _, sense, _ in spec if sense != "<=")
    width = n + extra + arts
    tab, basis, slack, art = [], [], n, n + extra
    for a, sense, b in spec:
        row = [Fraction(0)] * (width + 1)
        row[:n], row[-1] = a, b
        if sense != "=":
            row[slack] = Fraction(1 if sense == "<=" else -1)
            slack += 1
        if sense != "<=":
            row[art] = Fraction(1)
            basis.append(art)
            art += 1
        else:
            basis.append(slack - 1)
        tab.append(row)

    def pivot(r: int, c: int) -> None:
        tab[r] = [x / tab[r][c] for x in tab[r]]
        for i in range(len(tab)):
            if i != r and tab[i][c] != 0:
                f = tab[i][c]
                tab[i] = [x - f * y for x, y in zip(tab[i], tab[r])]
        basis[r] = c

    def run(obj: list[Fraction], allowed: range) -> bool:
        while True:
            c = next((j for j in allowed if obj[j] < 0), None)
            if c is None:
                return True
            ratios = [(tab[i][-1] / tab[i][c], basis[i], i) for i in range(len(tab)) if tab[i][c] > 0]
            if not ratios:
                return False
            r, f = min(ratios)[2], obj[c]
            pivot(r, c)
            obj[:] = [x - f * y for x, y in zip(obj, tab[r])]

    def reduced(c: Sequence[Fraction]) -> list[Fraction]:
        obj = list(c) + [Fraction(0)] * (width + 1 - len(c))
        for i, b in enumerate(basis):
            if obj[b] != 0:
                f = obj[b]
                obj = [x - f * y for x, y in zip(obj, tab[i])]
        return obj
    phase = reduced([Fraction(0)] * (n + extra) + [Fraction(1)] * arts)
    run(phase, range(width))
    if -phase[-1] != 0:
        return None
    for i in reversed(range(len(basis))):
        if basis[i] >= n + extra:
            c = next((j for j in range(n + extra) if tab[i][j] != 0), None)
            if c is None:
                del tab[i], basis[i]
            else:
                pivot(i, c)
    obj = reduced(list(cost))
    if not run(obj, range(n + extra)):
        return None
    x = [Fraction(0)] * n
    for i, col in enumerate(basis):
        if col < n:
            x[col] = tab[i][-1]
    return sum((c * v for c, v in zip(cost, x)), Fraction(0)), x


def lagrangian(prog: Program, prices: Sequence[Fraction]) -> Found:
    """The best combinable set at cash `prices` (one per lock) with the places hard: the Lagrangian of the program, exact."""
    return search(prog.pool, partial(weight, prices=Vector({r: float(p) for r, p in zip(prog.locks, prices)})), prog.places, Vector(), work=prog.work)


def master(prog: Program, cuts: Sequence[Cut], extra: Sequence[Row] = ()) -> list[Row]:
    """The rows of the cutting plane over (s_1 .. s_d, z): z + s . uses >= net for every cut, and `extra`."""
    return [([*cut.uses, Fraction(1)], ">=", cut.net) for cut in cuts] + list(extra)


def descend(prog: Program, cuts: list[Cut], cost: Sequence[Fraction], extra: Sequence[Row], seen: list[tuple[Move, ...]]) -> tuple[list[Fraction], Fraction, bool] | None:
    """Minimise `cost` over (s, z) with the cuts collected, adding the set the Lagrangian finds at the answer while it is cut off by more than
    EPS (each step adds a new set, so it ends): the prices s, z and whether it ended within STEPS. Sets met are appended to `seen`. None when
    the rows have no solution."""
    d = len(prog.locks)
    for _ in range(STEPS):
        got = lp_min(cost, master(prog, cuts, extra))
        if got is None:
            return None
        s, z = got[1][:d], got[1][d]
        found = lagrangian(prog, s)
        seen.append(found.picked)
        cut = cut_of(found.picked, prog.locks)
        if not found.exact or float(cut.net - sum((a * b for a, b in zip(s, cut.uses)), Fraction(0)) - z) <= EPS * (1.0 + abs(float(z))) or cut in cuts:
            return s, z, found.exact
        cuts.append(cut)
    return s, z, False


def cash_prices(prog: Program, tops: Sequence[Fraction], seen: list[tuple[Move, ...]], cuts: list[Cut]) -> tuple[list[Fraction], list[tuple[Fraction, Fraction | None]], Fraction, bool]:
    """The break price vector, the (low, high) of every cash price over the dual-optimal face and the dual optimum, with whether every
    step ended. The break is the lexicographic minimum of the face (the next lock's price lowest, then the next's): in one dimension the density of
    the break move. The face is the set of prices s with z: s . caps + z within the optimum; its ends are checked against the Lagrangian."""
    d = len(prog.locks)
    bounds: list[Row] = [([Fraction(int(i == j)) for j in range(d + 1)], "<=", tops[i]) for i in range(d)]
    cost = [*prog.caps, Fraction(1)]
    first = descend(prog, cuts, cost, bounds, seen)
    if first is None:
        return [Fraction(0)] * d, [(Fraction(0), None)] * d, Fraction(0), False
    s, z, exact = first
    optimum = sum((a * b for a, b in zip(prog.caps, s)), Fraction(0)) + z
    face: list[Row] = bounds + [([*prog.caps, Fraction(1)], "<=", optimum)]

    def axis(i: int, sign: int) -> list[Fraction]:
        return [Fraction(sign * int(i == j)) for j in range(d + 1)]
    pinned: list[Row] = list(face)
    break_at: list[Fraction] = []
    for i in range(d):
        got = descend(prog, cuts, axis(i, 1), pinned, seen)
        if got is None:
            break_at.append(break_at[-1] if break_at else s[i])
            continue
        exact = exact and got[2]
        break_at.append(got[0][i])
        pinned.append((axis(i, 1), "=", got[0][i]))
    spans = []
    for i in range(d):
        low = descend(prog, cuts, axis(i, 1), face, seen)
        high = descend(prog, cuts, axis(i, -1), face, seen)
        exact = exact and all(g is None or g[2] for g in (low, high))
        lo = break_at[i] if low is None else low[0][i]
        hi = None if high is None or high[0][i] >= tops[i] else high[0][i]
        spans.append((lo, hi))
    return break_at, spans, optimum, exact


def place_prices(places: Vector, value: Callable[[Vector], float]) -> Vector:
    """The points a squad place is worth: for each capped place, the gain in `value` (of the places left) from one more, 0 or more (0 when
    either side has no feasible set)."""
    out = {}
    for r, c in places.items():
        more = value(Vector({**places, r: c + 1.0}))
        here = value(places)
        out[r] = max(0.0, more - here) if math.isfinite(more) and math.isfinite(here) else 0.0
    return Vector(out)


class Dual(NamedTuple):
    """What the cutting plane gives over `limits`: the `funded` exact optimum, the `cash` prices of the break, midpoint (and none, lambda: 0) readings, the `faces` the cash
    prices span, the LP `bound`, the best set `free` with cash free and whether every search and the plane ended (`exact`)."""
    funded: tuple[Move, ...]
    cash: Mapping[str, Vector]
    faces: Mapping[Resource, tuple[float, float | None]]
    bound: float
    free: tuple[Move, ...]
    exact: bool
    sets: tuple[tuple[Move, ...], ...] = ()


def dual(pool: list[list[Move]], lim: Limits, work: Work | None = None) -> Dual:
    """The dual of the program over `lim` (every capped cash resource 0 or more): the cash prices of the readings that come from it and the one funded set. The one cutting plane:
    `solve` reads it at one lock, `price` at every capped resource; the searches share `work` when given."""
    locks, places, none = locks_of(lim), hard(lim), Vector()
    assert all(lim.caps[r] >= 0.0 for r in locks), "a base plan that leaves cash below 0 has no shadow price"
    free = search(pool, net_of, places, none, work=work)
    seen = [free.picked]
    d = len(locks)
    spans: list[tuple[Fraction, Fraction | None]] = [(Fraction(0), Fraction(0))] * d
    brk, bound, closed = [Fraction(0)] * d, Fraction(free.value), True
    if any(usage(free.picked, r) >= lim.caps[r] - EPS for r in locks):
        tops = [1 + max((Fraction(m.net) / Fraction(m.uses[r]) for g in pool for m in g if m.uses[r] > EPS and m.net > 0), default=Fraction(0)) for r in locks]
        prog = Program(pool, locks, tuple(Fraction(lim.caps[r]) for r in locks), places, work)
        brk, spans, bound, closed = cash_prices(prog, tops, seen, [cut_of((), locks), cut_of(free.picked, locks)])
    mid = [b if hi is None else (lo + hi) / 2 for b, (lo, hi) in zip(brk, spans)]
    zero = Vector({r: 0.0 for r in locks})
    cash = {"none": zero, "lambda": zero, "break": Vector({r: float(p) for r, p in zip(locks, brk)}), "midpoint": Vector({r: float(p) for r, p in zip(locks, mid)})}
    held = [m for m in seen if feasible(list(m), lim, lim.slots)]
    funded = search(pool, net_of, lim.caps, cash["break"], max(held, key=total, default=()), work)
    faces = {r: (float(lo), None if hi is None else float(hi)) for r, (lo, hi) in zip(locks, spans)}
    return Dual(funded.picked, cash, faces, float(bound), free.picked, free.exact and funded.exact and closed, tuple(seen))


def price(groups: Iterable[Sequence[Move]], lim: Limits) -> Pricing:
    """The Pricing of the moves over `lim` (every capped cash resource 0 or more: one per lock, the next lock first; the squad places): a price
    per euro of each lock's cash and per squad place, in the readings of READINGS, over ONE funded set, the exact optimum within the limits.
    Everything is the multiplier vector of the program's LP relaxation (cash relaxed, places hard in the Lagrangian; a lock's price is the
    value of one more euro of it):
      break     the lexicographic minimum of the dual-optimal face (the next lock's price lowest, then the next's): in one lock the density of
                the move the capacity refuses;
      midpoint  each cash price at the middle of the interval it spans over the face (the break where the face is a point or has no top). With several locks the vector of midpoints is not guaranteed to lie on the face (each price is
                within its own interval; no counterexample was found on the random instances tested, which assert it does);
      ipdiff    the CHORD, not the marginal price: for each lock the exact optimum's average rise per euro over the whole shortfall, i.e. when
                its cap grows by what the best set with cash free takes beyond it (0 where that fits): the lumpy program's, not its relaxation's;
      none, lambda  every cash price 0: `net` already values money at LAMBDA, so the two baselines differ only in what a reader makes of them.
    A place is priced at each reading as the value one more place adds: to the Lagrangian at its cash prices, to the exact optimum for
    ipdiff. All prices are 0 or more; a lock whose cap the best set with cash free fits has price 0 at every reading (its face is {0} when the fit leaves room). The dual is solved
    exactly (`lp_min`); `exact` is False when a search stopped at NODES, the searches of the call spent their shared PRICE_WORK, or the cutting plane stopped at STEPS (the numbers are then the best found). The face is the set of dual optima
    (a price whose dual value is the optimum, up to EPS). Total on any input whose caps are 0 or more."""
    pool = [list(g) for g in groups if g]
    locks, places, none = locks_of(lim), hard(lim), Vector()
    work = Work(PRICE_WORK)
    got = dual(pool, lim, work)
    cash_caps = Vector({r: lim.caps[r] for r in locks})

    def optimum(p: Vector) -> float:
        return search(pool, net_of, Vector({**cash_caps, **p}), none, work=work).value

    def lift(r: Resource) -> float:
        need = usage(got.free, r)
        return 0.0 if need - lim.caps[r] <= EPS else max(0.0, (search(pool, net_of, Vector({**cash_caps, r: need + EPS * (1.0 + abs(need)), **places}), none, work=work).value - optimum(places)) / (need - lim.caps[r]))

    def places_at(prices: Vector) -> Vector:
        return place_prices(places, lambda p: search(pool, partial(weight, prices=prices), p, none, work=work).value)
    readings = {k: Vector({**v, **places_at(v)}) for k, v in got.cash.items()}
    readings["ipdiff"] = Vector({**{r: lift(r) for r in locks}, **place_prices(places, optimum)})
    return Pricing(got.funded, {k: readings[k] for k in READINGS}, got.faces, got.bound, got.free, lim, got.exact and work.left >= 0)


class Ladder(NamedTuple):
    """A listing the board looked at: the player `key`, his `name`, the player of the eleven he `replaces`, the `reason` the board gives for
    leaving him out (None when it funds him), the `bidding` of its bids (their Offers carry the funded Approach of each) and the `close` stamp of its auction (None
    when it has none: the money is spent by the first lock)."""
    key: str
    name: str
    replaces: str | None
    reason: str | None
    bidding: Bidding
    close: str | None = None


class Base(NamedTuple):
    """The plan with no buy that every move is measured against: its `sells`, the `cash` it leaves at the lock (expected, euros) and the
    squad `slots` it leaves. `locks` the deadline stamps the cut can tell apart, ascending (the cash audit's: board.locks_reached): the cash at every one of them is that one `cash`
    (the credits all land by the first), what differs is which bids have closed before it."""
    sells: frozenset[str]
    cash: float
    slots: int
    locks: tuple[str, ...] = ()


def base_of(club: Club, base: Approach | None, found: Plan | None, locks: Sequence[str] = ()) -> Base | None:
    """The Base of a club at the deadline stamps `locks` (ascending): the secured cover's sales and expected cash when cash is below 0 and it has options (as board.base_doc), else the
    approach with no buy's. None when there is no such plan or it leaves cash below 0 at the lock."""
    if base is None or not base.feasible or found is None or not found.feasible:
        return None
    cash = found.after(club).lock_cash() if found.secured(club) else base.cash_if_lost
    return Base(found.sold, cash, club.squad_max - len(club.squad - found.sold), tuple(locks)) if cash >= 0 else None


def need_of(offer: Offer, base: Base) -> float:
    """The lock cash a bid takes beyond the base plan, euros: the bid priced at its win chance (the cash after it, if won and if lost, weighted by
    the chance) less what the base leaves. Negative when its sales raise more than it costs."""
    a = offer.found
    return base.cash - (offer.win * a.lock_margin + (1 - offer.win) * a.cash_if_lost)


def per_lock(base: Base, need: float, close: str | None) -> dict[Resource, float]:
    """The cash a move takes of each lock of `base`, `need` euros from the first lock after its `close` on (a bid's money stays spent at every later lock; a close of None is spent by
    the first), 0 at those the close has not come before: the cumulative structure of the cash audit."""
    return {lock_cash(i): need if close is None or close < stamp else 0.0 for i, stamp in enumerate(base.locks)}


def buy_rungs(ladder: Ladder, base: Base) -> list[Move]:
    """The moves of a listing: one per bid of its ladder that is funded, alternatives of one group. A buy claims the players it sells that the base
    does not, the base's sellers it keeps, and the place of the eleven it takes; it uses a squad place less those its sales free, against the base."""
    out = []
    for o in ladder.bidding.offers:
        a = o.found
        if not a.feasible:
            continue
        sold = a.tonight | a.if_won | a.if_lost
        claims = {"sold:" + k for k in sold - base.sells} | {"kept:" + k for k in base.sells - sold} | ({"place:" + ladder.replaces} if ladder.replaces else set())
        need = need_of(o, base)
        made = move(ladder.key, "buy", "buy:" + ladder.key, a.net, need, 1 - len(a.tonight | a.if_won) + len(base.sells), frozenset(claims), o.amount, base.cash - a.lock_margin)
        out.append(made._replace(uses=Vector({**made.uses, **per_lock(base, need, ladder.close)})))
    return out


def toggles(club: Club, side: Side, base: Base, money: Money) -> list[list[Move]]:
    """The moves that flip one player of the squad against the base plan: sell one the base keeps (net: less the points the eleven loses, plus the
    money value of his price over his expected offer; raises his price) or keep one it sells (the reverse). Each is its own group and claims the
    player; a flip that leaves no legal eleven is not a move."""
    price = approach.prices(club, False)
    gain = approach.gains(club, money, price)
    here = side.cost(base.sells)
    out: list[list[Move]] = []
    for k in sorted(club.squad):
        if k not in club.worth or here is None:
            continue
        keep = k in base.sells
        there = side.cost(base.sells - {k} if keep else base.sells | {k})
        if there is None:
            continue
        need = price[k] if keep else -price[k]
        flip = move(k, "keep" if keep else "sale", ("keep:" if keep else "sale:") + k, here - there + (-gain[k] if keep else gain[k]), need, 1 if keep else -1,
                    frozenset({("kept:" if keep else "sold:") + k, "place:" + k}))
        out.append([flip._replace(uses=Vector({**flip.uses, **per_lock(base, need, None)}))])
    return out


def walk_away_at(offers: Sequence[Offer], base: Base, s: float, kappa: float) -> float | None:
    """The price at which a listing's net, charged s per euro of lock cash (net less s x need, per bid), is 0: approach.zero_price of the shifted
    nets (a bid's cash moves with its price at its win chance, so past the ladder the net falls by (kappa + s) x win per euro). Nonincreasing in s
    for bids that take cash; s = 0 is the walk-away of approach.bidding."""
    return approach.zero_price([o._replace(found=o.found._replace(net=o.found.net - s * need_of(o, base))) for o in offers], kappa + s)


def move_row(m: Move, s: float, names: Mapping[str, str], funded: bool, reason: str | None = None) -> dict[str, Any]:
    """A move as the board shows it: net (points), need (M of lock cash), `per_million` its points per M of need (None with none), the bid of a buy,
    its net at the price s, whether it is funded and the reason it is not."""
    return {"key": m.key, "name": names.get(m.key, m.key), "kind": m.kind, "net": m.net, "need": m.need / PER_M,
            "per_million": m.net * PER_M / m.need if m.need else None, "net_at_s": weight(m, priced(s)), "bid": m.amount,
            "funded": funded, "reason": reason}


def refusal(group: Sequence[Move], found: Shadow) -> str:
    """Why a listing with a funded bid that nets above 0 is not funded: `displaced` when the price of cash is 0, a funded move claims what it does or the
    squad places are full, else cash_binding."""
    full = sum(f.slots for f in found.funded) + min(m.slots for m in group) > found.limits.slots
    return DISPLACED if not found.binding or full or any(clash(m, f) for m in group for f in found.funded) else BINDING


READING_KEYS = {"ipdiff": "ipdiff_chord"}


def twin_locks(groups: Iterable[Sequence[Move]], base: Base) -> list[list[int]]:
    """The locks of `base` (by index) grouped by the constraint they are: those whose use of cash is the same for every move, in order of the first of each. Locks that hold
    the same bids are one constraint, priced once."""
    pool = [m for g in groups for m in g]
    seen: dict[tuple[float, ...], list[int]] = {}
    for i in range(len(base.locks)):
        seen.setdefault(tuple(m.uses[lock_cash(i)] for m in pool), []).append(i)
    return list(seen.values())


def lock_limits(base: Base, twins: Sequence[Sequence[int]] | None = None) -> Limits:
    """The Limits of the per-lock program of `base`: the cash it leaves at the first lock of each of its `twins` (each set of locks that are one constraint; all of them alone
    when not given), the next first, and the squad places."""
    kept = [[i] for i in range(len(base.locks))] if twins is None else twins
    return Limits(Vector({**{lock_cash(t[0]): base.cash for t in kept}, SLOTS: float(base.slots)}))


def prices_doc(groups: Iterable[Sequence[Move]], base: Base, n: int) -> dict[str, Any] | None:
    """The prices of the per-lock program of `base` over `groups` (buy_rungs and toggles, whose uses name each lock), as the shadow document shows them, one entry per constraint
    in each list (locks that hold the same bids are one constraint, priced once: `locks` lists the stamps of each): `capacity`, `used` (by the funded moves) and `to_zero` in M,
    `per_million` the price in points per M of cash for each reading (`ipdiff_chord`: the optimum's average rise per euro over the whole shortfall, not the marginal price),
    `per_jornada` the break price per M and jornada of the `n` the money is read over, `face` the (low, high) the price spans over the dual-optimal set, `place` the points a
    squad place is worth at each reading, `funded` the keys of the program's funded set and `exact`. None when `base` has no lock."""
    if not base.locks:
        return None
    pool = [list(g) for g in groups]
    twins = twin_locks(pool, base)
    got = price(pool, lock_limits(base, twins))
    locks = locks_of(got.limits)
    return {"locks": [[base.locks[i] for i in t] for t in twins], "capacity": [got.limits.caps[r] / PER_M for r in locks], "used": [usage(got.funded, r) / PER_M for r in locks],
            "to_zero": [got.to_zero(r) / PER_M for r in locks],
            "per_million": {READING_KEYS.get(k, k): [got.readings[k][r] * PER_M for r in locks] for k in READINGS},
            "per_jornada": [got.prices[r] * PER_M / n if n else None for r in locks],
            "face": [[low * PER_M, None if high is None else high * PER_M] for low, high in (got.faces[r] for r in locks)],
            "place": {READING_KEYS.get(k, k): got.readings[k][SLOTS] for k in READINGS}, "funded": sorted(m.key for m in got.funded), "exact": got.exact}


def guarded(groups: Iterable[Sequence[Move]], base: Base, n: int) -> dict[str, Any] | None:
    """prices_doc, or {"failed": the error's class} when it raises (the traceback and a line on the log): a price that fails never gates the board."""
    try:
        return prices_doc(list(groups), base, n)
    except Exception as e:
        traceback.print_exc()
        print("board: shadow prices FAILED (the shadow's other keys stand)")
        return {"failed": type(e).__name__}


def report(club: Club, side: Side, base: Base | None, money: Money, ladders: Sequence[Ladder], names: Mapping[str, str]) -> dict[str, Any]:
    """The shadow document of a cut (no key of the board reads it): s in points per M of lock cash with its bracket, the capacity and what is used,
    the cash at the lock if every funded bid is won, the break, the funded moves, every listing looked at (`candidates`: funded, or with the
    reason it is not and its density; none is dropped) and the sales and keeps nearest the price. `s` is None when there is no base plan to
    measure against (`why`)."""
    if base is None:
        return {"s": None, "why": "no plan with no buy that leaves cash at the lock at 0 or more", "candidates": [], "funded": [], "prices": None}
    rungs = {x.key: buy_rungs(x, base) for x in ladders}
    sales = toggles(club, side, base, money)
    groups = [r for r in rungs.values() if r] + sales
    found = solve(groups, limits(base.cash, base.slots))
    s, taken = found.s, set(found.funded)
    rows = []
    for x in ladders:
        group = rungs[x.key]
        chosen = next((m for m in group if m in taken), None)
        positive = any(m.net > EPS for m in group)
        shown = chosen or max(group, key=lambda m: (weight(m, priced(s)), -m.need), default=None)
        reason = None if chosen else refusal(group, found) if positive else x.reason or "net_not_positive"
        row = {"key": x.key, "name": x.name, "rungs": len(group), "walk_away": x.bidding.walk_away,
               "walk_away_at_s": walk_away_at(x.bidding.offers, base, s, money.kappa) if group else None}
        rows.append({**(move_row(shown, s, names, chosen is not None, reason) if shown else {"key": x.key, "name": x.name, "funded": False, "reason": x.reason or "net_not_positive"}), **row})
    near = [m for g in sales for m in g if m not in taken]
    near = sorted(near, key=lambda m: (-weight(m, priced(s)), m.key))[:NEAR]
    moves = [move_row(m, s, names, True) for m in found.funded if m.kind != "buy"] + [move_row(m, s, names, False, refusal([m], found) if m.net > EPS else "costs_points") for m in near if weight(m, priced(s)) > -EPS]
    dense = found.high
    spent = used(found.funded)
    return {"s": s * PER_M, "per_jornada": s * PER_M / money.n if money.n else None, "bracket": [s * PER_M, None if dense is None else dense * PER_M], "binding": found.binding,
            "capacity": base.cash / PER_M, "used": spent / PER_M, "to_zero": found.to_zero / PER_M, "slots": base.slots,
            "cash_all_won": (base.cash - sum(m.hardest for m in found.funded)) / PER_M, "all_won_short": base.cash < sum(m.hardest for m in found.funded),
            "exact": found.exact,
            "break": [names.get(m.key, m.key) + (" (%s)" % m.kind) for m in found.break_item],
            "funded": [move_row(m, s, names, True) for m in found.funded], "candidates": rows, "sales": moves,
            "base_sells": [names.get(k, k) for k in sorted(base.sells)], "lambda": money.rate,
            "line": line_of(found, names), "prices": guarded(groups, base, money.n)}



def line_of(found: Shadow, names: Mapping[str, str]) -> str:
    """The shadow in one line: the price of cash and its bracket, what the capacity is and what stops mattering."""
    cap = found.limits.cash / PER_M
    if not found.binding:
        return "cash at the lock does not bind: every move that adds points fits in the %.1fM it leaves" % cap
    low, high = found.s * PER_M, found.high
    broke = ", ".join(sorted({names.get(m.key, m.key) for m in found.break_item}))
    return "cash at the lock is worth %.3f points per M (up to %s): %.1fM of capacity is used; %s is refused; %.1fM more would stop it mattering" % (
        low, "%.3f" % (high * PER_M) if high is not None else "no more", cap, broke or "nothing", found.to_zero / PER_M)


def _instance(rng: random.Random, conflicts: bool) -> tuple[list[list[Move]], Limits]:
    groups = []
    for g in range(rng.randint(2, 6)):
        rungs = []
        for r in range(rng.randint(1, 3)):
            claims = frozenset(rng.sample("abcd", rng.randint(0, 2))) if conflicts else frozenset()
            rungs.append(move("p%d" % g, rng.choice(["buy", "sale"]), "g%d" % g, rng.uniform(-3, 10), rng.uniform(-4, 10) * 1e6,
                              rng.choice([-1, 0, 1]) if conflicts else 0, claims, 1e6 * (r + 1)))
        groups.append(rungs)
    return groups, limits(rng.uniform(0, 12) * 1e6, rng.randint(0, 3) if conflicts else 9)


def _brute(groups: Sequence[Sequence[Move]], lim: Limits | None, slots: float, score: Callable[[Move], float]) -> float:
    best = float("-inf")
    for choice in product(*[[None, *g] for g in groups]):
        made = [m for m in choice if m is not None]
        if feasible(made, lim, slots):
            best = max(best, sum(score(m) for m in made))
    return best


def _selftest_resources() -> None:
    rng = random.Random(2)
    extra = Resource("extra", "unit")
    assert Vector({CASH: 1.0}) == Vector({CASH: 1.0}) and hash(Vector({CASH: 1.0, SLOTS: 2.0})) == hash(Vector({SLOTS: 2.0, CASH: 1.0}))
    assert Vector()[extra] == 0.0 and len(Vector({CASH: 1.0})) == 1, "a resource a Vector does not name is 0"
    m = move("k", "buy", "g", 1.0, 3.0, 2, frozenset({"c"}), 5.0, 7.0)
    assert (m.need, m.slots, m.hardest) == (3.0, 2.0, 7.0) and move("k", "buy", "g", 1.0, 3.0).hardest == 3.0, "the old constructor builds the uses"
    assert limits(4.0, 2).caps == Vector({CASH: 4.0, SLOTS: 2.0}) and hard(limits(4.0, 2)) == Vector({SLOTS: 2.0})
    for case in range(150):
        groups, lim = _instance(rng, True)
        groups = [[m._replace(uses=Vector({**m.uses, extra: rng.uniform(-1, 3)})) for m in g] for g in groups]
        caps = Vector({**lim.caps, extra: rng.uniform(0, 4)})
        found = search(groups, net_of, caps, priced(0.0))
        want = _brute(groups, Limits(caps), lim.slots, net_of)
        assert abs(found.value - want) < 1e-6, "every capped resource is kept within its cap, and the optimum is the best feasible set"
        assert feasible(list(found.picked), Limits(caps), lim.slots), "the picked moves fit every cap"
        free = solve(groups, lim)
        assert free.prices[SLOTS] == 0.0 and free.prices[CASH] == free.s, "the places are a hard limit: price 0"
        assert weight(groups[0][0], free.prices) == groups[0][0].net - free.s * groups[0][0].need, "a move at prices: net less price x use"


def _selftest_solver() -> None:
    rng = random.Random(156)
    binding = free = 0
    for case in range(400):
        conflicts = case % 2 == 0
        groups, lim = _instance(rng, conflicts)
        found = solve(groups, lim)
        want = _brute(groups, lim, lim.slots, lambda m: m.net)
        assert found.high is None or found.high > found.s, "the least dense funded move above the price is denser than it, or there is none"
        assert abs(total(found.funded) - want) < 1e-6, "the funded set is the optimum of every feasible set"
        assert feasible(list(found.funded), lim, lim.slots), "joint feasibility: no clash, the slots, the cash"
        assert found.s >= 0.0
        wants_more = used(found.free) > lim.cash + EPS
        assert (found.s > 0.0) == wants_more, "s is 0 exactly when the best set with cash free fits"
        if not found.binding:
            free += 1
            assert not found.lean and abs(total(found.funded) - _brute(groups, None, lim.slots, lambda m: m.net)) < 1e-6, "s = 0: the optimum with cash free, so today's"
            continue
        binding += 1
        assert used(found.rich) <= lim.cash + EPS < used(found.lean), "the break straddles the capacity"
        assert found.s == (total(found.lean) - total(found.rich)) / (used(found.lean) - used(found.rich)), "s is the slope between the two sets that straddle the capacity"

        def dual(s: float, groups: list[list[Move]] = groups, lim: Limits = lim) -> float:
            return s * lim.cash + _brute(groups, None, lim.slots, lambda m: weight(m, priced(s)))
        here = dual(found.s)
        assert here >= want - 1e-6, "weak duality: the bound is never under the optimum"
        assert all(dual(found.s * x) >= here - 1e-6 for x in (0.0, 0.5, 0.9, 1.1, 2.0)), "s is the minimum of the dual: no other price bounds tighter"
        if not conflicts:
            assert here - want <= max(m.net for g in groups for m in g) + 1e-6, "without clashes the bound is within one move of the optimum"
            refused = [m for g in groups for m in g if m.net > EPS and m.need > EPS and not any(m.group == f.group for f in found.funded)]
            assert all(lim.cash - used(found.funded) < m.need + EPS for m in refused), "complementary slackness: what is left is under any refused move's need"
        for c in (0.5, 3.0):
            scaled = solve([[m._replace(uses=Vector({**m.uses, CASH: m.need * c})) for m in g] for g in groups], limits(lim.cash * c, lim.slots))
            assert {(m.key, m.amount) for m in scaled.funded} == {(m.key, m.amount) for m in found.funded} and abs(scaled.s * c - found.s) < 1e-9 * (1 + found.s), \
                "homogeneity: money scaled, the same funding, s in points per unit of money"
            worth = solve([[m._replace(net=m.net * c) for m in g] for g in groups], lim)
            assert {(m.key, m.amount) for m in worth.funded} == {(m.key, m.amount) for m in found.funded} and abs(worth.s - found.s * c) < 1e-9 * (1 + c * found.s), \
                "homogeneity: points scaled, s scaled"
        mixed = [rng.sample(g, len(g)) for g in rng.sample(groups, len(groups))]
        again = solve(mixed, lim)
        assert {(m.key, m.amount) for m in again.funded} == {(m.key, m.amount) for m in found.funded} and abs(again.s - found.s) < 1e-12 * (1 + found.s), \
            "the order of the list does not matter"
    assert binding >= 100 and free >= 50, (binding, free)
    for case in range(120):
        groups, lim = _instance(rng, False)
        caps = sorted(rng.uniform(0, 14) * 1e6 for _ in range(6))
        prices = [solve(groups, limits(c, lim.slots)).s for c in caps]
        assert all(a >= b - 1e-12 for a, b in zip(prices, prices[1:])), "s is nonincreasing in the cash at the lock"
        base = solve(groups, lim)
        extra = move("new", "buy", "gnew", rng.uniform(0, 10), rng.uniform(0.5, 8) * 1e6, 0, frozenset(), 1e6)
        assert solve([*groups, [extra]], lim).s >= base.s - 1e-12, "a candidate that needs cash never lowers s"
        pick = [(i, 0) for i, g in enumerate(groups) if len(g) == 1 and g[0].need > EPS]
        if pick:
            i, j = rng.choice(pick)
            better = [list(g) for g in groups]
            better[i][j] = better[i][j]._replace(net=better[i][j].net + rng.uniform(0, 5))
            assert solve(better, lim).s >= base.s - 1e-12, "improving a move that needs cash (one with no alternative) never lowers s"
        dead = move("dead", "buy", "gdead", 0.0, 1e6, 0, frozenset(), 1e6)
        dead = dead._replace(net=base.s * dead.need * rng.uniform(0.0, 1.0))
        withdead = solve([*groups, [dead]], lim)
        assert abs(withdead.s - base.s) < 1e-12 * (1 + base.s) and total(withdead.funded) >= total(base.funded) - 1e-9, \
            "a candidate that nets under s x its need leaves s as it was and the optimum no worse"
    divisible = [[move("d%02d" % i, "buy", "d%02d" % i, rng.uniform(0.2, 2.0) * 1e-1, 0.1e6, 0, frozenset(), 1.0)] for i in range(60)]
    room = limits(2.05e6, 99)
    got = solve(divisible, room)
    order = sorted((g[0] for g in divisible), key=lambda m: (-m.net / m.need, m.key))
    assert set(m.key for m in got.funded) == {m.key for m in order[:20]}, "divisible moves: the funded set is the prefix by density"
    assert order[20].net / order[20].need - 1e-12 <= got.s <= order[19].net / order[19].need + 1e-12, "and s is the density at the cut"
    dead = move("dead", "buy", "gdead", got.s * 0.1e6 * 0.9, 0.1e6, 0, frozenset(), 1.0)
    assert {m.key for m in solve([*divisible, [dead]], room).funded} == {m.key for m in got.funded}, "divisible: a candidate that nets under s x its need is never funded"


def _combos(groups: Sequence[Sequence[Move]]) -> Iterator[list[Move]]:
    for choice in product(*[[None, *g] for g in groups]):
        made = [m for m in choice if m is not None]
        if all(not clash(a, b) for i, a in enumerate(made) for b in made[i + 1:]):
            yield made


def _locked(rng: random.Random, nlocks: int, conflicts: bool = True) -> tuple[list[list[Move]], Limits]:
    locks = [lock_cash(j) for j in range(nlocks)]
    groups = []
    for g in range(rng.randint(2, 5)):
        rungs = []
        for r in range(rng.randint(1, 2)):
            first, need = rng.randrange(nlocks), rng.uniform(-3, 9) * 1e6
            uses = {x: need if j >= first else 0.0 for j, x in enumerate(locks)} | {SLOTS: float(rng.choice([-1, 0, 1, 1]))}
            claims = frozenset(rng.sample("abc", rng.randint(0, 2))) if conflicts else frozenset()
            rungs.append(Move("p%d" % g, rng.choice(["buy", "sale"]), "g%d" % g, rng.uniform(-3, 10), Vector(uses), claims, 1e6 * (r + 1)))
        groups.append(rungs)
    caps = sorted(rng.uniform(0.5, 12) * 1e6 for _ in locks)
    return groups, Limits(Vector({**dict(zip(locks, caps)), SLOTS: float(rng.randint(0, 3))}))


def _dual(groups: Sequence[Sequence[Move]], lim: Limits, prices: Vector, hard_places: bool = False) -> float:
    spent = sum(p * lim.caps[r] for r, p in prices.items() if r in lim.caps)
    return spent + max(sum(weight(m, prices) for m in made) for made in _combos(groups) if not hard_places or sum(m.slots for m in made) <= lim.slots)


def _best(groups: Sequence[Sequence[Move]], prices: Vector) -> list[Move]:
    return max(_combos(groups), key=lambda made: sum(weight(m, prices) for m in made))


def _scaled(groups: Sequence[Sequence[Move]], lim: Limits, euros: float, points: float) -> tuple[list[list[Move]], Limits]:
    def cash(v: Vector) -> Vector:
        return Vector({r: x * euros if r.unit == EURO else x for r, x in v.items()})
    return ([[m._replace(net=m.net * points, uses=cash(m.uses)) for m in g] for g in groups], Limits(cash(lim.caps)))


def _keys(moves: Iterable[Move]) -> set[tuple[str, float | None]]:
    return {(m.key, m.amount) for m in moves}


def _selftest_lp() -> None:
    rng = random.Random(11)
    one = Fraction(1)
    got = lp_min([one, 2 * one], [([one, one], ">=", 3 * one), ([one, 3 * one], ">=", 4 * one)])
    assert got is not None and got[0] == Fraction(7, 2) and got[1] == [Fraction(5, 2), Fraction(1, 2)], "min x + 2y with x + y >= 3, x + 3y >= 4"
    q = Fraction
    beale = lp_min([q(-3, 4), q(20), q(-1, 2), q(6)], [([q(1, 4), q(-8), -one, q(9)], "<=", q(0)), ([q(1, 2), q(-12), q(-1, 2), q(3)], "<=", q(0)), ([q(0), q(0), one, q(0)], "<=", one)])
    assert beale is not None and beale[0] == q(-5, 4), "Beale's cycling example ends under Bland's rule at -5/4"
    assert lp_min([-one], [([one], ">=", one)]) is None, "a cost that falls without bound has no minimum"
    assert lp_min([one], [([one], "<=", one), ([one], ">=", 2 * one)]) is None, "rows with no solution"
    assert lp_min([one, one], [([one, -one], "=", -2 * one)]) == (2, [0, 2]), "an equality with a negative right side"
    for case in range(200):
        n, m = rng.randint(1, 3), rng.randint(1, 4)
        rows = [([Fraction(rng.randint(-3, 5)) for _ in range(n)], rng.choice(["<=", ">="]), Fraction(rng.randint(-4, 12))) for _ in range(m)]
        cost = [Fraction(rng.randint(-2, 5)) for _ in range(n)]
        grid = [(Fraction(a, 2), Fraction(b, 2), Fraction(c, 2))[:n] for a in range(0, 13) for b in range(0, 13 if n > 1 else 1) for c in range(0, 13 if n > 2 else 1)]
        fit = [x for x in grid if all((sum(a * v for a, v in zip(r, x)) <= b) if s == "<=" else (sum(a * v for a, v in zip(r, x)) >= b) for r, s, b in rows)]
        got = lp_min(cost, rows)
        if got is None:
            continue
        value, x = got
        assert all(v >= 0 for v in x) and value == sum(c * v for c, v in zip(cost, x)), "x is a point of x >= 0 with the cost it reports"
        assert all((sum(a * v for a, v in zip(r, x)) <= b) if s == "<=" else (sum(a * v for a, v in zip(r, x)) >= b) for r, s, b in rows), "and meets every row"
        assert all(sum(c * v for c, v in zip(cost, y)) >= value for y in fit), "no grid point beats it"


def _selftest_pricing() -> None:
    rng = random.Random(1216)
    seen = {"binding": 0, "free": 0, "places": 0}
    for case in range(160):
        nlocks = 1 + case % 3
        groups, lim = _locked(rng, nlocks, case % 4 != 3)
        found = price(groups, lim)
        locks, want = locks_of(lim), _brute(groups, lim, lim.slots, net_of)
        cashlim = Limits(Vector({r: lim.caps[r] for r in locks}))
        wanted = _brute(groups, cashlim, lim.slots, net_of) < _brute(groups, None, lim.slots, net_of) - 1e-9
        assert tuple(found.readings) == READINGS and all(set(v) == set(lim.caps) for v in found.readings.values()), "every reading prices every capped resource"
        assert all(x >= -1e-12 for v in found.readings.values() for x in v.values()), "P1: every price is 0 or more"
        assert abs(total(found.funded) - want) < 1e-6 and feasible(list(found.funded), lim, lim.slots), "P8: the funded set is the optimum within every cap"
        assert any(found.prices[r] > 0.0 for r in locks) == wanted, "P1: a cash price is above 0 exactly when the best set with cash free does not fit"
        for name in ("none", "lambda"):
            assert all(found.readings[name][r] == 0.0 for r in locks), "the baselines charge no cash"
        if not wanted:
            seen["free"] += 1
            assert all(found.readings[k][r] == 0.0 for k in READINGS for r in locks), "P1: a cash that fits is priced 0 at every reading"
            assert all(found.to_zero(r) == 0.0 for r in locks)
        else:
            seen["binding"] += 1
        seen["places"] += any(found.readings[k][SLOTS] > 0 for k in READINGS)
        for name, at in found.readings.items():
            assert _dual(groups, lim, at) >= want - 1e-6, "P2: weak duality at %s: the bound is never under the optimum" % name
            best = _best(groups, at)
            for other in _combos(groups):
                if all(usage(other, r) <= usage(best, r) + 1e-6 for r in lim.caps):
                    assert total(other) <= total(best) + 1e-6, "P3: Everett: the best set at %s is optimal for what it uses" % name
        assert abs(found.bound - _dual(groups, lim, Vector({r: found.prices[r] for r in locks}), True)) < 1e-6 * (1 + abs(found.bound)), "P2: the bound is the dual at the break"
        assert found.bound >= want - 1e-6
        for _ in range(4):
            nearby = Vector({r: found.prices[r] * rng.uniform(0.0, 2.0) + rng.choice([0.0, 1e-7]) for r in locks})
            assert _dual(groups, lim, nearby, True) >= found.bound - 1e-6 * (1 + abs(found.bound)), "P2: the break minimises the dual: no other price bounds tighter"
        if found.binding:
            assert _dual(groups, lim, Vector({r: found.readings["midpoint"][r] for r in locks}), True) <= found.bound + 1e-6 * (1 + abs(found.bound)), \
                "the midpoints are on the face on these instances: their dual is the bound"
        for r in locks:
            lo, hi = found.faces[r]
            assert lo - 1e-9 <= found.prices[r] <= (math.inf if hi is None else hi) + 1e-9, "P7: the break is on the face it spans"
            mid = found.readings["midpoint"][r]
            assert abs(mid - (found.prices[r] if hi is None else (lo + hi) / 2)) < 1e-9 * (1 + mid), "P7: the midpoint is the middle of the face (the break when it has no top)"
            if hi is not None and hi - lo <= 1e-12:
                assert abs(mid - found.prices[r]) < 1e-9, "P7: a face that is a point has the midpoint at the break"
        for r in locks:
            need = usage(found.free, r)
            raised = Limits(Vector({**lim.caps, r: need + EPS * (1.0 + abs(need))}))
            lift = (_brute(groups, raised, raised.slots, net_of) - want) / (need - lim.caps[r]) if need - lim.caps[r] > EPS else 0.0
            assert abs(found.readings["ipdiff"][r] - max(0.0, lift)) < 1e-9 * (1 + abs(lift)), "the ipdiff of a lock is the exact optimum's rise per euro up to what the free set takes"
        for c in (0.5, 3.0):
            euros = price(*_scaled(groups, lim, c, 1.0))
            worth = price(*_scaled(groups, lim, 1.0, c))
            assert abs(total(euros.funded) - total(found.funded)) < 1e-6 and abs(total(worth.funded) - c * total(found.funded)) < 1e-6 * (1 + c)
            for k in ("break", "midpoint", "ipdiff"):
                for r in lim.caps:
                    unit = 1.0 / c if r.unit == EURO else 1.0
                    assert abs(euros.readings[k][r] - found.readings[k][r] * unit) < 1e-8 * (1 + found.readings[k][r]), "P4: euros scaled: a price per euro scales back, a place's does not"
                    assert abs(worth.readings[k][r] - found.readings[k][r] * c) < 1e-8 * (1 + c * found.readings[k][r]), "P4: points scaled: every price scales"
        mixed = price([rng.sample(g, len(g)) for g in rng.sample(groups, len(groups))], lim)
        assert abs(total(mixed.funded) - total(found.funded)) < 1e-6 and all(abs(mixed.readings[k][r] - found.readings[k][r]) < 1e-8 * (1 + found.readings[k][r]) for k in ("break", "midpoint") for r in lim.caps), \
            "P10: the order of the list does not matter"
        assert found.exact
    assert seen["binding"] >= 60 and seen["free"] >= 20 and seen["places"] >= 20, seen


def _selftest_pricing_laws() -> None:
    rng = random.Random(77)
    for case in range(80):
        groups, lim = _locked(rng, 1 + case % 3, False)
        locks = locks_of(lim)
        j = rng.randrange(len(locks))
        caps = sorted(rng.uniform(0.5, 14) * 1e6 for _ in range(5))
        priced_at = [price(groups, Limits(Vector({**lim.caps, locks[j]: c}))) for c in caps]
        for a, b in zip(priced_at, priced_at[1:]):
            assert b.readings["midpoint"][locks[j]] <= a.readings["midpoint"][locks[j]] + 1e-9, "P5: the midpoint price of a lock is nonincreasing in that lock's cash"
            if j == 0:
                assert b.readings["break"][locks[0]] <= a.readings["break"][locks[0]] + 1e-9, "P5: so is the break price of the next lock"
        base = price(groups, lim)
        extra = Move("new", "buy", "gnew", rng.uniform(0, 10), Vector({**{r: rng.uniform(0.5, 8) * 1e6 for r in locks}, SLOTS: 0.0}), frozenset(), 1e6)
        grown = price([*groups, [extra]], lim)
        assert grown.bound >= base.bound - 1e-9 * (1 + base.bound), "P6: a candidate that needs cash never lowers the bound"
        if len(locks) == 1:
            assert grown.prices[locks[0]] >= base.prices[locks[0]] - 1e-9 * (1 + base.prices[locks[0]]), "P6: with one lock a candidate that needs cash never lowers its price (with several locks it can: the bound is the law)"
        dead = Move("dead", "buy", "gdead", 0.0, Vector({**{r: rng.uniform(0.5, 8) * 1e6 for r in locks}, SLOTS: float(rng.choice([0, 1]))}), frozenset(), 1e6)
        dead = dead._replace(net=-rng.uniform(0.0, 3.0))
        withdead = price([*groups, [dead]], lim)
        assert _keys(withdead.funded) == _keys(base.funded) and abs(withdead.bound - base.bound) < 1e-9 * (1 + base.bound), "P9: a move that costs points and needs cash changes nothing"
        cheap = dead._replace(net=sum(base.prices[r] * dead.uses[r] for r in locks) * rng.uniform(0.0, 1.0))
        assert abs(price([*groups, [cheap]], lim).bound - base.bound) < 1e-9 * (1 + base.bound), "P9: a move that nets under its charge leaves the dual optimum as it was"
    for case in range(120):
        groups, lim = _instance(rng, False)
        lone = limits(lim.cash, lim.slots)
        old, new = solve(groups, lone), price(groups, lone)
        assert abs(new.prices[CASH] - old.s) < 1e-9 * (1 + old.s) and new.exact == old.exact and abs(new.to_zero(CASH) - old.to_zero) < 1e-6, "P12: one lock is the single-price solve"
        assert abs(total(new.funded) - total(old.funded)) < 1e-6
        if old.high is not None:
            assert new.readings["midpoint"][CASH] <= max(old.high, old.s) + 1e-9 and new.readings["midpoint"][CASH] >= old.s - 1e-9, "P7: the midpoint lies between the break and the densest funded move"
    wide = 0
    for case in range(60):
        tied = [[move("t%d" % i, "buy", "t%d" % i, float(rng.randint(1, 5) * need), float(need), 0, frozenset(), 1.0)] for i, need in enumerate(rng.randint(1, 4) for _ in range(rng.randint(3, 6)))]
        room = limits(float(rng.randint(1, 8)), 9)
        got = price(tied, room)
        lo, hi = got.faces[CASH]
        assert solve(tied, room).s == got.prices[CASH], "P12: solve reads the break of the same dual"
        top = max(m.net / m.need for g in tied for m in g)
        flat = _dual(tied, room, Vector({CASH: got.prices[CASH]}))
        assert abs(flat - got.bound) < 1e-9 * (1 + flat) and flat >= _brute(tied, room, 9, net_of) - 1e-9, "P2: the dual at the break is the bound"
        wide += hi is not None and hi - lo > 1e-9
        for x in (0.0, 0.25, 0.5, 0.75, 1.0):
            at = lo + x * ((hi if hi is not None else top) - lo)
            assert abs(_dual(tied, room, Vector({CASH: at})) - flat) < 1e-9 * (1 + flat) or (hi is None and x == 1.0), "P7: every price on the face is dual optimal"
        for outside in (lo - 0.5, (hi if hi is not None else top) + 0.5):
            if outside >= 0.0:
                assert _dual(tied, room, Vector({CASH: outside})) > flat + 1e-9, "P7: no price off the face is"
        assert lo - 1e-9 <= got.prices[CASH] <= got.readings["midpoint"][CASH] + 1e-9 or hi is None, "P7: the break is the low end and the midpoint is no lower"
    assert wide >= 10, wide
    densities = [("a", 5.0, 2.0), ("b", 3.0, 2.0), ("c", 1.0, 2.0)]
    fit = [[Move(k, "buy", "g" + k, n, Vector({CASH: u, SLOTS: 1.0}), frozenset(), 1.0)] for k, n, u in densities]
    exact = price(fit, limits(2.0, 9))
    assert exact.prices[CASH] == 1.5 and exact.readings["midpoint"][CASH] == 2.0 and exact.faces[CASH] == (1.5, 2.5), "P7: a prefix that meets the capacity exactly: the face is [break density, last funded density]"
    assert [m.key for m in exact.funded] == ["a"]
    first, second = lock_cash(1), lock_cash(2)
    joint = [[Move(k, "buy", "g" + k, n, Vector({first: 1.0, second: 1.0}), frozenset(), 1.0)] for k, n in (("m1", 3.0), ("m2", 2.0))]
    both = price(joint, Limits(Vector({first: 1.0, second: 1.0})))
    assert [m.key for m in both.funded] == ["m1"] and both.bound == 3.0
    assert (both.prices[first], both.prices[second]) == (0.0, 2.0) and both.faces == {first: (0.0, 3.0), second: (0.0, 3.0)}, \
        "the break is the lexicographic minimum of the face: the next lock's price lowest, the next's lowest given that"
    assert _dual(joint, both.limits, both.prices) == both.bound and both.readings["midpoint"][first] == 1.5
    full = [[Move("m%d" % i, "buy", "m%d" % i, n, Vector({CASH: 0.0, SLOTS: 1.0}), frozenset(), 1.0)] for i, n in enumerate([4.0, 3.0, 2.0, 1.0])]
    for places in range(6):
        got = price(full, limits(5.0, places))
        best = sorted((m.net for g in full for m in g), reverse=True)
        want = best[places] if places < len(best) else 0.0
        assert abs(got.readings["break"][SLOTS] - want) < 1e-12 and abs(got.readings["ipdiff"][SLOTS] - want) < 1e-12, "P11: a place is worth the best move refused for want of one, 0 with a place free"
    for case in range(60):
        groups, lim = _locked(rng, 2, case % 2 == 0)
        got = price(groups, lim)
        cash = Vector({r: lim.caps[r] for r in locks_of(lim)})
        roomier = Limits(Vector({**lim.caps, SLOTS: lim.slots + 1}))
        want = max(0.0, _brute(groups, roomier, roomier.slots, net_of) - _brute(groups, lim, lim.slots, net_of))
        assert abs(got.readings["ipdiff"][SLOTS] - want) < 1e-6, "P11: the exact reading of a place is the optimum with one more"
        assert cash and got.readings["break"][SLOTS] >= 0.0


def _selftest_total() -> None:
    global NODES
    rng = random.Random(175)
    kept = NODES
    try:
        for case in range(600):
            NODES = rng.choice([1, 2, 3, 5, 8, 13, 40])
            groups, lim = _instance(rng, case % 2 == 0)
            found = solve(groups, lim)
            assert feasible(list(found.funded), lim, lim.slots), "solve is total: a node-capped search still returns a feasible set"
            assert not found.exact or abs(total(found.funded) - _brute(groups, lim, lim.slots, net_of)) < 1e-6, "and says exact only when it is the optimum"
            assert found.s >= 0.0
        for case in range(120):
            NODES = rng.choice([1, 3, 8, 40])
            groups, lim = _locked(rng, 1 + case % 3)
            capped = price(groups, lim)
            assert feasible(list(capped.funded), lim, lim.slots), "price is total too"
            assert not capped.exact or abs(total(capped.funded) - _brute(groups, lim, lim.slots, net_of)) < 1e-6, "and says exact only when it is the optimum"
    finally:
        NODES = kept
    for case in range(200):
        groups, lim = _instance(rng, True)
        zero = [list(g) + [Move("z%d" % i, "sale", "gz%d" % i, 0.0, Vector({CASH: rng.choice([-2e6, 0.0, 1e6]), SLOTS: float(rng.choice([-1, 0, 1]))}), frozenset(rng.sample("abcd", rng.randint(0, 1))), 1.0)]
                for i, g in enumerate(groups)]
        found = solve(zero, lim)
        assert abs(total(found.funded) - _brute(zero, lim, lim.slots, net_of)) < 1e-6, "moves of no net are made when (and only when) they free cash or places a buy needs"
        bare = search(zero, net_of, lim.caps, Vector())
        assert all(m.net > EPS or m.need < 0 or m.slots < 0 for m in bare.picked), "with no prices a move of no net that frees nothing is never made"
        for prices in (Vector(), priced(0.0), priced(rng.uniform(0, 3) * 1e-6)):
            got = search(zero, net_of, lim.caps, prices)
            assert abs(got.value - _brute(zero, lim, lim.slots, net_of)) < 1e-6, "search is exact at any price: the prices only tighten its bound"
    pruned = random.Random(3)
    divisible = [[move("d%02d" % i, "buy", "d%02d" % i, pruned.uniform(0.2, 2.0) * 1e-1, 0.1e6, 0, frozenset(), 1.0)] for i in range(16)]
    room = limits(16 * 0.1e6 / 3, 99)
    s = solve(divisible, room).s
    NODES = 3200
    try:
        assert search(divisible, net_of, room.caps, priced(s)).exact and not search(divisible, net_of, room.caps, Vector()).exact, \
            "a price at the multiplier prunes the search that no price leaves unfinished"
    finally:
        NODES = kept
    tie = [[move("x", "buy", "gb", 2.0, 1e6, 0, frozenset(), 1.0)], [move("x", "buy", "ga", 2.0, 1e6, 0, frozenset(), 1.0)]]
    assert [m.group for m in solve(tie, limits(1e6, 9)).funded] == ["ga"], "a tie goes to the earlier group by name"
    alt = [[move("k", "buy", "g", 2.0, 1e6, 0, frozenset(), 2.0), move("k", "buy", "g", 2.0, 1e6, 0, frozenset(), 1.0), move("j", "buy", "g", 2.0, 1e6, 0, frozenset(), 3.0)]]
    wide = [[move("k", "buy", "g", 2.0, 2e6, 0, frozenset(), 1.0), move("k", "buy", "g", 2.0, 1e6, 0, frozenset(), 2.0)]]
    assert [m.amount for m in solve(wide, limits(5e6, 9)).funded] == [2.0], "a tie within a group goes to the move that needs less cash"
    assert [(m.key, m.amount) for m in solve(alt, limits(1e6, 9)).funded] == [("j", 3.0)], "a tie within a group goes to the lower need, then the key, then the amount"
    assert [(m.key, m.amount) for m in solve([alt[0][:2]], limits(1e6, 9)).funded] == [("k", 1.0)]
    flagged = 0
    try:
        for case in range(300):
            groups, lim = _instance(rng, True)
            roomy = limits(1e9, lim.slots)
            for NODES in (2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64):
                first = search(groups, net_of, hard(roomy), Vector())
                if first.exact:
                    last = search(groups, net_of, roomy.caps, priced(0.0), first.picked)
                    if not last.exact:
                        flagged += 1
                        assert not solve(groups, roomy).exact, "s = 0: a funded search that stopped at NODES makes the result not exact, whatever the search for the free set did"
                    break
    finally:
        NODES = kept
    assert flagged >= 3, flagged
    a, b = Vector({CASH: 1.0}), Vector({CASH: 2.0})
    assert a != b and a != Vector({SLOTS: 1.0}) and a != Vector({CASH: 1.0, SLOTS: 0.0}) and a == Vector({CASH: 1.0}) and a != {CASH: 1.0}, "Vector equality compares what is named"
    assert len({hash(Vector({CASH: float(x)})) for x in range(20)}) > 10 and hash(Vector({CASH: 1.0, SLOTS: 2.0})) == hash(Vector({SLOTS: 2.0, CASH: 1.0})), "the hash follows the amounts"
    assert len({Vector({CASH: float(x)}) for x in range(20)}) == 20, "a Vector is a distinct key"


def _club(rng: random.Random, cash: float, offered: int = 4) -> tuple[Club, approach.Rounds, Side]:
    own = {"m%02d" % i: p for i, p in enumerate(["POR"] + ["DEF"] * 5 + ["MED"] * 5 + ["DEL"] * 3)}
    pos = own | {"a": "DEL", "b": "MED", "c": "DEF"}
    jornadas = (1, 2, 3)
    cells = {j: {k: rng.choice([0.0, 1.0, 2.0, 3.0, 5.0]) * 2 for k in own} | {"a": 18.0, "b": 14.0, "c": 12.0} for j in jornadas}
    window = valuation.Window(jornadas)
    rounds = approach.Rounds(cells, window, window)
    worth = {k: rng.choice([2e6, 4e6, 6e6]) for k in own}
    offers = {k: worth[k] * rng.choice([0.95, 1.0, 1.05]) for k in rng.sample(sorted(own), offered)}
    club = Club(frozenset(own), pos, worth, offers, cash, 5e6 * len(own))
    return club, rounds, Side(club.squad, pos, cells, rounds.arrives)


def _ladders(club: Club, rounds: approach.Rounds, base: Approach, money: Money, rng: random.Random) -> list[Ladder]:
    sides: dict[tuple[frozenset[str], tuple[int, ...]], Side] = {}
    out = []
    for k, ask in (("a", 8e6), ("b", 6e6), ("c", 5e6)):
        curve = [(1.0, 0.4), (1.1, 0.7), (1.3, 0.95)]

        def fund(amount: float, win: float, k: str = k) -> Approach | None:
            return approach.approach(club, k, amount, win, rounds, -base.net, sides, 0.0, money._replace(resale=hurdle.draw(ask)))
        found = approach.bidding(curve, ask, fund, money.kappa)
        reason = None if found.best is not None and found.best.found.net > 0.5 else "net_not_positive" if found.best is not None else "unfundable"
        out.append(Ladder(k, "name " + k, rng.choice(["m06", "m11", None]), reason, found))
    return out


def _secured(club: Club, base: Approach | None, rounds: approach.Rounds, side: Side, rate: float) -> Plan | None:
    draft = approach.plan(club, base, rounds, 1, side, rate=rate)
    return None if draft is None else approach.secure(club, draft, side, NO_OFFERS, 1, rate)


def _selftest_report() -> None:
    rng = random.Random(7)
    rate = 0.045
    seen = {"binding": 0, "free": 0, "funded": 0}
    for case in range(40):
        cash = rng.choice([-9e6, -3e6, 0.0, 2e6, 4e7])
        club, rounds, side = _club(rng, cash)
        money = Money(rate, len(rounds.arrives))
        base = approach.approach(club, None, 0.0, 1.0, rounds, money=money)
        found = _secured(club, base, rounds, side, rate)
        floor = base_of(club, base, found)
        assert floor is None or found is None or floor.sells == found.sold, "the base sells what the plan sells"
        ladders = _ladders(club, rounds, base, money, rng) if base is not None else []
        names = {k: k for k in club.squad | {"a", "b", "c"}}
        doc = report(club, side, floor, money, ladders, names)
        if floor is None:
            assert doc["s"] is None and doc["why"]
            continue
        assert [c["key"] for c in doc["candidates"]] == [x.key for x in ladders], "no silent drop: every listing looked at is a row, in order"
        for c in doc["candidates"]:
            assert (c["reason"] is None) == c["funded"], "a candidate is funded or has a reason"
            if not c["funded"]:
                assert c["reason"] in ("net_not_positive", "unfundable", BINDING, DISPLACED), c
                assert c["reason"] != BINDING or doc["binding"], "cash_binding says the price of cash is above 0"
        assert doc["used"] <= doc["capacity"] + 1e-6, "the funded moves fit in the cash the base leaves"
        funded = [c for c in doc["candidates"] if c["funded"]]
        seen["funded"] += len(funded)
        if doc["binding"]:
            seen["binding"] += 1
        else:
            seen["free"] += 1
            assert doc["s"] == 0.0 and doc["to_zero"] == 0.0
            for x in ladders:
                if x.bidding.offers:
                    assert walk_away_at(x.bidding.offers, floor, 0.0, money.kappa) == x.bidding.walk_away, "s = 0: the walk-away of the board"
        for x in ladders:
            if x.bidding.offers and all(need_of(o, floor) >= 0 for o in x.bidding.offers):
                walks = [walk_away_at(x.bidding.offers, floor, s * 1e-7, money.kappa) or 0.0 for s in (0.0, 0.5, 1.0, 2.0, 5.0)]
                assert all(a >= b - 1e-6 for a, b in zip(walks, walks[1:])), "a bid that takes cash walks away no higher at a higher price of cash"
        joint = solve([*(r for r in (buy_rungs(x, floor) for x in ladders) if r), *toggles(club, side, floor, money)], limits(floor.cash, floor.slots))
        assert feasible(list(joint.funded), joint.limits, joint.limits.slots), "joint feasibility: no player sold twice, the places, the cash"
        assert joint.exact
    assert seen["binding"] >= 3 and seen["free"] >= 3 and seen["funded"] >= 3, seen
    club, rounds, side = _club(random.Random(3), -6e6)
    money = Money(rate, len(rounds.arrives))
    base = approach.approach(club, None, 0.0, 1.0, rounds, money=money)
    floor = base_of(club, base, _secured(club, base, rounds, side, rate))
    assert floor is not None
    alone = report(club, side, floor, money, [], {k: k for k in club.squad})
    assert alone["funded"] == [] and alone["candidates"] == [], "no listing: no buy"
    assert alone["binding"] and all(m["kind"] in ("keep", "sale") for m in alone["sales"]) and alone["s"] > 0, \
        "no buy and cash below 0: the price of cash is the density of the cover's marginal sale"
    assert any(abs(m["per_million"] * 1.0 - alone["s"]) < 1e-9 * (1 + alone["s"]) for m in alone["sales"] if m["per_million"] is not None), \
        "and s equals that density"
    sale = move("p", "sale", "sale:p", -1.0, -2e6, -1, frozenset({"sold:p", "place:p"}))
    buy = move("q", "buy", "buy:q", 5.0, 1e6, 1, frozenset({"place:p"}))
    assert clash(sale, buy), "a sale of the player a buy replaces does not combine with it"
    crowded = [[move("g%d" % i, "buy", "g%d" % i, 1.0 + i % 7, 1e6 * (1 + i % 5), 1, frozenset({"c%d" % (i % 9)}), float(r)) for r in range(10)] for i in range(40)]
    big = solve(crowded, limits(20e6, 5))
    assert not big.exact and feasible(list(big.funded), big.limits, 5), "a search that cannot finish says so and still returns a feasible set"


def _selftest_base() -> None:
    rng = random.Random(5)
    rate = 0.045
    club, rounds, side = _club(rng, -6e6)
    base = approach.approach(club, None, 0.0, 1.0, rounds, money=Money(rate, len(rounds.arrives)))
    assert base is not None and base.feasible
    now, wait, kept = "m00", "m01", "m02"
    cover = approach.Cover.of({now}, [approach.Reserve(wait, (5e6, 0.0)), approach.Reserve(kept, (math.inf, math.inf))])
    option = approach.Option(cover, 3.0, 2e6, 6.0, 0.1)
    seed = frozenset({now, wait, kept})
    plain = approach.Cover.of({now}, [approach.Reserve(k, (0.0, 0.0)) for k in sorted(seed - {now})])
    secured = Plan(True, 0.0, 3.0, 1e7, plain, (option,))
    assert secured.secured(club)
    got = base_of(club, base, secured)
    assert got is not None
    assert got.sells == secured.sold == {now, wait} and kept not in got.sells, "the base sells what the cover sells, never a protected player"
    assert got.cash == option.cash and got.slots == club.squad_max - len(club.squad - secured.sold)
    rich, _, _ = _club(random.Random(5), 2e6)
    rich_base = approach.approach(rich, None, 0.0, 1.0, rounds, money=Money(rate, len(rounds.arrives)))
    assert rich_base is not None and rich_base.feasible
    unsecured = secured._replace(options=())
    assert not unsecured.secured(rich)
    got = base_of(rich, rich_base, unsecured)
    assert got is not None and got.sells == unsecured.sold == seed and got.cash == rich_base.cash_if_lost


def _stamped(rng: random.Random, floor: Base, locks: int) -> Base:
    return floor._replace(locks=tuple("2026-12-%02dT10:00Z" % (10 + 3 * i) for i in range(locks)))


def _selftest_prices() -> None:
    rng = random.Random(1217)
    rate = 0.045
    stamps = ("2026-12-10T10:00Z", "2026-12-13T10:00Z", "2026-12-16T10:00Z")
    for case in range(300):
        close = rng.choice([None, "2026-12-09T08:00Z", "2026-12-10T10:00Z", "2026-12-11T08:00Z", "2026-12-13T10:00Z", "2026-12-14T08:00Z", "2026-12-17T08:00Z"])
        spot = Base(frozenset(), 1e6, 3, stamps[:rng.randint(1, 3)])
        need = rng.uniform(-3, 5) * 1e6
        got = per_lock(spot, need, close)
        assert set(got) == {lock_cash(i) for i in range(len(spot.locks))}, "one resource per lock the base reaches"
        for i, stamp in enumerate(spot.locks):
            assert got[lock_cash(i)] == (need if close is None or close < stamp else 0.0), "a bid takes the cash of the locks after its close, in full"
        spent = [got[lock_cash(i)] != 0.0 for i in range(len(spot.locks))]
        assert spent == sorted(spent), "cumulative: a lock after one that holds the bid's money holds it too"
    seen = {"binding": 0, "later": 0, "several": 0, "alone": 0, "places": 0}
    for case in range(80):
        cash = rng.choice([-9e6, -3e6, 0.0, 2e6, 4e7])
        club, rounds, side = _club(rng, cash)
        money = Money(rate, len(rounds.arrives))
        base = approach.approach(club, None, 0.0, 1.0, rounds, money=money)
        found = _secured(club, base, rounds, side, rate)
        floor = base_of(club, base, found)
        if floor is None or base is None:
            continue
        floor = floor._replace(slots=rng.choice([0, 1, 2, floor.slots]))
        ladders = _ladders(club, rounds, base, money, rng)
        names = {k: k for k in club.squad | {"a", "b", "c"}}
        plain = report(club, side, floor, money, ladders, names)
        assert plain["prices"] is None, "a base with no lock has no per-lock prices"
        locked = _stamped(rng, floor, rng.randint(1, 3))
        closed = [x._replace(close=rng.choice([None, None, "2026-12-09T08:00Z", "2026-12-09T08:00Z", "2026-12-11T08:00Z", "2026-12-14T08:00Z"])) for x in ladders]
        doc = report(club, side, locked, money, closed, names)
        assert {k: v for k, v in doc.items() if k != "prices"} == {k: v for k, v in plain.items() if k != "prices"}, "shadow only: every key but the new one is what it was with no locks"
        out = doc["prices"]
        pool = [r for r in (buy_rungs(x, locked) for x in closed) if r] + toggles(club, side, locked, money)
        twins = twin_locks(pool, locked)
        n = len(twins)
        assert sorted(i for t in twins for i in t) == list(range(len(locked.locks))) and [t[0] for t in twins] == sorted(t[0] for t in twins), "every lock is in one constraint, the next first"
        assert out["locks"] == [[locked.locks[i] for i in t] for t in twins] and out["capacity"] == [floor.cash / PER_M] * n, "the cash at every lock is the base plan's"
        keys = ("none", "lambda", "break", "midpoint", "ipdiff_chord")
        assert tuple(out["per_million"]) == keys and tuple(out["place"]) == keys, "every reading, the chord named as one"
        assert all(len(v) == n and all(x >= 0.0 for x in v) for v in out["per_million"].values()) and all(x >= 0.0 for x in out["place"].values()), "a price is never negative"
        assert out["per_million"]["none"] == out["per_million"]["lambda"] == [0.0] * n, "the baselines charge no cash"
        assert len(out["used"]) == len(out["to_zero"]) == len(out["face"]) == len(out["per_jornada"]) == n and all(z >= 0.0 for z in out["to_zero"])
        assert all(abs(j * money.n - b) < 1e-9 * (1 + b) for j, b in zip(out["per_jornada"], out["per_million"]["break"])), "per jornada is the break price over the n of the money"
        assert all(low <= b + 1e-9 and (high is None or b <= high + 1e-9) for (low, high), b in zip(out["face"], out["per_million"]["break"])), "the break is on its face"
        assert all(u <= c + 1e-6 for u, c in zip(out["used"], out["capacity"])), "the program's funded moves fit every lock"
        read = price(pool, lock_limits(locked, twins))
        assert out["used"] == [sum(m.uses[lock_cash(t[0])] for m in read.funded) / PER_M for t in twins], "what is used is the funded moves' use of that lock"
        assert out["place"] == {READING_KEYS.get(k, k): read.readings[k][SLOTS] for k in READINGS} and out["funded"] == sorted(m.key for m in read.funded) \
            and all(out["per_million"][READING_KEYS.get(k, k)] == [read.readings[k][r] * PER_M for r in locks_of(read.limits)] for k in READINGS), "the document is the Pricing's readings, lock by lock"
        seen["places"] += len({read.readings[k][SLOTS] for k in READINGS}) > 1
        seen["binding"] += any(x > 0 for x in out["per_million"]["break"])
        seen["several"] += n > 1
        seen["alone"] += all(x.close is None or x.close < locked.locks[0] for x in closed)
        seen["later"] += any(c is not None and c > locked.locks[0] for c in (x.close for x in closed))
        if all(x.close is None or x.close < locked.locks[0] for x in closed):
            lone = solve(pool, limits(floor.cash, floor.slots))
            single = prices_doc(pool, locked._replace(locks=locked.locks[:1]), money.n)
            assert n == 1 and single is not None and {k: v for k, v in out.items() if k != "locks"} == {k: v for k, v in single.items() if k != "locks"}, \
                "every bid closed before the first lock: the locks are one constraint, and it has the one lock's price in every reading"
            assert abs(out["per_million"]["break"][0] - lone.s * PER_M) < 1e-9 * (1 + lone.s * PER_M) and out["funded"] == sorted(m.key for m in lone.funded), "which is the single-price solve"
    assert seen["binding"] >= 4 and seen["several"] >= 8 and seen["later"] >= 8 and seen["alone"] >= 8 and seen["places"] >= 1, seen
    first, second = lock_cash(0), lock_cash(1)
    pair = Base(frozenset(), 1e6, 9, stamps[:2])
    early = Move("e", "buy", "ge", 4.0, Vector({CASH: 1e6, **per_lock(pair, 1e6, "2026-12-09T08:00Z")}), frozenset(), 1.0)
    late = Move("l", "buy", "gl", 3.0, Vector({CASH: 1e6, **per_lock(pair, 1e6, "2026-12-11T08:00Z")}), frozenset(), 1.0)
    assert (early.uses[first], early.uses[second], late.uses[first], late.uses[second]) == (1e6, 1e6, 0.0, 1e6), "a bid closing between the locks is charged to the later one alone"
    table = prices_doc([[early], [late]], pair, 1)
    assert table is not None and table["funded"] == ["e"] and table["per_million"]["break"] == [0.0, 3.0] and table["per_million"]["midpoint"] == [0.5, 3.5] and table["face"] == [[0.0, 1.0], [3.0, 4.0]] \
        and table["used"] == [1.0, 1.0], \
        "the early bid fits the next lock alone (price 0) and takes the later lock's cash from the later bid, whose density sets that price"
    assert table["per_million"]["ipdiff_chord"] == [0.0, 3.0], "the chord over the shortfall: one more M funds the late bid"
    assert prices_doc([[early]], pair._replace(locks=()), 1) is None, "no lock, no per-lock prices"
    assert table["locks"] == [[stamps[0]], [stamps[1]]]
    twin = Base(frozenset(), 1e6, 9, stamps)
    both = [[Move("e", "buy", "ge", 4.0, Vector({CASH: 1e6, **per_lock(twin, 1e6, None)}), frozenset(), 1.0)], [Move("l", "buy", "gl", 3.0, Vector({CASH: 1e6, **per_lock(twin, 1e6, None)}), frozenset(), 1.0)]]
    merged, alone = prices_doc(both, twin, 1), prices_doc(both, twin._replace(locks=stamps[:1]), 1)
    assert merged is not None and alone is not None and merged["locks"] == [list(stamps)] and {k: v for k, v in merged.items() if k != "locks"} == {k: v for k, v in alone.items() if k != "locks"}, \
        "three locks that hold the same bids are one constraint: one price in every reading, the single lock's"
    assert alone["per_million"]["midpoint"][0] > 0.0 and alone["per_million"]["ipdiff_chord"][0] > 0.0, "and it binds, so the readings are not trivially equal"


def _selftest_failure() -> None:
    rng = random.Random(9)
    rate = 0.045
    club, rounds, side = _club(rng, -6e6)
    money = Money(rate, len(rounds.arrives))
    base = approach.approach(club, None, 0.0, 1.0, rounds, money=money)
    assert base is not None
    floor = base_of(club, base, _secured(club, base, rounds, side, rate), ("2026-12-10T10:00Z", "2026-12-13T10:00Z"))
    assert floor is not None
    ladders = _ladders(club, rounds, base, money, rng)
    names = {k: k for k in club.squad | {"a", "b", "c"}}
    good = report(club, side, floor, money, ladders, names)
    assert good["prices"] is not None and "failed" not in good["prices"]
    here = sys.modules[__name__]
    for broken in (RuntimeError("no"), AssertionError("a base below 0"), ZeroDivisionError()):
        def fail(groups: Iterable[Sequence[Move]], lim: Limits, broken: Exception = broken) -> Pricing:
            raise broken
        kept = here.price
        setattr(here, "price", fail)
        log = io.StringIO()
        try:
            with contextlib.redirect_stdout(log), contextlib.redirect_stderr(io.StringIO()):
                doc = report(club, side, floor, money, ladders, names)
        finally:
            setattr(here, "price", kept)
        assert doc["prices"] == {"failed": type(broken).__name__} and "FAILED" in log.getvalue(), "a failing price is named and the report goes on"
        assert {k: v for k, v in doc.items() if k != "prices"} == {k: v for k, v in good.items() if k != "prices"}, "and nothing else in the shadow changes"


def _selftest_ties() -> None:
    """Instances full of ties (whole nets and needs): the break is still a pair of sets that straddle the capacity and are best at s, whenever the best set with cash free does not fit."""
    rng = random.Random(8)
    straddled = zero = 0
    for case in range(400):
        groups = [[move("p%d" % g, rng.choice(["buy", "sale"]), "g%d" % g, float(rng.randint(-2, 8)), float(rng.randint(-3, 6)) * 1e6, rng.choice([-1, 0, 1]),
                        frozenset(rng.sample("abcd", rng.randint(0, 2))), 1e6 * (r + 1)) for r in range(rng.randint(1, 3))] for g in range(rng.randint(2, 6))]
        lim = limits(float(rng.randint(0, 10)) * 1e6, rng.randint(0, 3))
        found = solve(groups, lim)
        assert abs(total(found.funded) - _brute(groups, lim, lim.slots, net_of)) < 1e-6 and found.exact, "the funded set is the optimum"
        if used(found.free) <= lim.cash + EPS:
            assert not found.lean and found.s == 0.0
            continue
        straddled += 1
        zero += found.s == 0.0
        assert found.lean and used(found.lean) > lim.cash + EPS >= used(found.rich) - 2 * EPS, "a free set that does not fit has a break that straddles the capacity, at s = 0 too"
        best = _dual(groups, lim, priced(found.s), True) - found.s * lim.cash
        assert all(abs(total(x) - found.s * used(x) - best) < 1e-6 for x in (found.lean, found.rich)), "both sets are best at s"
    assert straddled >= 100 and zero >= 2, (straddled, zero)


def _selftest_budget() -> None:
    """Every search of one price takes its steps from the one budget the call made: none is run without it, and the call as a whole spends no more than that budget (and one step a search)."""
    rng = random.Random(5)
    here = sys.modules[__name__]
    real = search
    kept = PRICE_WORK
    try:
        for budget in (40, 3000, kept):
            globals()["PRICE_WORK"] = budget
            for case in range(30):
                groups, lock = _locked(rng, 1 + case % 3)
                spent: list[Work | None] = []

                def spy(*args: Any, **kwargs: Any) -> Found:
                    spent.append(kwargs["work"] if "work" in kwargs else args[5] if len(args) > 5 else None)
                    return real(*args, **kwargs)
                setattr(here, "search", spy)
                try:
                    price(groups, lock)
                finally:
                    setattr(here, "search", real)
                assert spent and all(w is not None for w in spent) and len({id(w) for w in spent}) == 1, "every search of a price shares the one budget"
                work = spent[0]
                assert work is not None and work.left >= -len(spent), "and the call spends no more than it, a step a search past it"
    finally:
        globals()["PRICE_WORK"] = kept


def _selftest_work() -> None:
    """The searches of one price share a budget: it bounds the whole call, and a call that runs out is still a feasible funded set, said not to be exact."""
    rng = random.Random(31)
    crowded = [[move("g%d" % i, "buy", "g%d" % i, 1.0 + i % 7, 1e6 * (1 + i % 5), 1, frozenset({"c%d" % (i % 9)}), float(r)) for r in range(10)] for i in range(40)]
    lim = limits(20e6, 5)
    for nodes in (1, 7, 50, 400):
        work = Work(nodes)
        first = search(crowded, net_of, lim.caps, Vector(), work=work)
        left = work.left
        second = search(crowded, net_of, lim.caps, Vector(), work=work)
        assert not first.exact and left == -1, "a search that spends the budget stops there, and says so"
        assert not second.exact and second.picked is not None, "and a search after it gets nothing more"
    easy = [[move("e%d" % i, "buy", "e%d" % i, 1.0 + i, 1e6, 0, frozenset(), 1.0)] for i in range(3)]
    work = Work(10_000)
    assert search(easy, net_of, limits(2e6, 9).caps, Vector(), work=work).exact and 0 < work.left < 10_000, "a small search spends a few steps and finishes"
    kept = PRICE_WORK
    try:
        for case in range(12):
            groups, lock = _locked(rng, 1 + case % 3)
            full = price(groups, lock)
            seen = False
            for budget in (1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1024, 4096):
                globals()["PRICE_WORK"] = budget
                got = price(groups, lock)
                seen = seen or got.exact
                assert not got.exact or {k: dict(v) for k, v in got.readings.items()} == {k: dict(v) for k, v in full.readings.items()}, "a price that says it is exact is the price with all the work it needs"
            assert seen, "some budget is enough"
        for budget in (1, 30, 400):
            globals()["PRICE_WORK"] = budget
            for case in range(20):
                groups, lock = _locked(rng, 1 + case % 3)
                got = price(groups, lock)
                assert feasible(list(got.funded), lock, lock.slots) and all(x >= 0.0 for v in got.readings.values() for x in v.values()), "a price that ran out of work is still a feasible set and prices 0 or more"
                assert budget > 1 or not got.exact, "and one step of work is never enough to say it is"
        globals()["PRICE_WORK"] = 1
        assert not price(crowded, limits(20e6, 5)).exact, "the hard board of the node-cap test is never exact on one step"
    finally:
        globals()["PRICE_WORK"] = kept
    assert price(crowded, limits(20e6, 5)).funded and PRICE_WORK <= 1_000_000, "the default budget is bounded"


def _unit_solver() -> None:
    _selftest_resources()
    _selftest_solver()
    _selftest_ties()
    _selftest_base()


def _unit_total() -> None:
    _selftest_lp()
    _selftest_total()


def _unit_pricing() -> None:
    _selftest_pricing()


def _unit_laws() -> None:
    _selftest_pricing_laws()


def _unit_prices() -> None:
    _selftest_prices()
    _selftest_failure()
    _selftest_work()
    _selftest_budget()


def _selftest() -> None:
    selftest_units.dispatch(__file__, {"solver": _unit_solver, "report": _selftest_report, "total": _unit_total, "pricing": _unit_pricing, "laws": _unit_laws, "prices": _unit_prices})
    if "--unit" not in sys.argv:
        print("shadow self-test OK")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
        raise SystemExit(0)
