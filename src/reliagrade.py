"""Attendance (grading): how often the owner acts in a window the board advised a move for. The concept is per WINDOW (one attention event
shared by every move of the window), not a multiplier on each move; the word reliability belongs to availgrade's calibration bins.
A window is the move's `window_end`: for a sell it is the lock, shared by every sale advised for it (windows cluster the sells); a bid or raise
has its own listing close, so its window holds one move and the windows of a kind mean different things. N_MIN windows is about a season of
sells: a thin sell estimate most of the year is the honest state.
Named rules, each tested:
  one_event_per_move: a move (kind, player, window_end) is read at its first-cut row only (cut == first_cut); identical rows collapse, so a move is
    counted once however many cuts advised it; rows of one move that disagree are an error.
  known_at_asof: a row counts only when it was observed by `asof`: the later of its seen_until (a sell's is the end of the late window plus the feed
    wait) and its window_end is not after asof, so a bid is not known before its close. Stamps are read with parse.snapshot_stamp (any digits form).
  window_is_the_unit: a move succeeds (sell: accepted; bid or raise: placed or accepted), fails (a bid or raise none seen where looked, or a late
    sale) or is censored; a window's share is its successes over its successes and failures, one observation however many moves it holds; a window
    with no determined move is not counted in `windows` or p.
  sell_none_is_censored: a sell none may be the offer expiring (it then pays offers.exists again), not inattention: until Conduct says whether the
    offer was alive, a sell none is censored, so it widens the bounds and never moves p.
  no_opportunity_is_censored: a failure of a move first advised less than `min_lead` (MIN_LEAD, one hour) before its window_end could not have been
    attended: it is censored.
  shrunk_toward_the_status_quo: p = (sum of shares + K p0) / (windows + K), (prior_fail, K) = ATTENDANCE_SMOOTH, p0 = 1 - prior_fail / K, the form of
    odds.LAPSE_SMOOTH: with every window attended p is above p0 and rises with the windows, with none it falls, and it tends to the raw rate.
  usable_from_n_min: from N_MIN windows p is the estimate and state is usable; below, p is None (read p only when state is usable) and state is thin.
  censoring_bounds: lo_cens / hi_cens recompute p with every censored move a failure / a success (a window of censored moves only enters as 0 / 1);
    censored rows never move p.
  interval_is_sampling_widened_by_censoring: (lo, hi) is the outer envelope of the 80% Wilson interval of p at windows + K observations and of
    (lo_cens, hi_cens); it contains p, the censoring bounds and, when thin, the prior.
Contract: attendance_of(rows, kind, asof=...) is one Attendance of the rows of that kind, the same in any order of the rows."""
from __future__ import annotations

import datetime as dt
import math
import sys
from collections import defaultdict
from collections.abc import Iterable, Sequence
from typing import NamedTuple

from ffcore.conduct import ACCEPTED, BID, LATE, NONE, PLACED, RAISE, SELL
from ffcore.parse import snapshot_stamp
from ffcore.records import Conduct

__all__ = ["ATTENDANCE_SMOOTH", "GRID_K", "MIN_LEAD", "N_MIN", "Attendance", "attendance_grid", "attendance_of", "prior_of"]

ATTENDANCE_SMOOTH = (1.0, 20)
GRID_K = (10, 20, 40)
N_MIN = 30
MIN_LEAD = dt.timedelta(hours=1)
Z80 = 1.2815515655446004
USABLE, THIN = "usable", "thin"
SUCCESS, FAILURE, CENSORED = "success", "failure", "censored"


class Attendance(NamedTuple):
    """The attendance of one kind at `asof`. Read `p` only when `state` is usable (None while thin; `prior` is always the status quo). (`lo`, `hi`) is the
    80% sampling interval widened by the censoring envelope (`lo_cens`, `hi_cens`: every censored move a failure / a success), `windows` the windows
    counted in p, `moves` every move read, `censored_moves` and `censored_windows` (windows with no determined move) what the bounds rest on, `k` the
    windows of the prior, `n_min` the windows needed and `asof` the stamp the rows were read at."""
    kind: str
    p: float | None
    prior: float
    lo: float
    hi: float
    lo_cens: float
    hi_cens: float
    windows: int
    moves: int
    censored_moves: int
    censored_windows: int
    k: int
    n_min: int
    asof: str
    state: str


def prior_of(smooth: tuple[float, int] = ATTENDANCE_SMOOTH) -> float:
    """The attendance assumed before evidence: 1 - prior_fail / K."""
    return 1.0 - smooth[0] / smooth[1]


def _at(s: str | None, what: str) -> dt.datetime:
    got = snapshot_stamp(s or "")
    if got is None:
        raise ValueError("%s is not a stamp: %r" % (what, s))
    return got


def _verdict(r: Conduct, min_lead: dt.timedelta) -> str:
    if r.outcome == NONE:
        v = FAILURE if r.covered and r.kind != SELL else CENSORED
    elif r.outcome == LATE and r.kind == SELL:
        v = FAILURE
    elif r.outcome == ACCEPTED or (r.outcome == PLACED and r.kind != SELL):
        return SUCCESS
    else:
        raise ValueError("outcome %r cannot be of a %s" % (r.outcome, r.kind))
    return CENSORED if v == FAILURE and _at(r.window_end, "window_end") - _at(r.first_cut, "first_cut") < min_lead else v


def _shrunk(shares: Sequence[float], smooth: tuple[float, int]) -> float:
    return (math.fsum(sorted(shares)) + smooth[1] * prior_of(smooth)) / (len(shares) + smooth[1])


def _wilson(q: float, n: float) -> tuple[float, float]:
    z2 = Z80 * Z80
    centre = (q + z2 / (2 * n)) / (1 + z2 / n)
    half = Z80 * math.sqrt(q * (1 - q) / n + z2 / (4 * n * n)) / (1 + z2 / n)
    return max(centre - half, 0.0), min(centre + half, 1.0)


def attendance_of(rows: Iterable[Conduct], kind: str, *, asof: str, smooth: tuple[float, int] = ATTENDANCE_SMOOTH,
                  min_lead: dt.timedelta = MIN_LEAD) -> Attendance:
    """The Attendance of `kind` from the rows known at `asof` (rules one_event_per_move to interval_is_sampling_widened_by_censoring). ValueError for a
    kind that is no kind, a smooth outside 0 <= prior_fail < K, an unreadable stamp, an outcome the kind cannot have and rows of a move that disagree."""
    if kind not in (BID, RAISE, SELL):
        raise ValueError("kind %r" % kind)
    if not 0 <= smooth[0] < smooth[1]:
        raise ValueError("smooth %r needs 0 <= prior_fail < K" % (smooth,))
    now = _at(asof, "asof")
    moves: dict[tuple[str, str], str] = {}
    for r in rows:
        if r.kind != kind or r.cut != r.first_cut:
            continue
        if max(_at(r.window_end, "window_end"), snapshot_stamp(r.seen_until or "") or _at(r.window_end, "window_end")) > now:
            continue
        v, k = _verdict(r, min_lead), (r.window_end, r.player)
        if moves.setdefault(k, v) != v:
            raise ValueError("rows of the move %r disagree" % (k,))
    windows: dict[str, list[str]] = defaultdict(list)
    for (end, _), v in moves.items():
        windows[end].append(v)
    share = [vs.count(SUCCESS) / (len(vs) - vs.count(CENSORED)) for vs in windows.values() if len(vs) > vs.count(CENSORED)]
    low = [vs.count(SUCCESS) / len(vs) for vs in windows.values()]
    high = [(len(vs) - vs.count(FAILURE)) / len(vs) for vs in windows.values()]
    prior = prior_of(smooth)
    p, lo_c, hi_c = _shrunk(share, smooth), _shrunk(low, smooth), _shrunk(high, smooth)
    n_eff = len(share) + smooth[1]
    lo, hi = min(_wilson(p, n_eff)[0], lo_c), max(_wilson(p, n_eff)[1], hi_c)
    usable = len(share) >= N_MIN
    return Attendance(kind, p if usable else None, prior, lo if usable else min(lo, prior), hi if usable else max(hi, prior), lo_c, hi_c, len(share),
                      len(moves), sum(v == CENSORED for v in moves.values()), len(windows) - len(share), smooth[1], N_MIN, asof, USABLE if usable else THIN)


def attendance_grid(rows: Iterable[Conduct], kind: str, asof: str, ks: Sequence[int] = GRID_K) -> tuple[Attendance, ...]:
    """The Attendance for each K of `ks` windows of prior, all at the prior ATTENDANCE_SMOOTH holds (the one free parameter laid out)."""
    held = list(rows)
    q = 1.0 - prior_of()
    return tuple(attendance_of(held, kind, asof=asof, smooth=(q * k, k)) for k in ks)


def _selftest() -> None:
    import itertools
    import random

    from ffcore.parse import stamp

    day0 = dt.datetime(2026, 1, 2, 10, 0, tzinfo=dt.timezone.utc)
    start = "2026-01-01T0000Z"
    far = "2100-01-01T0000Z"

    def win(i: int) -> str:
        return stamp(day0 + dt.timedelta(days=i))

    def row(player: str, end: str, outcome: str, kind: str = BID, *, covered: bool = True, seen: str | None = None, cut: str = start, first: str = start,
            n_cuts: int = 1) -> Conduct:
        return Conduct(cut=cut, kind=kind, player=player, advised=1.0, held=None, net=1.0, window_end=end, first_cut=first, n_cuts=n_cuts, outcome=outcome,
                       lo=None, at=None, amount=None, seen_until=seen or end, covered=covered)

    def world(n: int, attended: int, kind: str = BID) -> list[Conduct]:
        miss = LATE if kind == SELL else NONE
        return [row("p", win(i), ACCEPTED if i < attended else miss, kind) for i in range(n)]

    def got(rows: Sequence[Conduct], kind: str = BID, **kw: object) -> Attendance:
        return attendance_of(rows, kind, asof=far, **kw)  # type: ignore[arg-type]

    def p_of(a: Attendance) -> float:
        assert a.p is not None and a.state == USABLE
        return a.p

    prior = prior_of()
    e = got([])
    assert abs(prior - 0.95) < 1e-12 and (e.p, e.prior, e.state, e.windows, e.n_min, e.asof) == (None, prior, THIN, 0, N_MIN, far) and e.lo <= prior <= e.hi, \
        "no rows: p None, the prior, thin, an interval containing the prior"
    assert all(got(world(n, n)).state == THIN and got(world(n, n)).p is None for n in range(1, N_MIN)), "below N_MIN windows p is not given"
    big = [got(world(n, n)) for n in (30, 40, 80, 300)]
    assert all(p_of(a) >= prior for a in big) and all(p_of(a) < p_of(b) < 1.0 for a, b in zip(big, big[1:])), "all attended: at least the prior, rising with n"
    miss = [got(world(n, 0)) for n in (30, 40, 80, 300)]
    assert all(p_of(a) > p_of(b) for a, b in zip(miss, miss[1:])) and p_of(miss[0]) < prior, "none attended: p falls with n"
    assert abs(p_of(got(world(6000, 4800))) - 0.8) < 0.001, "tends to the raw rate"
    assert abs(p_of(got(world(600, 480))) - 0.8) < abs(p_of(got(world(60, 48))) - 0.8) < abs(prior - 0.8), "shrinkage monotone in n toward the raw rate"
    assert p_of(got(world(40, 30))) < p_of(got(world(40, 31))) < p_of(got(world(40, 32))), "monotone in the successes"
    full = got(world(30, 30))
    assert full.lo < p_of(full) < full.hi and full.lo_cens == full.hi_cens == p_of(full), "no censoring is still an interval: sampling noise"

    base = world(40, 30) + [row("q", win(i), ACCEPTED) for i in range(0, 40, 2)]
    e0 = got(base)
    assert got(base + [row(r.player, r.window_end, r.outcome) for r in base]) == e0, "duplicated rows change nothing"
    twin = got(base + [row("z" + r.player, r.window_end, r.outcome) for r in base])
    assert twin.p == e0.p and twin.windows == e0.windows and twin.moves == 2 * e0.moves and (twin.lo, twin.hi) == (e0.lo, e0.hi), \
        "windows, not moves: doubling the moves of every window leaves the estimate alone"
    uneven = [row("a%d" % i, win(0), ACCEPTED) for i in range(4)] + [row("b0", win(1), ACCEPTED)] + [row("b%d" % i, win(1), NONE) for i in (1, 2, 3)] \
        + [row("c", win(i), ACCEPTED) for i in range(2, 30)]
    assert abs(p_of(got(uneven)) - (1 + 0.25 + 28 + 19) / 50) < 1e-12, "a window's share is one observation whatever its size"

    cens = base + [row("c%d" % i, win(i), NONE, covered=False) for i in range(0, 40, 3)] + [row("only", win(50), NONE, covered=False)]
    c = got(cens)
    assert (c.p, c.windows) == (e0.p, e0.windows) and c.moves == e0.moves + 15 and c.censored_moves == 15 and c.censored_windows == 1, \
        "censored moves leave p and windows alone; moves count them; the all-censored window is not a window of p"
    assert c.lo_cens < e0.lo_cens <= p_of(e0) <= e0.hi_cens < c.hi_cens and c.lo <= e0.lo and c.hi >= e0.hi, "censored rows widen, never narrow"
    assert c.lo <= c.lo_cens <= p_of(c) <= c.hi_cens <= c.hi

    assert got(base + [row("s", win(i), NONE, SELL) for i in range(5)] + [row("s", win(i), ACCEPTED, SELL) for i in range(5, 35)], SELL).censored_moves == 5
    sells = [row("s", win(i), ACCEPTED, SELL) for i in range(30)]
    sn = got(sells + [row("t", win(i), NONE, SELL) for i in range(0, 30, 2)], SELL)
    assert sn.p == got(sells, SELL).p and sn.lo_cens < got(sells, SELL).lo_cens and sn.censored_moves == 15, "a sell none is censored (the offer may have expired)"
    assert p_of(got(sells + [row("t", win(0), LATE, SELL)], SELL)) < p_of(got(sells, SELL)), "a late sale is a failure"

    small = [row("f%d" % i, win(i), ACCEPTED if i % 3 else NONE) for i in range(30)]
    held = [row("k%d" % i, win(40 + i), NONE, covered=False) for i in range(5)] + [row("m%d" % i, win(i), NONE, covered=False) for i in (0, 1, 2)]
    ps = []
    for fill in itertools.product((ACCEPTED, NONE), repeat=len(held)):
        ps.append(p_of(got(small + [r._replace(outcome=o, covered=True) for r, o in zip(held, fill)])))
    sure = got(small + held)
    assert abs(sure.lo_cens - min(ps)) < 1e-12 and abs(sure.hi_cens - max(ps)) < 1e-12, "the censoring bounds are the extremes of every completion"
    assert all(sure.lo_cens - 1e-12 <= x <= sure.hi_cens + 1e-12 for x in ps) and sure.lo <= min(ps) and max(ps) <= sure.hi, "every completion inside (lo, hi)"

    future = base + [row("f%d" % i, win(60 + i), NONE, seen=win(60 + i)) for i in range(40)]
    assert attendance_of(future, BID, asof=win(45)) == attendance_of(base, BID, asof=win(45)), "rows seen after asof are ignored"
    one = [row("a", "2026-03-01T1000Z", ACCEPTED, seen="2026-03-01T0950Z")]
    assert attendance_of(one, BID, asof="2026-03-01T0955Z").moves == 0 and attendance_of(one, BID, asof="2026-03-01T1000Z").moves == 1, \
        "a bid row is not known before its close"
    late = [row("s", "2026-01-05T1000Z", ACCEPTED, SELL, seen="2026-01-09T1000Z")]
    assert attendance_of(late, SELL, asof="2026-01-05T2000Z").moves == 0 and attendance_of(late, SELL, asof="2026-01-09T1000Z").moves == 1, \
        "a sell is read by its seen_until"
    assert attendance_of(late, SELL, asof="2026-01-09 10:00:00").moves == 1 and attendance_of(late, SELL, asof="2026-01-09 09:59:00").moves == 0, \
        "stamps of other forms read as their digits"

    again = base + [row(r.player, r.window_end, NONE, cut="2026-01-01T0100Z", n_cuts=2) for r in base] + [row("orphan", win(1), NONE, cut="2026-01-01T0900Z", first="2026-01-01T0800Z")]
    assert got(again) == e0, "a move advised at later cuts is not counted again"

    near = [row("n", win(0), NONE, cut="x", first=stamp(day0 - dt.timedelta(minutes=20)))._replace(cut=stamp(day0 - dt.timedelta(minutes=20)))]
    assert got(near).censored_moves == 1 and got(near, min_lead=dt.timedelta(0)).censored_moves == 0, "a failure with no time to act is censored; the lead is a keyword"
    short = row("n", win(0), ACCEPTED, first=stamp(day0 - dt.timedelta(minutes=20)))._replace(cut=stamp(day0 - dt.timedelta(minutes=20)))
    assert got([short]).windows == 1, "a success with a short lead is still a success"

    assert got(world(40, 30, BID), SELL).windows == 0 and got(world(40, 30), RAISE).moves == 0, "kinds never mix"
    for bad in (lambda: got(world(3, 3), "buy"), lambda: got(world(3, 3), smooth=(20.0, 20)), lambda: got(world(3, 3), smooth=(-1.0, 20)),
                lambda: got([row("a", win(0), "weird")]), lambda: got([row("a", win(0), PLACED, SELL)], SELL), lambda: got([row("a", win(0), LATE)]),
                lambda: attendance_of([], BID, asof="soon"), lambda: got([row("a", win(0), ACCEPTED), row("a", win(0), NONE)])):
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("a bad input is a ValueError")
    for _ in range(20):
        mixed = random.sample(cens + again, len(cens + again))
        assert got(mixed) == got(cens + again), "order-free"
    grid = attendance_grid(base, BID, far)
    assert [g.k for g in grid] == [10, 20, 40] and len({g.prior for g in grid}) == 1 and grid[1] == e0, "the grid is K laid out at one prior"
    assert abs(p_of(grid[0]) - 0.75) < abs(p_of(grid[1]) - 0.75) < abs(p_of(grid[2]) - 0.75) and p_of(grid[2]) > p_of(grid[0]), "a larger K holds p nearer the prior"

    truth, hit, trials = 0.8, 0, 400
    for seed in range(trials):
        rng = random.Random(seed)
        a = got([row("p", win(i), ACCEPTED if rng.random() < truth else NONE) for i in range(100)])
        hit += a.lo <= truth <= a.hi
    assert 0.65 <= hit / trials <= 0.97, "a synthetic owner who attends 0.8 is inside the interval at about the nominal rate (%.2f)" % (hit / trials)
    print("reliagrade.py selftest OK (coverage %.2f)" % (hit / trials))


if __name__ == "__main__" and "--selftest" in sys.argv:
    _selftest()
