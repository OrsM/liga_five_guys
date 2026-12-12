"""Selftest fixtures shared by the suites of the decision modules: the random forecast a squad is judged over and the oracle of the points a squad scores over a window."""
from __future__ import annotations

import random
from collections.abc import Iterable, Mapping

import eleven
import valuation

__all__ = ["random_cells", "total_points"]


def random_cells(rng: random.Random, players: Iterable[str], jornadas: Iterable[int], pick: Iterable[float]) -> dict[int, dict[str, float]]:
    """The forecast of each of `jornadas` for each of `players`: a value drawn from `pick` for each."""
    return {j: {k: rng.choice(list(pick)) for k in players} for j in jornadas}


def total_points(squad: frozenset[str], pos: Mapping[str, str], cells: valuation.Cells, window: Iterable[int]) -> float | None:
    """The points of the best eleven of `squad` summed over `window` (eleven.best_total of each jornada); None when some jornada has no legal eleven."""
    seen = [eleven.best_total(squad, pos, cells[j]) for j in window]
    return None if None in seen else sum(x for x in seen if x is not None)
