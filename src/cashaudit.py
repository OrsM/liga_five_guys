"""The cash audit: the one place a set of bids is made jointly cash-funded. Each bid's plan is funded alone against the full cash (approach.approach); the audit
prices the covering sales of the set won together (approach.cover_cost: approach.recourse over the whole squad, every sale made) and keeps the advised bids of the
greatest joint net (`audit_cash`, `cash_audit`). A decision concept; the board only reads it."""
from __future__ import annotations

import random
import sys
from collections.abc import Callable, Mapping, Sequence
from itertools import combinations
from typing import NamedTuple

import decision
import valuation
from approach import Club, Rounds, cover_cost, won_club

__all__ = ["AUDIT_STEPS", "AUDIT_EPS", "Held", "Audit", "expected_loss", "audit_cash", "lost_of", "cash_audit"]


AUDIT_STEPS = 2000
AUDIT_EPS = 1e-9


class Held(NamedTuple):
    """A bid the cash audit weighs: the player `key`, the `amount` it is held at (the advised bid, or the bid placed as its move leaves it), `win` its
    chance, `net` its funded net bought alone, `window` the jornadas it adds points over, `value` the player's worth, `placed` whether the bid is on the account, `close` its auction's close."""
    key: str
    amount: float
    win: float
    net: float
    window: tuple[int, ...]
    value: float
    placed: bool
    close: str | None


class Audit(NamedTuple):
    """What the cash audit of one set of bids makes: the bids `kept`, the advised bids `dropped`, the joint net J* of the set held (`j_with`) and of the kept
    (`j_without` the dropped, never less) and `rivals` the kept bids that already need sales on their own (cash_audit's)."""
    kept: tuple[Held, ...]
    dropped: tuple[Held, ...]
    j_with: float
    j_without: float
    rivals: tuple[str, ...] = ()


def expected_loss(chances: Mapping[str, float], lost: Callable[[frozenset[str]], float]) -> float:
    """The expectation of `lost` (the points a set won costs) over the sets of the bids `chances` (player -> chance it is won) can be won (valuation.won_sets,
    the one expectation over won sets): the loss of the empty set when no bid is held, the cover cost of the base plan."""
    return sum(p * lost(won) for p, won in valuation.won_sets(chances))


def audit_cash(held: Sequence[Held], lost: Callable[[frozenset[str]], float]) -> Audit:
    """The cash audit of a set of bids `held` (the one place the advised set is made jointly cash-funded: each plan is funded alone against the full
    cash). With L = `lost` the points a set won costs (the cover of the club that has won it, approach.cover_cost, less the points it adds), the joint net
    of a set S is the order-free J*(S) = sum of the nets alone - [E L - L(none) - sum of w_i (L({i}) - L(none))], a fact of S alone (not of the chain's
    order, so never stale once a bid is dropped), E the exact expectation over the sets won (valuation.won_sets, at most 2^JOINT_MAX, so `held` is at most
    JOINT_MAX bids). The keep-set of the advised bids (never a placed one) with the greatest J* is kept, the whole set unless another is better by more
    than AUDIT_EPS (then the larger, then by key): J*(kept) >= J*(held), the same in any order of `held`."""
    ordered = sorted(held, key=lambda h: h.key)
    base = lost(frozenset())

    def joint(kept: Sequence[Held]) -> float:
        return sum(h.net for h in kept) - (expected_loss({h.key: h.win for h in kept}, lost) - base - sum(h.win * (lost(frozenset({h.key})) - base) for h in kept))
    advised = [h for h in ordered if not h.placed]
    best, best_j = ordered, joint(ordered)
    j_all = best_j
    for size in range(len(advised) - 1, -1, -1):
        for keep in combinations(advised, size):
            kept = [h for h in ordered if h.placed or h in keep]
            if (j := joint(kept)) > best_j + AUDIT_EPS:
                best, best_j = kept, j
    return Audit(tuple(best), tuple(h for h in ordered if h not in best), j_all, best_j)


def lost_of(squad: frozenset[str], pos: dict[str, str], cells: valuation.Cells, by_key: dict[str, Held], cover: Callable[[frozenset[str]], float]) -> Callable[[frozenset[str]], float]:
    """The L of audit_cash over the bids `by_key`: the `cover` of a set won less the points it adds to the squad, each bid's gain given the ones before it in key
    order (valuation.expected_gain over its window), so it is a fact of the set whatever order the chain chose."""
    gains = valuation.Memo()
    return lambda won: cover(won) - sum(valuation.expected_gain(squad, k, dict.fromkeys(sorted(won)[:i], 1.0), by_key[k].window, pos, cells, gains) for i, k in enumerate(sorted(won)))


def cash_audit(inp: decision.Inputs, club: Club, rate: float, held: Sequence[Held], memo: dict[frozenset[str], float]) -> dict[str, Audit]:
    """The advised bids of `held` (at most JOINT_MAX, see buy_lines) the lock cash does not carry with the others, each with its Audit. For every lock
    ahead the bids that close before it are a set to audit (each distinct set once, the smaller first; a bid dropped at one lock is not held at the next):
    one with two or more bids, one of them advised, whose cash at the lock with all won is below 0 is audited (audit_cash). `memo` remembers the cover
    cost of each set won across calls (each set priced once, at most AUDIT_STEPS steps beyond its first cover: approach.cover_cost)."""
    pos, cells = decision.cells_of(inp)
    window = decision.window_of(decision.lock_times(inp), cells, None)
    rounds = Rounds(cells, window, window)
    squad = decision.squad_of(inp)
    by_key = {h.key: h for h in held}

    def cover(won: frozenset[str]) -> float:
        if won not in memo:
            memo[won] = cover_cost(won_club(club, {k: (by_key[k].amount, by_key[k].value) for k in won}), rounds, rate, AUDIT_STEPS)
        return memo[won]

    lost = lost_of(squad, pos, cells, by_key, cover)
    kept = list(held)
    seen: set[frozenset[str]] = set()
    out: dict[str, Audit] = {}
    for lock in sorted(decision.deadline_times(inp).values()):
        before = [h for h in kept if h.close is None or h.close < lock]
        names = frozenset(h.key for h in before)
        if names in seen or len(before) < 2 or all(h.placed for h in before) or club.lock_cash(bid=sum(h.amount for h in before)) >= 0:
            seen.add(names)
            continue
        got = audit_cash(before, lost)
        got = got._replace(rivals=tuple(h.key for h in got.kept if cover(frozenset({h.key})) - cover(frozenset()) > 1e-6))
        out |= dict.fromkeys((h.key for h in got.dropped), got)
        gone = {h.key for h in got.dropped}
        kept = [h for h in kept if h.key not in gone]
        seen.add(names)
    return out


def _held(rng: random.Random, n: int, placed: int = 0) -> list[Held]:
    return [Held("K%d" % i, rng.uniform(1e6, 2e7), rng.choice([0.2, 0.5, 0.9, 1.0]), rng.uniform(0.6, 9.0), (), 1e7, i < placed, None) for i in range(n)]


def _selftest_cash_audit() -> None:
    rng = random.Random(31)
    drops = 0
    for case in range(120):
        held = _held(rng, rng.randint(2, 7), rng.randint(0, 2))
        by = {h.key: h for h in held}
        short = rng.choice([0.0, 3.0e-7, 1.5e-6])
        points = {h.key: rng.uniform(0.0, 4.0) for h in held}

        def lost(won: frozenset[str], by: dict[str, Held] = by, short: float = short, points: dict[str, float] = points) -> float:
            return (sum(by[k].amount for k in won) * short) ** 2 - sum(points[k] for k in won) * (1 + len(won) % 2)

        def star(keep: Sequence[Held], lost: Callable[[frozenset[str]], float] = lost) -> float:
            """J* of a set by its definition, over every mask of the bids won."""
            ev = 0.0
            for mask in range(1 << len(keep)):
                p, won = 1.0, set()
                for i, h in enumerate(keep):
                    p *= h.win if mask >> i & 1 else 1.0 - h.win
                    if mask >> i & 1:
                        won.add(h.key)
                ev += p * lost(frozenset(won))
            return sum(h.net for h in keep) - ev + lost(frozenset()) + sum(h.win * (lost(frozenset({h.key})) - lost(frozenset())) for h in keep)
        assert expected_loss({}, lost) == lost(frozenset()), "no bid held: the loss of the empty set, the base plan's"
        wins = {h.key: h.win for h in held}
        assert abs(expected_loss(wins, lost) - expected_loss(dict(reversed(wins.items())), lost)) < 1e-9, "the expected loss is a fact of the set of bids, in any order"
        got = audit_cash(held, lost)
        assert {h.key for h in got.kept} | {h.key for h in got.dropped} == set(by) and not {h.key for h in got.kept} & {h.key for h in got.dropped}, "kept and dropped are the set held"
        assert all(h.key in {x.key for x in got.kept} for h in held if h.placed), "a placed bid is never dropped"
        assert abs(got.j_with - star(held)) < 1e-6 and abs(got.j_without - star(list(got.kept))) < 1e-6, "J* is the definition's, of the set held and of the kept"
        assert got.j_without >= got.j_with - 1e-9, "the joint net of the kept is never less than of the set held"
        advised = [h for h in held if not h.placed]
        every = [star([h for h in held if h.placed or h in keep]) for size in range(len(advised) + 1) for keep in combinations(advised, size)]
        assert abs(got.j_without - max(every)) < 1e-6, "the keep-set kept has the greatest J* of every keep-set of the advised bids"
        if short == 0.0 and not any(points.values()):
            assert not got.dropped and abs(got.j_with - sum(h.net for h in held)) < 1e-9, "nothing lost: the set is whole and its joint net is the sum of the nets"
        shuffled = held[:]
        rng.shuffle(shuffled)
        again = audit_cash(shuffled, lost)
        assert sorted(h.key for h in again.kept) == sorted(h.key for h in got.kept) and abs(again.j_without - got.j_without) < 1e-9, "the order of the bids held does not matter"
        scaled = audit_cash([h._replace(net=3 * h.net) for h in held], lambda won: 3 * lost(won))
        assert sorted(h.key for h in scaled.kept) == sorted(h.key for h in got.kept) and abs(scaled.j_without - 3 * got.j_without) < 1e-6, "points in other units: the same bids are kept"
        counted: set[frozenset[str]] = set()

        def counting(won: frozenset[str], lost: Callable[[frozenset[str]], float] = lost) -> float:
            counted.add(won)
            return lost(won)
        audit_cash(held, counting)
        assert len(counted) <= 2 ** len(held), "each set won is priced at most once: at most 2^bids covers"
        drops += len(got.dropped)
    assert drops >= 20, "a bid was dropped where covering the bids together costs more than it adds"
    five = _held(rng, 5)
    chances = [p for p, _ in valuation.won_sets({h.key: h.win for h in five})]
    assert abs(sum(chances) - 1.0) < 1e-9, "the sets won have chances that add to 1"


def _selftest() -> None:
    _selftest_cash_audit()
    print("cashaudit self-test OK")


if __name__ == "__main__" and "--selftest" in sys.argv:
    _selftest()
