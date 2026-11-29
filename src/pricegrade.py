"""The standing grade table of the price forecast: how much of the change the fold fits a player over h nights he realises, by value
band and sign, and the gate the hold's factor above 30M is to be judged by (grading; informational: no decision reads it).

The table is price_fold.price_grade's cells; a fall or a rise cell is recorded each run as price_grade (record_rows) so that a
later run can say how the verdict moved (gate_line against the cells of the run before).

Named rules, each tested:
  gate_is_the_pre_registered_rule: the gate reads the GATE_BAND cell of each sign at GATE_H nights. The factor is dropped when the lower
    end of the ratio's interval is at most GATE_FLOOR, else raised when the ratios of both halves are within GATE_HALVES, else
    left; a cell with fewer than GATE_MIN_N pairs, or a half with none, gives no call.
  moved_is_a_different_call: a gate line names the signs whose call differs from the same sign's in the run before it.
  record_has_the_moves: record_rows holds each fall and rise cell with a ratio, and no flat one."""
from __future__ import annotations

import sys
from collections.abc import Iterable, Sequence
from typing import NamedTuple

from ffcore.price_fold import BANDS, GRADE_HORIZONS, ROLLUPS, SIGNS, Grade
from ffcore.records import PriceGrade

GATE_BAND = ">30M"
GATE_H = 14
GATE_FLOOR = 0.4
GATE_HALVES = (0.8, 1.2)
GATE_MIN_N = 30
GATE_SIGNS = ("rise", "fall")
TABLE_MIN_N = 20


class Verdict(NamedTuple):
    """The gate's reading of one sign's GATE_BAND cell at GATE_H nights and the call it makes."""
    sign: str
    n: int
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
    """The Verdict of each of GATE_SIGNS that cells hold the GATE_BAND cell of at GATE_H nights, in that order."""
    held = {c.sign: c for c in cells if c.band == GATE_BAND and c.h == GATE_H}
    return [Verdict(s, c.n, c.ratio, c.lo, c.hi, c.early, c.late, call_of(c)) for s in GATE_SIGNS if (c := held.get(s)) is not None]


def _share(x: float | None) -> str:
    return "-" if x is None else "%.2f" % x


def gate_line(cells: Iterable[PriceGrade], before: Iterable[PriceGrade] = ()) -> str:
    """One line: the gate's call and figures for each sign (gate of cells), and the signs whose call moved since before (the cells of
    the run before; rule moved_is_a_different_call); a line saying so when cells hold no gate cell."""
    now = gate(cells)
    if not now:
        return "price gate: no %s pairs at %d nights yet" % (GATE_BAND, GATE_H)
    parts = ["%s %.2f [%.2f, %.2f] halves %s / %s over %d: %s" % (v.sign, v.ratio, v.lo, v.hi, _share(v.early), _share(v.late), v.n, v.call)
             for v in now]
    was = {v.sign: v.call for v in gate(before)}
    moved = ["%s was %s" % (v.sign, was[v.sign]) for v in now if v.sign in was and was[v.sign] != v.call]
    return "price gate (%s at %d nights; drop at a lower bound of %.1f or less, raise with both halves in %.1f-%.1f): %s%s" % (
        GATE_BAND, GATE_H, GATE_FLOOR, *GATE_HALVES, "; ".join(parts), "; MOVED: " + ", ".join(moved) if moved else "")


def record_rows(grades: Iterable[Grade]) -> list[dict[str, object]]:
    """The price_grade fields (run_id left to the records) of each fall and rise cell with a ratio (rule record_has_the_moves)."""
    return [{"band": g.band, "sign": g.sign, "h": g.h, "n": g.n, "players": g.players, "ratio": g.ratio, "lo": g.lo, "hi": g.hi,
             "early": g.early, "late": g.late} for g in grades if g.ratio is not None and g.lo is not None and g.hi is not None]


def table(grades: Sequence[Grade]) -> str:
    """The cells as a table, one line per value band and sign (flat cells are counted in n elsewhere, not shown) and one column per
    horizon: the ratio of realised to fitted change, its interval and the pairs; a cell under TABLE_MIN_N pairs shows its n only."""
    by = {(g.band, g.sign, g.h): g for g in grades}
    width = 24
    lines = ["price overshoot: realised / fitted change [90% over players] and pairs, by value band at the start and sign of the fit",
             "%-8s %-5s" % ("band", "sign") + "".join(("%d nights" % h).rjust(width) for h in GRADE_HORIZONS)]
    for band in [b.name for b in BANDS] + list(ROLLUPS):
        for sign in SIGNS:
            if sign == "flat" or not any((band, sign, h) in by for h in GRADE_HORIZONS):
                continue
            cells = []
            for h in GRADE_HORIZONS:
                g = by.get((band, sign, h))
                cells.append("-" if g is None else "n=%d" % g.n if g.n < TABLE_MIN_N or g.ratio is None or g.lo is None or g.hi is None
                             else "%.2f [%.2f, %.2f] %d" % (g.ratio, g.lo, g.hi, g.n))
            lines.append("%-8s %-5s" % (band, sign) + "".join(c.rjust(width) for c in cells))
    return "\n".join(lines)


def _selftest() -> None:
    """The gate calls drop, raise, change nothing and too few at their edges; a moved call is named; the record holds the moves only;
    the table has a line per band and sign with cells."""
    def cell(lo: float, early: float | None, late: float | None, n: int = 100, sign: str = "rise", band: str = GATE_BAND, h: int = GATE_H) -> PriceGrade:
        return PriceGrade(1, band, sign, h, n, 20, 0.8, lo, 1.0, early, late)
    assert call_of(cell(GATE_FLOOR, 1.0, 1.0)) == "drop" and call_of(cell(GATE_FLOOR + 0.01, 1.0, 1.0)) == "raise", "the floor is a lower bound at most"
    assert call_of(cell(0.5, 0.8, 1.2)) == "raise" and call_of(cell(0.5, 0.79, 1.0)) == "change nothing" and call_of(cell(0.5, 1.0, 1.21)) == "change nothing"
    assert call_of(cell(0.1, 0.1, 0.1)) == "drop", "a low bound drops whatever the halves say"
    assert call_of(cell(0.9, 1.0, 1.0, n=GATE_MIN_N - 1)) == "too few" and call_of(cell(0.9, None, 1.0)) == "too few" and call_of(cell(0.9, 1.0, None)) == "too few"
    held = [cell(0.5, 1.0, 1.0), cell(0.5, 0.5, 1.0, sign="fall"), cell(0.9, 1.0, 1.0, band="30-60M"), cell(0.9, 1.0, 1.0, h=7), cell(0.9, 1.0, 1.0, sign="flat")]
    assert [(v.sign, v.call) for v in gate(held)] == [("rise", "raise"), ("fall", "change nothing")], "the gate cell of each sign only"
    assert gate(held[::-1]) == gate(held) and gate([]) == [] and "no >30M pairs" in gate_line([])
    same = gate_line(held, held)
    assert "MOVED" not in same and "raise" in same and "change nothing" in same
    moved = gate_line(held, [cell(0.1, 1.0, 1.0), cell(0.5, 0.5, 1.0, sign="fall")])
    assert "MOVED: rise was drop" in moved and "fall was" not in moved, "only the sign whose call differs is named"
    assert "MOVED" not in gate_line(held, [cell(0.5, 0.5, 1.0, sign="fall")]), "a sign the run before has no cell for has not moved"
    made = [Grade("30-60M", s, 14, 50, 9, 1.0, 2.0, 1.5, 0.5, 1.0, -1.0, -1.0, r, lo, hi, e, la)
            for s, r, lo, hi, e, la in (("rise", 0.7, 0.5, 0.9, 0.6, None), ("fall", 0.6, 0.4, 0.8, None, 0.9), ("flat", None, None, None, None, None))]
    rows = record_rows(made)
    assert [r["sign"] for r in rows] == ["rise", "fall"] and all(PriceGrade(1, **r) for r in rows), "record_rows holds the moves, as PriceGrade fields"  # type: ignore[arg-type]
    shown = table(made).splitlines()
    assert len(shown) == 4 and shown[2].startswith("30-60M   fall") and shown[3].startswith("30-60M   rise") and "0.70 [0.50, 0.90] 50" in shown[3]
    assert "n=5" in table([made[0]._replace(n=5)]) and "flat" not in table(made).split("\n", 2)[2]
    print("pricegrade self-test OK")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
