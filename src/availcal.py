"""The shadow recalibration of the availability belief (grading; informational: no decision, forecast number or decisions.json byte reads it, #167 U4).

A recalibration is a map p -> p' fitted on the graded cells (availgrade.Scored) to see how much Brier the belief would recover if its chance of appearing
were said again. Two are fitted, a logistic one (Platt: p' = sigma(a logit p + b), two numbers) and a monotone free one (isotonic); each is scored
leave-one-jornada-out, so a cell is always mapped by a fit that has not seen its jornada. The cells of p = 0 and p = 1 are no evidence of a slope and
stay where they are. The expected points e of a cell is p x the points he scores if he plays, so a map moves e in proportion: e' = e p' / p.

Diagnostics only: the e error is not the gate (the realised points of the eleven, #167 U6, is), and leave-one-jornada-out trains on later jornadas and on
neighbouring jornadas of the same player, so it is not out of time: a production change (S4) needs forward chaining.

Named rules, each tested:
  identity_when_a_is_one_and_b_is_zero: Platt(1, 0) is the identity.
  zero_and_one_stay: every recalibration leaves p = 0 and p = 1 where they are.
  isotonic_is_monotone: the isotonic map never decreases in p.
  held_out_jornada_is_never_seen: the p' of a cell does not depend on the outcomes or the p of any cell of its own jornada.
  recalibration_is_order_free: the p' of a cell does not depend on the order of the cells."""
from __future__ import annotations

import math
import random
import sys
from collections.abc import Callable, Sequence
from typing import NamedTuple, Protocol

import numpy as np

import availgrade
from availgrade import Scored

__all__ = ["Isotonic", "Platt", "Recovery", "Shadow", "farther", "isotonic", "leave_one_jornada_out", "line", "platt", "recovery", "shadow"]

PRIOR_SD = 1.0
NEWTON_STEPS = 50
CLIP = 1e-6


class Platt(NamedTuple):
    """The map p -> sigma(a logit p + b) of p in (0, 1); p = 0 and p = 1 stay."""
    a: float
    b: float

    def __call__(self, p: float) -> float:
        if not 0.0 < p < 1.0:
            return p
        q = min(max(p, CLIP), 1.0 - CLIP)
        return 1.0 / (1.0 + math.exp(-(self.a * math.log(q / (1.0 - q)) + self.b)))


class Isotonic(NamedTuple):
    """The non-decreasing map through the (knot, value) steps of an isotonic fit, linear between them and anchored by the segments from (0, 0) and to (1, 1)
    (so p' / p stays bounded as p -> 0); p = 0 and p = 1 stay."""
    knots: tuple[float, ...]
    values: tuple[float, ...]

    def __call__(self, p: float) -> float:
        if not 0.0 < p < 1.0 or not self.knots:
            return p
        return float(np.interp(p, (0.0, *self.knots, 1.0), (0.0, *self.values, 1.0)))


class Recalibration(Protocol):
    """A map of a chance p to a recalibrated chance p'."""
    def __call__(self, p: float) -> float: ...


Fit = Callable[[Sequence[Scored]], Recalibration]


def _inside(scored: Sequence[Scored]) -> list[Scored]:
    return [s for s in scored if 0.0 < s.p < 1.0]


def platt(scored: Sequence[Scored]) -> Platt:
    """The Platt map that fits the cells of p in (0, 1) by logistic regression of appeared on logit p with a Gaussian prior of sd PRIOR_SD on (a, b) centred
    on the identity (a = 1, b = 0), which keeps it defined when the cells are few or separable; the identity when there is none."""
    held = _inside(scored)
    if not held:
        return Platt(1.0, 0.0)
    p = np.clip(np.array([s.p for s in held]), CLIP, 1.0 - CLIP)
    x, y = np.log(p / (1.0 - p)), np.array([s.appeared for s in held], dtype=float)
    theta = np.array([1.0, 0.0])
    for _ in range(NEWTON_STEPS):
        q = 1.0 / (1.0 + np.exp(-(theta[0] * x + theta[1])))
        grad = np.array([np.sum((q - y) * x), np.sum(q - y)]) + (theta - np.array([1.0, 0.0])) / PRIOR_SD ** 2
        w = q * (1.0 - q)
        hess = np.array([[np.sum(w * x * x), np.sum(w * x)], [np.sum(w * x), np.sum(w)]]) + np.eye(2) / PRIOR_SD ** 2
        step = np.linalg.solve(hess, grad)
        theta = theta - step
        if float(np.max(np.abs(step))) < 1e-10:
            break
    return Platt(float(theta[0]), float(theta[1]))


def isotonic(scored: Sequence[Scored]) -> Isotonic:
    """The isotonic map of the cells of p in (0, 1): the pool-adjacent-violators fit of appeared on p, a step per block at the block's mean p."""
    mean_p: list[float] = []
    weight: list[int] = []
    appeared: list[int] = []
    last: list[float] = []
    for p, y in sorted((s.p, int(s.appeared)) for s in _inside(scored)):
        if last and last[-1] == p:
            weight[-1] += 1
            appeared[-1] += y
        else:
            mean_p.append(p)
            weight.append(1)
            appeared.append(y)
            last.append(p)
        while len(weight) > 1 and appeared[-2] * weight[-1] >= appeared[-1] * weight[-2]:
            w = weight[-2] + weight[-1]
            mean_p[-2] = (mean_p[-2] * weight[-2] + mean_p[-1] * weight[-1]) / w
            weight[-2], appeared[-2], last[-2] = w, appeared[-2] + appeared[-1], last[-1]
            mean_p.pop()
            weight.pop()
            appeared.pop()
            last.pop()
    return Isotonic(tuple(mean_p), tuple(a / w for a, w in zip(appeared, weight)))


def leave_one_jornada_out(scored: Sequence[Scored], fit: Fit) -> tuple[float, ...]:
    """The p' of each cell, in the order of scored: its p mapped by the fit of the cells of every other jornada (rule held_out_jornada_is_never_seen)."""
    held: dict[int, list[int]] = {}
    for i, s in enumerate(scored):
        held.setdefault(s.jornada, []).append(i)
    out = [0.0] * len(scored)
    for j, at in held.items():
        mapped = fit([s for s in scored if s.jornada != j])
        for i in at:
            out[i] = mapped(scored[i].p)
    return tuple(out)


class Recovery(NamedTuple):
    """What a recalibration recovers over n scored cells: the Brier of p and of p', the same over the watched bin (n cells of p in availgrade.WATCHED_BIN),
    that bin's contribution to the Brier gain (its n x gain / n), and the mean squared error of e and of e' against the points."""
    n: int
    brier: float
    recalibrated: float
    watched_n: int
    watched_brier: float
    watched_recalibrated: float
    e_error: float
    e_recalibrated: float

    @property
    def gain(self) -> float:
        return self.brier - self.recalibrated

    @property
    def watched_gain(self) -> float:
        return self.watched_brier - self.watched_recalibrated

    @property
    def watched_contribution(self) -> float:
        return self.watched_n * self.watched_gain / self.n


def recovery(scored: Sequence[Scored], mapped: Sequence[float]) -> Recovery:
    """The Recovery of mapping the p of each cell of a non-empty scored to the same position of mapped."""
    lo, hi = availgrade.WATCHED_BIN
    scale = [m / s.p if s.p > 0.0 else 1.0 for s, m in zip(scored, mapped)]

    def mean(values: Sequence[float]) -> float:
        return math.fsum(values) / len(values) if values else 0.0
    watched = [i for i, s in enumerate(scored) if lo <= s.p < hi]
    return Recovery(len(scored),
                    mean([(s.p - s.appeared) ** 2 for s in scored]), mean([(m - s.appeared) ** 2 for s, m in zip(scored, mapped)]),
                    len(watched), mean([(scored[i].p - scored[i].appeared) ** 2 for i in watched]),
                    mean([(mapped[i] - scored[i].appeared) ** 2 for i in watched]),
                    mean([(s.e - s.points) ** 2 for s in scored]), mean([(s.e * k - s.points) ** 2 for s, k in zip(scored, scale)]))


class Shadow(NamedTuple):
    """A set of scored cells recalibrated both ways: the Platt map fitted on all of them (the candidate constants), the Recovery of each leave-one-jornada-out,
    and the base rate of the watched bin."""
    jornadas: int
    platt: Platt
    by_platt: Recovery
    by_isotonic: Recovery
    watched_rate: float | None


def shadow(scored: Sequence[Scored]) -> Shadow | None:
    """The Shadow of scored, None when it is empty."""
    if not scored:
        return None
    lo, hi = availgrade.WATCHED_BIN
    inside = [s for s in scored if lo <= s.p < hi]
    return Shadow(len({s.jornada for s in scored}), platt(scored), recovery(scored, leave_one_jornada_out(scored, platt)),
                  recovery(scored, leave_one_jornada_out(scored, isotonic)), availgrade.base_rate(inside) if inside else None)


def farther(scored: Sequence[Scored]) -> tuple[tuple[int, Recovery], ...]:
    """The Recovery of the Platt map leave-one-jornada-out for the cells of each ahead past 0 (the cells of a later lock), in order of ahead (the isotonic
    fit is left to the cells at their lock: it costs several Platt)."""
    return tuple((k, recovery(cells, leave_one_jornada_out(cells, platt))) for k, cells in availgrade.stratify(scored, lambda s: s.ahead).items() if k != 0)


def line(scored: Sequence[Scored]) -> str:
    """The calibration shadow line over the scored cells of every ahead: for the cells at their lock (ahead 0), the Platt a and b fitted on all, the Brier
    each recalibration recovers leave-one-jornada-out (overall and over p in the watched bin, with that bin's n, base rate and contribution to the gain) and
    the mean squared error of e against the points before and after; then the Brier Platt recovers for the cells of each later ahead; "too few jornadas
    yet" under availgrade.MIN_JORNADAS, no cell graded at the lock when there is none."""
    now = shadow([s for s in scored if s.ahead == 0])
    if now is None:
        return "availability calibration: no cell graded yet at its lock"
    p, i = now.by_platt, now.by_isotonic
    lo, hi = availgrade.WATCHED_BIN
    thin = "; too few jornadas yet (%d needed)" % availgrade.MIN_JORNADAS if now.jornadas < availgrade.MIN_JORNADAS else ""
    return ("availability calibration (shadow, leave-one-jornada-out, nothing reads it), cells at lock: Platt a=%.2f b=%.2f recovers Brier %.4f of %.3f, isotonic %.4f; "
            "in %.1f-%.1f (n=%d, appeared %s) Platt recovers %.4f a cell (contributes %.4f of the %.4f), isotonic %.4f (contributes %.4f of the %.4f); e error against points %.2f -> Platt %.2f, isotonic %.2f; "
            "Platt recovers Brier by ahead: %s%s") % (
        now.platt.a, now.platt.b, p.gain, p.brier, i.gain, lo, hi, p.watched_n, availgrade.pct(now.watched_rate), p.watched_gain, p.watched_contribution, p.gain,
        i.watched_gain, i.watched_contribution, i.gain, p.e_error, p.e_recalibrated, i.e_recalibrated,
        ", ".join("%d %.4f" % (k, r.gain) for k, r in farther(scored)) or "none", thin)


def _selftest() -> None:
    rng = random.Random(167)

    def mk(jornada: int, p: float, appeared: bool, ahead: int = 0, flagged: bool = False, e: float = 0.0, points: float = 0.0) -> Scored:
        return Scored(jornada=jornada, p=p, appeared=appeared, ahead=ahead, flagged=flagged, e=e, points=points)

    def synthetic(n: int, truth: Callable[[float], float], jornadas: int = 8, power: float = 1.0) -> tuple[list[Scored], list[float]]:
        cells, chance = [], []
        for i in range(n):
            p = rng.random() ** power
            q = truth(p)
            cells.append(mk(1 + i % jornadas, p, rng.random() < q, 0, False, 3.0 * p, 3.0 * (rng.random() < q)))
            chance.append(q)
        return cells, chance

    def logistic(a: float, b: float) -> Callable[[float], float]:
        return lambda p: 1.0 / (1.0 + math.exp(-(a * math.log(p / (1.0 - p)) + b)))

    for m in (Platt(1.0, 0.0), Platt(1.7, -0.4), Isotonic((0.2, 0.5), (0.1, 0.9)), isotonic(synthetic(300, lambda p: p)[0]), platt(synthetic(300, lambda p: p)[0])):
        assert m(0.0) == 0.0 and m(1.0) == 1.0 and 0.0 <= m(0.37) <= 1.0, "zero_and_one_stay"
    assert all(abs(Platt(1.0, 0.0)(p) - p) < 1e-9 for p in (0.01, 0.3, 0.5, 0.99)), "identity_when_a_is_one_and_b_is_zero"
    assert platt(()) == Platt(1.0, 0.0) and isotonic(()) == Isotonic((), ()) and isotonic(())(0.4) == 0.4 and shadow(()) is None and farther(()) == ()

    fair, _ = synthetic(40000, lambda p: min(max(p, 1e-9), 1 - 1e-9))
    fair_shadow = shadow(fair)
    assert fair_shadow is not None and abs(fair_shadow.platt.a - 1.0) < 0.05 and abs(fair_shadow.platt.b) < 0.05
    fair_grade = availgrade.grade(fair)
    assert fair_grade is not None and fair_grade.murphy.reliability < 0.002 and abs(fair_shadow.by_platt.gain) < 0.001 and abs(fair_shadow.by_isotonic.gain) < 0.002, \
        "a_calibrated_forecast_has_no_reliability_term_and_recovers_nothing"
    assert abs(fair_shadow.by_platt.e_error - fair_shadow.by_platt.e_recalibrated) < 0.05

    a, b = 1.6, 0.5
    off, chance = synthetic(40000, logistic(a, b), power=1.3)
    closed = math.fsum((s.p - q) ** 2 for s, q in zip(off, chance)) / len(off)
    off_shadow = shadow(off)
    assert off_shadow is not None and off_shadow.by_platt.gain > 0.0 and off_shadow.by_isotonic.gain > 0.0
    assert abs(off_shadow.platt.a - a) < 0.1 and abs(off_shadow.platt.b - b) < 0.1, "Platt finds the slope and the shift"
    assert abs(off_shadow.by_platt.gain - closed) < 0.002, "a_miscalibrated_forecast_is_fixed_by_Platt_by_the_closed_form_gain"
    assert off_shadow.by_platt.watched_n > 0 and off_shadow.by_platt.watched_gain > 0.0 and 0.0 < off_shadow.by_platt.watched_contribution < off_shadow.by_platt.gain
    assert off_shadow.by_platt.e_recalibrated < off_shadow.by_platt.e_error, "moving p toward what happened moves e toward the points"

    import grading
    from ffcore.records import GradeCell
    cells = [GradeCell(0, 1 + i % 4, 1 + (i % 4) + i % 3, "p%d" % (i % 40), 0.5 + (i % 7), min(1.0, (i % 11) / 10), 0) for i in range(500)]
    points = {"p%d" % k: {j: float((k * j) % 9) for j in range(1, 8) if (k + j) % 3} for k in range(40)}
    held = availgrade.scored_cells(cells, set(), set(range(1, 8)), points)
    rows = grading.grade_rows([grading.GradeCell(c.from_j, c.jornada, c.player, c.predicted, c.plays, c.flagged) for c in cells], points)
    assert held.unscored == 0 and abs(recovery(held.scored, [s.p for s in held.scored]).e_error - grading.accuracy_of("all", 0, rows).rmse ** 2) < 1e-9, \
        "the e error is the squared RMSE of grading.accuracy_of on the same cells"
    low = isotonic([mk(1 + i % 5, 0.02 + 0.9 * (i % 50) / 50, i % 50 > 40) for i in range(500)])
    assert max(low(10.0 ** -k) / 10.0 ** -k for k in range(2, 9)) <= low.values[0] / low.knots[0] + 1e-9, "p'/p is bounded as p goes to 0"

    ties, _ = synthetic(6000, lambda p: p ** 2)
    ties = [s._replace(p=round(s.p, 1) or 0.1) for s in ties] + [mk(1, 0.5, True), mk(1, 0.5, False)]
    for sample in (off[:3000], ties, [mk(1, 0.3, True), mk(1, 0.3, False), mk(1, 0.7, False)]):
        fitted = isotonic(sample)
        assert all(x < y for x, y in zip(fitted.knots, fitted.knots[1:])) and all(x <= y for x, y in zip(fitted.values, fitted.values[1:])), "isotonic_is_monotone"
        grid = [i / 500 for i in range(501)]
        out = [fitted(g) for g in grid]
        assert all(x <= y for x, y in zip(out, out[1:])) and all(0.0 <= v <= 1.0 for v in out)

    few = off[:900]
    base = leave_one_jornada_out(few, platt)
    for target in (1, 4):
        broken = [s._replace(appeared=not s.appeared, p=1.0 - s.p, points=99.0) if s.jornada == target else s for s in few]
        again = leave_one_jornada_out(broken, platt)
        again_iso, base_iso = leave_one_jornada_out(broken, isotonic), leave_one_jornada_out(few, isotonic)
        mine = [i for i, s in enumerate(few) if s.jornada == target]
        assert all(base[i] == platt([s for s in few if s.jornada != target])(few[i].p) for i in mine)
        assert all(again[i] == platt([s for s in broken if s.jornada != target])(broken[i].p) for i in mine), "held_out_jornada_is_never_seen"
        assert all(base_iso[i] == isotonic([s for s in few if s.jornada != target])(few[i].p) for i in mine)
        assert all(again_iso[i] == isotonic([s for s in broken if s.jornada != target])(broken[i].p) for i in mine)
        assert any(again[i] != base[i] for i in range(len(few)) if i not in mine), "the other jornadas' fits do read it"
    order = list(range(len(few)))
    rng.shuffle(order)
    moved = leave_one_jornada_out([few[i] for i in order], platt)
    assert all(abs(moved[k] - base[i]) < 1e-9 for k, i in enumerate(order)), "recalibration_is_order_free"
    assert line([few[i] for i in order]) == line(few)

    same = recovery(few, [s.p for s in few])
    assert same.gain == 0.0 and same.watched_gain == 0.0 and same.e_error == same.e_recalibrated and same.watched_n == sum(0.6 <= s.p < 0.8 for s in few), \
        "the identity recovers nothing"
    assert recovery(few, [0.0 if s.p == 0.0 else 1.0 for s in few]).n == len(few)
    assert abs(recovery([mk(1, 0.5, True, 0, False, 2.0, 4.0)], [0.75]).e_recalibrated - (3.0 - 4.0) ** 2) < 1e-12, "e moves in proportion to p"

    multi = [s._replace(ahead=i % 3) for i, s in enumerate(off[:6000])]
    said = line(multi)
    assert said.startswith("availability calibration") and "Platt a=" in said and "too few" not in said and said.endswith("by ahead: %s" % ", ".join(
        "%d %.4f" % (k, r.gain) for k, r in farther(multi)))
    assert [k for k, _ in farther(multi)] == [1, 2] and sum(r.n for _, r in farther(multi)) == sum(s.ahead > 0 for s in multi)
    assert "too few jornadas yet (3 needed)" in line([s for s in few if s.jornada < 3]) and "no cell graded yet" in line(()) and "no cell graded" in line([s._replace(ahead=1) for s in few])
    print("availcal self-test OK")


if __name__ == "__main__" and "--selftest" in sys.argv:
    _selftest()
