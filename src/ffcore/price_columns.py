"""The price fold's pairs as columns: the grade table's episode ratios (price_fold.price_ratios) computed without a Python loop over pairs.

`Columns` keeps, append-only, every player's closed changes (value, signal x, day) and every horizon's refit days (end day, cumulative sxy and
sxx); `sync` brings it to the state of the fold, taking only what is new, and starts again when the fold holds less than it has. `episode_ratios`
is then the same table as the Python reference (the grade's cells of a fall or rise, their episodes, the realised over the fitted change):
each pair is one row of arrays, each cell's rows are ordered by player and day, a player's episodes are chosen in the one step of `_spells` (the
first row of a player and then each that starts at least h days after the one kept, by jumping to it), and the sums are math.fsum, so a ratio is
the reference's to the last bit. Nothing here reads a PriceState or a grade: changes, days and sums go in, (n, ratio) per (band, sign, horizon)
come out."""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any, NamedTuple

import numpy as np
import numpy.typing as npt

__all__ = ["Columns", "Episodes"]

I64 = npt.NDArray[np.int64]
F64 = npt.NDArray[np.float64]


class Episodes(NamedTuple):
    """The episodes of one cell: how many (n) and the sum of their realised changes over the sum of their fitted ones (None when they sum to 0)."""
    n: int
    ratio: float | None


def _ordinal(day: str, known: dict[str, int]) -> int:
    got = known.get(day)
    if got is None:
        got = known[day] = date.fromisoformat(day).toordinal()
    return got


def _spells(cell: I64, who: I64, day: I64, gap: I64) -> npt.NDArray[np.bool_]:
    """Which rows (ordered by cell, player, day) are kept: the first of each (cell, player) and then each that starts at least `gap` days (a
    row's own) after the one kept before it."""
    n = len(cell)
    if n == 0:
        return np.zeros(0, dtype=bool)
    group = cell * (1 << 24) + who
    key = group * (1 << 24) + day
    jump = np.searchsorted(key, key + gap, side="left")
    reach = jump < n
    jump = np.where(reach & (group[np.minimum(jump, n - 1)] == group), jump, n)
    kept = np.zeros(n + 1, dtype=bool)
    at = np.nonzero(np.concatenate(([True], group[1:] != group[:-1])))[0]
    while len(at):
        kept[at] = True
        at = jump[at]
        at = at[at < n]
    return kept[:n]


class Columns:
    """The append-only columns of one price fold: `players` x `room` closed changes and `horizons` x `days` refits."""

    def __init__(self, horizons: Sequence[int], edges: Sequence[float], episode_fit: float):
        self.horizons, self.edges, self.episode_fit = tuple(horizons), np.array(edges, dtype=np.float64), episode_fit
        self._start()

    def _start(self) -> None:
        self.who: dict[str, int] = {}
        self.names: list[str] = []
        self.room, self.span = 64, 64
        self.count = np.zeros(16, dtype=np.int64)
        self.value, self.signal = np.zeros((16, self.room)), np.zeros((16, self.room))
        self.day = np.zeros((16, self.room), dtype=np.int64)
        self.fitted = np.zeros(len(self.horizons), dtype=np.int64)
        self.end = np.zeros((len(self.horizons), self.span), dtype=np.int64)
        self.sxy, self.sxx = np.zeros((len(self.horizons), self.span)), np.zeros((len(self.horizons), self.span))
        self.days: set[int] = set()
        self.known: dict[str, int] = {}

    def _player(self, name: str) -> int:
        got = self.who.get(name)
        if got is None:
            got = self.who[name] = len(self.names)
            self.names.append(name)
            if got == len(self.count):
                grow = len(self.count)
                self.count = np.concatenate((self.count, np.zeros(grow, dtype=np.int64)))
                self.value, self.signal = (np.concatenate((a, np.zeros_like(a))) for a in (self.value, self.signal))
                self.day = np.concatenate((self.day, np.zeros_like(self.day)))
        return got

    def _widen(self, room: int, span: int) -> None:
        if room > self.room:
            pad = ((0, 0), (0, max(room, 2 * self.room) - self.room))
            self.value, self.signal, self.day = np.pad(self.value, pad), np.pad(self.signal, pad), np.pad(self.day, pad)
            self.room = self.value.shape[1]
        if span > self.span:
            pad = ((0, 0), (0, max(span, 2 * self.span) - self.span))
            self.end, self.sxy, self.sxx = np.pad(self.end, pad), np.pad(self.sxy, pad), np.pad(self.sxx, pad)
            self.span = self.end.shape[1]

    def sync(self, closed: Mapping[str, Sequence[Any]], days: Mapping[int, Sequence[Any]], sums: Mapping[int, Sequence[Any]]) -> None:
        """Bring the columns to `closed` (each player's closed changes, oldest first: .value, .x, .day), `days` (each horizon's refits, oldest
        first: .end_day) and `sums` (the cumulative .sxy, .sxx of each of them)."""
        if any(len(ch) < self.count[self.who[name]] for name, ch in closed.items() if name in self.who) \
                or any(len(days.get(h, ())) < self.fitted[k] for k, h in enumerate(self.horizons)):
            self._start()
        self._widen(max((len(ch) for ch in closed.values()), default=0), max((len(days.get(h, ())) for h in self.horizons), default=0))
        for name, ch in closed.items():
            at = self._player(name)
            for i in range(int(self.count[at]), len(ch)):
                c = ch[i]
                self.value[at, i], self.signal[at, i] = c.value, c.x
                self.day[at, i] = _ordinal(c.day, self.known)
                self.days.add(int(self.day[at, i]))
            self.count[at] = len(ch)
        for k, h in enumerate(self.horizons):
            fits, cum = days.get(h, ()), sums.get(h, ())
            for j in range(int(self.fitted[k]), len(fits)):
                self.end[k, j] = _ordinal(fits[j].end_day, self.known)
                self.sxy[k, j], self.sxx[k, j] = cum[j].sxy, cum[j].sxx
            self.fitted[k] = len(fits)

    def episode_ratios(self, live: Sequence[Any], top: int, bands: int, rollups: Sequence[Sequence[int]]) -> dict[tuple[int, int, int], Episodes]:
        """The episodes of each cell of a fall (sign 0) or rise (sign 1) at each horizon index, by band index (0 .. bands - 1, then
        bands + r for rollup r, the union of the bands rollups[r] names) that has some, for pairs ending at a closed change or at one of
        `live` (.ff_id, .i, .value, .day: a player's open change, ending at index i of his closed ones), horizons up to `top`, starting
        no earlier than the day a quarter through the days of every change."""
        for c in live:
            self._player(c.ff_id)
        n = len(self.names)
        rank = np.empty(n, dtype=np.int64)
        rank[sorted(range(n), key=self.names.__getitem__)] = np.arange(n)
        count = self.count[:n]
        total = int(count.sum())
        who = np.concatenate((np.repeat(np.arange(n, dtype=np.int64), count), np.array([self.who[c.ff_id] for c in live], dtype=np.int64)))
        offset = np.cumsum(count) - count
        index = np.concatenate((np.arange(total, dtype=np.int64) - np.repeat(offset, count), np.array([c.i for c in live], dtype=np.int64)))
        end_value = np.concatenate((self.value[who[:total], index[:total]], np.array([c.value for c in live], dtype=np.float64)))
        every = sorted(self.days | {_ordinal(c.day, self.known) for c in live})
        first = every[len(every) // 4] if every else 0
        cells: list[tuple[I64, I64, I64, F64, F64, I64]] = []
        for k, h in enumerate(self.horizons):
            fits = int(self.fitted[k])
            if h > top or not fits:
                continue
            ends = index >= h
            player, end, ended = who[ends], index[ends] - h, end_value[ends]
            start_day = self.day[player, end]
            row = start_day >= first
            seen = np.searchsorted(self.end[k, :fits], start_day, side="right") - 1
            row &= seen >= 0
            seen = np.maximum(seen, 0)
            sxx = self.sxx[k, seen]
            row &= sxx != 0
            with np.errstate(divide="ignore", invalid="ignore"):
                fit = self.sxy[k, seen] / sxx * self.signal[player, end]
            row &= np.abs(fit) >= self.episode_fit
            player, end, ended, start_day, fit = player[row], end[row], ended[row], start_day[row], fit[row]
            began = self.value[player, end]
            with np.errstate(divide="ignore", invalid="ignore"):
                change = np.where(began != 0, 100 * (ended / began - 1), np.nan)
            band = np.searchsorted(self.edges, began, side="left")
            sign = (fit > 0).astype(np.int64)
            in_band = [(band, np.ones(len(fit), dtype=bool))] + [(np.full(len(fit), bands + r), np.isin(band, part)) for r, part in enumerate(rollups)]
            for label, pick in in_band:
                cells.append(((label[pick] * 2 + sign[pick]) * len(self.horizons) + k, rank[player[pick]], start_day[pick], fit[pick], change[pick],
                              np.full(int(pick.sum()), h, dtype=np.int64)))
        out: dict[tuple[int, int, int], Episodes] = {}
        if not cells:
            return out
        cell, who_, day, fit, change, gap = (np.concatenate(part) for part in zip(*cells))
        order = np.lexsort((fit, day, who_, cell))
        cell, who_, day, fit, change, gap = cell[order], who_[order], day[order], fit[order], change[order], gap[order]
        keep = _spells(cell, who_, day, gap)
        cell, fit, change = cell[keep], fit[keep], change[keep]
        width = len(self.horizons)
        for code in np.unique(cell):
            rows = cell == code
            fitted, realised = fit[rows].tolist(), [x for x in change[rows].tolist() if not math.isnan(x)]
            total_fit = math.fsum(fitted)
            out[(int(code) // (2 * width), int(code) // width % 2, int(code) % width)] = Episodes(
                len(fitted), math.fsum(realised) / total_fit if total_fit != 0 else None)
        return out


class _Chg(NamedTuple):
    ff_id: str
    value: float
    x: float
    day: str
    i: int


class _Fit(NamedTuple):
    end_day: str


class _Cum(NamedTuple):
    sxy: float
    sxx: float


def _reference(columns_horizons: Sequence[int], edges: Sequence[float], episode_fit: float, closed: Mapping[str, Sequence[_Chg]], live: Sequence[_Chg],
               days: Mapping[int, Sequence[_Fit]], sums: Mapping[int, Sequence[_Cum]], top: int) -> dict[tuple[int, int, int], Episodes]:
    """The episodes of each cell computed pair by pair in plain Python (rollup 0 is bands 2 and 3), the specification `Columns` must equal."""
    import bisect
    every = sorted({c.day for ch in closed.values() for c in ch} | {c.day for c in live})
    first = every[len(every) // 4] if every else ""
    cells: dict[tuple[int, int, int], list[tuple[str, str, float, float | None, int]]] = {}
    for b in [c for ch in closed.values() for c in ch] + list(live):
        for k, h in enumerate(columns_horizons):
            if h > min(b.i, top):
                continue
            a = closed[b.ff_id][b.i - h]
            ends = [d.end_day for d in days.get(h, ())]
            at = bisect.bisect_right(ends, a.day) - 1
            if a.day < first or at < 0 or sums[h][at].sxx == 0:
                continue
            fit = sums[h][at].sxy / sums[h][at].sxx * a.x
            if abs(fit) < episode_fit:
                continue
            band = sum(a.value > e for e in edges)
            row = (a.day, a.ff_id, fit, 100 * (b.value / a.value - 1) if a.value != 0 else None, h)
            for label in [band] + ([len(edges) + 1] if band >= 2 else []):
                cells.setdefault((label, int(fit > 0), k), []).append(row)
    out: dict[tuple[int, int, int], Episodes] = {}
    for key, rows in cells.items():
        last: dict[str, int] = {}
        kept = []
        for r in sorted(rows, key=lambda r: (r[0], r[1], r[2])):
            at = date.fromisoformat(r[0]).toordinal()
            if r[1] not in last or at - last[r[1]] >= r[4]:
                last[r[1]] = at
                kept.append(r)
        total = math.fsum(r[2] for r in kept)
        out[key] = Episodes(len(kept), math.fsum(r[3] for r in kept if r[3] is not None) / total if total != 0 else None)
    return out


def _selftest() -> None:
    """Columns gives the reference's episodes bit for bit: in one sync, in several (growing past the initial room and span), after a fold that
    holds less than it had (a start again), and for players named in any order."""
    import random
    from datetime import timedelta
    rng = random.Random(5)
    horizons, edges, fit_min = (1, 3, 7), (10.0, 30.0, 60.0), 10.0
    names = ["p%02d" % i for i in range(14)]
    start = date(2026, 8, 1)

    def build(n_changes: int, n_days: int) -> tuple[dict[str, list[_Chg]], dict[int, list[_Fit]], dict[int, list[_Cum]]]:
        closed = {n: [_Chg(n, rng.choice((5.0, 20.0, 45.0, 90.0)) * rng.uniform(0.5, 1.5), rng.uniform(-30, 30), (start + timedelta(rng.randint(0, 150))).isoformat(), i)
                      for i in range(n_changes)] for n in names}
        for n, ch in closed.items():
            ch.sort(key=lambda c: c.day)
            closed[n] = [c._replace(i=i) for i, c in enumerate(ch)]
        days = {h: [_Fit((start + timedelta(7 * j)).isoformat()) for j in range(n_days)] for h in horizons}
        sums = {h: [_Cum(rng.uniform(-50, 50) * (j + 1), rng.uniform(0, 3) * (j + 1)) for j in range(n_days)] for h in horizons}
        return closed, days, sums

    closed, days, sums = build(90, 70)
    live = [_Chg(n, 30.0 * rng.uniform(0.5, 1.5), rng.uniform(-30, 30), (start + timedelta(160)).isoformat(), len(closed[n])) for n in names[:9]]
    want = _reference(horizons, edges, fit_min, closed, live, days, sums, 7)
    assert want and any(e.n > 1 for e in want.values()), "the scratch data has episodes spaced more than once"

    def got(cols: Columns) -> dict[tuple[int, int, int], Episodes]:
        return cols.episode_ratios(live, 7, 4, [[2, 3]])

    whole = Columns(horizons, edges, fit_min)
    whole.sync(closed, days, sums)
    assert got(whole) == want, "one sync equals the reference"
    steps = Columns(horizons, edges, fit_min)
    for cut in (20, 61, 90):
        steps.sync({n: ch[:cut] for n, ch in closed.items()}, {h: d[:cut // 2] for h, d in days.items()}, {h: c[:cut // 2] for h, c in sums.items()})
    steps.sync(closed, days, sums)
    assert got(steps) == want and steps.room > 64 and steps.span > 64, "syncs of what is new, growing the room, equal one sync"
    steps.sync({n: ch[:30] for n, ch in closed.items()}, {h: d[:10] for h, d in days.items()}, {h: c[:10] for h, c in sums.items()})
    steps.sync(closed, days, sums)
    assert got(steps) == want, "a fold with less than the columns hold starts them again"
    nothing = Columns(horizons, edges, 1e9)
    nothing.sync(closed, days, sums)
    assert got(nothing) == {} == _reference(horizons, edges, 1e9, closed, live, days, sums, 7), "pairs that are all too small to be episodes give no cell"
    backwards = Columns(horizons, edges, fit_min)
    backwards.sync(dict(reversed(list(closed.items()))), days, sums)
    assert got(backwards) == want, "players in any order give the same cells"
    print("ffcore.price_columns self-test OK")


if __name__ == "__main__":
    _selftest()
