"""What each lock found (ingest): `read` the facts of one minute, `due` the jornadas to write, `lock_check` the LockCheck of a jornada. A fact, no
estimate, no decision reads it.
Named rules, each tested:
  due_is_a_passed_next_lock: a jornada is due when it is done, is not in known, and the NEXT LOCK (lock_after: the chronological one, which odds.jornada_points
    takes as the lock of jornada + 1, the same while locks ascend with the jornada) has passed, which is when its points are known; a jornada with no lock after
    it is never due; nor is one whose lock was read before the first observation (`first`): it could never be written and would be swept on every run.
  points_between_locks: a jornada's points are the team's known points a minute before the next lock less those a minute before its own (points_between).
  worth_is_the_jornada_paid: the jornada pays the eleven fielded at the lock including a match advanced before it (j6, Celta at 09-03: team points between the
    locks 55 = 22 advanced + 33 after, and the eleven's Season.scored 55; the points at the lock's own read do not include it), so worth is the whole
    Season.scored of the eleven; counting only matches after the lock would read 33 against 55 paid.
  voided_is_zero_points_of_a_scoring_eleven: voided only when the team scored 0 and the eleven fielded (the app's) has worth above 0; so voided implies an
    eleven, and the reason (cash below 0) is the row's cash, not an assumption.
  stale_standings_are_unknown: my standings row older than STALE_HOURS at the minute read gives no cash and no points (STALE_HOURS: the observed gaps between
    standings snapshots are 0.7 h at the median and 11.75 h at most since October, the night gap; only 2 of 948 exceed 24 h, 24.2 h and a 58 h outage), so
    a stale read makes no row and the jornada stays due.
  unknown_is_not_written: no cash, or no points at either lock, makes no row.
Contract: lock_check(...) gives the same LockCheck for the same reads and scores whenever it is made; due(...) names each jornada at most once."""
from __future__ import annotations

import datetime as dt
import sys
from collections.abc import Collection, Mapping
from typing import Any, NamedTuple

from ffcore import current, ledger, state
from ffcore import records as rec
from ffcore.parse import snapshot_stamp, stamp
from ffcore.season_facts import lock_after

__all__ = ["FOLDS", "MINUTE", "STALE_HOURS", "Read", "due", "lock_check", "points_between", "read", "read_at"]

MINUTE = dt.timedelta(minutes=1)
STALE_HOURS = 24.0
FOLDS = (*ledger.LEDGER_FACTS, state.latest_fact("api_lineup"))


class Read(NamedTuple):
    """My facts at one minute: cash by the ledger fold and the team's known points (None when the standings do not say or are stale) and the players the
    app had fielded."""
    cash: float | None
    points: float | None
    eleven: frozenset[str]


def read_at(lock: dt.datetime) -> dt.datetime:
    """Where a lock is read: a minute before it."""
    return lock - MINUTE


def points_between(own: float | None, after: float | None) -> float | None:
    """What was scored between two readings of known points (the team's at a lock and at the next): their difference, None unless both are known."""
    return None if own is None or after is None else after - own


def fresh(observed_at: str, cut: str) -> bool:
    """Whether a snapshot is at most STALE_HOURS before the cut."""
    then, now = snapshot_stamp(observed_at), snapshot_stamp(cut)
    return then is not None and now is not None and (now - then).total_seconds() <= STALE_HOURS * 3600


def read(world: state.World, identity: current.Identity, league: ledger.League) -> Read:
    """The Read of the world (my_cash_is_standings_money, stale_standings_are_unknown; points are those of my standings row)."""
    mine = next((s for s in current.standings(world) if s.manager == league.me), None)
    current_row = mine is not None and fresh(mine.observed_at, world.cut)
    return Read(next((c.cash for c in ledger.cash(world, identity, league) if c.manager == league.me), None) if current_row else None,
                mine.team_points if mine is not None and current_row else None,
                frozenset(a.player for a in current.app_lineup(world, identity) if a.player is not None))


def due(locks: Mapping[int, dt.datetime], done: Collection[int], now: dt.datetime, known: Collection[int], first: dt.datetime | None) -> dict[int, dt.datetime]:
    """The jornadas to write, each with the lock after its own (due_is_a_passed_next_lock); `known` the jornadas written, `first` the first moment
    the standings were observed (None: nothing was)."""
    after = {j: lock_after(when, list(locks.values())) for j, when in locks.items()}
    return {j: nxt for j, nxt in after.items() if j in done and nxt is not None and nxt <= now and j not in known and first is not None and read_at(locks[j]) >= first}


def lock_check(jornada: int, lock: dt.datetime, before: Read, after: Read, scored: Mapping[str, Mapping[int, float]]) -> rec.LockCheck | None:
    """The LockCheck of the jornada whose lock is `lock`, from the reads a minute before it and a minute before the next lock, `scored` each player's
    points by jornada (points_between_locks, worth_is_the_jornada_paid, voided_is_zero_points_of_a_scoring_eleven, unknown_is_not_written)."""
    points = points_between(before.points, after.points)
    if before.cash is None or points is None:
        return None
    worth = sum(scored.get(p, {}).get(jornada, 0.0) for p in sorted(before.eleven))
    return rec.LockCheck(stamp(lock), jornada, before.cash, len(before.eleven), worth, points, points == 0 and worth > 0)


def _selftest() -> None:
    import random

    from ffcore import observations as ob

    def at(day: int) -> dt.datetime:
        return dt.datetime(2026, 12, day, 17, 0, tzinfo=dt.timezone.utc)

    first = at(1) - dt.timedelta(days=30)
    locks = {5: at(1), 6: at(8), 7: at(15)}
    assert due(locks, {5, 6}, at(9), set(), first) == {5: at(8)}, "a jornada is due once the lock after its own has passed"
    assert due(locks, {5, 6, 7}, at(20), set(), first) == {5: at(8), 6: at(15)}, "the last lock has none after it: never due"
    assert due(locks, {6}, at(20), set(), first) == {6: at(15)}, "only a done jornada is due"
    assert due(locks, {5, 6}, at(20), {5}, first) == {6: at(15)} and due(locks, {5, 6}, at(20), {5, 6}, first) == {}, "a jornada written is not due again, whatever its lock stamp"
    assert due(locks, {5}, at(8) - MINUTE, set(), first) == {} and due(locks, {5}, at(8), set(), first) == {5: at(8)}, "a lock at the moment has passed"
    assert due(locks, {5, 6}, at(20), set(), None) == {}, "nothing observed: nothing is due"
    assert due(locks, {5, 6}, at(20), set(), at(1)) == {6: at(15)} and due(locks, {5, 6}, at(20), set(), read_at(at(1))) == {5: at(8), 6: at(15)}, \
        "a lock read before the first observation is never due; one read at it is"
    assert due({5: at(8), 6: at(1)}, {5, 6}, at(20), set(), first) == {6: at(8)}, "the next lock is the chronological one, not the next jornada's"

    for _ in range(50):
        a, b, c = random.randint(0, 90), random.randint(0, 90), random.uniform(-1e3, 1e3)
        assert points_between(a + c, b + c) is not None and abs(points_between(a + c, b + c) - points_between(a, b)) < 1e-9, "the points do not depend on where the count starts"  # type: ignore[operator]
    assert points_between(None, 3.0) is None and points_between(3.0, None) is None and points_between(3.0, 8.0) == 5.0

    squad = frozenset("abcdefghijk")
    score = {p: {5: float(i)} for i, p in enumerate(sorted(squad), 1)}
    ok = Read(2e6, 100.0, squad)
    over = Read(None, 160.0, frozenset())
    got = lock_check(5, at(1), ok, over, score)
    assert got == rec.LockCheck(stamp(at(1)), 5, 2e6, 11, 66.0, 60.0, False), "paid points: not voided, whatever the cash"
    voided = lock_check(5, at(1), ok._replace(cash=-1.0), over._replace(points=100.0), score)
    assert voided is not None and voided.voided and voided.points == 0 and voided.worth > 0 and voided.cash < 0, "zero points of a scoring eleven is voided"
    paid = lock_check(5, at(1), ok, over._replace(points=100.0 + 66.0), score)
    assert paid is not None and not paid.voided and paid.worth == paid.points == 66.0, "a jornada that paid the eleven, an advanced match among it, is not voided"
    nothing = lock_check(5, at(1), ok._replace(eleven=frozenset()), over._replace(points=100.0), score)
    assert nothing is not None and not nothing.voided and nothing.eleven == 0, "no eleven fielded: nothing was lost to void"
    blank = lock_check(5, at(1), ok, over._replace(points=100.0), {})
    assert blank is not None and not blank.voided, "an eleven that scored nothing loses nothing"
    for r in (ok._replace(cash=None), ok._replace(points=None)):
        assert lock_check(5, at(1), r, over._replace(points=100.0), score) is None, "an unknown fact makes no row"
    assert lock_check(5, at(1), ok, over._replace(points=None), score) is None

    for _ in range(30):
        cash = random.uniform(-5e6, 5e6)
        eleven = frozenset(random.sample(sorted(squad), random.randint(0, 11)))
        pts = random.choice([0.0, random.uniform(0, 90)])
        pays = {p: {5: random.choice([0.0, 3.0, 6.0])} for p in squad}
        row = lock_check(5, at(1), Read(cash, 10.0, eleven), Read(None, 10.0 + pts, frozenset()), pays)
        assert row is not None
        assert not row.voided or (row.eleven > 0 and row.worth > 0 and row.points == 0), "voided implies an eleven that scored and a team that did not"
        assert rec.decode("lock_check", 1, rec.encode(row).encode()) == row, "a LockCheck round-trips"
    assert lock_check(5, at(1), ok, over, score) == got, "the same reads give the same row"

    tables: dict[str, list[Any]] = {
        "api_standings": [ob.ApiStandings("2026-12-01T1000Z", "laliga", 1, 42.0, 7.0, 0.0, 5e6, "t1", "u1", "ann"), ob.ApiStandings("2026-12-01T1000Z", "laliga", 2, 40.0, 7.0, 0.0, 9e6, "t2", "u2", "bob")],
        "api_lineup": [ob.ApiLineup("2026-12-01T1000Z", "laliga", 5.0, 0.0, pid, "s1", "4-4-2", pid, pid) for pid in ("a1", "a2")],
        "api_teams": [ob.ApiTeams("2026-12-01T1000Z", "laliga", 5.0, 1.0, 0.0, pid, "", "ann", "", "", "", "") for pid in ("a1", "a2", "a3")]}
    obs, identity, mine = ob.of(tables), current.Identity({}, {"a1": "p1", "a2": "p2", "a3": "p3"}), ledger.League("ann", 200e6)
    folds = {n: state.FOLDS[n] for n in FOLDS}
    seen = read(state.world_at(obs, "2026-12-01T1659Z", folds), identity, mine)
    assert seen == Read(5e6, 42.0, frozenset({"p1", "p2"})), "cash from the ledger fold (my standings money), points from my standings row, the eleven the app fielded"
    assert seen.cash == {c.manager: c.cash for c in ledger.cash(state.world_at(obs, "2026-12-01T1659Z", folds), identity, mine)}["ann"]
    edge = "2026-12-02T1000Z"
    assert read(state.world_at(obs, edge, folds), identity, mine).points == 42.0, "a row STALE_HOURS old is read"
    late = read(state.world_at(obs, "2026-12-02T1001Z", folds), identity, mine)
    assert late.cash is None and late.points is None and late.eleven == seen.eleven, "a standings row older than STALE_HOURS gives no cash and no points: no row, due again"
    assert read(state.world_at(obs, "2026-12-01T1659Z", folds), identity, ledger.League("zed", 200e6)).points is None, "a manager with no standings row has no points"
    print("lockcheck.py selftest OK")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
