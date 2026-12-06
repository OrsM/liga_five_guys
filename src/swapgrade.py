"""The grade of the swaps the board logs as dec_swap (#163 spot 2, step 1: a shadow, informational: no decision reads any of it), and the gate a
later step is to be judged by.

A dec_swap row says what a swap of one of my players who is expected to fall for a listed player of his position would net, today's way and with the
fall credited (hurdle.fall). Fourteen nights after its cut (HORIZON_DAYS, hurdle.HOLD_NIGHTS) the market says what happened: this module grades the rows
that are old enough, in euros turned to points at the row's own kappa, and reads the falls of the players I held the same way (realised over fitted,
price_fold.overshoot of the episodes of the Predicted rows they make), so that the credit's premise, that a fall is partly given back, is measured on the
players it would be applied to.

Named rules, each tested:
  swap_money_is_the_three_drifts: a graded swap's money is kappa x (draw of the value of `out` at the cut less at HORIZON_DAYS later + draw of the value of
    `into` then less its price: its value at the cut, its price the one it was won at when the results say so, else its ask x CLEARING), as the sum of
    avoided (the fall of `out` not suffered), y_drift (the move of `into` after the cut) and premium (its value at the cut less what is paid); its net is
    that money plus the row's points.
  episodes_are_one_swap_per_player_per_14_nights: the swaps graded are, of the best swap of each (cut, out) (the greatest net1, then the player into) whose fit is
    a fall (price_fold.sign_of) and whose net0 is 0 or less and net1 above 0 (what the credit adds: incremental), those that start a spell of `out`
    (price_fold.spaced, HORIZON_DAYS), in the order of the cut; the same for the rows in any order.
  blocks_are_14_nights_from_the_first_cut: a swap's block is the number of whole BLOCK_DAYS from the day of the first cut logged to its own.
  held_falls_are_price_fold_episodes: a held fall is graded as price_fold grades a pair (one Predicted row per (cut, out), its fit and what the value did in
    HORIZON_DAYS), by band (BANDS, then the ROLLUPS) for my squad and for the eleven; their cell is price_fold.overshoot of its episodes.
  gate_is_the_pre_registered_rule: STEP2 is written down before any row was graded and is not tuned: the swaps of the eleven and of the squad each have
    at least min_episodes of at least min_blocks blocks, and a mean net above 0 whose interval lower bound, by player and by block, is above 0; the eleven's
    own fall cell of the GATE_BAND (pricegrade) has at least min_episodes, a ratio of at least ratio_min and a lower bound above ratio_floor; the table's
    GATE_BAND fall cells at 7 and at 14 nights keep their order (the shorter the higher); and min_jornadas jornadas have been played since the first cut.
    A condition that has too few episodes to say is "too few", not "not met"."""
from __future__ import annotations

import datetime as dt
import math
import random
import sys
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import NamedTuple

import hurdle
import pricegrade
from ffcore import price_fold
from ffcore.parse import snapshot_stamp
from ffcore.records import DecSwap

MEASURE = "swap_grade"
HORIZON_DAYS = hurdle.HOLD_NIGHTS
BLOCK_DAYS = 14
CLEARING = 1.057  # the median clearing premium measured in #145, as the #163 replay (section C) used it; no code measures it: change it only with a new measurement
SETS = ("eleven", "squad")
TABLE_NIGHTS = (7, 14)


class Gate(NamedTuple):
    """The pre-registered step-2 gate (rule gate_is_the_pre_registered_rule): the least jornadas, episodes per set and blocks; the lower bound the net's
    intervals must be above; the least ratio and the floor of the lower bound of the eleven's own fall cell."""
    min_jornadas: int
    min_episodes: int
    min_blocks: int
    net_floor: float
    ratio_min: float
    ratio_floor: float


STEP2 = Gate(4, 8, 4, 0.0, 0.5, pricegrade.GATE_FLOOR)


class Outcome(NamedTuple):
    """What the market gave for one row: the value of `out` and of `into` HORIZON_DAYS after the cut (None: not seen) and the price `into` was won at."""
    x: float | None
    y: float | None
    won: float | None


class Swap(NamedTuple):
    """A graded swap: its row, its three drifts in points (rule swap_money_is_the_three_drifts) and its block."""
    row: DecSwap
    avoided: float
    y_drift: float
    premium: float
    block: int

    @property
    def money(self) -> float:
        return self.avoided + self.y_drift + self.premium

    @property
    def net(self) -> float:
        return self.money + (self.row.points or 0.0)


def day_of(cut: str) -> dt.date:
    """The day of a cut stamp (2026-11-01T1000Z)."""
    return dt.date.fromisoformat(cut[:10])


def due(rows: Iterable[DecSwap], now: dt.datetime) -> list[DecSwap]:
    """The rows whose cut is at least HORIZON_DAYS before now, in the order given."""
    out = []
    for r in rows:
        at = snapshot_stamp(r.cut)
        if at is not None and at + dt.timedelta(days=HORIZON_DAYS) <= now:
            out.append(r)
    return out


def moment_of(cut: str) -> dt.datetime:
    """The moment HORIZON_DAYS after the cut."""
    at = snapshot_stamp(cut)
    assert at is not None
    return at + dt.timedelta(days=HORIZON_DAYS)


def played(cut: str, locks: Mapping[int, dt.datetime], done: Iterable[int]) -> int:
    """The jornadas of `done` that locked after the cut."""
    at = snapshot_stamp(cut)
    return sum(1 for j in set(done) if at is not None and j in locks and locks[j] > at)


def best_swaps(rows: Iterable[DecSwap]) -> list[DecSwap]:
    """For each (cut, out) with a swap (into not None) the one of the greatest net1, the least player into on ties, ordered by cut then out."""
    best: dict[tuple[str, str], DecSwap] = {}
    for r in rows:
        if r.into is None or r.net1 is None:
            continue
        held = best.get((r.cut, r.out))
        if held is None or (-r.net1, r.into) < (-(held.net1 or 0.0), held.into or ""):
            best[(r.cut, r.out)] = r
    return [best[k] for k in sorted(best)]


def incremental(row: DecSwap) -> bool:
    """Whether the credit is what makes the swap pay: its net0 is 0 or less and its net1 above 0, of a player whose fit is a fall."""
    return row.net0 is not None and row.net1 is not None and row.net0 <= 0.0 < row.net1 and price_fold.sign_of(100 * row.fit_x) == "fall"


def episodes(rows: Iterable[DecSwap]) -> list[DecSwap]:
    """The incremental best swaps that start a spell of their player (rule episodes_are_one_swap_per_player_per_14_nights)."""
    return price_fold.spaced([r for r in best_swaps(rows) if incremental(r)], lambda r: (r.out, r.cut[:10], HORIZON_DAYS))


def paid(row: DecSwap, won: float | None) -> float:
    """What `into` is bought for: the price he was won at, else his asking price at CLEARING."""
    return won if won is not None else (row.ask_y or 0.0) * CLEARING


def grade(row: DecSwap, got: Outcome, origin: dt.date) -> Swap | None:
    """The Swap of a row with an into and an Outcome that saw both players (None otherwise): rules swap_money_is_the_three_drifts and
    blocks_are_14_nights_from_the_first_cut (origin the day of the first cut logged)."""
    if row.value_y is None or got.x is None or got.y is None:
        return None
    k = row.kappa
    return Swap(row, k * (hurdle.draw(row.value_x) - hurdle.draw(got.x)), k * (hurdle.draw(got.y) - hurdle.draw(row.value_y)),
                k * (hurdle.draw(row.value_y) - paid(row, got.won)), (day_of(row.cut) - origin).days // BLOCK_DAYS)


class Cell(NamedTuple):
    """A set of graded swaps: n of them over `players` players and `blocks` blocks, the mean of each drift, of the money and of the net, and the interval
    (price_fold.cluster_interval over the clusters) of the mean net by player and by block (None with no swap)."""
    n: int
    players: int
    blocks: int
    avoided: float
    y_drift: float
    premium: float
    money: float
    net: float
    by_player: tuple[float, float] | None
    by_block: tuple[float, float] | None


def _mean_interval(swaps: Sequence[Swap], cluster: Callable[[Swap], object]) -> tuple[float, float]:
    groups: dict[object, list[float]] = defaultdict(list)
    for s in swaps:
        groups[cluster(s)].append(s.net)
    return price_fold.cluster_interval([(math.fsum(groups[g]), float(len(groups[g]))) for g in sorted(groups, key=repr)])


def cell(swaps: Sequence[Swap]) -> Cell:
    """The Cell of the swaps (zeros and no interval with none)."""
    n = len(swaps)
    if not n:
        return Cell(0, 0, 0, 0.0, 0.0, 0.0, 0.0, 0.0, None, None)
    mean = lambda f: math.fsum(f(s) for s in swaps) / n  # noqa: E731
    return Cell(n, len({s.row.out for s in swaps}), len({s.block for s in swaps}), mean(lambda s: s.avoided), mean(lambda s: s.y_drift),
                mean(lambda s: s.premium), mean(lambda s: s.money), mean(lambda s: s.net),
                _mean_interval(swaps, lambda s: s.row.out), _mean_interval(swaps, lambda s: s.block))


def graded_cells(rows: Sequence[DecSwap], outcome: Callable[[DecSwap], Outcome]) -> dict[str, Cell]:
    """The Cell of the eleven's and of the squad's episodes of the rows (episodes) whose Outcome saw both players (the first cut logged among all `rows`
    giving the origin of the blocks)."""
    if not rows:
        return {s: cell([]) for s in SETS}
    origin = min(day_of(r.cut) for r in rows)
    swaps = [s for r in episodes(rows) if (s := grade(r, outcome(r), origin)) is not None]
    return {"eleven": cell([s for s in swaps if s.row.in_eleven]), "squad": cell(swaps)}


def predicted(row: DecSwap, x: float) -> price_fold.Predicted:
    """The pair a held fall is: the player `out` of the row, at the day of its cut, fitted `fit_x` (in %) and realised the move of his value to x."""
    return price_fold.Predicted(HORIZON_DAYS, row.out, row.cut[:10], row.value_x, 100 * row.fit_x, 100 * (x / row.value_x - 1) if row.value_x else None, 0.0)


def held_falls(rows: Iterable[DecSwap], seen: Callable[[DecSwap], float | None]) -> dict[tuple[str, str], price_fold.Overshoot]:
    """The cell of each (set of SETS, band of BANDS then ROLLUPS) that has episodes (rule held_falls_are_price_fold_episodes): of the rows once for each
    (cut, out), the rows whose player's value `seen` after HORIZON_DAYS."""
    once: dict[tuple[str, str], DecSwap] = {}
    for r in rows:
        once.setdefault((r.cut, r.out), r)
    pairs = [(r, predicted(r, x)) for k, r in sorted(once.items()) if (x := seen(r)) is not None and price_fold.sign_of(100 * r.fit_x) == "fall"]
    out: dict[tuple[str, str], price_fold.Overshoot] = {}
    for name in SETS:
        mine = [p for r, p in pairs if name == "squad" or r.in_eleven]
        for band in [b.name for b in price_fold.BANDS] + list(price_fold.ROLLUPS):
            parts = price_fold.ROLLUPS.get(band, (band,))
            got = price_fold.overshoot(price_fold.episodes([p for p in mine if price_fold.band_of(p.value) in parts]))
            if got is not None:
                out[(name, band)] = got
    return out


def measure_values(cells: Mapping[str, Cell], falls: Mapping[tuple[str, str], price_fold.Overshoot], table: Iterable[price_fold.Grade],
                   jornadas: int) -> dict[str, float]:
    """The numbers of a grading as the flat keys of the measure_log (MEASURE): `<set>.<field>` for each Cell, `fall.<set>.<band>.<field>` for each held
    fall cell, `table.<band>.<h>` the ratio of the table's fall episodes of the GATE_BAND at the TABLE_NIGHTS, and `jornadas`; `conditions` and held_line read these keys."""
    out: dict[str, float] = {"jornadas": float(jornadas)}
    for name, c in cells.items():
        out |= {"%s.%s" % (name, f): float(getattr(c, f)) for f in ("n", "players", "blocks", "avoided", "y_drift", "premium", "money", "net")}
        for by, interval in (("player", c.by_player), ("block", c.by_block)):
            if interval is not None:
                out |= {"%s.net_lo_%s" % (name, by): interval[0], "%s.net_hi_%s" % (name, by): interval[1]}
    for (name, band), o in falls.items():
        out |= {"fall.%s.%s.%s" % (name, band, f): float(getattr(o, f)) for f in ("n", "players", "ratio", "lo", "hi")}
    for g in table:
        if (g.band, g.sign) == (pricegrade.GATE_BAND, "fall") and g.h in TABLE_NIGHTS and g.episodes is not None:
            out["table.%s.%d" % (g.band, g.h)] = g.episodes.ratio
    return out


class Condition(NamedTuple):
    """One condition of the gate: its name, `status` ("met", "not met" or "too few") and the figures it was read from."""
    name: str
    status: str
    figures: str


def _status(met: bool, enough: bool) -> str:
    return "too few" if not enough else "met" if met else "not met"


def _shown(x: float | None, form: str = "%+.1f") -> str:
    """A figure as `form` says, a dash for none."""
    return "-" if x is None else form % x


def conditions(values: Mapping[str, float]) -> list[Condition]:
    """The Conditions of STEP2 over the measure_log values of a grading (measure_values), in the order of the rule gate_is_the_pre_registered_rule;
    a value the grading did not make reads as absent, never as 0."""
    out = [Condition("jornadas", _status(values.get("jornadas", 0.0) >= STEP2.min_jornadas, True), "%d of %d" % (values.get("jornadas", 0.0), STEP2.min_jornadas))]
    for name in SETS:
        n, blocks = values.get(name + ".n", 0.0), values.get(name + ".blocks", 0.0)
        enough = n >= STEP2.min_episodes and blocks >= STEP2.min_blocks
        out.append(Condition(name + " episodes", _status(enough, True), "%d episodes of %d blocks, needs %d of %d" % (n, blocks, STEP2.min_episodes, STEP2.min_blocks)))
        lows = [values.get("%s.net_lo_%s" % (name, by)) for by in ("player", "block")]
        known = all(x is not None for x in lows)
        net = values.get(name + ".net", 0.0)
        out.append(Condition(name + " net", _status(known and net > STEP2.net_floor and all(x > STEP2.net_floor for x in lows if x is not None), enough and known),
                             "mean %+.1f, lower bound %s by player, %s by block" % (net, _shown(lows[0]), _shown(lows[1]))))
    key = "fall.eleven.%s." % pricegrade.GATE_BAND
    seen, ratio, low = values.get(key + "n", 0.0), values.get(key + "ratio"), values.get(key + "lo")
    out.append(Condition("eleven's own fall", _status(ratio is not None and low is not None and ratio >= STEP2.ratio_min and low > STEP2.ratio_floor, seen >= STEP2.min_episodes),
                         "%s %s: ratio %s [lower bound %s], needs %.1f and above %.1f" % (seen and "%d episodes of" % seen or "no", pricegrade.GATE_BAND,
                                                                                       _shown(ratio, "%.2f"), _shown(low, "%.2f"), STEP2.ratio_min, STEP2.ratio_floor)))
    near, far = (values.get("table.%s.%d" % (pricegrade.GATE_BAND, h)) for h in TABLE_NIGHTS)
    out.append(Condition("horizon order", _status(near is not None and far is not None and near > far, near is not None and far is not None),
                         "%s fall at %d nights %s, at %d nights %s" % (pricegrade.GATE_BAND, TABLE_NIGHTS[0], "-" if near is None else "%.2f" % near, TABLE_NIGHTS[1],
                                                                       "-" if far is None else "%.2f" % far)))
    return out


def gate_line(values: Mapping[str, float]) -> str:
    """One line: the gate's conditions and where each stands (conditions); nothing here advises a swap or is read by one."""
    if not values:
        return "swap gate (step 2, informational): no swap graded yet"
    return "swap gate (step 2, pre-registered; informational, no decision reads it): " + "; ".join("%s %s (%s)" % (c.name, c.status, c.figures) for c in conditions(values))


def held_line(values: Mapping[str, float]) -> str:
    """One line: the realised over the fitted fall at HORIZON_DAYS of the players I held, by value band, for the squad and the eleven's own cell of each
    band that has one (episodes: one per player per HORIZON_DAYS, fit at least price_fold.EPISODE_FIT %), beside the grade table's same cell."""
    cells = []
    for name in SETS:
        for band in [b.name for b in price_fold.BANDS] + list(price_fold.ROLLUPS):
            key = "fall.%s.%s." % (name, band)
            if key + "ratio" in values:
                cells.append("%s %s %.2f [%.2f, %.2f] (%d episodes of %d players)" % (name, band, values[key + "ratio"], values[key + "lo"], values[key + "hi"],
                                                                                     values[key + "n"], values[key + "players"]))
    if not cells:
        return "held falls (realised / fitted at %d nights): none graded yet" % HORIZON_DAYS
    return "held falls (realised / fitted at %d nights, episodes: one per player per %d nights, fit >= %g%%): %s" % (
        HORIZON_DAYS, HORIZON_DAYS, price_fold.EPISODE_FIT, "; ".join(cells))


def _rows(rng: random.Random, n: int = 300) -> list[DecSwap]:
    out = []
    for i in range(n):
        cut = "2026-11-%02dT%02d00Z" % (1 + i % 28, rng.choice((9, 15, 21)))
        out.append(DecSwap(cut, "p%d" % rng.randint(0, 9), rng.choice((None, "y%d" % rng.randint(0, 5))), "MED", rng.random() < 0.5, rng.choice((5e6, 20e6, 40e6)),
                           -rng.uniform(0.0, 0.3), 0.7, -rng.uniform(0.0, 0.2), 20e6, 19e6, "2026-11-30T2100Z", -0.02, 1.0, -0.02, rng.uniform(-5, 5), 26, 0.045,
                           1e-7, 19e6, 0.9, -0.1, 1.0, 0.1, rng.uniform(-2, 2), rng.uniform(-2, 2), None))
    return out


def _selftest() -> None:
    rng = random.Random(163)
    rows = _rows(rng)
    flat = Outcome(2e7, 2e7, None)
    origin = min(day_of(r.cut) for r in rows)
    swap = grade(rows[0]._replace(into="y", value_y=1e7, ask_y=1e7, kappa=1e-6, value_x=2e7, points=1.5), Outcome(1.8e7, 1.2e7, None), dt.date(2026, 11, 1))
    assert swap is not None
    direct = 1e-6 * (hurdle.draw(2e7) - hurdle.draw(1.8e7) + hurdle.draw(1.2e7) - 1e7 * CLEARING)
    assert abs(swap.money - direct) < 1e-9 and abs(swap.net - (direct + 1.5)) < 1e-9, "money is the draws of what was avoided and gained, less the price"
    assert abs(swap.avoided + swap.y_drift + swap.premium - swap.money) < 1e-12 and swap.avoided > 0 > swap.premium
    won = grade(rows[0]._replace(into="y", value_y=1e7, ask_y=1e7, kappa=1e-6, value_x=2e7, points=0.0), Outcome(1.8e7, 1.2e7, 1.1e7), dt.date(2026, 11, 1))
    assert won is not None and abs(won.premium - 1e-6 * (hurdle.draw(1e7) - 1.1e7)) < 1e-9, "a price the results know is the one paid"
    assert grade(rows[0]._replace(into=None, value_y=None), flat, origin) is None and grade(rows[0]._replace(into="y", value_y=1e7), Outcome(None, 1.0, None), origin) is None
    assert [grade(rows[0]._replace(cut=c, into="y", value_y=1e7, ask_y=1e7), flat, dt.date(2026, 11, 1)).block  # type: ignore[union-attr]
            for c in ("2026-11-01T1000Z", "2026-11-14T1000Z", "2026-11-15T1000Z", "2026-11-29T2100Z")] == [0, 0, 1, 2], "blocks are 14 nights from the first cut"

    utc = dt.timezone.utc
    assert played("2026-11-01T1000Z", {1: dt.datetime(2026, 10, 30, tzinfo=utc), 2: dt.datetime(2026, 11, 2, tzinfo=utc), 3: dt.datetime(2026, 11, 9, tzinfo=utc)},
                  [1, 2, 4]) == 1 and played("x", {}, [1]) == 0, "the jornadas done that locked after the cut"
    chosen = best_swaps(rows)
    assert chosen == best_swaps(rows[::-1]) == best_swaps(chosen + rows), "the best swap of each (cut, out): the same for the rows in any order"
    assert len({(r.cut, r.out) for r in chosen}) == len(chosen) and all(r.into is not None for r in chosen)
    for r in chosen:
        mine = [x for x in rows if (x.cut, x.out) == (r.cut, r.out) and x.into is not None]
        assert all(x.net1 is not None and r.net1 is not None and x.net1 <= r.net1 + 1e-12 for x in mine), "none has a greater net1"
    spells = episodes(rows)
    assert spells == episodes(rows[::-1]) and all(incremental(r) for r in spells), "episodes are incremental, in any order"
    for who in {r.out for r in spells}:
        mine = [r for r in spells if r.out == who]
        assert all((day_of(b.cut) - day_of(a.cut)).days >= HORIZON_DAYS for a, b in zip(mine, mine[1:])), "a player's episodes start a horizon apart"
    assert not incremental(rows[0]._replace(net0=0.5, net1=1.0, fit_x=-0.2)) and not incremental(rows[0]._replace(net0=-1.0, net1=-0.5, fit_x=-0.2))
    assert not incremental(rows[0]._replace(net0=-1.0, net1=0.0, fit_x=-0.2)) and not incremental(rows[0]._replace(net0=0.0, net1=0.0, fit_x=-0.2)), "the credit must make it pay: net1 above 0"
    assert incremental(rows[0]._replace(net0=0.0, net1=0.1, fit_x=-0.2)) and not incremental(rows[0]._replace(net0=-1.0, net1=0.1, fit_x=-0.01)), "a fall of 5% or more"

    sets = graded_cells(rows, lambda r: Outcome(r.value_x * 0.9, (r.value_y or 1e7) * 1.0, None))
    assert set(sets) == set(SETS) and sets["squad"].n >= sets["eleven"].n > 0 and graded_cells([], lambda r: flat)["squad"].n == 0
    for name, c in sets.items():
        assert c.by_player is not None and c.by_block is not None and c.by_player[0] <= c.net <= c.by_player[1] + 1e-9 or c.n < 3, name
        assert abs(c.avoided + c.y_drift + c.premium - c.money) < 1e-9 and c.players <= c.n and c.blocks <= c.n
    assert graded_cells(rows[::-1], lambda r: Outcome(r.value_x * 0.9, (r.value_y or 1e7) * 1.0, None)) == sets, "the same for the rows in any order"
    late = due(rows, dt.datetime(2026, 11, 20, tzinfo=dt.timezone.utc))
    assert late and all(r.cut < "2026-11-07T0000Z" for r in late) and due([], dt.datetime(2027, 1, 1, tzinfo=dt.timezone.utc)) == [], "a row is due 14 nights after its cut"

    given_back = held_falls(rows, lambda r: r.value_x * (1 + 0.5 * r.fit_x))
    whole = held_falls(rows, lambda r: r.value_x * (1 + r.fit_x))
    assert given_back and set(k[0] for k in given_back) <= set(SETS), "cells of the eleven and the squad"
    for (name, band), o in whole.items():
        assert abs(o.ratio - 1.0) < 1e-9 and o.n >= o.players > 0 and (name, band) in given_back and abs(given_back[(name, band)].ratio - 0.5) < 1e-9, \
            "a value that falls as fitted is a ratio of 1, half of it 0.5, in every cell"
        assert band in [b.name for b in price_fold.BANDS] + list(price_fold.ROLLUPS)
    if ("squad", ">30M") in whole:
        parts = [whole[("squad", b)] for b in price_fold.ROLLUPS[">30M"] if ("squad", b) in whole]
        assert whole[("squad", ">30M")].n == sum(p.n for p in parts), "a roll-up holds its parts' episodes"
    assert all(whole[("eleven", b)].n <= whole[("squad", b)].n for (n_, b) in whole if n_ == "eleven"), "the eleven's cell is inside the squad's"
    assert held_falls(rows, lambda r: None) == {} and held_falls([], lambda r: 1.0) == {}

    table = [price_fold.Grade(">30M", "fall", h, 50, 9, 1.0, 2.0, 1.5, 0.5, 1.0, -1.0, -1.0, None, price_fold.Overshoot(40, 9, ratio, 0.5, 0.9, None, None))
             for h, ratio in ((7, 0.98), (14, 0.71), (3, 1.0))]
    values = measure_values(sets, whole, table, 5)
    assert all(isinstance(v, float) for v in values.values()) and values["table.>30M.7"] == 0.98 and values["table.>30M.14"] == 0.71 and "table.>30M.3" not in values
    assert measure_values({}, {}, [], 0) == {"jornadas": 0.0} and measure_values(sets, dict(reversed(list(whole.items()))), table[::-1], 5) == values

    ready = {"jornadas": 4.0, "eleven.n": 8.0, "eleven.blocks": 4.0, "eleven.net": 1.0, "eleven.net_lo_player": 0.1, "eleven.net_lo_block": 0.2,
             "squad.n": 21.0, "squad.blocks": 4.0, "squad.net": 5.0, "squad.net_lo_player": 1.5, "squad.net_lo_block": 3.0,
             "fall.eleven.>30M.n": 8.0, "fall.eleven.>30M.ratio": 0.6, "fall.eleven.>30M.lo": 0.45, "table.>30M.7": 0.98, "table.>30M.14": 0.71}
    assert {c.status for c in conditions(ready)} == {"met"}, "every condition at its edge is met"
    for key, worse, expected in (("jornadas", 3.0, {"jornadas": "not met"}), ("eleven.n", 7.0, {"eleven episodes": "not met", "eleven net": "too few"}),
                                 ("eleven.blocks", 3.0, {"eleven episodes": "not met", "eleven net": "too few"}), ("squad.n", 7.0, {"squad episodes": "not met", "squad net": "too few"}),
                                 ("eleven.net", 0.0, {"eleven net": "not met"}), ("eleven.net_lo_player", 0.0, {"eleven net": "not met"}),
                                 ("squad.net_lo_block", 0.0, {"squad net": "not met"}), ("fall.eleven.>30M.ratio", 0.49, {"eleven's own fall": "not met"}),
                                 ("fall.eleven.>30M.lo", 0.4, {"eleven's own fall": "not met"}), ("fall.eleven.>30M.n", 7.0, {"eleven's own fall": "too few"}),
                                 ("table.>30M.14", 0.98, {"horizon order": "not met"})):
        got = {c.name: c.status for c in conditions({**ready, key: worse})}
        assert got == {c.name: expected.get(c.name, "met") for c in conditions(ready)}, (key, got)
    assert {c.name: c.status for c in conditions({k: v for k, v in ready.items() if not k.startswith("table")})}["horizon order"] == "too few", "no table cell: too few, not 0"
    global STEP2
    pinned = STEP2
    try:
        STEP2 = pinned._replace(min_jornadas=9, min_episodes=3, ratio_min=0.9)
        got = {c.name: c.status for c in conditions({**ready, "jornadas": 8.0, "eleven.n": 3.0, "squad.n": 3.0})}
        assert got["jornadas"] == "not met" and got["eleven episodes"] == "met" and got["squad episodes"] == "met" and got["eleven's own fall"] == "not met", "the gate is STEP2, as it stands"
        assert "of 9" in gate_line({**ready, "jornadas": 8.0}), "the line says the gate in force"
    finally:
        STEP2 = pinned
    assert {c.status for c in conditions(ready)} == {"met"}
    assert [c.status for c in conditions({})][0] == "not met" and "no swap graded" in gate_line({}) and "no decision reads it" in gate_line(ready)
    assert all(x in gate_line(ready) for x in ("eleven episodes", "squad net", "eleven's own fall", "horizon order")), "every condition is on the line"
    assert "none graded" in held_line({}) and "eleven >30M 0.60" in held_line(ready | {"fall.eleven.>30M.hi": 0.9, "fall.eleven.>30M.players": 7.0})
    print("swapgrade self-test OK")


if __name__ == "__main__" and "--selftest" in sys.argv:
    _selftest()
