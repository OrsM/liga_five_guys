"""The offer model (decision): what an offer on a listed player of yours is, in one place. An OfferModel is `ratios` the offers over value seen,
ascending (none: the prior) and `exists` the chance a player listed when a close comes has an offer on it. Constructors: prior_model (today's constants),
from_world (the ratios of a World, the existence a fitted read gives), with_exists. Selectors, the readers' only door: observed, seen, mean, spread, low, top,
price, prices, sample, draw, percentile, tail, existence_of. At the prior each is what the readers spelled before the model existed (the constants of SALE_ESTIMATE, SALE_SD and the existence). ASSUMED is the existence a caller with no close left to wait through assumes of a player it may sell (an offer is there: the neutral element of the
chance, not the model's `exists`), the one place that says it. low(prior_model()) is the margin approach.funded keeps on money still to come: the prior's constant, not
the sd of the day's ratios, so a lock's cash does not move with the sample seen (reading the seen one is a change of decisions). A model with no ratios seen (observed False) is read two ways: mean, spread, low, sample, draw and tail fall back to the normal prior of
SALE_ESTIMATE and SALE_SD (a chance or a draw needs a distribution), while percentile and top are None (there is no empirical distribution to place
a ratio in or to take a top of). This module imports no hurdle or worth, so those may read it."""
from __future__ import annotations

import ast
import bisect
import math
import random
import statistics
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from statistics import NormalDist
from typing import Any, NamedTuple

from ffcore import current, state
from ffcore.fitted import Read
from ffcore.pricing import drifted
from ffcore.rules import EXISTS, PRIORS, SALE_ESTIMATE, SALE_SD, Name

SPREAD = 100
ASSUMED = 1.0


class OfferModel(NamedTuple):
    """The offers over value seen, ascending (`ratios`; none is the prior), and `exists` the chance a player listed when a close comes has one."""
    ratios: tuple[float, ...]
    exists: float


def prior_model() -> OfferModel:
    """The model before any offer is seen: no ratios, existence the prior's."""
    return OfferModel((), PRIORS[EXISTS].value)


def from_world(world: state.World, fitted: Mapping[Name, Read]) -> OfferModel:
    """The model at the cut of the world: the ratios of the market offers it has seen (current.offer_ratios), sorted, the existence `fitted` reads for rules.EXISTS.
    A function of the world and the read alone; no ratio seen is prior_model's ratios."""
    return OfferModel(tuple(sorted(x.ratio for x in current.offer_ratios(world))), fitted[EXISTS].value)


def from_ratios(ratios: Iterable[float], exists: float = PRIORS[EXISTS].value) -> OfferModel:
    """The model of the offer over value `ratios` (one per offer, any order), sorted, with existence `exists` (the prior's by default)."""
    return OfferModel(tuple(sorted(ratios)), exists)


def with_exists(m: OfferModel, exists: float) -> OfferModel:
    """The model m with existence `exists`."""
    return m._replace(exists=exists)


def _normal(n: int) -> tuple[float, ...]:
    return tuple(NormalDist(SALE_ESTIMATE, SALE_SD).inv_cdf((i + 0.5) / n) for i in range(n))


def observed(m: OfferModel) -> bool:
    """Whether any offer has been seen (ratios not empty): what separates the empirical model from the prior."""
    return bool(m.ratios)


def seen(m: OfferModel) -> int:
    """How many offers the model has seen: the length of its ratios, 0 for the prior."""
    return len(m.ratios)


def mean(m: OfferModel) -> float:
    """The expected offer over value: the mean of the ratios seen, SALE_ESTIMATE when none."""
    return statistics.fmean(m.ratios) if m.ratios else SALE_ESTIMATE


def spread(m: OfferModel) -> float:
    """The standard deviation of the offer over value: that of the ratios seen, SALE_SD when none. 0 or more."""
    return statistics.pstdev(m.ratios) if m.ratios else SALE_SD


def low(m: OfferModel) -> float:
    """One standard deviation below the mean offer's ratio of the value it is read at: 1 - spread(m) (1 - SALE_SD at the prior), the margin a cover keeps."""
    return 1 - spread(m)


def top(m: OfferModel) -> float | None:
    """The top offer over value: the highest ratio seen; None when none (the prior has no top)."""
    return m.ratios[-1] if m.ratios else None


def price(ratio: float, value: float, drift: float, night: int) -> float:
    """The offer of `ratio` over the value of a player worth `value` tonight whose value changes by `drift` (a fraction) a night, `night` nights from now
    (pricing.drifted): the one place an offer is priced, whatever the model (a model gives ratios, not prices). Nondecreasing in ratio and value, scale-invariant in value."""
    return ratio * drifted(value, drift, night)


def prices(ratios: Sequence[float], value: float, drift: float, night: int) -> tuple[float, ...]:
    """The offers (price) of each of `ratios` (ascending) at that night: ascending."""
    return tuple(price(r, value, drift, night) for r in ratios)


def sample(m: OfferModel, n: int = SPREAD) -> tuple[float, ...]:
    """The ratios a player's offer is drawn from, iid, ascending: the ratios seen thinned to `n` evenly spaced ones when more than n, the quantiles of
    a normal of mean SALE_ESTIMATE and spread SALE_SD when none (n = SPREAD)."""
    if not m.ratios:
        return _normal(n)
    return m.ratios if len(m.ratios) <= n else tuple(m.ratios[int((i + 0.5) * len(m.ratios) / n)] for i in range(n))


def draw(m: OfferModel, rng: random.Random) -> float | None:
    """One night's offer over value from `rng`: a ratio of sample(m) (one draw of rng.randrange), None with probability 1 - exists (one draw of rng.random)."""
    ratios = sample(m)
    ratio = ratios[rng.randrange(len(ratios))]
    return ratio if rng.random() < m.exists else None


def percentile(m: OfferModel, ratio: float) -> float | None:
    """The share of the ratios seen at or below `ratio`: in [0, 1], nondecreasing in ratio, 0 below every ratio and 1 at or above the highest. None when none."""
    if not m.ratios:
        return None
    return bisect.bisect_right(m.ratios, ratio) / len(m.ratios)


def tail(m: OfferModel, t: float) -> float:
    """The chance a player listed when a close comes has an offer of at least t times his value: exists times the share of sample(m) at or above t. In [0, exists],
    nonincreasing in t."""
    ratios = m.ratios or sample(m)
    return m.exists * ((len(ratios) - bisect.bisect_left(ratios, t)) / len(ratios))


def existence_of(m: OfferModel, listable: bool) -> float:
    """The chance a player has an offer at the close: exists when `listable` (in the squad and listed or relisted before the close), 0 when not. In [0, 1]."""
    return m.exists if listable else 0.0


def _models(rng: random.Random, count: int) -> list[OfferModel]:
    out = [prior_model(), OfferModel((), rng.random()), OfferModel((1.0,), 1.0), OfferModel((0.9, 0.9, 1.1), 0.0)]
    for _ in range(count):
        out.append(OfferModel(tuple(sorted(rng.gauss(rng.uniform(0.9, 1.1), rng.uniform(0.001, 0.2)) for _ in range(rng.randint(1, 400)))), rng.random()))
    return out


def _selftest_prior() -> None:
    """At the prior each selector is what today's readers compute, bit for bit, whatever the ratios and the existence."""
    import hurdle
    rng = random.Random(5)
    assert prior_model() == OfferModel((), PRIORS[EXISTS].value) and prior_model().exists == PRIORS[EXISTS].value
    assert mean(prior_model()) == SALE_ESTIMATE and spread(prior_model()) == SALE_SD
    assert from_ratios([1.1, 0.9, 1.0]) == OfferModel((0.9, 1.0, 1.1), PRIORS[EXISTS].value) and from_ratios([], 0.5) == OfferModel((), 0.5), "sorted, the prior existence by default"
    assert prices((0.9, 1.0, 1.1), 2e7, 0.01, 2) == tuple(r * drifted(2e7, 0.01, 2) for r in (0.9, 1.0, 1.1)) and prices((), 1.0, 0.0, 0) == (), "each ratio's price, in the order given"
    for m in _models(rng, 60):
        assert len(sample(m)) <= SPREAD and list(sample(m)) == sorted(sample(m))
        for r in (0.0, 0.5, 0.99, 1.0, 1.2, rng.random() * 1.3):
            assert percentile(m, r) == (bisect.bisect_right(m.ratios, r) / len(m.ratios) if m.ratios else None)
        for _ in range(5):
            ratio, value, drift, night = rng.uniform(0.5, 1.5), rng.uniform(0.0, 5e7), rng.uniform(-0.05, 0.05), rng.randrange(6)
            assert price(ratio, value, drift, night) == ratio * drifted(value, drift, night) and prices((ratio,), value, drift, night) == (price(ratio, value, drift, night),)
            assert hurdle.draw(value) == SALE_ESTIMATE * value == mean(prior_model()) * value
        for seed in range(8):
            a, b = random.Random(seed), random.Random(seed)
            ratios = sample(m)
            ratio = ratios[a.randrange(len(ratios))]
            assert draw(m, b) == (ratio if a.random() < m.exists else None), "the draw grading.slot_of makes"
            assert a.getstate() == b.getstate(), "the same draws of the generator"
    assert tuple(sample(prior_model(), 7)) == tuple(NormalDist(SALE_ESTIMATE, SALE_SD).inv_cdf((i + 0.5) / 7) for i in range(7))
    assert len(sample(prior_model())) == 100 == SPREAD and len(sample(OfferModel(tuple(sorted(rng.random() for _ in range(971))), 1.0))) == 100, "a drawn sample has 100 ratios"
    assert seen(prior_model()) == 0 and seen(OfferModel((1.0, 1.0), 0.5)) == 2 and not observed(prior_model()) and top(prior_model()) is None and percentile(prior_model(), 1.0) is None
    assert low(prior_model()) == 1 - SALE_SD and top(OfferModel((0.9, 1.2), 1.0)) == 1.2 and observed(OfferModel((1.0,), 1.0))
    normal = NormalDist(SALE_ESTIMATE, SALE_SD)
    for t in (0.5, 0.9, 0.997, 1.05, 1.2, 2.0):
        count = sum(normal.inv_cdf((i + 0.5) / SPREAD) >= t for i in range(SPREAD))
        assert tail(prior_model(), t) == PRIORS[EXISTS].value * (count / SPREAD), "with none seen the tail is the normal prior's"
    tied = OfferModel((0.9, 1.0, 1.0, 1.1), 0.8)
    assert tail(tied, 1.0) == 0.8 * 0.75 and tail(tied, 1.1) == 0.8 * 0.25 and tail(tied, 1.1000001) == 0.0 and percentile(tied, 1.0) == 0.75, "at or above t; at or below the ratio"
    assert abs(statistics.fmean(sample(prior_model())) - SALE_ESTIMATE) < 1e-12 and abs(statistics.pstdev(sample(prior_model())) - SALE_SD) < 0.002


def _selftest_imports() -> None:
    """Production code of this module imports no hurdle, worth or approach."""
    tree = ast.parse(Path(__file__).read_text())
    prod = [n for n in tree.body if not (isinstance(n, ast.FunctionDef) and n.name.startswith("_selftest"))]
    named = {a.name.split(".")[0] for n in prod for x in ast.walk(n) if isinstance(x, (ast.Import, ast.ImportFrom))
             for a in ([ast.alias(x.module or "")] if isinstance(x, ast.ImportFrom) else x.names)}
    assert not named & {"hurdle", "worth", "approach"}, named


def _selftest_selectors() -> None:
    """The selectors' laws: price nondecreasing in ratio and value and scale-invariant, tail in [0, exists] and nonincreasing in t and nondecreasing in exists,
    percentile and existence_of in range, mean and spread of the sample, a draw's frequency of no offer 1 - exists, and existence moving nothing else."""
    rng = random.Random(9)
    for m in _models(rng, 80):
        lo, hi = (min(m.ratios), max(m.ratios)) if m.ratios else (0.0, 2.0)
        ts = sorted(rng.uniform(lo - 0.2, hi + 0.2) for _ in range(12))
        tails = [tail(m, t) for t in ts]
        assert all(0.0 <= x <= m.exists + 1e-15 for x in tails) and tails == sorted(tails, reverse=True), "tail in [0, exists], nonincreasing in t"
        assert tail(m, -1e9) == m.exists and tail(m, 1e9) == 0.0
        assert abs(tail(with_exists(m, 1.0), ts[3]) * m.exists - tail(m, ts[3])) < 1e-12, "tail is exists times the share at or above t"
        assert all(tail(with_exists(m, e), ts[0]) <= tail(with_exists(m, e + 0.1), ts[0]) for e in (0.0, 0.5, 0.8)), "tail nondecreasing in exists"
        shares = [x for t in ts if (x := percentile(m, t)) is not None]
        assert len(shares) == (len(ts) if m.ratios else 0) and shares == sorted(shares) and all(0.0 <= x <= 1.0 for x in shares)
        if m.ratios:
            assert observed(m) and top(m) == hi and 1 - spread(m) == low(m)
            n = len(m.ratios)
            assert abs(mean(m) - math.fsum(m.ratios) / n) < 1e-12 and abs(spread(m) - math.sqrt(math.fsum((x - mean(m)) ** 2 for x in m.ratios) / n)) < 1e-12
            assert tail(m, lo) == m.exists and abs(tail(m, hi) - m.exists * (n - bisect.bisect_left(m.ratios, hi)) / n) < 1e-12 and tail(m, hi) > 0.0 or m.exists == 0.0, "an offer at t counts"
            assert lo - 1e-12 <= mean(m) <= hi + 1e-12 and spread(m) >= 0.0 and percentile(m, lo - 1) == 0.0 and percentile(m, hi) == 1.0
            assert set(sample(m)) <= set(m.ratios) and set(sample(m, 10 ** 6)) == set(m.ratios)
        assert 0.0 <= existence_of(m, True) <= 1.0 and existence_of(m, False) == 0.0 and existence_of(m, True) == m.exists
        assert with_exists(m, 0.5).ratios == m.ratios and sample(with_exists(m, 0.5)) == sample(m) and mean(with_exists(m, 0.5)) == mean(m)
        ratios_ = sorted(rng.uniform(0.5, 1.5) for _ in range(5))
        value, drift, night, k = rng.uniform(1e6, 5e7), rng.uniform(-0.05, 0.05), rng.randrange(6), rng.uniform(0.1, 9.0)
        prices = [price(r, value, drift, night) for r in ratios_]
        assert prices == sorted(prices) and all(p >= 0.0 for p in prices), "nondecreasing in ratio"
        assert price(1.0, value, drift, night) <= price(1.0, value * 1.5, drift, night) and abs(price(1.0, value * k, drift, night) - k * price(1.0, value, drift, night)) <= 1e-9 * value * k
    sure = with_exists(prior_model(), ASSUMED)
    assert all(draw(sure, random.Random(s)) is not None for s in range(200)) and tail(sure, -1e9) == 1.0, "the assumed existence is a sure offer"
    for e in (0.0, 0.3, 0.93, 1.0):
        m = OfferModel(tuple(sorted(rng.uniform(0.9, 1.1) for _ in range(50))), e)
        absent = sum(draw(m, random.Random(s)) is None for s in range(2000))
        assert abs(absent / 2000 - (1 - e)) <= 4 * math.sqrt(max(e * (1 - e), 1e-9) / 2000) + 1e-9 * (e in (0.0, 1.0)), "a draw has no offer with probability 1 - exists"
        assert all(r is None or r in m.ratios for r in (draw(m, random.Random(s)) for s in range(50)))


def _selftest_world() -> None:
    """The model of a world is the ratios the world has seen and the read's existence, whatever the cut sweep it is built in; with no ratio it is the prior's."""
    from ffcore import observations as ob
    from ffcore.decision_facts import _CUTS, _scratch
    from ffcore.loader import PRIOR_READS
    obs, _, _ = _scratch()
    fitted = {EXISTS: PRIOR_READS[EXISTS]._replace(value=0.9)}
    alone = [from_world(state.world_at(obs, c), fitted) for c in _CUTS]
    assert state.sweep(obs, list(_CUTS), lambda w: from_world(w, fitted)) == alone, "a cut alone equals the cut inside a sweep"
    assert state.sweep(obs, list(_CUTS)[::-1], lambda w: from_world(w, fitted)) == alone[::-1]
    for c, m in zip(_CUTS, alone):
        w = state.world_at(obs, c)
        assert m == from_ratios((x.ratio for x in current.offer_ratios(w)), 0.9), "the ratios the world has seen, sorted"
    assert from_world(state.world_at(ob.of({}), "2026-01-01T0000Z"), fitted) == OfferModel((), 0.9) and sample(OfferModel((), 0.9)) == sample(prior_model())
    rng = random.Random(4)
    for _ in range(20):
        n = rng.randint(1, 30)
        values = [rng.uniform(1.0, 50.0) for _ in range(n)]
        money = [rng.uniform(0.7, 1.3) * v for v in values]
        teams = [ob.ApiTeams("01", "laliga", v, 1.0, 0.0, "a%d" % i, "", "ann", "", "", "", "t%d" % i) for i, v in enumerate(values)]
        made = [ob.ApiOffers("01", "laliga", x, "t%d" % i, "o%d" % i, "", "c%d" % i, "", "true") for i, x in enumerate(money)]
        rows: dict[str, list[Any]] = {"api_teams": teams, "api_offers": made}
        got = from_world(state.world_at(ob.of(rows), "01"), fitted)
        assert got == OfferModel(tuple(sorted(x / v for x, v in zip(money, values))), 0.9), "each offer once over the player's value"
        later: dict[str, list[Any]] = {"api_teams": teams + [ob.ApiTeams("02", "laliga", 1.0, 1.0, 0.0, "a0", "", "ann", "", "", "", "t0")],
                 "api_offers": made + [ob.ApiOffers("02", "laliga", 9.0, "t0", "o99", "", "c99", "", "true")]}
        assert from_world(state.world_at(ob.of(later), "01"), fitted) == got, "rows after the cut change nothing"
        assert len(from_world(state.world_at(ob.of(later), "02"), fitted).ratios) == n + 1


def _selftest() -> None:
    _selftest_imports()
    _selftest_prior()
    _selftest_selectors()
    _selftest_world()
    print("offers self-test OK")


if __name__ == "__main__" and "--selftest" in sys.argv:
    _selftest()
