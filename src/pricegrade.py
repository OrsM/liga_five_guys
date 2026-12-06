"""The standing grade table of the price forecast: how much of the change the fold fits a player over h nights he realises, by value
band and sign, and the gate the hold's factor above HOLD_VALUE is to be judged by (grading; informational: no decision reads it).

The table is price_fold.price_grade's cells over all pairs (overlapping: the independent evidence is the players and about h-night
date blocks, so the table shows both); the gate reads the cell's episodes (one pair per player per h nights, fitted
EPISODE_FIT % or more), the estimand it was pre-registered on. A fall or a rise cell is recorded each run as price_grade (record_rows,
a row per basis) so that a later run can say how the verdict moved (gate_line against the cells of the run before).

Named rules, each tested:
  gate_is_the_pre_registered_rule: the gate reads the rise cell of the band above hurdle.HOLD_VALUE (GATE_BAND) at hurdle.HOLD_NIGHTS
    nights (GATE_H), on the basis episodes, the hold's rise credit being the one lever it judges (a fall has no rule). The factor is
    dropped when the lower end of the ratio's interval is at most GATE_FLOOR, else raised when the ratios of both halves are within
    GATE_HALVES, else left; a cell with fewer than GATE_MIN_N episodes, or a half with none, gives no call.
  moved_is_a_different_call: a gate line names the signs whose call differs from the same sign's in the run before it.
  record_has_the_moves: record_rows holds each fall and rise cell's pairs and episodes, and no flat cell."""
from __future__ import annotations

import sys
from collections.abc import Iterable, Sequence
from typing import NamedTuple

import hurdle
from ffcore.price_fold import BANDS, EPISODE_FIT, GRADE_HORIZONS, RATIO_MIN_N, ROLLUPS, SIGNS, Grade, Overshoot
from ffcore.records import PriceGrade

GATE_H = hurdle.HOLD_NIGHTS
GATE_BAND = next(name for name, parts in ROLLUPS.items()
                 if [b.hi for b in BANDS][[b.name for b in BANDS].index(parts[0]) - 1] == hurdle.HOLD_VALUE)
GATE_BASIS = "episodes"
GATE_FLOOR = 0.4
GATE_HALVES = (0.8, 1.2)
GATE_MIN_N = RATIO_MIN_N
GATE_SIGNS = ("rise",)
TABLE_MIN_N = 20


class Verdict(NamedTuple):
    """The gate's reading of one sign's GATE_BAND episodes at GATE_H nights and the call it makes."""
    sign: str
    n: int
    players: int
    ratio: float
    lo: float
    hi: float
    early: float | None
    late: float | None
    call: str


def call_of(cell: PriceGrade) -> str:
    """drop, raise, change nothing or too few (rule gate_is_the_pre_registered_rule)."""
    if cell.n < GATE_MIN_N or cell.early is None or cell.late is None:
        return "too few"
    if cell.lo <= GATE_FLOOR:
        return "drop"
    if all(GATE_HALVES[0] <= half <= GATE_HALVES[1] for half in (cell.early, cell.late)):
        return "raise"
    return "change nothing"


def gate(cells: Iterable[PriceGrade]) -> list[Verdict]:
    """The Verdict of each of GATE_SIGNS that cells hold the GATE_BASIS cell of GATE_BAND at GATE_H nights for, in that order."""
    held = {c.sign: c for c in cells if (c.band, c.h, c.basis) == (GATE_BAND, GATE_H, GATE_BASIS)}
    return [Verdict(s, c.n, c.players, c.ratio, c.lo, c.hi, c.early, c.late, call_of(c)) for s in GATE_SIGNS if (c := held.get(s)) is not None]


def _share(x: float | None) -> str:
    return "-" if x is None else "%.2f" % x


def gate_line(cells: Iterable[PriceGrade], before: Iterable[PriceGrade] = ()) -> str:
    """One line: the gate's estimand, thresholds, and call and figures for each sign (gate of cells), and the signs whose call moved since
    before (the cells of the run before; rule moved_is_a_different_call); a line saying so when cells hold no gate cell."""
    now = gate(cells)
    what = "%s %s at %d nights, episodes: one per player per %d nights, fit >= %g%%" % (GATE_BAND, "/".join(GATE_SIGNS), GATE_H, GATE_H, EPISODE_FIT)
    if not now:
        return "price gate (%s): no episodes yet" % what
    parts = ["%s %.2f [%.2f, %.2f] halves %s / %s over %d episodes of %d players: %s"
             % (v.sign, v.ratio, v.lo, v.hi, _share(v.early), _share(v.late), v.n, v.players, v.call) for v in now]
    was = {v.sign: v.call for v in gate(before)}
    moved = ["%s was %s" % (v.sign, was[v.sign]) for v in now if v.sign in was and was[v.sign] != v.call]
    return "price gate (%s; drop at a lower bound of %.1f or less, raise with both halves in %.1f-%.1f; falls have no rule): %s%s" % (
        what, GATE_FLOOR, *GATE_HALVES, "; ".join(parts), "; MOVED: " + ", ".join(moved) if moved else "")


def record_rows(grades: Iterable[Grade]) -> list[dict[str, object]]:
    """The price_grade fields (run_id left to the records) of each fall and rise cell's pairs and episodes (rule record_has_the_moves)."""
    return [{"band": g.band, "sign": g.sign, "h": g.h, "basis": basis, **{f: getattr(o, f) for f in ("n", "players", "ratio", "lo", "hi", "early", "late")}}
            for g in grades for basis, o in (("pairs", g.pairs), ("episodes", g.episodes)) if o is not None]


def table(grades: Sequence[Grade]) -> str:
    """The cells' pairs as a table, one line per value band and sign (flat cells are counted in n elsewhere, not shown) and one column per
    horizon: the ratio of realised to fitted change, its interval, the pairs and the players; a cell under TABLE_MIN_N pairs shows its n only.
    n counts overlapping pairs: the independent evidence is the players and the h-night date blocks."""
    by = {(g.band, g.sign, g.h): g for g in grades}
    width = 30
    lines = ["price overshoot: realised / fitted change [90% over players], pairs / players; n = overlapping pairs, independent evidence is the "
             "player count and about h-night date blocks",
             "%-8s %-5s" % ("band", "sign") + "".join(("%d nights" % h).rjust(width) for h in GRADE_HORIZONS)]
    for band in [b.name for b in BANDS] + list(ROLLUPS):
        for sign in SIGNS:
            if sign == "flat" or not any((band, sign, h) in by for h in GRADE_HORIZONS):
                continue
            cells = []
            for h in GRADE_HORIZONS:
                g = by.get((band, sign, h))
                o = None if g is None else g.pairs
                cells.append("-" if g is None else "n=%d" % g.n if g.n < TABLE_MIN_N or o is None
                             else "%.2f [%.2f, %.2f] %d/%d" % (o.ratio, o.lo, o.hi, g.n, g.players))
            lines.append("%-8s %-5s" % (band, sign) + "".join(c.rjust(width) for c in cells))
    return "\n".join(lines)


def _selftest() -> None:
    """The gate calls drop, raise, change nothing and too few at their edges, on episode cells only and for the rise only; its band and
    horizon are the hold's; a moved call is named; the record holds each moving cell's pairs and episodes; the table has a line per
    band and sign with cells."""
    def cell(lo: float, early: float | None, late: float | None, n: int = 100, sign: str = "rise", band: str = GATE_BAND, h: int = GATE_H,
             basis: str = GATE_BASIS) -> PriceGrade:
        return PriceGrade(1, band, sign, h, basis, n, 20, 0.8, lo, 1.0, early, late)
    assert GATE_H == hurdle.HOLD_NIGHTS and GATE_H in GRADE_HORIZONS, "the gate reads the horizon the hold reads"
    parts = ROLLUPS[GATE_BAND]
    edges = {b.name: (lo, b.hi) for b, lo in zip(BANDS, [0.0, *[x.hi for x in BANDS]])}
    assert edges[parts[0]][0] == hurdle.HOLD_VALUE and parts == tuple(b.name for b in BANDS if edges[b.name][0] >= hurdle.HOLD_VALUE), \
        "the gate band is every band above the hold's value edge"
    assert call_of(cell(GATE_FLOOR, 1.0, 1.0)) == "drop" and call_of(cell(GATE_FLOOR + 0.01, 1.0, 1.0)) == "raise", "the floor is a lower bound at most"
    lo_, hi_ = GATE_HALVES
    for early, late, want in ((lo_, hi_, "raise"), (lo_ - 0.01, 1.0, "change nothing"), (1.0, hi_ + 0.01, "change nothing"), (hi_, lo_, "raise"),
                              (0.67, 1.01, "change nothing"), (0.91, 0.96, "raise")):
        assert call_of(cell(0.5, early, late)) == want, (early, late, want)
    assert call_of(cell(0.1, 0.1, 0.1)) == "drop", "a low bound drops whatever the halves say"
    assert call_of(cell(0.9, 1.0, 1.0, n=GATE_MIN_N - 1)) == "too few" and call_of(cell(0.9, 1.0, 1.0, n=GATE_MIN_N)) == "raise"
    assert call_of(cell(0.9, None, 1.0)) == "too few" and call_of(cell(0.9, 1.0, None)) == "too few"
    held = [cell(0.5, 1.0, 1.0), cell(0.5, 0.5, 1.0, sign="fall"), cell(0.9, 1.0, 1.0, band="30-60M"), cell(0.9, 1.0, 1.0, h=7),
            cell(0.9, 1.0, 1.0, sign="flat"), cell(0.1, 0.1, 0.1, basis="pairs")]
    assert [(v.sign, v.call) for v in gate(held)] == [("rise", "raise")], "the episodes of the rise cell of the gate band only, never the pairs or a fall"
    assert gate(held[::-1]) == gate(held) and gate([]) == [] and "no episodes yet" in gate_line([])
    same = gate_line(held, held)
    assert "MOVED" not in same and "raise" in same and "episodes: one per player per 14 nights, fit >= 10%" in same and "over 100 episodes of 20 players" in same \
        and "falls have no rule" in same and "fall 0" not in same
    moved = gate_line(held, [cell(0.1, 1.0, 1.0)])
    assert "MOVED: rise was drop" in moved, "the sign whose call differs is named"
    assert "MOVED" not in gate_line(held, [cell(0.5, 0.5, 1.0, sign="fall")]), "a sign the run before has no cell for has not moved"
    obs = Overshoot(50, 9, 0.7, 0.5, 0.9, 0.6, None)
    made = [Grade("30-60M", s, 14, 50, 9, 1.0, 2.0, 1.5, 0.5, 1.0, -1.0, -1.0, a, e)
            for s, a, e in (("rise", obs, obs._replace(n=12)), ("fall", obs._replace(ratio=0.6), None), ("flat", None, None))]
    rows = record_rows(made)
    assert [(r["sign"], r["basis"], r["n"]) for r in rows] == [("rise", "pairs", 50), ("rise", "episodes", 12), ("fall", "pairs", 50)] \
        and all(PriceGrade(1, **r) for r in rows), "record_rows holds each moving cell's pairs and episodes, as PriceGrade fields"  # type: ignore[arg-type]
    shown = table(made).splitlines()
    assert len(shown) == 4 and shown[2].startswith("30-60M   fall") and shown[3].startswith("30-60M   rise") and "0.70 [0.50, 0.90] 50/9" in shown[3]
    assert "overlapping" in shown[0] and "players" in shown[0]
    assert "n=5" in table([made[0]._replace(n=5)]) and "flat" not in table(made).split("\n", 2)[2]
    print("pricegrade self-test OK")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
