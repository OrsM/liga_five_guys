"""The cash-loss measure (#156 U1, shared with #165): the points a club is expected to lose to a cash shortfall at a lock, as a function of the cash the lock
holds. A decision concept that only WRAPS the existing procedures and prices no cover of its own: the cover of a set of bids won is approach.cover_cost
(recourse.recourse with every sale made), the expectation over the sets won is cashaudit.expected_loss (valuation.won_sets). Log-only: nothing here decides.

`cash_loss` gives a `CashLoss`: for each lock the function L(c), the expected cover cost when the lock holds `c` before the bids that close ahead of it are
won. Selectors: `at(lock, c)` = L(c), `slope(lock, c)` = -dL/dc as a central finite difference over `STEP` (points per euro, never below 0), `p_short(lock, c)`
the chance the bids won leave the lock below 0. Each lock is read alone: a later lock's loss given an earlier cover is read at the cash that lock holds,
never summed with the earlier one, so the losses of two locks do not add."""
from __future__ import annotations

import random
import sys
from collections.abc import Mapping
from typing import NamedTuple

import valuation
from approach import Club, Rounds, cover_cost, won_club
from cashaudit import AUDIT_STEPS, expected_loss
from inflow import Inflow

__all__ = ["STEP", "Bid", "CashLoss", "cash_loss"]

STEP = 1e6


class Bid(NamedTuple):
    """A bid that may be won: its `chance`, the `amount` paid if won and the player's worth `value`."""
    chance: float
    amount: float
    value: float


class CashLoss:
    """The expected points lost to cash below 0 at each lock of `locks` (lock -> the keys of `bids` that close before it), given the `club` (its cash and its
    credit counted as the lock's own cash `c`, the club with that much at the lock before any bid), the `rounds` it is valued over, the `rate` of money
    and the cover's search `budget`. Pure; each (cash, set won) is covered once."""

    def __init__(self, club: Club, rounds: Rounds, rate: float, bids: Mapping[str, Bid], locks: Mapping[str, frozenset[str]], budget: int | None = AUDIT_STEPS):
        self.club, self.rounds, self.rate, self.bids, self.locks, self.budget = club, rounds, rate, bids, locks, budget
        self.memo: dict[tuple[float, frozenset[str]], float] = {}

    def held(self, lock: str, c: float) -> tuple[Club, dict[str, float], Mapping[str, Bid]]:
        """The club whose lock holds `c`, the chances of the bids that close before `lock` and those bids."""
        here = {k: self.bids[k] for k in sorted(self.locks[lock])}
        return self.club._replace(cash=c - self.club.inflow.expected), {k: b.chance for k, b in here.items()}, here

    def won_at(self, club: Club, here: Mapping[str, Bid], won: frozenset[str]) -> Club:
        """The club of `club` that has won the bids `won` of `here`."""
        return won_club(club, {k: (here[k].amount, here[k].value) for k in won})

    def at(self, lock: str, c: float) -> float:
        """The points expected lost at `lock` holding `c` (euros): the expected cover cost over the sets won of the bids closing before it. 0 when `c` is 0
        or more and no bid closes before it; nonincreasing in `c`."""
        club, chances, here = self.held(lock, c)

        def cover(won: frozenset[str]) -> float:
            if (c, won) not in self.memo:
                self.memo[c, won] = cover_cost(self.won_at(club, here, won), self.rounds, self.rate, self.budget)
            return self.memo[c, won]
        return expected_loss(chances, cover)

    def slope(self, lock: str, c: float, step: float = STEP) -> float:
        """-dL/dc at `c`: the points the next euro at `lock` saves, the difference of `at` over `step` either side of `c`, 0 or more."""
        return max(0.0, (self.at(lock, c - step) - self.at(lock, c + step)) / (2 * step))

    def p_short(self, lock: str, c: float) -> float:
        """The chance the bids closing before `lock` that are won leave it below 0 (so the cover sells): the expected indicator over the same sets won."""
        club, chances, here = self.held(lock, c)
        return expected_loss(chances, lambda won: float(self.won_at(club, here, won).lock_cash() < 0))


def cash_loss(club: Club, rounds: Rounds, rate: float, bids: Mapping[str, Bid], locks: Mapping[str, frozenset[str]], budget: int | None = AUDIT_STEPS) -> CashLoss:
    """The CashLoss of `club` over `rounds` at `rate`: the bids (key -> Bid) that may be won and for each lock of `locks` the keys of those closing before
    it. The one constructor; it calls no pricing of its own (see the module docstring)."""
    return CashLoss(club, rounds, rate, bids, {k: frozenset(v) for k, v in locks.items()}, budget)


def _club(rng: random.Random) -> tuple[Club, Rounds, dict[str, Bid], dict[str, frozenset[str]]]:
    own = {"m%02d" % i: p for i, p in enumerate(["POR"] * 2 + ["DEF"] * 5 + ["MED"] * 5 + ["DEL"] * 3)}
    jornadas = tuple(range(1, rng.randint(2, 4)))
    cells = {j: {k: rng.choice([0.0, 1.0, 2.0, 3.0, 5.0]) * 2 for k in own} for j in jornadas}
    window = valuation.Window(jornadas)
    worth = {k: rng.choice([2e6, 4e6, 6e6, 9e6]) for k in own}
    offers = {k: worth[k] * rng.choice([0.95, 1.0]) for k in rng.sample(sorted(own), rng.randint(0, 5))}
    credit = rng.choice([0.0, 1e6, 3e6])
    club = Club(frozenset(own), own, worth, offers, 0.0, 5e6 * len(own), inflow=Inflow(credit, credit / 2, None, ()))
    bids = {"b%d" % i: Bid(rng.choice([0.2, 0.5, 0.9, 1.0]), rng.uniform(1e6, 2.4e7), rng.uniform(1e6, 1e7)) for i in range(rng.randint(0, 3))}
    names = sorted(bids)
    locks = {"early": frozenset(names[:1]), "late": frozenset(names)}
    return club, Rounds(cells, window, window), bids, locks


def _scaled(club: Club, rounds: Rounds, bids: Mapping[str, Bid], k: float) -> tuple[Club, Mapping[str, Bid]]:
    i = club.inflow
    return (club._replace(worth={p: k * v for p, v in club.worth.items()}, offers={p: k * v for p, v in club.offers.items()}, cash=k * club.cash,
                          team_value=k * club.team_value, inflow=Inflow(k * i.expected, k * i.low, i.at, i.jornadas, k * i.sd)),
            {p: Bid(b.chance, k * b.amount, k * b.value) for p, b in bids.items()})


def _oracle(club: Club, rounds: Rounds, rate: float, bids: Mapping[str, Bid], closing: frozenset[str], c: float) -> float:
    """The expected cover cost at a lock holding `c` by its definition: every subset of the `closing` bids, weighted by the chance it is exactly the set won."""
    keys = sorted(closing)
    base = club._replace(cash=c - club.inflow.expected)
    total = 0.0
    for mask in range(1 << len(keys)):
        won = [k for i, k in enumerate(keys) if mask >> i & 1]
        p = 1.0
        for i, k in enumerate(keys):
            p *= bids[k].chance if mask >> i & 1 else 1.0 - bids[k].chance
        if p > 0.0:
            total += p * cover_cost(won_club(base, {k: (bids[k].amount, bids[k].value) for k in won}), rounds, rate, AUDIT_STEPS)
    return total


def _selftest_locks() -> None:
    """Locks are read by their own bid sets, and a bid won for certain counts while one never won does not."""
    rng = random.Random(7)
    seen = 0
    while seen < 5:
        club, rounds, _, _ = _club(rng)
        sure, never, late = Bid(1.0, 2.4e7, 5e6), Bid(0.0, 2.4e7, 5e6), Bid(1.0, 2.4e7, 5e6)
        bids = {"a": sure, "b": never, "c": late}
        locks = {"early": frozenset({"a", "b"}), "late": frozenset({"a", "b", "c"}), "none": frozenset()}
        loss = cash_loss(club, rounds, 0.03, bids, locks)
        c = 2.5e7
        only = cover_cost(won_club(club._replace(cash=c - club.inflow.expected), {"a": (sure.amount, sure.value)}), rounds, 0.03, AUDIT_STEPS)
        assert abs(loss.at("early", c) - only) < 1e-9, "the bid won for certain is covered and the bid never won is not"
        assert loss.at("none", c) == 0.0 and loss.p_short("none", c) == 0.0, "a lock no bid closes before has no loss at cash 0 or more"
        both = _oracle(club, rounds, 0.03, bids, locks["late"], c)
        assert abs(loss.at("late", c) - both) < 1e-9
        if both > only + 1e-9:
            seen += 1
            assert loss.p_short("early", c) == 0.0 and loss.p_short("late", c) == 1.0, "one certain 24M bid leaves the lock whole, two leave it short"
            assert loss.at("early", c) != loss.at("late", c), "locks with different bids lose differently"
    falling = loss
    falling.at = lambda lock, c: c  # type: ignore[method-assign]
    assert falling.slope("late", 0.0) == 0.0, "a measure that rose with cash would still never report a negative slope"


def _selftest() -> None:
    rng = random.Random(156)
    shorts = nonzero = 0
    for _ in range(14):
        club, rounds, bids, locks = _club(rng)
        rate = rng.choice([0.0, 0.03])
        loss = cash_loss(club, rounds, rate, bids, locks)
        cs = sorted(rng.uniform(-3e7, 3e7) for _ in range(4))
        for lock in locks:
            seen = [loss.at(lock, c) for c in cs]
            assert all(a >= b - 1e-9 for a, b in zip(seen, seen[1:])), "the loss never rises with the cash at the lock"
            assert all(x >= -1e-9 for x in seen) and all(0.0 <= loss.p_short(lock, c) <= 1.0 + 1e-9 for c in cs)
            assert all(loss.slope(lock, c) >= 0.0 for c in cs), "a euro never costs points"
            c = cs[0]
            assert abs(loss.slope(lock, c) - max(0.0, (loss.at(lock, c - STEP) - loss.at(lock, c + STEP)) / (2 * STEP))) < 1e-15, "the slope is the finite difference of `at`"
            assert abs(loss.at(lock, c) - _oracle(club, rounds, rate, bids, locks[lock], c)) < 1e-9, \
                "one expectation and one cover: the sets won of the bids closing before the lock, each priced by approach.cover_cost of the club that has won it"
            nonzero += loss.at(lock, c) > 0
            shorts += loss.p_short(lock, c) > 0
        flat = cash_loss(club, rounds, rate, {}, {"x": frozenset()})
        for c in cs:
            assert flat.at("x", c) == cover_cost(club._replace(cash=c - club.inflow.expected), rounds, rate, AUDIT_STEPS), "no bid: the base plan's cover cost, the one cover_cost"
            assert (c < 0) or flat.at("x", c) == 0.0, "cash at the lock 0 or more and no bid: nothing lost"
            assert flat.p_short("x", c) == float(c < 0)
        reverse = cash_loss(club, rounds, rate, dict(reversed(list(bids.items()))), {k: frozenset(reversed(sorted(v))) for k, v in locks.items()})
        assert all(abs(reverse.at(lock, cs[1]) - loss.at(lock, cs[1])) < 1e-9 for lock in locks), "a fact of the set of bids, in any order"
        scale = rng.choice([0.5, 2.0, 3.0])
        big, big_bids = _scaled(club, rounds, bids, scale)
        scaled = cash_loss(big, rounds, rate / scale, big_bids, locks)
        for lock in locks:
            for c in cs:
                assert abs(scaled.at(lock, scale * c) - loss.at(lock, c)) < 1e-6, "euros in other units: the same points"
    assert nonzero >= 8 and shorts >= 8, "the cases lose points: %d %d" % (nonzero, shorts)
    _selftest_locks()
    print("cashloss self-test OK")


if __name__ == "__main__" and "--selftest" in sys.argv:
    _selftest()
