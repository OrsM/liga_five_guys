"""Price series, momentum and the price trend as a fold over the market snapshots (forecast): what the selectors
price_values .. price_grade and price_step / momentum_day say, from the observed market rows alone.

One fold, "price", registered with ffcore.state: its state holds each day's closing snapshot of the market, each
player's closed days (price_step), his changes with the signal x each carries (price_series), and per horizon
h <= level the sums momentum fits on, per closing day and cumulative (momentum_day). Everything else is a
selector over that state at the cut, a function of the rows with observed_at <= cut and nothing else: the day of
the cut is the day of the last snapshot, its rows are live (not closed) and only worked out against the closed
days. Momentum has no window: all-time sums over the closed days, with the live day's pairs added. The constants
(pricing.CLIP, PRICE_W0..2, PRICE_FOCUS) are those standing when the sweep starts.

Named rules, each tested:
  last_snapshot_of_a_day: a day closes on the rows of its last snapshot; earlier ones that day are dropped.
  step_needs_positive_prev: a value's change is None for a player's first day or after a value of 0.
  signal_falls_back: a missing older change counts as the next newer one (x = w0*c + w1*(c1|c) + w2*(c2|c1|c)).
  sums_in_rows_order: the pairs of a day add into the sums player after player in rows_of order (observed_at, source, ff_id), and
    two rows of one player in a closed snapshot chain in it, so every figure here is a function of the set of rows and not of the
    order the page listed them in.
  live_rows_not_chained: two rows of one player in the live snapshot are each worked out against the last closed
    day, while two in a closed snapshot chain.
  zero_start_no_y: a pair whose start value is 0 has no change (None): it adds x*x, nothing to x*y.
  slope_none_on_zero_sxx: a cumulative slope with sum x*x 0 is None, and a trend with no slope is 0.
  hmax_median: the longest horizon is a quarter of the median count of changes over players (closed or live; the
    live rows of one player add), at least 1.
  price_obs_counts_single_sightings: a player seen once has an Obs with no change, a flat one changes of 0.
  signal_spans_three_updates: a change is in the signal x of its own update and the next two (weights w0, w1, w2), then no more.
  slope_fits_h_update_change: on a constant rise slope * x is the change over h updates, however large the rise.
  carry_reaches_one: carry is a horizon's slope over the longest's, so the last is 1.0 and it grows with h on a rise.
  trend_follows_the_signal: a rising player's trend is above 0, a falling one's below, a flat one's 0; a single day gives none.
  grade_beats_no_change: on steady rises and falls momentum's rmse is below that of no change.
  forecast_follows_slope: expected_value is value * (1 + slope * x / 100) for h up to the longest horizon, with a spread
    only for a player worth PRICE_FOCUS.
  grade_days: price_grade fits from the day a quarter through the distinct change days.
  grade_partitions_the_pairs: each graded pair is in exactly one value band and one sign (fall, flat, rise by the fit against
    MOVE), so the cells of the bands and signs at a horizon hold each pair once; the ">30M" cell is the 30-60M and >60M pairs.
  overshoot_is_realised_over_fitted: a fall or rise cell's ratio is the sum of the realised changes over the sum of the fitted
    ones (a flat cell has none); its interval is the percentiles of that ratio over resamples of its players (GRADE_DRAWS under
    GRADE_SEED), so the rows in any order give the same cell; its halves are the ratio of the pairs starting before and from the
    calendar middle of its start days.
  episodes_are_one_pair_per_player_per_h_nights: a cell's episodes are, of its pairs fitted EPISODE_FIT % or more either way, each
    player's first by start day and then each the next that starts at least h nights after the one kept; they have their own Overshoot.
  ratios_are_the_episodes_ratios: price_ratios holds, for each fall or rise cell of price_grade with episodes, the ratio, n of its Grade.episodes,
    each pair in one cell (one band, sign and horizon); ratios_read_no_later_row: a row after the cut changes none of them.
  momentum_reads_no_later_row: price_change_at (player, stamp) is the newest value above 0 observed at or before the stamp
    over the same MOMENTUM_DAYS earlier, less 1; None when either has none; a row after the stamp changes nothing, and
    several snapshots on one day each count.
Selectors: price_state; the selectors by their names (price_values .. price_grade, price_ratios) over a PriceState;
price_momentum_of is the Prices of the state."""
from __future__ import annotations

import bisect
import itertools
import math
import random
from collections import defaultdict
from datetime import date, timedelta
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, NamedTuple, TypeVar, cast

import numpy as np

from ffcore import observations as ob
from ffcore import pricing
from ffcore.price_columns import Columns
from ffcore import state as st
from ffcore.parse import snapshot_stamp, stamp

T = TypeVar("T")
MOMENTUM_DAYS = 3
GRADE_HORIZONS = (1, 3, 7, 14, 21)
MOVE = 5.0  # a fitted change of this many % or more, either way, is a move (a fall or a rise); under it the pair is flat
GRADE_DRAWS = 4000
EPISODE_FIT = 10.0  # an episode is a pair fitted at least this many % either way
GRADE_SEED = 57
GRADE_TAIL = 5.0  # the interval is the GRADE_TAIL and 100 - GRADE_TAIL percentiles
RATIO_MIN_N = 30  # a cell of fewer episodes has no ratio worth reading: the fit stands as it is
SIGNS = ("fall", "flat", "rise")


class Prices(NamedTuple):
    """Momentum as the price fold fits it: a slope per horizon, the share of a trend made after each update, each
    player's trend in %, and the horizon."""
    slope: dict[int, float]
    carry: tuple[float, ...]
    trend: dict[str, float]
    horizon: int


class Constants(NamedTuple):
    clip: float
    w0: float
    w1: float
    w2: float
    focus: float


class Step(NamedTuple):
    ff_id: str
    n: int
    day: str
    observed_at: str
    value: float
    step: float | None
    i: int | None
    s1: float | None
    s2: float | None


class Change(NamedTuple):
    ff_id: str
    observed_at: str
    day: str
    step: float
    x: float
    i: int
    value: float


class Obs(NamedTuple):
    ff_id: str
    observed_at: str
    value: float
    first_at: str
    step: float | None


class Sums(NamedTuple):
    sxy: float
    sxx: float
    fxy: float
    fxx: float
    fyy: float
    fn: int

    def __add__(self, o: "Sums") -> "Sums":  # type: ignore[override]
        return Sums(self.sxy + o.sxy, self.sxx + o.sxx, self.fxy + o.fxy, self.fxx + o.fxx, self.fyy + o.fyy, self.fn + o.fn)


NO_SUMS = Sums(0.0, 0.0, 0.0, 0.0, 0.0, 0)


class Acc:
    """The running Sums of one horizon while its pairs are added: mutable because _add_pairs is the fold's hot loop (a Sums per pair cost ~10% of board time); local to the fold, never escapes (sums() is the value read)."""
    __slots__ = ("sxy", "sxx", "fxy", "fxx", "fyy", "fn")

    def __init__(self) -> None:
        self.sxy = self.sxx = self.fxy = self.fxx = self.fyy = 0.0
        self.fn = 0

    def sums(self) -> Sums:
        return Sums(self.sxy, self.sxx, self.fxy, self.fxx, self.fyy, self.fn)


class Predicted(NamedTuple):
    h: int
    ff_id: str
    day: str
    value: float
    fit: float
    actual: float | None
    again: float


class Ratio(NamedTuple):
    """What the fit realised in one cell of the grade table, as a decision reads it: the realised over the fitted change of the episodes
    (EPISODE_FIT) of a value band (a BANDS name or a ROLLUPS one) and a sign (fall or rise) at h updates, over n episodes."""
    band: str
    sign: str
    h: int
    n: int
    ratio: float


class Band(NamedTuple):
    """A value band: the values above the previous band's top and up to hi."""
    name: str
    hi: float


BANDS = (Band("<=10M", 10e6), Band("10-30M", 30e6), Band("30-60M", 60e6), Band(">60M", math.inf))
_BAND_TOPS = [b.hi for b in BANDS]
ROLLUPS = {">30M": ("30-60M", ">60M")}


class DayFit(NamedTuple):
    h: int
    end_day: str
    sxy: float
    sxx: float
    fxy: float
    fxx: float
    fyy: float
    fn: int


class Ahead(NamedTuple):
    ff_id: str
    i: int
    day: str
    x: float
    value: float
    h: int
    end_at: str
    end_day: str
    change: float | None


class Pair(NamedTuple):
    h: int
    ff_id: str
    i: int
    end_day: str
    x: float
    focus: bool
    y: float | None


class HorizonSums(NamedTuple):
    h: int
    sums: Sums


class Fit(NamedTuple):
    h: int
    slope: float
    rmse: float | None


class Carry(NamedTuple):
    h: int
    carry: float


class DaySlope(NamedTuple):
    day: str
    slope: float | None


class Trend(NamedTuple):
    ff_id: str
    day: str
    trend: float


class PlayerTrend(NamedTuple):
    ff_id: str
    trend: float


class Expected(NamedTuple):
    ff_id: str
    h: int
    day: str
    value: float
    expected_value: float
    spread: float | None


class Overshoot(NamedTuple):
    """What a set of pairs of one sign realised against what was fitted: its pairs and players, the ratio of the sum realised to the sum
    fitted, its player-cluster interval (lo, hi) and the ratio of the early and the late half (None for a half with no pairs)."""
    n: int
    players: int
    ratio: float
    lo: float
    hi: float
    early: float | None
    late: float | None


class Grade(NamedTuple):
    """One cell of the grade table: the pairs of a value band (a BANDS name or a ROLLUPS one) and a sign (SIGNS) at h updates,
    the forecast's errors in % (rmse, rmse_none for no change, rmse_again for the last change again, mae, mae_none), its mean and
    the mean realised change, and for a fall or a rise the Overshoot of all its pairs (overlapping: the evidence is the players and
    the date blocks) and of its episodes (None for a flat cell, or a set with no pairs)."""
    band: str
    sign: str
    h: int
    n: int
    players: int
    rmse: float | None
    rmse_none: float | None
    rmse_again: float | None
    mae: float | None
    mae_none: float | None
    predicted: float | None
    actual: float | None
    pairs: Overshoot | None
    episodes: Overshoot | None


class ValueSeries(NamedTuple):
    """One player's values above 0 in the order the market rows came: stamps[i] is the stamp of values[i]; stamps never decrease."""
    stamps: list[str]
    values: list[float]


NO_VALUES = ValueSeries([], [])


class ClosedTrends:
    """The trends of every closed change at horizon h (0: none fitted), appended as days close and never
    rewritten: rows is in closing order, and a closed day's slope at h is fixed once it has closed."""

    def __init__(self, h: int) -> None:
        self.h = h
        self.slope: dict[str, float | None] = {}
        self.fitted = 0
        self.closed = 0
        self.rows: list[Trend] = []
        self.by_player: dict[str, tuple[list[str], list[float]]] = {}


class PriceState:
    """The state of the "price" fold; read only through the selectors of this module."""

    def __init__(self) -> None:
        self.k = Constants(float(pricing.CLIP), float(pricing.PRICE_W0), float(pricing.PRICE_W1),
                           float(pricing.PRICE_W2), float(pricing.PRICE_FOCUS))
        self.values: dict[str, ValueSeries] = {}
        self.stamp = ""
        self.day = ""
        self.pending: list[ob.Market] = []
        self.daily: list[ob.Market] = []
        self.steps: dict[str, list[Step]] = defaultdict(list)
        self.changes: dict[str, list[Change]] = defaultdict(list)
        self.level = 0
        self.closed_changes: list[list[tuple[str, int]]] = []
        self.days: dict[int, list[DayFit]] = defaultdict(list)
        self.cum: dict[int, list[Sums]] = defaultdict(list)
        self.fit_ends: dict[int, list[str]] = defaultdict(list)
        self.memo: dict[str, Any] = {}
        self.trends = ClosedTrends(0)
        self.pairs: dict[str, list[list[CellPair]]] = {}
        self.pairs_level = 0
        self.pairs_first = ""
        self.columns = Columns(GRADE_HORIZONS, [b.hi for b in BANDS[:-1]], EPISODE_FIT)


def _clip(v: float, lim: float) -> float:
    return -lim if v < -lim else lim if v > lim else v


def _signal(k: Constants, step: float, s1: float | None, s2: float | None) -> float:
    c = _clip(step, k.clip)
    c1 = None if s1 is None else _clip(s1, k.clip)
    c2 = None if s2 is None else _clip(s2, k.clip)
    older = c if c1 is None else c1
    return k.w0 * c + k.w1 * older + k.w2 * (older if c2 is None else c2)


def _add_pairs(acc: list[Acc], k: Constants, ch: list[Change], j: int, value: float, lo: int, top: int) -> None:
    """The pairs ending in value at a player's change number j (ch[:j] are the starts), lo <= h <= top, added to
    acc: row h - 1 holds sxy, sxx, fxy, fxx, fyy, fn of horizon h; acc grows to the longest h reached (each h up
    to it has a row)."""
    m = min(j, top)
    while len(acc) < m:
        acc.append(Acc())
    clip, focus = k.clip, k.focus
    for h in range(lo, m + 1):
        a = ch[j - h]
        s = acc[h - 1]
        x = a.x
        s.sxx += x * x
        av = a.value
        if av == 0:
            continue
        y = 100 * (value / av - 1)
        lim = clip * h
        y = -lim if y < -lim else lim if y > lim else y
        s.sxy += x * y
        if av >= focus:
            s.fxy += x * y
            s.fxx += x * x
            s.fyy += y * y
            s.fn += 1


def _quarter_median(counts: Iterable[int]) -> int:
    """A quarter of the median of counts (the mean of the two middle ones, truncated, when even), at least 1."""
    ns = sorted(counts)
    m = len(ns)
    if not m:
        return 1
    return max(1, int((ns[(m + 1) // 2 - 1] + ns[(m + 2) // 2 - 1]) / 2) // 4)


def _fit_days(s: PriceState, acc: list[Acc], day: str, lo: int) -> None:
    for h in range(lo, len(acc) + 1):
        s.days[h].append(DayFit(h, day, *acc[h - 1].sums()))
        s.fit_ends[h].append(day)
        s.cum[h].append((s.cum[h][-1] if s.cum[h] else NO_SUMS) + acc[h - 1].sums())


def _widen(s: PriceState, top: int) -> None:
    """Hold the per-day and cumulative sums of every horizon up to top, worked out from the closed days (a no-op
    when s.level >= top)."""
    lo = s.level + 1
    if top < lo:
        return
    for made in s.closed_changes:
        acc: list[Acc] = []
        for ff, j in made:
            ch = s.changes[ff]
            _add_pairs(acc, s.k, ch, j, ch[j].value, lo, top)
        if made:
            _fit_days(s, acc, s.changes[made[0][0]][made[0][1]].day, lo)
    s.level = top


def _close(s: PriceState, rows: list[ob.Market]) -> None:
    s.daily.extend(rows)
    acc: list[Acc] = []
    made: list[tuple[str, int]] = []
    day = rows[0].observed_at[:10]
    for r in _valued(rows):
        closed = s.steps[r.ff_id]
        prev = closed[-1].value if closed else None
        step = 100 * (r.value / prev - 1) if prev is not None and prev > 0 else None
        if step is None:
            closed.append(Step(r.ff_id, len(closed), day, r.observed_at, r.value, None, None, None, None))
            continue
        ch = s.changes[r.ff_id]
        s1 = ch[-1].step if ch else None
        s2 = ch[-2].step if len(ch) > 1 else None
        _add_pairs(acc, s.k, ch, len(ch), r.value, 1, s.level)
        made.append((r.ff_id, len(ch)))
        closed.append(Step(r.ff_id, len(closed), day, r.observed_at, r.value, step, len(ch), s1, s2))
        ch.append(Change(r.ff_id, r.observed_at, day, step, _signal(s.k, step, s1, s2), len(ch), r.value))
    _fit_days(s, acc, day, 1)
    s.closed_changes.append(made)
    _widen(s, _quarter_median(len(s.changes.get(ff, ())) for ff in s.steps))


def _step(s: PriceState, row: ob.Market) -> PriceState:
    if row.ff_id and row.value is not None and row.value > 0:
        series = s.values.setdefault(row.ff_id, ValueSeries([], []))
        series.stamps.append(row.observed_at)
        series.values.append(row.value)
    s.memo.clear()
    if row.observed_at != s.stamp:
        day = row.observed_at[:10]
        if s.pending and day != s.day:
            _close(s, s.pending)
        s.pending = []
        s.stamp, s.day = row.observed_at, day
    s.pending.append(row)
    return s


FOLD = st.register(st.Fold("price", "market", PriceState, _step))


def _held(f: Callable[[PriceState], T]) -> Callable[[PriceState], T]:
    """f as a selector remembered until the next row folds in (its value must not be changed by a caller)."""
    def held(s: PriceState) -> T:
        if f.__name__ not in s.memo:
            s.memo[f.__name__] = f(s)
        return cast(T, s.memo[f.__name__])
    held.__name__ = f.__name__
    held.__doc__ = f.__doc__
    return held


def price_state(world: st.World) -> PriceState:
    """The state of the price fold in world."""
    return cast(PriceState, st.fact(world, "price"))


def price_values(s: PriceState) -> Mapping[str, ValueSeries]:
    """Each player's values above 0 over every market row up to the cut (a row with no player, no value or a value of 0 adds none),
    kept as the rows fold in; read only, and the same up to any stamp whatever rows follow it."""
    return s.values


def market_daily(s: PriceState) -> list[ob.Market]:
    """The rows of each day's last snapshot up to the cut (the cut's day's included)."""
    return s.daily + s.pending


def price_day_now(s: PriceState) -> str:
    """The day of the last snapshot up to the cut ('' when none)."""
    return s.day


class Valued(NamedTuple):
    ff_id: str
    observed_at: str
    value: float


def _valued(rows: list[ob.Market]) -> list[Valued]:
    return [Valued(r.ff_id, r.observed_at, r.value) for r in rows if r.ff_id and r.value is not None]


def price_obs(s: PriceState) -> list[Obs]:
    """Every valued day of each player up to the cut (the live day chained), with the change since the previous."""
    out = [Obs(x.ff_id, x.observed_at, x.value, ch[0].observed_at, x.step)
           for ch in s.steps.values() for x in ch]
    last = {ff: ch[-1].value for ff, ch in s.steps.items()}
    first = {ff: ch[0].observed_at for ff, ch in s.steps.items()}
    for r in _valued(s.pending):
        prev = last.get(r.ff_id)
        out.append(Obs(r.ff_id, r.observed_at, r.value, first.setdefault(r.ff_id, r.observed_at),
                       100 * (r.value / prev - 1) if prev is not None and prev > 0 else None))
        last[r.ff_id] = r.value
    return out


def price_step(s: PriceState) -> list[Step]:
    """The closed days of every player (as of the cut)."""
    return [x for ch in s.steps.values() for x in ch]


def momentum_day(s: PriceState) -> list[DayFit]:
    """What each closed day added to the fit, per horizon h <= hmax, for the days with pairs (horizons beyond hmax
    are held only as far as earlier cuts needed them, so they are not part of the result)."""
    top = price_hmax(s)
    return [d for h, ds in s.days.items() if h <= top for d in ds]


@_held
def price_live(s: PriceState) -> list[Step]:
    """The cut's day: each valued row of the last snapshot against its player's last closed day."""
    out = []
    for r in _valued(s.pending):
        closed = s.steps.get(r.ff_id, [])
        ch = s.changes.get(r.ff_id, [])
        pv = closed[-1].value if closed else None
        if pv is not None and pv > 0:
            out.append(Step(r.ff_id, len(closed), s.day, r.observed_at, r.value, 100 * (r.value / pv - 1), len(ch),
                            ch[-1].step if ch else None, ch[-2].step if len(ch) > 1 else None))
        else:
            out.append(Step(r.ff_id, len(closed), s.day, r.observed_at, r.value, None, None, None, None))
    return out


@_held
def _live_changes(s: PriceState) -> list[Change]:
    return [Change(x.ff_id, x.observed_at, x.day, x.step, _signal(s.k, x.step, x.s1, x.s2), x.i, x.value)
            for x in price_live(s) if x.step is not None and x.i is not None]


def price_series(s: PriceState) -> list[Change]:
    """Every change up to the cut, closed and live, with its signal x."""
    return [c for ch in s.changes.values() for c in ch] + _live_changes(s)


@_held
def price_hmax(s: PriceState) -> int:
    """The longest horizon fitted: a quarter of the median number of changes over players, at least 1."""
    lens: dict[str, int] = {ff: len(s.changes.get(ff, ())) for ff in s.steps}
    for x in price_live(s):
        lens[x.ff_id] = lens.get(x.ff_id, 0) + (x.step is not None)
    top = _quarter_median(lens.values())
    _widen(s, top)
    return top


def _closed_ends(s: PriceState) -> list[tuple[list[Change], Change]]:
    """Each closed change with its player's closed changes (the starts a pair looks back on)."""
    return [(ch, c) for ch in s.changes.values() for c in ch]


def _live_ends(s: PriceState) -> list[tuple[list[Change], Change]]:
    """Each live change with its player's closed changes."""
    return [(s.changes.get(c.ff_id, []), c) for c in _live_changes(s)]


def _ends(s: PriceState) -> list[tuple[list[Change], Change]]:
    """Each change, closed or live, with its player's closed changes (the starts a pair looks back on)."""
    return _closed_ends(s) + _live_ends(s)


def price_ahead(s: PriceState) -> list[Ahead]:
    """Each player's change over the h changes after his i-th (closed), ending at each later change, h <= hmax."""
    top = price_hmax(s)
    out = []
    for ch, b in _ends(s):
        for h in range(1, min(b.i, top) + 1):
            a = ch[b.i - h]
            out.append(Ahead(a.ff_id, a.i, a.day, a.x, a.value, h, b.observed_at, b.day,
                             100 * (b.value / a.value - 1) if a.value != 0 else None))
    return out


def momentum_pairs(s: PriceState) -> list[Pair]:
    """price_ahead with the move clipped at CLIP an update (y) and whether the player was worth PRICE_FOCUS."""
    return [Pair(p.h, p.ff_id, p.i, p.end_day, p.x, p.value >= s.k.focus,
                 None if p.change is None else _clip(p.change, s.k.clip * p.h)) for p in price_ahead(s)]


@_held
def momentum_sums(s: PriceState) -> list[HorizonSums]:
    """The fit's sums per horizon h <= hmax: the closed days' and the live day's pairs."""
    top = price_hmax(s)
    live: list[Acc] = []
    for c in _live_changes(s):
        _add_pairs(live, s.k, s.changes.get(c.ff_id, []), c.i, c.value, 1, top)
    out = []
    for h in range(1, top + 1):
        if not s.cum.get(h) and h > len(live):
            continue
        out.append(HorizonSums(h, (s.cum[h][-1] if s.cum.get(h) else NO_SUMS) + (live[h - 1].sums() if h <= len(live) else NO_SUMS)))
    return out


def momentum(s: PriceState) -> list[Fit]:
    """One least-squares slope through the origin per horizon and the spread of a change around it for the focus
    players (None where there are none); horizons with no x*x are absent."""
    out = []
    for h, m in momentum_sums(s):
        if m.sxx == 0:
            continue
        slope = m.sxy / m.sxx
        rmse = math.sqrt(max(m.fyy - 2 * m.sxy / m.sxx * m.fxy + m.sxy * m.sxy / (m.sxx * m.sxx) * m.fxx, 0) / m.fn) \
            if m.fn > 0 else None
        out.append(Fit(h, slope, rmse))
    return out


def price_carry(s: PriceState) -> list[Carry]:
    """The share of a trend (its move over the longest horizon fitted) made after each update, by horizon."""
    fits = momentum(s)
    if not fits or fits[-1].slope == 0:
        return []
    return [Carry(f.h, f.slope / fits[-1].slope) for f in fits]


def price_slope(s: PriceState) -> list[DaySlope]:
    """The slope at the longest horizon fitted, each closed day with pairs (the fit on the pairs ended by it) and
    the cut's day (momentum's)."""
    fits = momentum(s)
    if not fits:
        return []
    top = fits[-1]
    out = [DaySlope(d.end_day, c.sxy / c.sxx if c.sxx != 0 else None)
           for d, c in zip(s.days.get(top.h, ()), s.cum.get(top.h, ()))]
    return out + [DaySlope(s.day, top.slope)]


def _closed_trends(s: PriceState) -> tuple[ClosedTrends, float]:
    fits = momentum(s)
    h = fits[-1].h if fits else 0
    if s.trends.h != h:
        s.trends = ClosedTrends(h)
    kept = s.trends
    days, cums = s.days.get(h, ()), s.cum.get(h, ())
    for d, cum in zip(days[kept.fitted:], cums[kept.fitted:]):
        kept.slope[d.end_day] = cum.sxy / cum.sxx if cum.sxx != 0 else None
    kept.fitted = len(days)
    for made in s.closed_changes[kept.closed:]:
        for ff, j in made:
            c = s.changes[ff][j]
            t = Trend(c.ff_id, c.day, (kept.slope.get(c.day) or 0.0) * c.x)
            kept.rows.append(t)
            series_days, series_values = kept.by_player.setdefault(t.ff_id, ([], []))
            series_days.append(t.day)
            series_values.append(t.trend)
    kept.closed = len(s.closed_changes)
    return kept, (fits[-1].slope if fits else 0.0) or 0.0


def price_trend_daily(s: PriceState) -> list[Trend]:
    """Each change's value change in % over the horizon: the slope of its day (0 with none) times its signal x.
    The closed days' entries are kept in the state and extended by the days closed since the last read; only the
    live day's are worked out. Closed days come in closing order, then the live day's."""
    kept, live = _closed_trends(s)
    return kept.rows + [Trend(c.ff_id, c.day, live * c.x) for c in _live_changes(s)]


def price_trend_at(s: PriceState) -> Callable[[str, str], float | None]:
    """The lookup (player, day) -> the trend of the player's last entry of price_trend_daily, in (day, order) order,
    on or before that day, None before the player's first; it reads the kept per-player series and works out only
    the live day's entries."""
    kept, live = _closed_trends(s)
    fresh: dict[str, list[Trend]] = defaultdict(list)
    for c in _live_changes(s):
        fresh[c.ff_id].append(Trend(c.ff_id, c.day, live * c.x))

    def trend_at(player: str, day: str) -> float | None:
        days, values = kept.by_player.get(player, ([], []))
        i = bisect.bisect_right(days, day) - 1
        newest = max((t for t in reversed(fresh.get(player, ())) if t.day <= day), key=lambda t: t.day, default=None)
        if newest is not None and (i < 0 or newest.day >= days[i]):
            return newest.trend
        return values[i] if i >= 0 else None
    return trend_at


def price_change_at(s: PriceState) -> Callable[[str, str], float | None]:
    """The lookup (player, stamp) -> the player's value at the stamp over his value MOMENTUM_DAYS before, less 1: each value
    the newest above 0 of a row observed at or before that moment; None when the player has none at either moment. The same
    for a stamp whatever the cut, as long as the cut is not before it (rule momentum_reads_no_later_row). The lookup reads the live
    series: valid only for stamps at or before the cut and while no later row folds in (use it call-local)."""
    series = s.values

    def value_at(player: str, stamp: str) -> float | None:
        stamps, values = series.get(player, NO_VALUES)
        i = bisect.bisect_right(stamps, stamp)
        return values[i - 1] if i else None

    def change_at(player: str, at: str) -> float | None:
        moment = snapshot_stamp(at)
        now = value_at(player, at)
        then = value_at(player, stamp(moment - timedelta(days=MOMENTUM_DAYS))) if moment is not None else None
        return None if now is None or then is None else now / then - 1
    return change_at


def price_trend(s: PriceState) -> list[PlayerTrend]:
    """The trend of each player whose last change is the cut's day."""
    fits = momentum(s)
    slope = fits[-1].slope if fits else 0.0
    return [PlayerTrend(c.ff_id, slope * c.x) for c in _live_changes(s)]


def _julian(day: str) -> float:
    return date.fromisoformat(day).toordinal() + 1721424.5


def price_nights(s: PriceState, next_lock: float | None) -> int:
    """The nights from the cut's day to the next lock (a Julian day, None when unknown), within 1 and the longest horizon."""
    top = price_hmax(s)
    return max(1, min(top, top if next_lock is None else math.ceil(next_lock - _julian(s.day))))


def price_forecast(s: PriceState, next_lock: float | None, floor: int = 1) -> list[Expected]:
    """Each player's expected value night by night from the cut's day to the next lock (a Julian day, None when
    unknown) or to `floor` nights when that is further, at most the longest horizon: h updates on, value, expected value
    and spread."""
    nights = max(price_nights(s, next_lock), min(price_hmax(s), floor))
    fits = [f for f in momentum(s) if f.h <= nights]
    out = []
    for c in _live_changes(s):
        for f in fits:
            out.append(Expected(c.ff_id, f.h, (date.fromisoformat(s.day) + timedelta(days=f.h)).isoformat(), c.value,
                                c.value * (1 + f.slope * c.x / 100),
                                c.value * f.rmse / 100 if c.value >= s.k.focus and f.rmse is not None else None))
    return out


def _mean(xs: list[float]) -> float | None:
    return math.fsum(xs) / len(xs) if xs else None


def _root(xs: list[float]) -> float | None:
    m = _mean(xs)
    return None if m is None else math.sqrt(m)


def band_of(value: float) -> str:
    """The name of the band of BANDS the value is in (up to its top): the first whose hi is at least the value. A NaN is in none (StopIteration)."""
    i = bisect.bisect_left(_BAND_TOPS, value)
    if not value <= _BAND_TOPS[i]:
        raise StopIteration(value)
    return BANDS[i].name


def sign_of(fit: float) -> str:
    """fall when the fitted change is at most -MOVE %, rise when at least MOVE %, else flat."""
    return "fall" if fit <= -MOVE else "rise" if fit >= MOVE else "flat"


def ratio_of(rows: list[Predicted]) -> float | None:
    """The sum of the realised changes over the sum of the fitted ones (None for no rows, or fits that sum to 0)."""
    fit = math.fsum(r.fit for r in rows)
    return math.fsum(r.actual for r in rows if r.actual is not None) / fit if rows and fit != 0 else None


def cluster_interval(sums: Sequence[tuple[float, float]]) -> tuple[float, float]:
    """The GRADE_TAIL and 100 - GRADE_TAIL percentiles of the sum of the first over the sum of the second of GRADE_DRAWS resamples, under GRADE_SEED,
    of the clusters `sums` (a pair of sums each): the interval of a ratio over clusters, the same for the clusters in any order once sorted by the caller.
    The one bootstrap of a ratio."""
    clusters = np.array(sums)
    draws = np.random.default_rng(GRADE_SEED).integers(0, len(clusters), (GRADE_DRAWS, len(clusters)))
    lo, hi = np.percentile(clusters[:, 0][draws].sum(axis=1) / clusters[:, 1][draws].sum(axis=1), [GRADE_TAIL, 100 - GRADE_TAIL])
    return float(lo), float(hi)


def _interval(rows: list[Predicted]) -> tuple[float, float]:
    """cluster_interval of the realised and fitted sums of each player of rows (all of one sign, so a draw's fitted sum is not 0): the same for the
    rows in any order."""
    by_player: dict[str, list[Predicted]] = defaultdict(list)
    for r in rows:
        by_player[r.ff_id].append(r)
    return cluster_interval([(math.fsum(r.actual or 0.0 for r in by_player[p]), math.fsum(r.fit for r in by_player[p])) for p in sorted(by_player)])


def _halves(rows: list[Predicted]) -> tuple[list[Predicted], list[Predicted]]:
    """The rows starting before the calendar middle of their start days, and those from it on."""
    days = [date.fromisoformat(r.day).toordinal() for r in rows]
    middle = (min(days) + max(days)) / 2 if days else 0.0
    return ([r for r, d in zip(rows, days) if d < middle], [r for r, d in zip(rows, days) if d >= middle])


def overshoot(rows: list[Predicted]) -> Overshoot | None:
    """The Overshoot of rows of one sign (None for none)."""
    ratio = ratio_of(rows)
    if ratio is None:
        return None
    early, late = _halves(rows)
    lo, hi = _interval(rows)
    return Overshoot(len(rows), len({r.ff_id for r in rows}), ratio, lo, hi, ratio_of(early), ratio_of(late))


def spaced(rows: Iterable[T], key: Callable[[T], tuple[str, str, int]]) -> list[T]:
    """The rows, in the order given, that start a spell: key(row) is (player, day, h), and a row is kept when its player has none kept or the
    last kept started h or more days before. The one spacing of episodes, whatever the rows are."""
    last: dict[str, int] = {}
    out = []
    for r in rows:
        who, day, h = key(r)
        at = date.fromisoformat(day).toordinal()
        if who not in last or at - last[who] >= h:
            last[who] = at
            out.append(r)
    return out


def episodes(rows: list[Predicted]) -> list[Predicted]:
    """The rows fitted EPISODE_FIT % or more either way, one per player per h nights (rule episodes_are_one_pair_per_player_per_h_nights):
    in order of start day, a row is kept when its player has none kept or the last kept started h or more days before (spaced)."""
    return spaced(sorted((r for r in rows if abs(r.fit) >= EPISODE_FIT), key=lambda r: (r.day, r.ff_id, r.fit)), lambda r: (r.ff_id, r.day, r.h))


def _cell(band: str, sign: str, h: int, rows: list[Predicted]) -> Grade:
    both = [(r.fit, r.actual, r.again) for r in rows if r.actual is not None]
    actual = [a for _, a, _ in both]
    moved = sign != "flat"
    return Grade(band, sign, h, len(rows), len({r.ff_id for r in rows}),
                 _root([(p - a) ** 2 for p, a, _ in both]), _root([a * a for a in actual]), _root([(g - a) ** 2 for _, a, g in both]),
                 _mean([abs(p - a) for p, a, _ in both]), _mean([abs(a) for a in actual]), _mean([p for p, _, _ in both]), _mean(actual),
                 overshoot(rows) if moved else None, overshoot(episodes(rows)) if moved else None)


class CellPair(NamedTuple):
    """One pair of the grade table: the band of its start and the sign of its fit (the cell it falls in, with its h) and the row."""
    band: str
    sign: str
    row: Predicted


def _pairs_of_end(s: PriceState, ch: list[Change], b: Change, first: str = "") -> list[CellPair]:
    """The pairs of the change b against its player's closed changes ch, one for each h in GRADE_HORIZONS (in order) with an h-th change
    before it and a fit with a spread on the start's day: what momentum fitted on the pairs ended by then forecast, against what happened.
    Only those starting on the day first or later are made, none dropped that a view at first or later keeps (the view's own top and first
    are _cells_view's)."""
    out = []
    clip, fit_ends, cum, i = s.k.clip, s.fit_ends, s.cum, b.i
    for h in GRADE_HORIZONS:
        if h > i or h > s.level:
            break
        a = ch[i - h]
        if a.day < first:
            continue
        at = bisect.bisect_right(fit_ends[h], a.day) - 1
        if at < 0 or cum[h][at].sxx == 0:
            continue
        fit = cum[h][at]
        p = fit.sxy / fit.sxx * a.x
        out.append(CellPair(band_of(a.value), sign_of(p), Predicted(h, a.ff_id, a.day, a.value, p, 100 * (b.value / a.value - 1) if a.value != 0 else None,
                                                                    h * _clip(a.step, clip))))
    return out


def _cells_view(table: Iterable[CellPair], live: Iterable[CellPair], top: int, first: str) -> dict[tuple[str, str, int], list[Predicted]]:
    """The cells of the pairs table then live (in that order) that a cut keeps, those at h up to top and starting on the day first or
    later, by band of the start (BANDS, then ROLLUPS, a roll-up the rows of its parts in the order of its parts), sign of the fit (SIGNS)
    and h in GRADE_HORIZONS (rule grade_partitions_the_pairs)."""
    cells: dict[tuple[str, str, int], list[Predicted]] = defaultdict(list)
    for p in itertools.chain(table, live):
        if p.row.h <= top and p.row.day >= first:
            cells[(p.band, p.sign, p.row.h)].append(p.row)
    for name, parts in ROLLUPS.items():
        for sign in SIGNS:
            for h in GRADE_HORIZONS:
                if any(cells.get((part, sign, h)) for part in parts):
                    cells[(name, sign, h)] = [r for part in parts for r in cells.get((part, sign, h), [])]
    return cells


def _closed_pairs(s: PriceState, first: str) -> Iterable[CellPair]:
    """The pairs of every closed change starting on the day first or later (_pairs_of_end), by player in the order of s.changes and by
    change, the same as worked out afresh. Kept on s and extended by the changes closed since the last call, for as long as first does not
    fall (it rises as days go on): a closed change's pairs never change, until the horizons held (s.level) widen, which gives every change
    more pairs, or first falls, which wants the pairs before it; either starts the table again."""
    if s.pairs_level != s.level or first < s.pairs_first:
        s.pairs, s.pairs_level = {}, s.level
    s.pairs_first = first
    for ff, ch in s.changes.items():
        mine = s.pairs.setdefault(ff, [])
        mine.extend(_pairs_of_end(s, ch, b, first) for b in ch[len(mine):])
    return itertools.chain.from_iterable(itertools.chain.from_iterable(s.pairs[ff] for ff in s.changes))


@_held
def _cells(s: PriceState) -> dict[tuple[str, str, int], list[Predicted]]:
    """Momentum's forecast of a change over h updates, each day refitted on the pairs ended by it (from the day a quarter through the
    change days), against what happened: the pairs of each value band of the pair's start (BANDS, then ROLLUPS), sign of its fit (SIGNS)
    and h in GRADE_HORIZONS (rule grade_partitions_the_pairs); the pairs of every end (_pairs_of_end) kept by _cells_view."""
    top = price_hmax(s)
    days = sorted({c.day for c in price_series(s)})
    first = days[len(days) // 4] if days else ""
    return _cells_view(_closed_pairs(s, first), [p for ch, b in _live_ends(s) for p in _pairs_of_end(s, ch, b, first)], top, first)


def _cell_keys(cells: Mapping[tuple[str, str, int], Any]) -> list[tuple[str, str, int]]:
    """The keys of the cells that have pairs, by band (BANDS, then ROLLUPS), sign (SIGNS) and h (GRADE_HORIZONS)."""
    return [(band, sign, h) for band in [b.name for b in BANDS] + list(ROLLUPS) for sign in SIGNS for h in GRADE_HORIZONS if cells.get((band, sign, h))]


def price_grade(s: PriceState) -> list[Grade]:
    """The cells of the grade table of the pairs of the price fold's forecast (_cells): one Grade per value band of the pair's start (BANDS,
    then ROLLUPS), sign of its fit (SIGNS) and h in GRADE_HORIZONS that has pairs, in that order (rule grade_partitions_the_pairs)."""
    cells = _cells(s)
    return [_cell(*key, cells[key]) for key in _cell_keys(cells)]


@_held
def price_ratios(s: PriceState) -> tuple[Ratio, ...]:
    """The Ratio of each fall and rise cell of the grade table that has episodes, in the order of price_grade: the realised over the fitted
    change (ratio_of) of the cell's episodes, the ratio its Grade.episodes states, without the interval. A function of the rows up to the
    cut (rule ratios_read_no_later_row); read from the state's columns (price_columns), the same numbers as the cells give."""
    top = price_hmax(s)
    s.columns.sync(s.changes, s.days, s.cum)
    bands = [b.name for b in BANDS]
    names = bands + list(ROLLUPS)
    got = s.columns.episode_ratios(_live_changes(s), top, len(bands), [[bands.index(p) for p in parts] for parts in ROLLUPS.values()])
    out = []
    for band, name in enumerate(names):
        for sign, label in ((0, "fall"), (1, "rise")):
            for k, h in enumerate(GRADE_HORIZONS):
                found = got.get((band, sign, k))
                if found is not None and found.ratio is not None:
                    out.append(Ratio(name, label, h, found.n, found.ratio))
    return tuple(out)


def price_momentum_of(s: PriceState) -> Prices:
    """The Prices as of the state's cut: slope per horizon, carry, each live player's trend
    and the horizon."""
    slope = {f.h: f.slope for f in momentum(s)}
    return Prices(slope, tuple(c.carry for c in price_carry(s)), {t.ff_id: t.trend for t in price_trend(s)},
                  max(slope, default=1))


def everything(s: PriceState, next_lock: float | None = None) -> dict[str, Any]:
    """Every selector's rows in a canonical (sorted) form: what the invariants compare."""
    return {name: sorted(rows, key=repr) for name, rows in (
        ("values", [(k, tuple(v.stamps), tuple(v.values)) for k, v in price_values(s).items()]),
        ("daily", market_daily(s)), ("obs", price_obs(s)), ("step", price_step(s)),
        ("day", momentum_day(s)), ("live", price_live(s)), ("series", price_series(s)), ("ahead", price_ahead(s)),
        ("pairs", momentum_pairs(s)), ("sums", momentum_sums(s)), ("momentum", momentum(s)),
        ("carry", price_carry(s)), ("slope", price_slope(s)), ("trend_daily", price_trend_daily(s)),
        ("trend", price_trend(s)), ("forecast", price_forecast(s, next_lock)), ("grade", price_grade(s)))} \
        | {"hmax": price_hmax(s), "now": price_day_now(s)}


def _market(rng: random.Random) -> list[ob.Market]:
    """Eight players over 40 days of two snapshots each, one value 0, one duplicated row, moves of both signs."""
    value = {"p%d" % i: 5e6 * (i + 1) for i in range(8)}
    rows: list[ob.Market] = []
    for d in range(40):
        day = (date(2026, 9, 1) + timedelta(days=d)).isoformat()
        for hour in ("08", "20"):
            at = "%sT%s00Z" % (day, hour)
            for ff in sorted(value):
                if rng.random() < 0.8:
                    value[ff] = max(300000.0, value[ff] * (1 + rng.uniform(-0.05, 0.08)))
                if ff == "p3" and d == 20:
                    value[ff] = 0.0
                rows.append(ob.Market(at, "", value[ff], ff, "DEL", "RMA"))
            rows.append(ob.Market(at, "", None, "p9", "DEL", "RMA"))
            rows.append(ob.Market(at, "", 1.0, "", "DEL", "RMA"))
    rows.append(ob.Market("2026-10-10T2000Z", "", 6e6, "p1", "DEL", "RMA"))
    return rows


def _selftest_grade() -> None:
    """The cell of known pairs recovers its ratio and halves, its interval is fixed by the seed and covers the ratio of players with
    a spread of ratios, the same for the rows in any order; the cells of a market partition its pairs by band, sign and horizon with
    the roll-up their parts; a market whose rich players give back the move they were fitted on has a lower ratio there than the
    cheap ones; the grade of a cut is the same with later rows."""
    rng = random.Random(5)

    def pairs(kappa: float, n: int = 120, players: int = 12) -> list[Predicted]:
        out = []
        for i in range(n):
            fit = rng.choice((-1, 1)) * rng.uniform(MOVE, 30)
            out.append(Predicted(7, "p%d" % (i % players), "2026-10-%02d" % (1 + i % 28), 40e6, fit, kappa * fit, 0.0))
        return out
    known = pairs(0.6)
    for sign, rows in (("rise", [r for r in known if r.fit > 0]), ("fall", [r for r in known if r.fit < 0])):
        cell = _cell(">30M", sign, 7, rows)
        got = cell.pairs
        assert got is not None and math.isclose(got.ratio, 0.6), "a cell recovers its ratio"
        assert math.isclose(got.lo, 0.6) and math.isclose(got.hi, 0.6) and got.early is not None and got.late is not None \
            and math.isclose(got.early, 0.6) and math.isclose(got.late, 0.6), "a ratio the same on every pair has no spread and the same in both halves"
        assert got.n == cell.n == len(rows) and got.players == cell.players == len({r.ff_id for r in rows})
        assert _cell(">30M", sign, 7, rows[::-1]) == _cell(">30M", sign, 7, sorted(rows, key=repr)) == cell, "rows in any order give one cell"
    by_player = [r._replace(actual=r.fit * (0.2 if r.ff_id < "p5" else 1.0)) for r in known if r.fit > 0]
    spread = _cell(">30M", "rise", 7, by_player).pairs
    assert spread is not None and spread.lo < spread.ratio < spread.hi and spread.lo > 0.2 and spread.hi < 1.0, \
        "players with different ratios give an interval around the pooled one"
    assert _cell(">30M", "rise", 7, by_player).pairs == spread, "the bootstrap seed is fixed"
    early = [r for r in by_player if r.day < "2026-10-15"]
    late = [r._replace(actual=r.fit * 0.5) for r in by_player if r.day >= "2026-10-15"]
    halves = _cell(">30M", "rise", 7, early + late).pairs
    assert halves is not None and halves.late is not None and math.isclose(halves.late, 0.5) and halves.early is not None and halves.early != halves.late, \
        "halves split the days"
    flat = _cell("<=10M", "flat", 7, [r._replace(fit=1.0, actual=3.0) for r in known])
    assert flat.pairs is None and flat.episodes is None and flat.n == len(known), "a flat cell has no ratio"

    def day(n: int) -> str:
        return (date(2026, 9, 1) + timedelta(days=n)).isoformat()
    track = [Predicted(7, "a", day(n), 40e6, 12.0, 6.0, 0.0) for n in range(30)] + [Predicted(7, "b", day(n), 40e6, -12.0, -3.0, 0.0) for n in (0, 3, 7, 8)] \
        + [Predicted(7, "c", day(n), 40e6, 9.9, 9.9, 0.0) for n in range(30)]
    chosen = episodes(track)
    assert [(r.ff_id, r.day) for r in chosen] == [("a", day(0)), ("b", day(0)), ("a", day(7)), ("b", day(7)), ("a", day(14)), ("a", day(21)), ("a", day(28))], \
        "one pair per player per h nights, from the first, only those fitted EPISODE_FIT or more either way"
    assert episodes(track[::-1]) == chosen and episodes([]) == [], "episodes: rows in any order, none"
    eps = _cell(">30M", "rise", 7, [r for r in track if r.fit > 0]).episodes
    assert eps is not None and eps.n == 5 and eps.players == 1 and math.isclose(eps.ratio, 0.5), "the episode cell has its own n, players and ratio"
    assert episodes([r._replace(h=3) for r in track if r.ff_id == "a"])[1].day == day(3), "the spacing is the cell's h"
    for value in (1.0, 5e6, 10e6, 10e6 + 0.01, 29.99e6, 30e6, 30e6 + 1, 60e6, 60e6 + 1, 1e15):
        assert [b.name for b in BANDS if band_of(value) == b.name] == [band_of(value)] and band_of(value) in {b.name for b in BANDS}
        for fit in (-1e3, -MOVE, -MOVE + 1e-9, 0.0, MOVE - 1e-9, MOVE, 1e3):
            assert sign_of(fit) in SIGNS and (sign_of(fit) == "fall") == (fit <= -MOVE) and (sign_of(fit) == "rise") == (fit >= MOVE), \
                "every value is in one band and every fit has one sign"
    def linear_band_of(value: float) -> str:
        return next(b.name for b in BANDS if value <= b.hi)

    rng = random.Random(11)
    probes = [0.0, -1.0, -math.inf, math.inf, 1e300, 5e-324] + [x for b in BANDS if b.hi != math.inf for x in (b.hi, math.nextafter(b.hi, -math.inf), math.nextafter(b.hi, math.inf))] \
        + [rng.uniform(0, 1e8) for _ in range(2000)]
    assert all(band_of(v) == linear_band_of(v) for v in probes), "band_of is the first band whose top is at least the value, at every edge, just beside it and at the extremes"
    for bad in (math.nan, None):
        outcomes: list[type | None] = []
        for fn in (linear_band_of, band_of):
            try:
                fn(bad)  # type: ignore[arg-type]
                outcomes.append(None)
            except Exception as e:
                outcomes.append(type(e))
        assert outcomes[0] == outcomes[1] and outcomes[0] is not None, "NaN and None fail as the linear definition did"
    assert sorted(b.hi for b in BANDS) == [b.hi for b in BANDS] and all(name in {b.name for b in BANDS} for parts in ROLLUPS.values() for name in parts)

    def market(giveback: float) -> list[ob.Market]:
        out = []
        for p in range(40):
            rich = p < 14
            v = (40e6 if rich else 4e6) * (1 + p / 100)
            drift = random.Random(p)
            rate = 0.0
            for d in range(70):
                if d % 10 == 0:
                    rate = drift.choice((-0.03, -0.02, 0.02, 0.03))
                v *= 1 + (0.0 if rich and d % 10 >= 3 and giveback else rate)
                at = (date(2026, 8, 1) + timedelta(days=d)).isoformat() + "T0800Z"
                out.append(ob.Market(at, "", v, "m%d" % p, "DEL", "RMA"))
        return out
    cut = "2026-10-12T0900Z"
    cells = price_grade(price_state(st.world_at(ob.of({"market": market(True)}), cut, {"price": FOLD})))
    kept = price_grade(price_state(st.world_at(ob.of({"market": market(False)}), cut, {"price": FOLD})))
    assert cells and kept
    for h in GRADE_HORIZONS:
        atoms = [c for c in cells if c.h == h and c.band in {b.name for b in BANDS}]
        assert len({(c.band, c.sign) for c in atoms}) == len(atoms), "one cell per band and sign"
        for c in cells:
            if c.band in ROLLUPS and c.h == h:
                parts = [x for x in atoms if x.band in ROLLUPS[c.band] and x.sign == c.sign]
                assert c.n == sum(x.n for x in parts), "a roll-up holds its parts' pairs"
    def at(grades: list[Grade], band: str, h: int) -> float:
        moved = [c.pairs for c in grades if c.band == band and c.h == h and c.pairs is not None]
        return math.fsum(c.ratio * c.n for c in moved) / sum(c.n for c in moved)
    assert at(cells, ">30M", 7) < at(kept, ">30M", 7) - 0.15 and at(cells, ">30M", 7) < at(cells, "<=10M", 7) - 0.15, \
        "rich players that give a move back are fitted above what they realise"
    shuffled = price_grade(price_state(st.world_at(ob.of({"market": market(True)[::-1]}), cut, {"price": FOLD})))
    def close(x: Any, y: Any) -> bool:
        if isinstance(x, tuple):
            return len(x) == len(y) and all(close(u, v) for u, v in zip(x, y))
        return x == y if x is None or y is None or isinstance(x, (str, int)) else math.isclose(x, y, rel_tol=1e-9)
    assert len(shuffled) == len(cells) and all(close(a, b) for a, b in zip(shuffled, cells)), \
        "rows in any order give one grade (to the last digits of the fold's own sums)"
    state_of = price_state(st.world_at(ob.of({"market": market(True)}), cut, {"price": FOLD}))
    ratios = price_ratios(state_of)
    moving = {(c.band, c.sign, c.h): c.episodes for c in cells if c.episodes is not None}
    assert ratios and {(x.band, x.sign, x.h): (x.n, x.ratio) for x in ratios} == {k: (e.n, e.ratio) for k, e in moving.items()} \
        and [(x.band, x.sign, x.h) for x in ratios] == [k for k in ((c.band, c.sign, c.h) for c in cells) if k in moving], \
        "a Ratio for each fall or rise cell with episodes, in the grade's order, the ratio and n its Grade.episodes states: one implementation"
    assert all(x.sign != "flat" and x.band in {b.name for b in BANDS} | set(ROLLUPS) and x.h in GRADE_HORIZONS and x.n > 0 for x in ratios)
    assert [(x.band, x.sign, x.h, x.n) for x in price_ratios(price_state(st.world_at(ob.of({"market": market(True)[::-1]}), cut, {"price": FOLD})))] \
        == [(x.band, x.sign, x.h, x.n) for x in ratios], "rows in any order give the same cells"
    assert all(close(a.ratio, b.ratio) for a, b in zip(price_ratios(price_state(st.world_at(ob.of({"market": market(True)[::-1]}), cut, {"price": FOLD}))), ratios))
    assert price_ratios(price_state(st.world_at(ob.of({"market": [r for r in market(True) if r.observed_at <= "2026-10-01T0800Z"]}), cut, {"price": FOLD}))) == price_ratios(
        price_state(st.world_at(ob.of({"market": market(True)}), "2026-10-01T0900Z", {"price": FOLD}))), "the ratios of a cut read no later row"
    spell: list[tuple[str, str, int, int]] = [(rng.choice("abc"), day(rng.randint(0, 40)), rng.choice((3, 7, 14)), i) for i in range(300)]
    spell.sort(key=lambda r: r[1])
    starts = spaced(spell, lambda r: r[:3])
    assert starts == [r for r in spell if r in starts], "spaced keeps rows, in the order given"
    for who in "abc":
        mine = [r for r in starts if r[0] == who]
        assert all(date.fromisoformat(b[1]).toordinal() - date.fromisoformat(a[1]).toordinal() >= b[2] for a, b in zip(mine, mine[1:])), "a player's spells start h days apart"
    assert spaced([], lambda r: r[:3]) == [] and spaced(starts, lambda r: r[:3]) == starts, "spaced is idempotent"
    earlier = ob.of({"market": [r for r in market(True) if r.observed_at <= "2026-10-01T0800Z"]})
    assert price_grade(price_state(st.world_at(earlier, cut, {"price": FOLD}))) == price_grade(
        price_state(st.world_at(ob.of({"market": market(True)}), "2026-10-01T0900Z", {"price": FOLD}))), "the grade of a cut reads no later row"


def _selftest_cells() -> None:
    """The grade table's pairs of a cut, the whole dict (keys and lists in order, ROLLUPS included), equal the from-scratch definition on
    several markets and cuts, in a sweep and alone, and the pairs are the same at every cut a market reaches."""
    def oracle(s: PriceState, at: int = 1) -> dict[tuple[str, str, int], list[Predicted]]:
        top = price_hmax(s)
        days = sorted({c.day for c in price_series(s)})
        first = days[at * len(days) // 4] if days else ""
        cells: dict[tuple[str, str, int], list[Predicted]] = defaultdict(list)
        ends_of = {h: [d.end_day for d in s.days.get(h, [])] for h in GRADE_HORIZONS}
        for ch, b in _ends(s):
            for h in GRADE_HORIZONS:
                if h > min(b.i, top) or ch[b.i - h].day < first:
                    continue
                a = ch[b.i - h]
                at = bisect.bisect_right(ends_of[h], a.day) - 1
                if at < 0 or s.cum[h][at].sxx == 0:
                    continue
                fit = s.cum[h][at]
                p = fit.sxy / fit.sxx * a.x
                cells[(band_of(a.value), sign_of(p), h)].append(
                    Predicted(h, a.ff_id, a.day, a.value, p, 100 * (b.value / a.value - 1) if a.value != 0 else None, h * _clip(a.step, s.k.clip)))
        for name, parts in ROLLUPS.items():
            for sign in SIGNS:
                for h in GRADE_HORIZONS:
                    if any(cells.get((part, sign, h)) for part in parts):
                        cells[(name, sign, h)] = [r for part in parts for r in cells.get((part, sign, h), [])]
        return cells
    only = {"price": FOLD}
    for seed in (1, 2, 3):
        names = {"p%d" % i: "q%d" % j for i, j in enumerate(random.Random(seed).sample(range(8), 8))}
        joined = {"q0": "2026-09-12", "q1": "2026-09-20"}
        rows = [r for r in (r_._replace(ff_id=names.get(r_.ff_id, r_.ff_id)) for r_ in _market(random.Random(seed))) if r.observed_at >= joined.get(r.ff_id, "")]
        obs = ob.of({"market": rows})
        cuts = ["2026-09-05T0900Z", "2026-09-20T0800Z", "2026-09-20T2100Z", "2026-10-09T2000Z", "2026-10-10T0000Z"]
        got = st.sweep(obs, cuts[::-1], lambda w: list(_cells(price_state(w)).items()), only)[::-1]
        assert any(g for g in got) and any(k[0] in ROLLUPS for g in got for k, _ in g), "the markets have pairs and roll-ups"
        for c, g in zip(cuts, got):
            s = price_state(st.world_at(obs, c, only))
            assert g == list(oracle(s).items()) == list(_cells(s).items()), "the cells of a cut are the from-scratch definition, in order"
            table = [p for ch, b in _closed_ends(s) for p in _pairs_of_end(s, ch, b)]
            live = [p for ch, b in _live_ends(s) for p in _pairs_of_end(s, ch, b)]
            assert all(p.row.h <= b.i for ch, b in _ends(s) for p in _pairs_of_end(s, ch, b)), "a pair looks back h changes that exist"
            top = price_hmax(s)
            assert _cells_view(table, live, top, "") != {} or not g
            assert _cells_view(table, live, 0, "") == {}, "no h up to 0"
            for narrow, wide in (((top, "2026-09-25"), (top, "")), ((1, ""), (top, ""))):
                inner, outer = _cells_view(table, live, *narrow), _cells_view(table, live, *wide)
                assert all(set(rows) <= set(outer[k]) and rows == [r for r in outer[k] if r in set(rows)] for k, rows in inner.items()), \
                    "a cut's view keeps the pairs of the table, in its order: the table is the same for any top and first"
        stamps = sorted({r.observed_at for r in rows})
        dense = sorted(set(stamps[::3]) | set(stamps[1::7]))

        def seen(w: st.World) -> tuple[Any, ...]:
            s_ = price_state(w)
            days_ = sorted({c.day for c in price_series(s_)})
            want = oracle(s_)
            got_ = _cells(s_)
            assert list(got_.items()) == list(want.items()), "incremental cells equal the from-scratch definition, whole dict in order"
            assert price_grade(s_) == [_cell(*k, want[k]) for k in _cell_keys(want)], "the grade table of a cut"
            out = (list(got_.items()), price_grade(s_), price_ratios(s_), price_hmax(s_), days_[len(days_) // 4] if days_ else "", s_.level)
            if len(s_.values) and w.cut[11:13] == "08" and w.cut[8:10] in ("10", "20"):
                every = [p for ch, b in _closed_ends(s_) for p in _pairs_of_end(s_, ch, b)]
                assert list(_closed_pairs(s_, "")) == every, "a first lower than the table's starts it again"
                assert [p for p in _closed_pairs(s_, out[4]) if p.row.day >= out[4]] == [p for p in every if p.row.day >= out[4]], "the pairs from first on"
                s_.memo.clear()
                assert list(_cells(s_).items()) == list(got_.items()), "the cells are the same after the table was started again"
            return out
        swept = st.sweep(obs, dense, seen, only)
        assert swept == [seen(st.world_at(obs, c, only)) for c in dense], "a sweep over many cuts equals each cut alone"
        assert len({x[3] for x in swept}) > 1 and len({x[4] for x in swept}) > 1 and len({x[5] for x in swept}) > 1, \
            "top, first and the horizons held all change across the cuts"
        assert any(not x[0] for x in swept) and any(x[0] for x in swept), "empty cells at the first cuts, pairs after"
        pick = random.Random(seed)

        def firsts(w: st.World) -> tuple[list[tuple[Any, Any]], list[tuple[Any, Any]]]:
            s_ = price_state(w)
            top = price_hmax(s_)
            days_ = sorted({c.day for c in price_series(s_)})
            at = pick.randrange(4)
            first = days_[at * len(days_) // 4] if days_ else ""
            live = [p for ch, b in _live_ends(s_) for p in _pairs_of_end(s_, ch, b, first)]
            return list(_cells_view(_closed_pairs(s_, first), live, top, first).items()), list(oracle(s_, at).items())
        for view, want in st.sweep(obs, dense, firsts, only):
            assert view == want, "the cells at a first that falls (to a middle one above the table's lowest, or after a rise), whole dict in order, equal the from-scratch definition"


def _selftest() -> None:
    """Later rows leave a cut unchanged; any subset or order of cuts gives each cut the same facts; one cut alone
    equals the cut inside a sweep; the incremental sums equal a recomputation from the pairs; the named
    rules hold on small cases."""
    rows = _market(random.Random(7))
    obs = ob.of({"market": rows})
    only = {"price": FOLD}

    rng = random.Random(3)
    for _ in range(50):
        a, b = (Sums(rng.uniform(-9, 9), rng.uniform(-9, 9), rng.uniform(-9, 9), rng.uniform(-9, 9), rng.uniform(-9, 9), rng.randint(0, 9)) for _ in range(2))
        assert tuple(x + y for x, y in zip(a, b)) == tuple(a + b) == tuple(b + a) and a + NO_SUMS == a, "Sums adds field by field"
    def read(w: st.World) -> Any:
        return everything(price_state(w))
    cuts = ["2026-09-01T0900Z", "2026-09-10T0800Z", "2026-09-30T2100Z", "2026-10-09T2000Z", "2026-10-10T0000Z"]
    alone = {c: st.world_at(obs, c, only) for c in cuts}
    inside = dict(zip(cuts, st.sweep(obs, cuts, read, only)))
    assert all(read(alone[c]) == inside[c] for c in cuts)
    for order in (cuts[::-1], [cuts[3], cuts[0], cuts[3]], [cuts[2]]):
        assert st.sweep(obs, order, read, only) == [inside[c] for c in order]
    for _again in range(3):
        shuffled = ob.of({"market": random.Random(_again).sample(rows, len(rows))})
        assert ob.rows_of(shuffled, "market") == ob.rows_of(obs, "market") and st.sweep(shuffled, cuts, read, only) == [inside[c] for c in cuts], \
            "sums_in_rows_order: the rows in any order give the same sums, trends and series, to the last digit"
    later = ob.of({"market": rows + [ob.Market("2026-10-12T0800Z", "", 9e6, "p1", "DEL", "RMA"),
                                      ob.Market("2026-10-13T0800Z", "", 1e6, "p2", "DEL", "RMA")]})
    assert [read(st.world_at(later, c, only)) for c in cuts] == [inside[c] for c in cuts]

    with st.run_scope():
        for order in (cuts, cuts[::-1], [cuts[3], cuts[0], cuts[3]]):
            for c in order:
                assert [read(w) for w in [st.world_at(obs, c, only)]] == [inside[c]], \
                    "a price state shared by readers (each memo and widening a function of the state) reads as a fresh fold, in any order"
        assert st.world_at(obs, cuts[3], only).facts["price"] is st.world_at(obs, cuts[3], only).facts["price"]
        assert st.world_at(later, cuts[3], only).facts["price"] is not st.world_at(obs, cuts[3], only).facts["price"], "a table with more rows is another input"

    s = price_state(alone["2026-10-09T2000Z"])
    assert price_day_now(s) == "2026-10-09" and price_hmax(s) >= 1
    by_h: dict[int, list[float]] = defaultdict(lambda: [0.0, 0.0])
    for p in momentum_pairs(s):
        if p.h <= price_hmax(s):
            by_h[p.h][1] += p.x * p.x
            by_h[p.h][0] += p.x * p.y if p.y is not None else 0.0
    sums = {h.h: h.sums for h in momentum_sums(s)}
    assert set(sums) == set(by_h)
    for h, (sxy, sxx) in by_h.items():
        assert math.isclose(sums[h].sxy, sxy, rel_tol=1e-9, abs_tol=1e-9) and math.isclose(sums[h].sxx, sxx, rel_tol=1e-9)
    assert [f.h for f in momentum(s)] == sorted(f.h for f in momentum(s))
    assert {t.ff_id for t in price_trend(s)} <= {t.ff_id for t in price_trend_daily(s) if t.day == "2026-10-09"}
    assert price_momentum_of(s).horizon == max(f.h for f in momentum(s))

    def trends_of(rows_: list[ob.Market], chunks: list[int]) -> list[list[Trend]]:
        state = FOLD.start()
        out = []
        for lo, hi in zip([0, *chunks], [*chunks, len(rows_)]):
            for r in rows_[lo:hi]:
                state = FOLD.step(state, r)
            out.append(sorted(price_trend_daily(state), key=repr))
        return out
    at_once = trends_of(rows, [])[0]
    assert trends_of(rows, [len(rows) // 3, len(rows) // 2])[-1] == at_once, "chunked fold equals one fold"
    assert trends_of(rows, [len(rows) // 3])[-1] == at_once
    def rebuilt(state: PriceState, player: str, day: str) -> float | None:
        mine = sorted(price_trend_daily(state), key=lambda t: (t.ff_id, t.day))
        return next((t.trend for t in reversed(mine) if t.ff_id == player and t.day <= day), None)
    players = sorted({r.ff_id for r in rows})
    days = sorted({r.observed_at[:10] for r in rows}) + ["0000-00-00", "9999-99-99"]
    for chunks in ([len(rows) // 3, len(rows) // 2], [1, 2, 3, len(rows) // 2], [len(rows) - 1]):
        walked = FOLD.start()
        for lo, hi in zip([0, *chunks], [*chunks, len(rows)]):
            for r in rows[lo:hi]:
                walked = FOLD.step(walked, r)
            scratch = FOLD.start()
            for r in rows[:hi]:
                scratch = FOLD.step(scratch, r)
            lookup = price_trend_at(walked)
            assert all(lookup(p, d) == rebuilt(scratch, p, d) for p in [*players, "nobody"] for d in days), \
                "price_trend_at equals the last entry on or before the day of a from-scratch rebuild, at any cut"
    series = [ob.Market(at, "", v, "a", "DEL", "RMA") for at, v in (
        ("2026-09-01T0800Z", 100.0), ("2026-09-02T0800Z", 0.0), ("2026-09-03T0800Z", 110.0), ("2026-09-04T0800Z", 120.0),
        ("2026-09-04T1800Z", 125.0), ("2026-09-05T0800Z", 150.0), ("2026-09-06T0800Z", 90.0))]
    expected = {"2026-09-04T0800Z": 1.2 - 1, "2026-09-04T0900Z": 1.2 - 1, "2026-09-04T1800Z": 1.25 - 1, "2026-09-05T0800Z": 1.5 - 1,
                "2026-09-03T0800Z": None, "2026-09-02T0800Z": None}
    for upto in (4, 5, 6, len(series)):
        walked = FOLD.start()
        for r in series[:upto]:
            walked = FOLD.step(walked, r)
        at = price_change_at(walked)
        assert all(at("a", k) == v for k, v in expected.items() if k <= series[upto - 1].observed_at) and at("nobody", "2026-09-04T0800Z") is None, \
            "momentum is the value at the stamp over the value 3 days before (a 0 is no value), the same whatever rows follow and the day's later snapshots"
    steady = [ob.Market("2026-09-%02dT0800Z" % (n + 1), "", v, "a", "DEL", "RMA")
              for n, v in enumerate([100.0, 100.0, 101.0, 103.0, 104.0, 108.0, 109.0])]
    early, final = trends_of(steady, [5])
    shut = {(t.ff_id, t.day) for t in early if t.day < "2026-09-05"}
    assert shut and {t for t in final if (t.ff_id, t.day) in shut} == {t for t in early if (t.ff_id, t.day) in shut}, \
        "rows after a day closes leave its entries unchanged"

    def scratch_series(rows_: list[ob.Market]) -> dict[str, tuple[list[str], list[float]]]:
        out: dict[str, tuple[list[str], list[float]]] = {}
        for r in rows_:
            if r.ff_id and r.value is not None and r.value > 0:
                out.setdefault(r.ff_id, ([], []))[0].append(r.observed_at)
                out[r.ff_id][1].append(r.value)
        return out
    for seed in range(20):
        rng = random.Random(seed)
        played: list[ob.Market] = []
        gone: set[str] = set()
        folded = FOLD.start()
        for n in range(60):
            now = "2026-09-%02dT%02d00Z" % (1 + n // 4, 8 + 3 * (n % 4))
            if n == 30:
                gone = {"p%d" % rng.randrange(6)}
            for ff in ["p%d" % i for i in range(6)] + ["", "p7"]:
                if ff in gone or rng.random() < 0.2:
                    continue
                v = rng.choice([None, 0.0, -1.0, rng.uniform(1.0, 9e6)])
                for r in [ob.Market(now, "", v, ff, "DEL", "RMA")] * rng.choice([1, 1, 2]):
                    played.append(r)
                    folded = FOLD.step(folded, r)
            if rng.random() < 0.3:
                late = ob.Market(now, "", rng.uniform(1.0, 9e6), "p%d" % rng.randrange(6), "DEL", "RMA")
                played.append(late)
                folded = FOLD.step(folded, late)
            assert {k: tuple(v) for k, v in price_values(folded).items()} == {k: tuple(v) for k, v in scratch_series(played).items()}, \
                "the value series folded row by row equals the series rebuilt from the rows, at every prefix"
            expect = scratch_series(played)
            change = price_change_at(folded)
            for ff in ("p0", "p3", "nobody"):
                stamps_, values_ = expect.get(ff, ([], []))
                for probe in (now, "2026-08-30T0000Z"):
                    i = bisect.bisect_right(stamps_, probe)
                    moment = snapshot_stamp(probe)
                    then = 0 if moment is None else bisect.bisect_right(stamps_, stamp(moment - timedelta(days=MOMENTUM_DAYS)))
                    want = values_[i - 1] / values_[then - 1] - 1 if i and then else None
                    assert change(ff, probe) == want, "price_change_at reads the series as the rows give it"

    def mk(at: str, v: dict[str, float | None]) -> list[ob.Market]:
        return [ob.Market(at, "", x, ff, "DEL", "RMA") for ff, x in v.items()]
    small = mk("2026-08-10T0800Z", {"a": 100.0, "b": 7.0}) + mk("2026-08-11T0800Z", {"a": 105.0}) \
        + mk("2026-08-11T2000Z", {"a": 110.0}) + mk("2026-08-12T2000Z", {"a": 0.0}) \
        + mk("2026-08-13T2000Z", {"a": 50.0}) + mk("2026-08-14T0800Z", {"a": 60.0})
    w = price_state(st.world_at(ob.of({"market": small}), "2026-08-14T0900Z", only))
    got = [(x.ff_id, x.n, x.day, None if x.step is None else round(x.step, 4), x.i) for x in price_step(w)]
    assert got == [("a", 0, "2026-08-10", None, None), ("a", 1, "2026-08-11", 10.0, 0), ("a", 2, "2026-08-12", -100.0, 1),
                   ("a", 3, "2026-08-13", None, None), ("b", 0, "2026-08-10", None, None)], \
        "last_snapshot_of_a_day, step_needs_positive_prev"
    assert [round(c.x, 9) for c in price_series(w)[:2]] == [4.0 + 4.0 + 2.0, 0.4 * -20 + 0.4 * 10 + 0.2 * 10], "signal_falls_back"
    dup = small + mk("2026-08-14T0800Z", {"a": 70.0})
    live = price_live(price_state(st.world_at(ob.of({"market": dup}), "2026-08-14T0900Z", only)))
    assert [(round(x.step or 0, 4), x.i) for x in live if x.ff_id == "a"] == [(20.0, 2), (40.0, 2)], "live_rows_not_chained"
    zero = mk("2026-08-10T0800Z", {"a": 100.0}) + mk("2026-08-11T0800Z", {"a": 0.0}) + mk("2026-08-12T0800Z", {"a": 50.0}) \
        + mk("2026-08-13T0800Z", {"a": 10.0})
    zw = price_state(st.world_at(ob.of({"market": zero}), "2026-08-13T0900Z", only))
    assert momentum_pairs(zw)[0].y is None and momentum_sums(zw)[0].sums.sxy == 0.0 and momentum_sums(zw)[0].sums.sxx > 0, "zero_start_no_y"

    def after(rows_: list[ob.Market], cut: str) -> PriceState:
        return price_state(st.world_at(ob.of({"market": rows_}), cut, only))

    def daily(values: list[float], ff: str = "a") -> list[ob.Market]:
        return [r for i, v in enumerate(values) for r in mk("2026-09-%02dT0800Z" % (i + 1), {ff: v})]
    d = ["2026-09-%02d" % n for n in range(1, 7)]
    z = after(daily([100.0, 100.0, 100.0, 110.0, 121.0, 133.0]), "2026-09-06T0900Z")
    assert price_hmax(z) == 1
    got_slope = price_slope(z)
    assert [(x.day, x.slope) for x in got_slope[:2]] == [(d[2], None), (d[3], None)], "slope_none_on_zero_sxx"
    assert got_slope[2].day == d[4] and math.isclose(got_slope[2].slope or 0.0, (4 * 10) / (4 * 4)) \
        and (got_slope[3].day, got_slope[3].slope) == (d[5], momentum(z)[-1].slope), "slope_none_on_zero_sxx"
    t4 = after(daily([100.0, 110.0, 121.0, 133.0]), "2026-09-04T0900Z")
    trend = {x.day: x.trend for x in price_trend_daily(t4)}
    x1 = 0.4 * 10 + 0.4 * 10 + 0.2 * 10
    assert trend[d[1]] == 0.0 and math.isclose(trend[d[2]], 1.0 * x1), "slope_none_on_zero_sxx"
    flat = after(daily([100.0, 100.0, 100.0, 100.0]), "2026-09-04T0900Z")
    assert momentum(flat) == [] and price_series(flat) and all(x.trend == 0.0 for x in price_trend_daily(flat)), \
        "slope_none_on_zero_sxx"

    def counted(counts: list[int]) -> PriceState:
        rows_: list[ob.Market] = []
        for n in range(max(counts, default=0) + 1):
            day = "2026-09-%02d" % (21 + n)
            rows_ += mk(day + "T0800Z", {"q%d" % i: 100.0 * 1.07 ** (n - (max(counts) - c))
                                         for i, c in enumerate(counts) if max(counts) - n <= c})
        return after(rows_, "2026-09-%02dT0900Z" % (21 + max(counts, default=0)))
    assert price_hmax(price_state(st.world_at(ob.of({"market": []}), "2026-09-21T0900Z", only))) == 1, "hmax_median"
    for counts, want in (([3], 1), ([8, 8, 8, 8], 2), ([7, 8], 1), ([16, 4], 2), ([7, 7], 1), ([8, 8], 2)):
        assert price_hmax(counted(counts)) == want, "hmax_median"
    c8 = counted([8, 8])
    assert [len(c8.changes[ff]) for ff in ("q0", "q1")] == [7, 7], "hmax_median"

    g = after(daily([1.1 ** n * 100 for n in range(12)]), "2026-09-12T0900Z")
    ch = price_series(g)
    gdays = sorted({c.day for c in ch})

    def graded(index: int) -> int:
        return sum(1 for b in range(1, len(ch)) if ch[b - 1].day >= gdays[index])
    n_all = [sum(r.n for r in price_grade(g) if r.h == 1 and r.band in {b.name for b in BANDS})]
    assert len(gdays) == 11 and n_all == [graded(11 // 4)] == [8] and graded(len(gdays) // 3) == 7, "grade_days"

    once = [r for n in range(3) for r in mk("2026-08-%02dT0800Z" % (10 + n), {"up": 100.0 * 1.05 ** n, "flat": 100.0, **(
        {"once": 50.0} if n == 0 else {})})]
    seen_obs = price_obs(after(once, "2026-08-12T0900Z"))

    def steps_of(ff: str) -> list[float | None]:
        return [None if o.step is None else round(o.step, 9) for o in sorted(seen_obs, key=lambda o: o.observed_at) if o.ff_id == ff]
    assert (steps_of("once"), steps_of("flat"), steps_of("up")) == ([None], [None, 0.0, 0.0], [None, 5.0, 5.0]), \
        "price_obs_counts_single_sightings"
    spans = price_series(after(daily([100.0, 110.0, 110.0, 110.0, 110.0, 110.0]), "2026-09-06T0900Z"))
    assert [round(c.x, 9) for c in spans] == [10.0, 6.0, 2.0, 0.0, 0.0], "signal_spans_three_updates"

    def run(series: dict[str, list[float]]) -> PriceState:
        return after([r for n in range(max(len(v) for v in series.values()))
                      for r in mk("2026-08-%02dT2359Z" % (10 + n), {k: v[n] for k, v in series.items() if n < len(v)})],
                     "2026-08-30T0000Z")
    by = {k + str(i): [100 * g ** n for n in range(20)] for k, g in (("up", 1.05), ("down", 0.98), ("flat", 1.0)) for i in range(12)}
    mixed = run(by)
    rising = {f.h: f.slope for f in momentum(run({k: v for k, v in by.items() if k.startswith("up")}))}
    assert abs(rising[3] * 5.0 - (1.05 ** 3 - 1) * 100) < 1e-6, "slope_fits_h_update_change"
    fast = {f.h: f.slope for f in momentum(run({"r%d" % i: [100 * 1.15 ** n for n in range(13)] for i in range(3)}))}
    assert abs(fast[2] * 15.0 - (1.15 ** 2 - 1) * 100) < 1e-6, "slope_fits_h_update_change: a rise over several updates is not clipped as one"
    carry = [c.carry for c in price_carry(mixed)]
    assert carry[-1] == 1.0 and 0 < carry[0] < carry[1], "carry_reaches_one"
    trend = {t.ff_id: t.trend for t in price_trend(mixed)}
    assert trend["up0"] > 0 > trend["down0"] and trend["flat0"] == 0.0, "trend_follows_the_signal"
    assert price_trend(after(daily([100.0]), "2026-09-01T0900Z")) == [], "trend_follows_the_signal: one day gives none"
    graded_h1 = [x for x in price_grade(mixed) if x.h == 1 and x.band in {b.name for b in BANDS}]
    assert graded_h1 and all(x.rmse is not None and x.rmse_none is not None and x.rmse < x.rmse_none for x in graded_h1) \
        and any(x.h == 3 for x in price_grade(mixed)), "grade_beats_no_change"
    from ffcore.forecast import set_constants
    with set_constants(PRICE_FOCUS=0.0):
        focused = run(by)
    live_x = {c.ff_id: c.x for c in price_series(focused) if c.day == price_day_now(focused)}
    slope_of = {f.h: f.slope for f in momentum(focused)}
    ahead = price_forecast(focused, None)
    assert ahead and all(abs(e.expected_value - e.value * (1 + slope_of[e.h] * live_x[e.ff_id] / 100)) < 1e-6 for e in ahead), \
        "forecast_follows_slope: the value times one plus slope times signal"
    assert max(e.h for e in ahead) <= max(slope_of) and all(e.spread is not None and e.spread >= 0 for e in ahead), \
        "forecast_follows_slope: nights up to the horizon, each with a spread for a player worth the focus"
    assert all(e.spread is None for e in price_forecast(mixed, None)), "forecast_follows_slope: no spread under the focus"
    soon = _julian(focused.day) + 1.5
    near, held = price_forecast(focused, soon), price_forecast(focused, soon, 100)
    assert price_nights(focused, soon) == min(2, price_hmax(focused)) and max(e.h for e in near) == price_nights(focused, soon), "forecast_stops_at_the_lock"
    assert [e for e in held if e.h <= price_nights(focused, soon)] == near and max(e.h for e in held) == price_hmax(focused), \
        "forecast_floor_reaches_past_the_lock: the rows to the lock are the same, then to the floor or the longest horizon"

    cuts_ = ["2026-%s-%02dT1200Z" % (("09", n) if n <= 30 else ("10", n - 30)) for n in range(2, 41)]
    swept = st.sweep(obs, cuts_, lambda w_: (price_hmax(price_state(w_)), price_state(w_).level,
                                             max(price_state(w_).days, default=0), read(w_)), only)
    seen = [x[0] for x in swept]
    assert seen[-1] > seen[0] and len(set(seen)) >= 3
    for i, (hm, level, widest, facts) in enumerate(swept):
        assert widest <= level <= max(seen[:i + 1]), "level bounded by the horizons in use"
        assert facts == read(st.world_at(obs, cuts_[i], only)), "a cut alone equals the cut inside a sweep"
    _selftest_grade()
    _selftest_cells()
    print("ffcore.price_fold self-test OK")


if __name__ == "__main__":
    _selftest()
