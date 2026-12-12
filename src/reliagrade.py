"""Attendance (grading): how often the owner acts in a window the board advised a move for. The concept is per WINDOW (one attention event
shared by every move of the window), not a multiplier on each move; the word reliability belongs to availgrade's calibration bins.
Named rules, each tested:
  one_event_per_move: a move (kind, player, window_end) is read at its first-cut row only (cut == first_cut); identical rows collapse, so a move is
    counted once however many cuts advised it.
  known_at_asof: a row counts only when it was observed by `asof`: its seen_until (a sell's is the end of the late window plus the feed wait), else its
    window_end, is not after asof.
  window_is_the_unit: a move succeeds (sell: accepted; bid or raise: placed or accepted), fails (a covered none, or late) or is censored (an uncovered
    none); a window's share is its successes over its successes and failures, one observation however many moves it holds; windows with no determined
    move are not counted in p.
  shrunk_toward_the_status_quo: p = (sum of shares + K p0) / (windows + K), (prior_fail, K) = ATTENDANCE_SMOOTH, p0 = 1 - prior_fail / K, the form of
    odds.LAPSE_SMOOTH: with every window attended p is above p0 and rises with the windows, with none it falls, and it tends to the raw rate.
  usable_from_n_min: from N_MIN windows p is the estimate and state is usable; below, p is the prior and state is thin.
  censoring_bounds: lo / hi recompute p with every censored move a failure / a success (a window of censored moves only enters as 0 / 1); censored rows
    never move p, only widen (lo, hi), which contain p and, when thin, the prior.
Contract: attendance_of(rows, kind, asof=...) is one Attendance of the rows of that kind, the same in any order of the rows, pure (no store, no params,
nothing reads it yet)."""
from __future__ import annotations

import math
import sys
from collections import defaultdict
from collections.abc import Iterable
from typing import NamedTuple

from ffcore.conduct import ACCEPTED, BID, LATE, NONE, PLACED, RAISE, SELL
from ffcore.records import Conduct

__all__ = ["ATTENDANCE_SMOOTH", "N_MIN", "Attendance", "attendance_of", "prior_of"]

ATTENDANCE_SMOOTH = (1.0, 20)
N_MIN = 30
USABLE, THIN = "usable", "thin"
SUCCESS, FAILURE, CENSORED = "success", "failure", "censored"


class Attendance(NamedTuple):
    """The attendance of one kind: `p` (shrunk; the prior while thin), the bounds (`lo`, `hi`) the censored moves allow, the `windows` counted in p, the
    `moves` read, the `k` windows of the prior, the `prior` and the `state` (usable or thin)."""
    kind: str
    p: float
    lo: float
    hi: float
    windows: int
    moves: int
    k: int
    prior: float
    state: str


def prior_of(smooth: tuple[float, int] = ATTENDANCE_SMOOTH) -> float:
    """The attendance assumed before evidence: 1 - prior_fail / K."""
    return 1.0 - smooth[0] / smooth[1]


def _verdict(r: Conduct) -> str:
    if r.outcome == NONE:
        return FAILURE if r.covered else CENSORED
    if r.outcome == LATE:
        return FAILURE
    return SUCCESS if r.outcome == ACCEPTED or (r.outcome == PLACED and r.kind != SELL) else FAILURE


def _shrunk(shares: list[float], smooth: tuple[float, int]) -> float:
    return (math.fsum(sorted(shares)) + smooth[1] * prior_of(smooth)) / (len(shares) + smooth[1])


def attendance_of(rows: Iterable[Conduct], kind: str, *, asof: str, smooth: tuple[float, int] = ATTENDANCE_SMOOTH) -> Attendance:
    """The Attendance of `kind` from the rows known at `asof` (rules one_event_per_move to censoring_bounds)."""
    assert kind in (BID, RAISE, SELL), kind
    moves: dict[tuple[str, str], str] = {}
    for r in rows:
        if r.kind == kind and r.cut == r.first_cut and (r.seen_until or r.window_end) <= asof:
            v = _verdict(r)
            moves[(r.window_end, r.player)] = min(moves.get((r.window_end, r.player), v), v)
    windows: dict[str, list[str]] = defaultdict(list)
    for (end, _), v in moves.items():
        windows[end].append(v)
    share = {end: vs.count(SUCCESS) / (len(vs) - vs.count(CENSORED)) for end, vs in windows.items() if len(vs) > vs.count(CENSORED)}
    low = [vs.count(SUCCESS) / len(vs) for vs in windows.values()]
    high = [(len(vs) - vs.count(FAILURE)) / len(vs) for vs in windows.values()]
    prior = prior_of(smooth)
    p, lo, hi = _shrunk(list(share.values()), smooth), _shrunk(low, smooth), _shrunk(high, smooth)
    usable = len(share) >= N_MIN
    return Attendance(kind, p if usable else prior, lo if usable else min(lo, prior), hi if usable else max(hi, prior), len(share), len(moves), smooth[1],
                      prior, USABLE if usable else THIN)


def _selftest() -> None:
    import random

    def row(player: str, end: str, outcome: str, kind: str = SELL, *, covered: bool = True, seen: str | None = None, cut: str = "c1", first: str = "c1",
            n_cuts: int = 1) -> Conduct:
        return Conduct(cut, kind, player, 1.0, None, 1.0, end, first, n_cuts, outcome, None, None, None, seen or end, covered)

    def win(i: int) -> str:
        return "2026-01-%02dT1000Z" % (i + 1)

    def world(n: int, attended: int, kind: str = SELL) -> list[Conduct]:
        return [row("p", win(i), ACCEPTED if i < attended else NONE, kind) for i in range(n)]

    def got(rows: list[Conduct], kind: str = SELL, **kw: object) -> Attendance:
        return attendance_of(rows, kind, asof="2030-01-01T0000Z", **kw)  # type: ignore[arg-type]

    prior = prior_of()
    assert abs(prior - 0.95) < 1e-12 and got([]).p == prior and got([]).state == THIN and got([]).lo <= prior <= got([]).hi, "no rows: the prior, thin, bounds contain it"
    full = [attendance_of(world(n, n), SELL, asof="2030-01-01T0000Z") for n in range(1, 31)]
    assert all(a.p >= prior for a in full) and all(b.windows > a.windows for a, b in zip(full, full[1:])), "all attended: at least the prior"
    big = [got(world(n, n)) for n in (30, 40, 80, 300)]
    assert all(a.state == USABLE for a in big) and all(a.p < b.p < 1.0 for a, b in zip(big, big[1:])), "all attended: p increases with n and stays below 1"
    assert [a.p for a in big] == sorted(a.p for a in big)
    miss = [got(world(n, 0)) for n in (30, 40, 80, 300)]
    assert all(a.p > b.p for a, b in zip(miss, miss[1:])) and miss[0].p < prior, "none attended: p decreases with n"
    thin = got(world(10, 3))
    assert (thin.state, thin.p, thin.windows) == (THIN, prior, 10) and thin.lo <= prior <= thin.hi, "below the floor: the prior, thin"
    for n in (60, 600, 6000):
        raw = 0.8
        e = got(world(n, int(n * raw)))
        assert abs(e.p - raw) < abs(got(world(30, 24)).p - raw) + 1e-9 and abs(e.p - raw) <= abs(prior - raw), "shrinkage: nearer the raw rate as n grows"
    assert abs(got(world(6000, 4800)).p - 0.8) < 0.001, "tends to the raw rate"
    assert got(world(40, 30)).p < got(world(40, 31)).p < got(world(40, 32)).p, "monotone in the successes"

    base = world(40, 30) + [row("q", win(i), ACCEPTED) for i in range(0, 40, 2)]
    e0 = got(base)
    dup = base + [row(r.player, r.window_end, r.outcome) for r in base]
    assert got(dup) == e0, "duplicated rows change nothing"
    twin = [r for r in base] + [row("z" + r.player, r.window_end, r.outcome) for r in base]
    assert got(twin)[:2] == e0[:2] and got(twin).windows == e0.windows and got(twin).p == e0.p, "windows, not moves: a window's moves doubled leave p alone"
    assert got(twin).moves == 2 * e0.moves

    cens = base + [row("c%d" % i, win(i), NONE, covered=False) for i in range(0, 40, 3)] + [row("only", "2026-02-01T0000Z", NONE, covered=False)]
    c = got(cens)
    assert c.p == e0.p and c.windows == e0.windows, "censored rows never move p or the windows counted"
    assert c.lo <= e0.lo <= e0.p <= e0.hi <= c.hi and (c.lo < e0.lo or c.hi > e0.hi), "censored rows widen the bounds, never narrow them"
    assert c.lo <= c.p <= c.hi
    assert got([row("a", win(0), NONE, BID, covered=False)], BID).hi > got([], BID).hi - 1e-12 and got([row("a", win(0), NONE, BID, covered=False)], BID).lo <= got([], BID).lo

    future = base + [row("f%d" % i, "2026-03-%02dT1000Z" % (i + 1), NONE, seen="2026-03-%02dT2000Z" % (i + 1)) for i in range(40)]
    asof = "2026-02-01T0000Z"
    assert attendance_of(future, SELL, asof=asof) == attendance_of(base, SELL, asof=asof), "rows seen after asof are ignored"
    late = [row("s", "2026-01-01T1000Z", ACCEPTED, seen="2026-01-09T1000Z")]
    assert attendance_of(late, SELL, asof="2026-01-05T0000Z").moves == 0 and attendance_of(late, SELL, asof="2026-01-09T1000Z").moves == 1, "a sell is read by its seen_until"

    again = base + [row(r.player, r.window_end, NONE, cut="c2", first="c1", n_cuts=2) for r in base] + [row("orphan", win(1), NONE, cut="c9", first="c8", n_cuts=2)]
    assert got(again) == e0, "a move advised at later cuts is not counted again"
    assert got(world(40, 30, BID), BID).p == got(world(40, 30)).p and got(world(40, 30, BID), SELL).windows == 0, "kinds never mix"
    bids = [row("b", win(i), PLACED, BID) for i in range(1, 31)]
    assert got([row("b", win(0), PLACED, BID), *bids], BID).p > got([row("b", win(0), NONE, BID), *bids], BID).p, "a placed bid is attended, a covered none is not"
    sells = [row("s", win(i), ACCEPTED) for i in range(1, 31)]
    assert got([row("s", win(0), LATE), *sells]).p < got([row("s", win(0), ACCEPTED), *sells]).p, "late is a failure"
    assert got([row("s", win(0), PLACED), *sells]).p == got([row("s", win(0), LATE), *sells]).p, "a sell is not attended by a placed row"
    assert got(world(40, 20), smooth=(1.0, 40)).p > got(world(40, 20)).p, "a larger K holds the estimate nearer the prior"
    for _ in range(20):
        mixed = random.sample(cens + again, len(cens + again))
        assert got(mixed) == got(cens + again), "order-free"
    print("reliagrade.py selftest OK")


if __name__ == "__main__" and "--selftest" in sys.argv:
    _selftest()
