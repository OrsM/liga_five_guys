"""The standing grade of the availability belief (grading; informational: no decision, forecast number or decisions.json byte reads it, #167 S0).

The belief is the chance a player appears in a jornada that the forecast already holds (grade_cell.plays, read at the lock of its own jornada); the
outcome is whether he appeared (season_facts.appearances). The score is the Brier of one against the other, beside the base rate and the constant forecast
that says it, and the reliability of p in bins; over the season and over the last RECENT_JORNADAS jornadas scored.

Named rules, each tested:
  unit_is_the_cell_at_its_own_lock: a graded cell is a grade_cell of from_j == jornada (at_lock).
  unscored_is_counted_not_graded: a cell with no p, or of a jornada not done, is left out of every score and counted in unscored.
  absent_from_appearances_did_not_appear: in a done jornada a player not in the appearances did not appear.
  constant_baseline_is_base_rate_times_its_complement: the constant forecast of the base rate b scores b(1-b).
  bins_partition_the_scored: every scored cell is in exactly one bin; p of 1 is in the last."""
from __future__ import annotations

import math
import random
import sys
from bisect import bisect_right
from collections.abc import Collection, Iterable, Iterator, Sequence
from typing import Any, NamedTuple

import numpy as np
import numpy.typing as npt

from ffcore import current, loader, season_facts, state
from ffcore import observations as ob
from ffcore.clock import cut
from ffcore.records import GRADE_CELL_DTYPE, GradeCell, grade_cell_array, grade_cell_rows
from ffcore.store import RunRecords

__all__ = ["Bin", "Cells", "Grade", "Outcomes", "Scored", "Standing", "at_lock", "base_rate", "bins", "brier", "grade", "health", "in_contention", "line", "outcomes",
           "recent", "scored_cells", "standing"]

EDGES = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)
RECENT_JORNADAS = 3
MIN_JORNADAS = 3
CONTENTION = 0.05


class Scored(NamedTuple):
    """A graded cell: the jornada, the chance p the forecast gave the player, and whether he appeared."""
    jornada: int
    p: float
    appeared: bool


class Cells(NamedTuple):
    """The scored cells and how many cells could not be scored."""
    scored: tuple[Scored, ...]
    unscored: int


class Bin(NamedTuple):
    """The scored cells with p in [lo, hi) (the last bin closed): their n, mean p and share appeared; the last two None when empty."""
    lo: float
    hi: float
    n: int
    forecast: float | None
    rate: float | None


class Grade(NamedTuple):
    """The grade of scored cells: n, the jornadas they span, the base rate (share appeared), the Brier of p, the Brier of the constant forecast of the
    base rate (base_rate x (1 - base_rate)) and the bins."""
    n: int
    jornadas: int
    base_rate: float
    brier: float
    constant: float
    bins: tuple[Bin, ...]


def at_lock(cells: npt.NDArray[Any]) -> Iterator[GradeCell]:
    """The rows of a grade_cell array that stand at the lock of their own jornada (from_j == jornada), in order."""
    return grade_cell_rows(cells[cells["from_j"] == cells["jornada"]], 0)


def scored_cells(cells: Iterable[GradeCell], appeared: Collection[tuple[str, int]], done: Collection[int]) -> Cells:
    """The cells with a p and of a done jornada, each with whether (player, jornada) is in appeared; and the number of cells that cannot be scored
    (no p, or jornada not done)."""
    scored, unscored = [], 0
    for c in cells:
        if c.plays is None or c.jornada not in done:
            unscored += 1
        else:
            scored.append(Scored(c.jornada, c.plays, (c.player, c.jornada) in appeared))
    return Cells(tuple(scored), unscored)


def brier(scored: Sequence[Scored]) -> float:
    """The mean of (p - appeared)^2 over a non-empty scored."""
    return math.fsum((s.p - s.appeared) ** 2 for s in scored) / len(scored)


def base_rate(scored: Sequence[Scored]) -> float:
    """The share of a non-empty scored that appeared."""
    return sum(s.appeared for s in scored) / len(scored)


def bins(scored: Sequence[Scored], edges: Sequence[float] = EDGES) -> tuple[Bin, ...]:
    """The first Bin holds the cells of p == 0 exactly (lo == hi == 0); then one Bin per interval of edges [lo, hi) (the last closed) over the rest,
    so the bins partition the scored; a p outside [0, 1], or NaN, raises ValueError."""
    held: list[list[Scored]] = [[] for _ in range(len(edges))]
    for s in scored:
        if not 0.0 <= s.p <= 1.0:
            raise ValueError("p outside [0, 1]: %r" % s.p)
        held[0 if s.p == 0.0 else min(bisect_right(edges, s.p) - 1, len(edges) - 2) + 1].append(s)
    return tuple(Bin(lo, hi, len(h), math.fsum(s.p for s in h) / len(h) if h else None, base_rate(h) if h else None)
                 for lo, hi, h in zip((0.0, *edges), (0.0, *edges[1:]), held))


def grade(scored: Sequence[Scored]) -> Grade | None:
    """The Grade of scored, None when it is empty."""
    if not scored:
        return None
    b = base_rate(scored)
    return Grade(len(scored), len({s.jornada for s in scored}), b, brier(scored), b * (1.0 - b), bins(scored))


def recent(scored: Sequence[Scored], last: int = RECENT_JORNADAS) -> tuple[Scored, ...]:
    """The scored cells of the last `last` jornadas that have any."""
    keep = set(sorted({s.jornada for s in scored})[-last:])
    return tuple(s for s in scored if s.jornada in keep)


def in_contention(scored: Sequence[Scored]) -> tuple[Scored, ...]:
    """The scored cells with p >= CONTENTION: the players the forecast gives a real chance."""
    return tuple(s for s in scored if s.p >= CONTENTION)


class Standing(NamedTuple):
    """The grade over the whole season of the scored cells and over their last RECENT_JORNADAS jornadas; None when there is no cell."""
    season: Grade | None
    latest: Grade | None


def standing(scored: Sequence[Scored]) -> Standing:
    """The Standing of scored."""
    return Standing(grade(scored), grade(recent(scored)))


def line(everyone: Standing, contention: Standing, unscored: int) -> str:
    """The standing line: for all players' cells and for those in contention (p >= CONTENTION), the season's Brier with its n, jornadas, base rate and
    constant forecast and the last jornadas'; the reliability bins of all cells (mean p -> share appeared, n; p = 0 apart); the cells left unscored;
    "too few jornadas yet" under MIN_JORNADAS; no cell graded when there is none."""
    season = everyone.season
    if season is None:
        return "availability: no cell graded yet (%d without p or outcome)" % unscored

    def head(g: Grade | None) -> str:
        return "none" if g is None else "Brier %.3f over %d cells of %d jornada%s, base rate %.0f%% (constant forecast %.3f)" % (
            g.brier, g.n, g.jornadas, "" if g.jornadas == 1 else "s", 100 * g.base_rate, g.constant)

    def scope(label: str, s: Standing) -> str:
        return "%s: %s; last %d jornadas %s" % (label, head(s.season), RECENT_JORNADAS, head(s.latest))
    shown = ", ".join("%s %.2f->%.0f%% (n=%d)" % ("p=0" if b.lo == b.hi else "%.1f-%.1f" % (b.lo, b.hi), b.forecast, 100 * b.rate, b.n)
                      for b in season.bins if b.forecast is not None and b.rate is not None)
    thin = "; too few jornadas yet (%d needed)" % MIN_JORNADAS if season.jornadas < MIN_JORNADAS else ""
    return "availability: %s; %s; by p (mean p -> appeared): %s; %d unscored%s" % (
        scope("all players' cells", everyone), scope("in contention (p>=%s)" % CONTENTION, contention), shown, unscored, thin)


class Outcomes(NamedTuple):
    """What happened: who appeared, as (player, jornada), and the jornadas done."""
    appeared: frozenset[tuple[str, int]]
    done: frozenset[int]


def outcomes(world: state.World, identity: current.Identity) -> Outcomes:
    """The Outcomes of the world: season_facts.appearances and jornadas_done."""
    return Outcomes(frozenset((a.player, a.jornada) for a in season_facts.appearances(world, identity)),
                    frozenset(season_facts.jornadas_done(world)))


def health(records: RunRecords | None, obs: ob.Observations | None) -> str:
    """The standing line of the availability belief: the latest grade_cell records (odds.latest_grades, the run's or the newest published run's) against
    the appearances and jornadas done at the health cut (obs as parsed.read gives it, read here when None)."""
    import grading
    import odds
    from ffcore import parsed
    if obs is None:
        obs = parsed.read(parsed.paths_in())
    identity = loader.identity_in(obs)
    cells = odds.latest_grades(records) if records is not None else np.empty(0, dtype=GRADE_CELL_DTYPE)
    seen = state.sweep(obs, [cut()], lambda w: outcomes(w, identity), grading.OUTCOME_FOLDS)[0]
    got = scored_cells(at_lock(cells), seen.appeared, seen.done)
    return line(standing(got.scored), standing(in_contention(got.scored)), got.unscored)


def _selftest() -> None:
    rng = random.Random(167)

    def cell(player: str, j: int, p: float | None, from_j: int | None = None) -> GradeCell:
        return GradeCell(0, j if from_j is None else from_j, j, player, 1.0, p, 0)
    rows = [cell("p%d" % i, 1 + i % 6, rng.random()) for i in range(300)]
    appeared = {(c.player, c.jornada) for c in rows if rng.random() < 0.6}
    got = scored_cells(rows, appeared, set(range(1, 7)))
    assert len(got.scored) == 300 and got.unscored == 0
    shuffled = list(got.scored)
    rng.shuffle(shuffled)
    assert brier(shuffled) == brier(got.scored) and grade(shuffled) == grade(got.scored), "order_of_rows_is_irrelevant"

    perfect = tuple(Scored(1 + i % 4, float(i % 3 == 0), i % 3 == 0) for i in range(60))
    assert brier(perfect) == 0.0, "a_perfect_forecast_scores_zero"
    worst = tuple(Scored(1, float(i % 2), i % 2 == 0) for i in range(10))
    assert brier(worst) == 1.0
    for _ in range(20):
        sample = [Scored(1 + i % 5, 0.0, rng.random() < rng.random()) for i in range(rng.randrange(1, 80))]
        b = base_rate(sample)
        flat = [s._replace(p=b) for s in sample]
        assert abs(brier(flat) - b * (1 - b)) < 1e-12 and abs(grade(sample).constant - b * (1 - b)) < 1e-12, "constant_baseline_is_b_times_one_minus_b"  # type: ignore[union-attr]
    for edges in (EDGES, (0.0, 0.5, 1.0), (0.0, 0.1, 0.3, 0.9, 1.0)):
        sample = [Scored(1, p, rng.random() < p) for p in [0.0, 1.0, *edges, *(rng.random() for _ in range(200))]]
        made = bins(sample, edges)
        assert len(made) == len(edges) and sum(b.n for b in made) == len(sample), "bins_partition_the_scored"
        assert made[0].n == sum(s.p == 0.0 for s in sample) and made[0].rate == base_rate([s for s in sample if s.p == 0.0]), "p == 0 is a bin of its own"
        assert all((b.n == 0) == (b.forecast is None and b.rate is None) for b in made)
        assert all(b.lo <= b.forecast <= b.hi for b in made if b.forecast is not None), "a bin holds the p of its interval"  # type: ignore[operator]
        assert made[-1].n >= 2 and made[0].n >= 1 and made[1].lo == 0.0 and made[1].hi == edges[1], "p of 1 is in the last bin, p of 0 in the first"
    for bad in (-0.1, 1.1, math.nan):
        try:
            bins([Scored(1, 0.5, True), Scored(1, bad, True)])
        except ValueError:
            continue
        raise AssertionError("a p outside [0, 1] or NaN is refused: %r" % bad)

    mixed = [cell("a", 2, 0.5), cell("b", 2, None), cell("c", 9, 0.5), cell("e", 2, 0.8)]
    got = scored_cells(mixed, {("a", 2)}, {2, 3})
    assert got == Cells((Scored(2, 0.5, True), Scored(2, 0.8, False)), 2), "no_p_and_not_done_are_counted_never_scored"
    assert scored_cells(mixed, {("a", 2)}, set()).scored == () and scored_cells(mixed, {("a", 2)}, set()).unscored == 4
    ahead = grade_cell_array([cell("a", 2, 0.5), cell("a", 3, 0.6, from_j=2), cell("a", 3, 0.7), cell("b", 2, None)])
    assert [(c.player, c.jornada, c.plays) for c in at_lock(ahead)] == [("a", 2, 0.5), ("a", 3, 0.7), ("b", 2, None)], "a cell of an earlier lock is not the unit"

    many = tuple(Scored(j, 0.5, j % 2 == 0) for j in range(1, 9))
    assert {s.jornada for s in recent(many)} == {6, 7, 8} and set(recent(many)) <= set(many) and recent((), 3) == ()
    assert {s.jornada for s in recent(many, 20)} == set(range(1, 9)), "a window larger than the season is the season"

    assert grade(()) is None and standing(()) == Standing(None, None) and in_contention(()) == ()
    assert "no cell graded yet" in line(standing(()), standing(()), 4) and "4 without" in line(standing(()), standing(()), 4)
    season_cells = tuple(Scored(1 + i % 8, p, rng.random() < p) for i in range(400) for p in [0.0 if i % 3 == 0 else rng.random()])
    wide = standing(season_cells)
    cont = standing(in_contention(season_cells))
    assert wide.season is not None and cont.season is not None and all(s.p >= CONTENTION for s in in_contention(season_cells))
    assert set(in_contention(season_cells)) <= set(season_cells) and cont.season.n < wide.season.n and cont.season.base_rate > wide.season.base_rate, "contention drops the p of 0"
    said = line(wide, cont, 3)
    assert "all players' cells: Brier %.3f" % wide.season.brier in said and "in contention (p>=0.05): Brier %.3f" % cont.season.brier in said
    assert "p=0 0.00->" in said and "3 unscored" in said and "too few" not in said and said.count("constant forecast") == 4
    few = standing(season_cells[:2])
    assert "too few jornadas yet (%d needed)" % MIN_JORNADAS in line(few, few, 0) and "last 3 jornadas none" in line(Standing(wide.season, None), cont, 0)

    import grading
    from ffcore import season_facts as sf
    world_obs = sf.scratch()
    ids = current.Identity(ff=sf.SCRATCH_IDENTITY_FF, app={})
    end = state.world_at(world_obs, "2026-08-30T1000Z")
    seen = outcomes(end, ids)
    assert seen == outcomes(state.world_at(world_obs, "2026-08-30T1000Z", grading.OUTCOME_FOLDS), ids) and seen.appeared and seen.done, "the outcome folds are enough"
    players = sorted({p for p, _ in seen.appeared} | {"idz"})
    every = grade_cell_array([cell(p, j, 0.5) for p in players for j in sorted(seen.done)])
    assert any(x[1] in seen.done for x in seen.appeared), "the world has appearances in a done jornada"
    got = scored_cells(at_lock(every), seen.appeared, seen.done)
    assert got.unscored == 0 and len(got.scored) == len(players) * len(seen.done)
    assert {(p, s.jornada) for p, s in zip((p for p in players for _ in seen.done), got.scored) if s.appeared} == {a for a in seen.appeared if a[1] in seen.done}, \
        "every appeared (player, jornada) with a cell is scored appeared, and no other is"
    print("availgrade self-test OK")


if __name__ == "__main__" and "--selftest" in sys.argv:
    _selftest()
