"""The season's facts as of a cut (ingest): the calendar, the games, the points credited and the squads, each a fold
over the observations or a selector over the World's folds (state.py). Reads only matches, points, starters and the
market's club of a player; every selector is a pure function of the World (and, for players, of an identity).

Folds (registered): kickoffs, first_results, points_changes, season_last. Selectors: kickoffs, blind_results,
jornada_calendar, unclear_blocks, round_locks, effective_deadline, next_deadline, clubs_played, club_fixture, jornadas_done, club_games, counts, scored, counted,
squad_minutes, appearances, player_jornadas, known_points, played_points, season_record, pick, last_season, listing_close. An Identity (current.py) maps a starter's
(player_slug, player_name, team_slug), through its ff map, to his player id.

Two readings of the points, chosen by the reader and never mixed: `scored` is what each player did in every match played, whenever it
was (season_record and played_points, the forecast's rates and spread read it); `counted` is what the jornada's credit paid, the matches
that count for it (`counts`; player_jornadas, which grading's Season.scored reads). The fixtures, clubs played, calendar state and
squads of a jornada read `counting_games` or `games` the same way.

Named rules, each tested:
  utc_stamp       a kickoff text is read in UTC (a text without a zone is UTC) and stamped YYYY-MM-DDTHHMMZ;
                  text that is not an instant has no stamp.
  julian_day      a kickoff's julian day is (unix milliseconds, rounded to the millisecond, + 210866760000000) / 86400000.
  newest_kickoff  a fixture's kickoff is the newest row's that has a jornada and a stamp; a played match's page that
                  drops it leaves the last one.
  first_seen      a fixture with no kickoff ever seen counts as played when its result was first seen; ties between
                  rows of one stamp go to the first stored.
  first_fetch     a player's points are credited only from changes after the season's first fetch, except a single
                  game seen at it, which goes to his club's first jornada.
  last_game       a change is credited to the jornada of the club's latest game at or before the stamp it was seen
                  (the latest kickoff, ties to the higher jornada); a player with no club in the market is credited
                  against all clubs' games.
  one_per_fixture two fixtures of a club in one jornada are two rows.
  league_listings_only            a listing counts for listing_close only with seller marketPlayerLeague, a known player,
                                  a sale_price present and not 0, and a non-empty expires_at; a player's close is the latest
                                  of his counted listings' julian days.
  close_group_keeps_unparseable   a player whose counted listings all expire at a text that is not an instant has a
                                  ListingClose with t None.
  pick_pulls_toward_neutral       pick is (pick_k * neutral_start / 100 + apps) / (pick_k + squads): his appearances over matchday
                                  squads pulled toward neutral_start percent, worth pick_k matches; no squads: neutral_start / 100.
  counts_is_before_the_credit     a match counts for its jornada unless it kicks off after the jornada's end (the credit is paid then);
                                  such a match is no fixture or club played of that jornada, does not keep it open (state, next) and has no points or squad in player_jornadas
                                  (`counted`); scored, season_record and played_points still read it: what a player did teaches his rate.
  known_is_a_played_match         known_points has a row for a (player, jornada) only when the jornada locks after the cut and the player's club has played its
                                  counting match in it (clubs_played); its pts is his player_jornadas points there, which is what that match pays: a fact, no
                                  forecast; a player may also have a fixture left in it (two counting matches of his club), the reader adds the two.
  played_is_scored_and_appeared   played_points has a row only for a (player, jornada) with BOTH a scored row and an
                                  appearance; its pts is the sum of his scored rows only (None if all are None)."""
from __future__ import annotations

import bisect
import random
import sys
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any, NamedTuple

from ffcore import observations as ob
from ffcore import state as st
from ffcore.current import Identity, listings, player_club
from ffcore.parse import INSTANTS, snapshot_stamp
from ffcore.rules import MATCH_LEN, block_is_clear, main_block
from stats import shrink

STAMP = "%Y-%m-%dT%H%MZ"
JULIAN_EPOCH_MS = 210866760000000
UNIX_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
ANY_CLUB = "*"


class Kickoff(NamedTuple):
    home: str
    away: str
    jornada: int
    kick: str
    t: float


class Blind(NamedTuple):
    home: str
    away: str
    jornada: int
    seen: str


class Calendar(NamedTuple):
    jornada: int
    lock: str | None
    deadline: str | None
    end: str | None
    next: str | None
    state: str


class RoundLock(NamedTuple):
    jornada: int
    lock: str
    deadline: str


class NextDeadline(NamedTuple):
    deadline: str | None
    t: float | None


class ClubPlayed(NamedTuple):
    jornada: int
    club: str


class Fixture(NamedTuple):
    jornada: int
    club: str
    opp: str
    kick: str | None


class ClubGame(NamedTuple):
    club: str
    jornada: int
    at: str
    counts: bool


class Change(NamedTuple):
    player: str
    at: str
    id: int
    pts: float | None


class Scored(NamedTuple):
    player: str
    jornada: int
    pts: float | None
    at: str
    id: int


class SquadMinutes(NamedTuple):
    match_id: str
    team_slug: str
    player_slug: str
    player: str | None
    jornada: int
    mins: float


class Appearance(NamedTuple):
    player: str
    jornada: int


class PlayerJornada(NamedTuple):
    player: str
    jornada: int
    pts: float | None


class PlayedPoints(NamedTuple):
    player: str
    jornada: int
    pts: float | None


class SeasonRecord(NamedTuple):
    player: str
    pts: float | None
    apps: float
    squads: float


class LastSeason(NamedTuple):
    ff_id: str
    pts: float | None
    pj: float | None


class PointsChanges(NamedTuple):
    first: dict[str, str]
    prev: dict[tuple[str, str], tuple[float | None, float | None]]
    changes: dict[str, list[Change]]
    rows: int


class ListingClose(NamedTuple):
    player: str
    t: float | None


@lru_cache(maxsize=INSTANTS)
def _utc(text: str | None) -> datetime | None:
    """The UTC instant of a kickoff or listing text (no zone means UTC), None when it is not one. Pure and memoised,
    like utc_stamp, julian_day, stamp_jd and parse.snapshot_stamp: a text has one reading, held at most INSTANTS texts."""
    if not text:
        return None
    try:
        t = datetime.fromisoformat(text)
    except ValueError:
        return None
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)


def lock_after(at: datetime, locks: Sequence[datetime]) -> datetime | None:
    """The first of the locks strictly after at (a lock at at itself is not after it), or None if none is."""
    return min((x for x in locks if x > at), default=None)


@lru_cache(maxsize=INSTANTS)
def utc_stamp(text: str | None) -> str | None:
    """The stamp YYYY-MM-DDTHHMMZ (UTC) of an instant's text, None when it is not one."""
    t = _utc(text)
    return None if t is None else t.strftime(STAMP)


@lru_cache(maxsize=INSTANTS)
def julian_day(text: str | None) -> float | None:
    """The julian day of an instant's text (rounded to the millisecond), None when it is not one."""
    t = _utc(text)
    if t is None:
        return None
    millis = ((t - UNIX_EPOCH) // timedelta(microseconds=1) + 500) // 1000
    return (millis + JULIAN_EPOCH_MS) / 86400000.0


@lru_cache(maxsize=INSTANTS)
def stamp_jd(s: str | None) -> float | None:
    """A snapshot stamp (2026-11-01T2224Z, or with seconds, as snapshot_stamp reads it) as a julian day,
    None if it is not one."""
    t = snapshot_stamp(s) if s else None
    return None if t is None else t.timestamp() / 86400.0 + 2440587.5


def _kickoffs_step(state: dict[tuple[str, str], Kickoff], row: ob.Matches) -> dict[tuple[str, str], Kickoff]:
    kick = utc_stamp(row.kickoff)
    if row.jornada is not None and kick is not None:
        state[(row.home, row.away)] = Kickoff(row.home, row.away, row.jornada, kick, julian_day(row.kickoff) or 0.0)
    return state


def _first_results_step(state: dict[tuple[str, str], Blind], row: ob.Matches) -> dict[tuple[str, str], Blind]:
    if row.score != "" and row.jornada is not None:
        state.setdefault((row.home, row.away), Blind(row.home, row.away, row.jornada, row.observed_at))
    return state


def _points_step(state: PointsChanges, row: ob.Points) -> PointsChanges:
    first = state.first.setdefault(row.season, row.observed_at)
    if row.ff_id != "":
        key = (row.season, row.ff_id)
        points0, games0 = state.prev.get(key, (0.0, 0.0))
        state.prev[key] = (row.points, row.games)
        changed = not (row.points == points0 and row.games == games0)
        if changed and (row.observed_at > first or (row.games is not None and row.games <= 1)):
            pts = None if row.points is None or points0 is None else row.points - points0
            state.changes.setdefault(row.season, []).append(Change(row.ff_id, row.observed_at, state.rows + 1, pts))
    return state._replace(rows=state.rows + 1)


def _season_last_step(state: dict[str, dict[str, ob.Points]], row: ob.Points) -> dict[str, dict[str, ob.Points]]:
    state.setdefault(row.season, {})[row.ff_id] = row
    return state


KICKOFFS = st.register(st.Fold("kickoffs", "matches", dict, _kickoffs_step)).fact
FIRST_RESULTS = st.register(st.Fold("first_results", "matches", dict, _first_results_step)).fact
POINTS_CHANGES = st.register(st.Fold("points_changes", "points", lambda: PointsChanges({}, {}, {}, 0), _points_step)).fact
SEASON_LAST = st.register(st.Fold("season_last", "points", dict, _season_last_step)).fact


def kickoffs(world: st.World) -> tuple[Kickoff, ...]:
    """Each fixture's newest kickoff at the cut (rule newest_kickoff), in no particular order."""
    return tuple(st.fact(world, KICKOFFS).values())


def blind_results(world: st.World) -> tuple[Blind, ...]:
    """The fixtures with a score seen and no kickoff ever seen, each with when its first result was seen (rule
    first_seen)."""
    known = st.fact(world, KICKOFFS)
    return tuple(b for key, b in st.fact(world, FIRST_RESULTS).items() if key not in known)


class Match(NamedTuple):
    jornada: int
    match_id: str
    home: str
    away: str
    score: str


class Game(NamedTuple):
    jornada: int
    match_id: str
    home: str
    away: str
    score: str
    at: str | None
    counts: bool


class Span(NamedTuple):
    start: str | None
    first: str | None
    end: str | None
    blind: bool


def _matches(world: st.World) -> tuple[Match, ...]:
    return tuple(Match(m.jornada, m.match_id, m.home, m.away, m.score) for m in st.latest(world, "matches")
                 if m.jornada is not None)


def counts(end: str | None, at: str | None) -> bool:
    """Whether a match that counts as played at `at` (a stamp; None: not known) counts for a jornada whose credit is paid after
    `end` (its main block's last kickoff; None with a blind result): it does unless `at` is after `end`. The one definition, read once
    per game by `games`; a match that does not count is no fixture, club played, squad or points of its jornada, and does not keep
    the jornada open (it scores for no one). It follows the block, so a changed rules.BLOCK_GAP or a jornada whose block is unclear
    (unclear_blocks: two clusters of near-equal size) changes which matches count; a jornada with a blind result counts all."""
    return end is None or at is None or at <= end


def _spans(world: st.World) -> dict[int, Span]:
    kicks = st.fact(world, KICKOFFS)
    blind = {b.jornada for b in blind_results(world)}
    stamps: dict[int, dict[float, str]] = {}
    times: dict[int, list[float]] = {}
    for m in _matches(world):
        stamps.setdefault(m.jornada, {})
        times.setdefault(m.jornada, [])
        found = kicks.get((m.home, m.away))
        if found is not None:
            stamps[m.jornada][found.t] = found.kick
            times[m.jornada].append(found.t)
    out = {}
    for j, ts in times.items():
        block = main_block(ts)
        known = j not in blind
        out[j] = Span(None if block is None else stamps[j][block[0]], min(stamps[j].values(), default=None),
                      None if block is None or not known else stamps[j][block[1]], not known)
    return out


def _games(world: st.World, spans: Mapping[int, Span]) -> tuple[Game, ...]:
    kicks = st.fact(world, KICKOFFS)
    first = st.fact(world, FIRST_RESULTS)
    out = []
    for m in _matches(world):
        found, seen = kicks.get((m.home, m.away)), first.get((m.home, m.away))
        at = found.kick if found is not None else (seen.seen if seen is not None else None)
        out.append(Game(m.jornada, m.match_id, m.home, m.away, m.score, at, counts(spans[m.jornada].end, at)))
    return tuple(out)


@st.per_cut
def games(world: st.World) -> tuple[Game, ...]:
    """Each current match with a jornada: when it counts as played (its kickoff, else when its result was first seen; None
    with neither) and whether it counts for its jornada (`counts`)."""
    return _games(world, _spans(world))


@st.per_cut
def counting_games(world: st.World) -> tuple[Game, ...]:
    """The `games` that count for their jornada (`counts`): the matches the jornada's credit, squads, fixtures and state read."""
    return tuple(g for g in games(world) if g.counts)


@st.per_cut
def jornada_calendar(world: st.World) -> tuple[Calendar, ...]:
    """One row a jornada of the current matches, by jornada: its lock (the first kickoff of its main block, rules.main_block; None
    with a blind result: the freeze of the eleven and the valuation read it), its deadline (the earliest known kickoff, so not after
    the lock; None with a blind result: when cash must be >= 0 and a buy is late; the loss is asymmetric, a jornada voided by cash
    below 0 when the app locks earlier than the block rule says, so the deadline is the earlier moment), its end (the last kickoff
    of the block, None with a blind result: some kickoffs unknown; a moved match sets neither), the next kickoff of a match to
    play that counts (None with none, a match put back past the credit not included), and its state over the matches that count:
    done (every one scored), behind (started before the latest start at or before the cut, one left), under way (started, one left),
    ahead. A match put back past the credit (`counts`) neither keeps its jornada open nor is its next kickoff."""
    spans = _spans(world)
    left: dict[int, int] = dict.fromkeys(spans, 0)
    unplayed: dict[int, list[str]] = {}
    for g in _games(world, spans):
        if g.counts:
            left[g.jornada] += g.score == ""
            if g.score == "" and g.at is not None:
                unplayed.setdefault(g.jornada, []).append(g.at)
    last = max((sp.start for sp in spans.values() if sp.start is not None and sp.start <= world.cut), default=None)
    out = []
    for jornada in sorted(spans):
        sp = spans[jornada]
        if left[jornada] == 0:
            state = "done"
        elif sp.start is not None and last is not None and sp.start < last:
            state = "behind"
        elif sp.start is not None and sp.start <= world.cut:
            state = "under way"
        else:
            state = "ahead"
        out.append(Calendar(jornada, None if sp.blind else sp.start, None if sp.blind else sp.first, sp.end,
                            min(unplayed.get(jornada, ()), default=None), state))
    return tuple(out)


def unclear_blocks(world: st.World) -> tuple[int, ...]:
    """The jornadas not done whose known kickoffs do not make a clear main block (rules.block_is_clear): their lock is a guess."""
    kicks = st.fact(world, KICKOFFS)
    open_ = {c.jornada for c in jornada_calendar(world) if c.state != "done"}
    times: dict[int, list[float]] = {}
    for m in _matches(world):
        if m.jornada in open_ and (m.home, m.away) in kicks:
            times.setdefault(m.jornada, []).append(kicks[(m.home, m.away)].t)
    return tuple(j for j in sorted(times) if not block_is_clear(times[j]))


def round_locks(world: st.World) -> tuple[RoundLock, ...]:
    """When each jornada locks (and its deadline), those with a lock known."""
    return tuple(RoundLock(c.jornada, c.lock, c.deadline or c.lock) for c in jornada_calendar(world) if c.lock is not None)


def effective_deadline(r: RoundLock, cut: str) -> str:
    """When cash must be >= 0 for the jornada r, as of the cut: its deadline while that is still ahead, else its lock (a deadline that
    has passed says nothing about the block's start). The one definition; locks_of and next_deadline read it. A late buy is not this:
    a close after the cut is after a passed deadline too, so late_arrivals reads Calendar.deadline as it is."""
    return r.deadline if r.deadline > cut else r.lock


def next_deadline(world: st.World) -> NextDeadline:
    """The first effective_deadline after the cut of the jornadas still to lock, and its julian day; both None once none is left.
    What the prices run up to and what the cash must be ready for, not the freeze (round_locks)."""
    after = [effective_deadline(r, world.cut) for r in round_locks(world) if r.lock > world.cut]
    if not after:
        return NextDeadline(None, None)
    return NextDeadline(min(after), stamp_jd(min(after)))


def _unfinished(world: st.World) -> tuple[Game, ...]:
    state = {c.jornada: c.state for c in jornada_calendar(world)}
    return tuple(g for g in counting_games(world) if state[g.jornada] != "done")


@st.per_cut
def clubs_played(world: st.World) -> tuple[ClubPlayed, ...]:
    """The clubs with a scored match that counts (`counts`) in each jornada not done, by jornada then club."""
    open_matches = _unfinished(world)
    pairs = {ClubPlayed(m.jornada, club) for m in open_matches if m.score != "" for club in (m.home, m.away) if club != ""}
    return tuple(sorted(pairs))


def club_fixture(world: st.World) -> tuple[Fixture, ...]:
    """Each club's match still to play that counts (`counts`: not one put back past its jornada's credit) in each jornada not
    done: its opponent and kickoff (None if unknown); one row a fixture (rule one_per_fixture)."""
    rows = set()
    for m in _unfinished(world):
        if m.score != "":
            continue
        kick = m.at
        if m.home != "":
            rows.add(Fixture(m.jornada, m.home, m.away, kick))
        if m.away != "":
            rows.add(Fixture(m.jornada, m.away, m.home, kick))
    return tuple(sorted(rows, key=lambda f: (f.jornada, f.club, f.opp, f.kick or "")))


def jornadas_done(world: st.World) -> tuple[int, ...]:
    """The jornadas every match of which has a score, ascending."""
    return tuple(c.jornada for c in jornada_calendar(world) if c.state == "done")


@st.per_cut
def club_games(world: st.World) -> tuple[ClubGame, ...]:
    """`games` seen per club: a row a club and game that has a time (`Game.at`), with the game's `counts`; the games with no
    time are not here."""
    out = []
    for g in games(world):
        if g.at is not None:
            out += [ClubGame(club, g.jornada, g.at, g.counts) for club in (g.home, g.away) if club != ""]
    return tuple(out)


class Credited(NamedTuple):
    scored: Scored
    counts: bool


class Played(NamedTuple):
    at: str
    jornada: int
    counts: bool


def _credit(games: list[Played], at: str, first: str) -> Played | None:
    if not games:
        return None
    if at == first:
        return min(games, key=lambda g: g.jornada)
    i = bisect.bisect_right(games, Played(at, sys.maxsize, True))
    return games[i - 1] if i else None


@st.per_cut
def _credited(world: st.World) -> tuple[Credited, ...]:
    seen = st.fact(world, POINTS_CHANGES)
    if not seen.first:
        return ()
    season = max(seen.first)
    games: dict[str, list[Played]] = defaultdict(list)
    for g in club_games(world):
        games[g.club].append(Played(g.at, g.jornada, g.counts))
        games[ANY_CLUB].append(Played(g.at, g.jornada, g.counts))
    for held in games.values():
        held.sort()
    clubs = {r.player: r.club for r in player_club(world)}
    credited: dict[tuple[str, str], Played | None] = {}
    out = []
    for c in seen.changes.get(season, ()):
        key = (clubs.get(c.player) or ANY_CLUB, c.at)
        if key not in credited:
            credited[key] = _credit(games.get(key[0], []), c.at, seen.first[season])
        game = credited[key]
        if game is not None:
            out.append(Credited(Scored(c.player, game.jornada, c.pts, c.at, c.id), game.counts))
    return tuple(out)


def scored(world: st.World) -> tuple[Scored, ...]:
    """The points changes of the latest season at the cut, credited to a jornada (rules first_fetch, last_game), in
    rows_of order (observed_at, then player): what each player did in each match played, whenever it was."""
    return tuple(c.scored for c in _credited(world))


def counted(world: st.World) -> tuple[Scored, ...]:
    """The `scored` changes that count for their jornada (`counts`): a change of a match played after its jornada's credit
    is credited to no one (it stays out of the jornada, not moved to the club's earlier game)."""
    return tuple(c.scored for c in _credited(world) if c.counts)


def _squads(world: st.World, identity: Identity, matches: Iterable[Game]) -> list[SquadMinutes]:
    ff = identity.ff
    jornada = {g.match_id: g.jornada for g in matches}
    out = []
    for s in st.latest(world, "starters"):
        role, minute = s.role, s.minute
        if (role != "starter" and role != "sub") or s.match_id not in jornada:
            continue
        if role == "starter":
            mins = MATCH_LEN if minute is None else minute
        else:
            mins = 0.0 if minute is None else MATCH_LEN - minute
        out.append(SquadMinutes(s.match_id, s.team_slug, s.player_slug, ff.get((s.player_slug, s.player_name, s.team_slug)),
                                jornada[s.match_id], mins if mins > 0.0 else 0.0))
    return out


@st.per_cut
def squad_minutes(world: st.World, identity: Identity) -> tuple[SquadMinutes, ...]:
    """Each starter or sub of a current starters row of a match with a jornada, and his minutes: a starter the
    whole match unless he came off, a sub none unless he came on."""
    return tuple(_squads(world, identity, games(world)))


@st.per_cut
def _counting_squads(world: st.World, identity: Identity) -> tuple[SquadMinutes, ...]:
    return tuple(_squads(world, identity, counting_games(world)))


def _played(squads: Iterable[SquadMinutes]) -> set[tuple[str, int]]:
    return {(q.player, q.jornada) for q in squads if q.player is not None and q.mins > 0}


def appearances(world: st.World, identity: Identity) -> tuple[Appearance, ...]:
    """Each jornada a known player started or came on in, once, by player and jornada."""
    return tuple(map(Appearance._make, sorted(_played(squad_minutes(world, identity)))))


def _total(values: Iterable[float | None]) -> float | None:
    held = [v for v in values if v is not None]
    return sum(held) if held else None


def _jornadas(rows: Iterable[Scored], squads: Iterable[SquadMinutes]) -> dict[tuple[str, int], list[float | None]]:
    points: dict[tuple[str, int], list[float | None]] = defaultdict(list)
    for s in rows:
        points[(s.player, s.jornada)].append(s.pts)
    scorers = {player for player, _ in points}
    for q in squads:
        if q.player is not None and q.player in scorers:
            points[(q.player, q.jornada)].append(0.0)
    return points


def player_jornadas(world: st.World, identity: Identity) -> tuple[PlayerJornada, ...]:
    """Each scoring player's jornadas (scored in, or in the matchday squad) of the matches that count for them (`counted`) and
    his points there, by player and jornada: what the jornada's credit paid."""
    points = _jornadas(counted(world), _counting_squads(world, identity))
    return tuple(PlayerJornada(p, j, _total(v)) for (p, j), v in sorted(points.items()))


def known_points(world: st.World, identity: Identity) -> tuple[PlayerJornada, ...]:
    """The points already paid, by player and jornada, in the jornadas that lock after the cut, to the players whose club has played its counting
    match in one (clubs_played): what a match advanced before its jornada's lock (j6's Celta at 09-03) gives the eleven fielded at it, a fact
    where the forecast has no cell (club_fixture is the matches still to play). A player is read through his club at the cut, whatever club
    he played for. Rule known_is_a_played_match."""
    open_ = {c.jornada for c in jornada_calendar(world) if c.lock is not None and c.lock > world.cut}
    played = {(c.jornada, c.club) for c in clubs_played(world) if c.jornada in open_}
    club = {r.player: r.club for r in player_club(world)}
    return tuple(r for r in player_jornadas(world, identity) if (r.jornada, club.get(r.player, "")) in played)


def played_points(world: st.World, identity: Identity) -> tuple[PlayedPoints, ...]:
    """Each (player, jornada) with a scored row and an appearance: his scored rows' points summed, by player and
    jornada (rule played_is_scored_and_appeared)."""
    played = _played(squad_minutes(world, identity))
    points: dict[tuple[str, int], list[float | None]] = defaultdict(list)
    for s in scored(world):
        points[(s.player, s.jornada)].append(s.pts)
    return tuple(PlayedPoints(p, j, _total(v)) for (p, j), v in sorted(points.items()) if (p, j) in played)


def season_record(world: st.World, identity: Identity) -> tuple[SeasonRecord, ...]:
    """Each scoring player's season so far: points, appearances and matchday squads (jornadas scored in or
    squadded), by player."""
    squads = squad_minutes(world, identity)
    played = _played(squads)
    by_player: dict[str, list[tuple[int, float | None]]] = defaultdict(list)
    for (p, j), v in _jornadas(scored(world), squads).items():
        by_player[p].append((j, _total(v)))
    return tuple(SeasonRecord(p, _total(pts for _, pts in rows), float(sum((p, j) in played for j, _ in rows)),
                              float(len(rows))) for p, rows in sorted(by_player.items()))


def pick(record: SeasonRecord, neutral_start: float, pick_k: float) -> float:
    """The chance a player is picked if fit after his next match: his appearances over matchday squads pulled
    toward neutral_start percent, worth pick_k matches."""
    return float(shrink(neutral_start / 100.0, pick_k, record.apps, record.squads))


def last_season(world: st.World) -> tuple[LastSeason, ...]:
    """Each player's last points row of the season before the latest one at the cut; none with one season only."""
    seasons = st.fact(world, SEASON_LAST)
    older = [s for s in seasons if s < max(seasons, default="")]
    if not older:
        return ()
    return tuple(LastSeason(r.ff_id, r.points, r.games) for r in seasons[max(older)].values())


def _latest_close(held: float | None, t: float | None) -> float | None:
    if held is None:
        return t
    return held if t is None else max(held, t)


def listing_close(world: st.World, identity: Identity) -> tuple[ListingClose, ...]:
    """Each player on the game's market with a counted listing: the latest julian day of his counted listings'
    expires_at (rules league_listings_only, close_group_keeps_unparseable), no particular order."""
    close: dict[str, float | None] = {}
    for r in listings(world, identity):
        if r.seller == "marketPlayerLeague" and r.player is not None and r.sale_price is not None and r.sale_price != 0.0 \
                and r.expires_at:
            close[r.player] = _latest_close(close.get(r.player), julian_day(r.expires_at))
    return tuple(ListingClose(p, t) for p, t in close.items())


def _m(at: str, mid: str, j: int | None, home: str, away: str, score: str, kickoff: str) -> ob.Matches:
    return ob.Matches(at, "s", j, mid, "", home, away, score, kickoff)


def _p(at: str, ff: str, points: float | None, games: float, season: str = "26") -> ob.Points:
    return ob.Points(at, "s", points, games, 0.0, ff, "", "", "", season)


def _mk(at: str, ff: str, club: str) -> ob.Market:
    return ob.Market(at, "s", 1.0, ff, "DEL", club)


def _st(at: str, mid: str, team: str, slug: str, role: str, minute: float | None) -> ob.Starters:
    return ob.Starters(at, "s", minute, slug, slug.upper(), team, mid, role)


SCRATCH_IDENTITY_FF = {("pa", "PA", "A"): "ida", ("pb", "PB", "B"): "idb", ("pc", "PC", "C"): "idc"}


def scratch() -> ob.Observations:
    d1, d2, d3, d4 = "2026-08-14T1000Z", "2026-08-16T1000Z", "2026-08-20T1000Z", "2026-08-23T1000Z"
    matches = [
        _m(d1, "m1", 1, "A", "B", "", "2026-08-15T20:00:00+02:00"),
        _m(d1, "m2", 1, "C", "D", "", ""),
        _m(d1, "m3", 2, "A", "C", "", "2026-08-22T19:00:00+00:00"),
        _m(d1, "m4", 2, "B", "D", "", "2026-08-22T21:00:00+00:00"),
        _m(d1, "m5", 2, "A", "D", "", "2026-08-23T12:00:00"),
        _m(d2, "m1", 1, "A", "B", "1-0", ""),
        _m(d2, "m2", 1, "C", "D", "2-2", ""),
        _m(d2, "m2", 3, "C", "D", "2-2", ""),
        _m(d3, "m3", 2, "A", "C", "0-0", ""),
        _m(d4, "m5", 2, "A", "D", "1-1", ""),
        _m(d4, "m4", 2, "B", "D", "", "2026-08-22T20:00:00+00:00"),
    ]
    points = [_p(d1, "ida", 10.0, 4.0, "25"), _p(d1, "idb", 7.0, 3.0, "25"), _p(d2, "ida", 12.0, 5.0, "25"), _p(d2, "", 1.0, 1.0, "25"),
              _p(d2, "ida", 5.0, 2.0), _p(d2, "idb", 2.0, 1.0), _p(d2, "idc", 3.0, 1.0), _p(d3, "ida", 9.0, 3.0), _p(d3, "idb", 2.0, 1.0),
              _p(d4, "ida", 9.0, 3.0), _p(d4, "idc", 6.0, 2.0), _p(d4, "idb", 4.0, 2.0)]
    market = [_mk(d1, "ida", "A"), _mk(d1, "idb", "B"), _mk(d1, "idc", "C"), _mk(d3, "ida", "A"), _mk(d3, "idb", "B"),
              _mk(d3, "idc", ""), ob.Market(d3, "t", 1.0, "ida", "DEL", "Z")]
    starters = [_st(d2, "m1", "A", "pa", "starter", None), _st(d2, "m1", "B", "pb", "sub", 60.0),
                _st(d2, "m1", "B", "pz", "starter", 80.0), _st(d3, "m3", "C", "pc", "sub", None),
                _st(d3, "m3", "A", "pa", "starter", 70.0), _st(d4, "m5", "A", "pa", "starter", None),
                _st(d4, "m1", "A", "pa", "starter", 200.0)]
    return ob.of({"matches": matches, "points": points, "market": market, "starters": starters})


def _view(world: st.World) -> Any:
    ids = Identity(ff=SCRATCH_IDENTITY_FF, app={})
    return (world.cut, kickoffs(world), blind_results(world), jornada_calendar(world), round_locks(world),
            next_deadline(world), clubs_played(world), club_fixture(world), jornadas_done(world), sorted(club_games(world)),
            scored(world), sorted(squad_minutes(world, ids), key=repr), appearances(world, ids), player_jornadas(world, ids),
            season_record(world, ids), sorted(last_season(world)), known_points(world, ids))


def _selftest_counts() -> None:
    """counts_is_before_the_credit over random calendars: a jornada of a block of matches, one advanced before it, and matches put
    back past its end. Whatever the dates and the order the rows are stored in, and scaled by any factor: the points and squads of a
    put-back match are in no fact of the jornada (`counted`, player_jornadas), but what the player did stays in `scored` and
    season_record; the advanced and block matches count; a put-back match is no fixture, no club played, does not keep the
    jornada open and is not its next kickoff. A club that plays the next jornada before its put-back match: that match's points
    are credited to no one, not to the next jornada. A jornada with a blind result counts every match."""
    def hours(h: float) -> datetime:
        return datetime(2026, 9, 1, tzinfo=timezone.utc) + timedelta(hours=h)

    def seen(h: float) -> str:
        return hours(h).strftime(STAMP)

    for seed in range(10):
        gen = random.Random(seed)
        block = sorted(gen.uniform(0, 80) for _ in range(gen.randint(4, 8)))
        advanced = block[0] - gen.uniform(5 * 24, 30 * 24)
        back = sorted(block[-1] + gen.uniform(5 * 24, 40 * 24) for _ in range(gen.randint(1, 3)))
        kicks = [advanced] + block + back
        n = 1 + len(block)
        names = [("H%d" % i, "V%d" % i) for i in range(len(kicks))]
        pts = [float(gen.randint(-2, 12)) for _ in kicks]
        before, after = seen(block[-1] + 12), seen(back[-1] + 12)
        ids = Identity(ff={("s%d" % i, "S%d" % i, h): "id%d" % i for i, (h, _) in enumerate(names)}, app={})

        def world(scale: float, cut: str, order: int) -> st.World:
            played, put_back = range(n), range(n, len(kicks))
            matches = [_m(seen(-24 * 40), "m%d" % i, 1, h, v, "", hours(k).isoformat()) for i, ((h, v), k) in enumerate(zip(names, kicks))]
            matches += [_m(before, "m%d" % i, 1, names[i][0], names[i][1], "1-0", "") for i in played]
            matches += [_m(after, "m%d" % i, 1, names[i][0], names[i][1], "1-0", "") for i in put_back]
            points = [_p(seen(-24 * 39), "id%d" % i, 0.0, 0.0) for i in range(len(kicks))]
            points += [_p(before, "id%d" % i, scale * pts[i], 1.0) for i in played]
            points += [_p(after, "id%d" % i, scale * pts[i], 1.0) for i in put_back]
            market = [_mk(seen(-24 * 39), "id%d" % i, h) for i, (h, _) in enumerate(names)]
            starters = [_st(before if i < n else after, "m%d" % i, h, "s%d" % i, "starter", None) for i, (h, _) in enumerate(names)]
            rows: dict[str, list[Any]] = {"matches": matches, "points": points, "market": market, "starters": starters}
            if order:
                gen2 = random.Random(order)
                for r in rows.values():
                    gen2.shuffle(r)
            return st.world_at(ob.of(rows), cut)

        credit = {"id%d" % i: pts[i] for i in range(n)}
        everyone = {"id%d" % i for i in range(len(kicks))}
        for scale in (1.0, 3.0):
            for order in (0, 1, 2):
                late = world(scale, after, order)
                want = {k: scale * v for k, v in credit.items()}
                assert {s.player: s.pts for s in counted(late)} == want, "a match played after the credit contributes 0; advanced and block matches count"
                assert {p.player: p.pts for p in player_jornadas(late, ids)} == want, "nor does its squad"
                assert {s.player for s in scored(late)} == everyone and {r.player for r in season_record(late, ids)} == everyone, \
                    "what was done stays a fact and teaches the rates"
                assert {g.match_id for g in counting_games(late)} == {"m%d" % i for i in range(n)}
        wait = world(1.0, before, 0)
        row, = jornada_calendar(wait)
        assert (row.state, row.next) == ("done", None) and not club_fixture(wait), \
            "a put-back match neither keeps the jornada open nor is a fixture or its next kickoff"
        mid = world(1.0, seen(block[-1] - 1), 0)
        row, = jornada_calendar(mid)
        assert row.state == "under way" and row.next is not None and row.next <= seen(block[-1]), "a block match left keeps it open"
        assert {f.club for f in club_fixture(mid)} == {c for i in range(n) for c in names[i]}, "the fixtures are those of the block and the advanced match"
    run = [_m(seen(-24 * 40), "a%d" % i, 1, "R%d" % i, "S%d" % i, "", hours(24.0 * i).isoformat()) for i in range(3)]
    run += [_m(seen(-24 * 40), "p0", 1, "R0", "T0", "", hours(24.0 * 30).isoformat()),
            _m(seen(-24 * 40), "q0", 2, "R0", "U0", "", hours(24.0 * 8).isoformat()),
            _m(seen(-24 * 40), "q1", 2, "X1", "Y1", "", hours(24.0 * 8).isoformat())]
    run += [_m(seen(100), "a%d" % i, 1, "R%d" % i, "S%d" % i, "1-0", "") for i in range(3)]
    run += [_m(seen(24 * 8 + 6), "q0", 2, "R0", "U0", "1-0", ""), _m(seen(24 * 8 + 6), "q1", 2, "X1", "Y1", "1-0", ""),
            _m(seen(24 * 30 + 6), "p0", 1, "R0", "T0", "1-0", "")]
    pr = [_p(seen(-24 * 39), "ia", 0.0, 0.0), _p(seen(-24 * 39), "ib", 0.0, 0.0), _p(seen(100), "ia", 5.0, 1.0), _p(seen(100), "ib", 2.0, 1.0),
          _p(seen(24 * 8 + 6), "ia", 7.0, 2.0), _p(seen(24 * 30 + 6), "ia", 16.0, 3.0), _p(seen(24 * 30 + 6), "ib", 4.0, 2.0)]
    mk = [_mk(seen(-24 * 39), "ia", "R0"), _mk(seen(-24 * 39), "ib", "R1")]
    base: dict[str, list[Any]] = {"matches": run, "points": pr, "market": mk, "starters": []}
    gap = st.world_at(ob.of(base), seen(24 * 20))
    played_j2 = st.world_at(ob.of(base), seen(24 * 31))
    assert [(c.jornada, c.state) for c in jornada_calendar(gap)] == [(1, "done"), (2, "done")] and not club_fixture(gap), \
        "j1's put-back match, not yet played, leaves j1 done and is no fixture"
    got = {(s.player, s.jornada): s.pts for s in counted(played_j2)}
    assert got == {("ia", 1): 5.0, ("ib", 1): 2.0, ("ia", 2): 2.0}, \
        "R0 plays j2 before its put-back j1 match: the put-back points (9) are credited to no one, not to j2, and the block points stay"
    assert sorted(((s.player, s.jornada, s.pts) for s in scored(played_j2)), key=repr) == sorted(
        [("ia", 1, 5.0), ("ib", 1, 2.0), ("ia", 2, 2.0), ("ia", 1, 9.0), ("ib", 1, 2.0)], key=repr), "the performance is still scored"
    blind = st.world_at(ob.of({"matches": [_m(seen(0), "b0", 1, "B0", "C0", "1-0", ""), _m(seen(0), "b1", 1, "B1", "C1", "", hours(900).isoformat())]}), seen(1))
    assert counting_games(blind) == games(blind) and all(g.counts for g in games(blind)) and all(c.counts for c in club_games(blind)), \
        "a jornada with a blind result has no end: every match counts, the blind one (at = when its result was first seen) too"
    assert {f.club for f in club_fixture(blind)} == {"B1", "C1"}
    assert {(c.club, c.at) for c in club_games(blind)} == {("B0", seen(0)), ("C0", seen(0)), ("B1", seen(900)), ("C1", seen(900))}, \
        "a club's game is its match's time: the kickoff, else when the blind result was first seen"


def _advanced(cut: str) -> st.World:
    """One jornada seen at `cut`: A-B advanced to hour 0 (played: result and the points of ida 7 and idb 2 seen at hour 6), C-D and E-F
    its main block on day 20 (results and idc's 5 points seen at hour 490)."""
    def hours(h: float) -> datetime:
        return datetime(2026, 9, 1, tzinfo=timezone.utc) + timedelta(hours=h)

    def seen(h: float) -> str:
        return hours(h).strftime(STAMP)

    ids = {"A": "ida", "B": "idb", "C": "idc"}
    kicks = [("m0", "A", "B", 0.0), ("m1", "C", "D", 24.0 * 20), ("m2", "E", "F", 24.0 * 20 + 2)]
    rows: dict[str, list[Any]] = {
        "matches": [_m(seen(-48), m, 1, h, a, "", hours(k).isoformat()) for m, h, a, k in kicks]
                   + [_m(seen(6), "m0", 1, "A", "B", "1-0", "")] + [_m(seen(490), m, 1, h, a, "1-0", "") for m, h, a, _ in kicks[1:]],
        "points": [_p(seen(-40), i, 0.0, 0.0) for i in ids.values()] + [_p(seen(6), "ida", 7.0, 1.0), _p(seen(6), "idb", 2.0, 1.0),
                                                                         _p(seen(490), "idc", 5.0, 1.0)],
        "market": [_mk(seen(-40), i, c) for c, i in ids.items()], "starters": []}
    return st.world_at(ob.of(rows), cut)


def _selftest_known() -> None:
    """known_is_a_played_match: before the advanced match's result is seen nothing is known; once it is, its players' points are, by
    player and jornada, and those players have no fixture left (the forecast has no cell for them); once the block is played the
    jornada is done and nothing is known."""
    ids = Identity(ff={("sa", "SA", "A"): "ida", ("sb", "SB", "B"): "idb", ("sc", "SC", "C"): "idc"}, app={})
    before, unseen, played, done = ("2026-08-31T0000Z", "2026-09-01T0300Z", "2026-09-02T0000Z", "2026-09-23T0000Z")
    assert known_points(_advanced(before), ids) == () and known_points(_advanced(unseen), ids) == (), "no result seen: nothing is known"
    assert known_points(_advanced(done), ids) == (), "the jornada done: its points are the credit's, nothing is still to know"
    assert known_points(_advanced("2026-09-21T0100Z"), ids) == (), "the lock passed: the eleven is frozen, nobody values the jornada"
    world = _advanced(played)
    got = known_points(world, ids)
    assert {(k.player, k.jornada): k.pts for k in got} == {("ida", 1): 7.0, ("idb", 1): 2.0}, "the advanced match's points, none of the block's"
    club = {r.player: r.club for r in player_club(world)}
    left = {(f.jornada, f.club) for f in club_fixture(world)}
    assert all((k.jornada, club[k.player]) not in left for k in got), "a known player has no fixture left in his jornada"
    assert {c.club for c in clubs_played(world)} == {"A", "B"} and {f.club for f in club_fixture(world)} == {"C", "D", "E", "F"}
    assert {(p.player, p.pts) for p in player_jornadas(_advanced(done), ids)} == {("ida", 7.0), ("idb", 2.0), ("idc", 5.0)}


def _selftest_instants() -> None:
    """The readers of an instant agree: a snapshot stamp and the same minute as a kickoff text are one instant in every
    reader, a text that is no instant reads None in every reader, and a repeated or reordered read gives the same value."""
    stamps = ["2026-11-01T2224Z", "2026-08-15T1800Z", "1970-01-01T0000Z", "2026-02-28T2359Z"]
    for stamp in stamps + stamps[::-1]:
        kick = f"{stamp[:11]}{stamp[11:13]}:{stamp[13:15]}:00+00:00"
        assert snapshot_stamp(stamp) == _utc(kick) and utc_stamp(kick) == stamp
        assert stamp_jd(stamp) == julian_day(kick)
    for bad in ["", "soon", "2026-13-40", None, "2026-02-30T0000Z"]:
        assert utc_stamp(bad) is julian_day(bad) is stamp_jd(bad) is _utc(bad) is None, bad
    assert utc_stamp("2026-08-15T20:00:00+02:00") == "2026-08-15T1800Z"
    assert julian_day("2026-08-15T20:00:00+02:00") == julian_day("2026-08-15T18:00:00Z")


def _selftest() -> None:
    """The named rules on a small league; later rows leave a cut unchanged, any subset or order of cuts gives each
    the same view, and a cut alone equals the cut inside a sweep."""
    assert utc_stamp("2026-08-15T20:00:00+02:00") == "2026-08-15T1800Z"
    assert utc_stamp("2026-08-15T20:00:00") == "2026-08-15T2000Z" and utc_stamp("") is None and utc_stamp("soon") is None
    assert stamp_jd("1970-01-01T0000Z") == 2440587.5 and stamp_jd("x") is None and stamp_jd(None) is None
    assert julian_day("1970-01-01T00:00:00Z") == 2440587.5 and julian_day("x") is None
    assert julian_day("2026-01-01T00:00:00.0006Z") == julian_day("2026-01-01T00:00:00.001Z") != julian_day("2026-01-01T00:00:00Z")
    _selftest_instants()
    obs = scratch()
    cuts = ["2026-08-13T0000Z", "2026-08-14T1000Z", "2026-08-15T1000Z", "2026-08-16T1000Z", "2026-08-20T1000Z", "2026-08-23T1000Z"]
    worlds = {c: st.world_at(obs, c) for c in cuts}
    views = {c: _view(w) for c, w in worlds.items()}
    assert [v for v in st.sweep(obs, cuts, _view)] == [views[c] for c in cuts]
    rng = random.Random(7)
    for _ in range(8):
        pick_cuts = [rng.choice(cuts) for _ in range(rng.randint(1, 8))]
        assert st.sweep(obs, pick_cuts, _view) == [views[c] for c in pick_cuts]
    later = ob.of({t: list(ob.rows_of(obs, t)) + [_m("2026-09-01T0000Z", "m9", 9, "A", "B", "", "2026-09-05T20:00:00Z")]
                   if t == "matches" else list(ob.rows_of(obs, t)) for t in ob.TABLES if t in obs.tables})
    assert all(_view(st.world_at(later, c)) == views[c] for c in cuts)
    def iso(hours: float) -> str:
        return (datetime(2026, 9, 1, tzinfo=timezone.utc) + timedelta(hours=hours)).isoformat()

    def lock_end(offsets: list[float]) -> list[tuple[int, str | None, str | None]]:
        rows = [_m("2026-08-01T0000Z", "x%d" % i, 1, "H%d" % i, "V%d" % i, "", iso(t)) for i, t in enumerate(offsets)]
        return [(c.jornada, c.lock, c.end) for c in jornada_calendar(st.world_at(ob.of({"matches": rows}), "2026-08-01T0000Z"))]

    for seed in range(12):
        gen = random.Random(seed)
        block = [gen.uniform(0, 80) for _ in range(gen.randint(6, 10))]                       # a span under BLOCK_GAP days
        moved = [gen.choice((-1, 1)) * gen.uniform(5 * 24, 60 * 24) + (0 if gen.random() < .5 else 80) for _ in range(gen.randint(0, 3))]
        moved = [t for t in moved if all(abs(t - u) > 5 * 24 for u in block)]

        first, last = utc_stamp(iso(min(block))), utc_stamp(iso(max(block)))
        assert lock_end(block) == [(1, first, last)], "with no moved match the lock is the earliest kickoff and the end the latest"
        assert lock_end(block + moved) == lock_end(block) == lock_end(moved + block[::-1]), "a moved match sets neither lock nor end"
        rows = [_m("2026-08-01T0000Z", "x%d" % i, 1, "H%d" % i, "V%d" % i, "", iso(t)) for i, t in enumerate(block + moved)]
        row, = jornada_calendar(st.world_at(ob.of({"matches": rows}), "2026-08-01T0000Z"))
        assert row.deadline == utc_stamp(iso(min(block + moved))) and (row.deadline or "") <= (row.lock or ""), "the deadline is the earliest known kickoff, never after the lock"
        assert (row.deadline == row.lock) == (not moved or min(moved) > min(block)), "it is the lock unless a match moved before the block"
        ordered = sorted(block)
        assert lock_end(ordered[1:] + [ordered[-1] + 7 * 24]) == [(1, utc_stamp(iso(ordered[1])), last)], \
            "the first kickoff postponed beyond the block: the next kickoff locks, the end stays"
    rows = [_m("2026-08-01T0000Z", "x%d" % i, 1, "H%d" % i, "V%d" % i, "", iso(t)) for i, t in enumerate((0.0, 24.0, 50.0, 70.0))]

    def cal(extra: list[ob.Matches], cut: str) -> list[tuple[str | None, str | None]]:
        return [(c.lock, c.end) for c in jornada_calendar(st.world_at(ob.of({"matches": rows + extra}), cut))]

    put_back = [_m("2026-08-02T0000Z", "x0", 1, "H0", "V0", "", iso(24 * 30))]
    assert cal(put_back, "2026-08-01T0000Z") == cal([], "2026-08-01T0000Z") == [(utc_stamp(iso(0.0)), utc_stamp(iso(70.0)))], "purity over cuts"
    assert cal(put_back, "2026-08-02T0000Z") == [(utc_stamp(iso(24.0)), utc_stamp(iso(70.0)))], "the first postponed far: the next is the lock"
    far = st.world_at(ob.of({"matches": rows + put_back}), "2026-08-02T0000Z")
    assert [r.lock for r in round_locks(far)] == [next_deadline(far).deadline] == [utc_stamp(iso(24.0))], "the locks read the block, not the moved match"
    same = [_m("2026-08-01T0000Z", "s%d" % i, 2, "S%d" % i, "T%d" % i, "", iso(24 * (40 if i < 3 else 0))) for i in range(5)]
    assert [(c.lock, c.end) for c in jornada_calendar(st.world_at(ob.of({"matches": same}), "2026-08-01T0000Z"))] == \
        [(utc_stamp(iso(40 * 24)),) * 2], "kickoffs at one instant count one each: three at once outweigh two"
    early = [_m("2026-08-02T0000Z", "x3", 1, "H3", "V3", "", iso(-24 * 20))]
    ahead = st.world_at(ob.of({"matches": rows + early}), "2026-08-02T0000Z")
    row, = jornada_calendar(ahead)
    assert [r.lock for r in round_locks(ahead)] == [utc_stamp(iso(0.0))] and next_deadline(ahead).deadline == utc_stamp(iso(-24 * 20)), \
        "the next deadline is the early match, the lock the block"
    assert (row.lock, row.deadline, row.end) == (utc_stamp(iso(0.0)), utc_stamp(iso(-24 * 20)), utc_stamp(iso(50.0))), \
        "a match advanced far before the block: the deadline is its kickoff, the lock the block's start"
    passed = rows + [_m("2026-08-02T0000Z", "x3", 1, "H3", "V3", "", iso(-24 * 20))] + [
        _m("2026-08-01T0000Z", "n%d" % i, 2, "N%d" % i, "M%d" % i, "", iso(24 * 30 + i)) for i in range(3)]
    late = st.world_at(ob.of({"matches": passed}), "2026-08-20T0000Z")
    assert [(r.jornada, effective_deadline(r, late.cut)) for r in round_locks(late)] == [(1, utc_stamp(iso(0.0))), (2, utc_stamp(iso(24 * 30)))] and \
        next_deadline(late).deadline == utc_stamp(iso(0.0)), "a deadline already passed: the block's start is next, not the next jornada's"
    blind = [_m("2026-08-01T0000Z", "b0", 3, "B0", "C0", "1-0", ""), _m("2026-08-01T0000Z", "b1", 3, "B1", "C1", "", iso(0.0))]
    row, = jornada_calendar(st.world_at(ob.of({"matches": blind}), "2026-08-02T0000Z"))
    assert (row.lock, row.deadline, row.end) == (None, None, None) and row.next == utc_stamp(iso(0.0)), \
        "a blind result: kickoffs unknown, so no lock, deadline or end (the known ones cannot say)"
    split = [_m("2026-08-01T0000Z", "q%d" % i, 4, "Q%d" % i, "R%d" % i, "", iso(24 * 20 * (i // 3) + i)) for i in range(6)]
    assert unclear_blocks(st.world_at(ob.of({"matches": split}), "2026-08-01T0000Z")) == (4,) and \
        unclear_blocks(st.world_at(ob.of({"matches": split + [_m("2026-08-01T0000Z", "q%d" % i, 4, "Q%d" % i, "R%d" % i, "", iso(5 + i)) for i in range(7, 10)]}),
                      "2026-08-01T0000Z")) == (), "two clusters of 3 are a coin flip; 6 against 3 is clear"
    inner = [_m("2026-08-02T0000Z", "x1", 1, "H1", "V1", "", iso(60.0))]
    assert cal(inner, "2026-08-02T0000Z") == cal([], "2026-08-01T0000Z"), "a block match moved inside the block moves neither lock nor end"

    kicks = {k.home + k.away: k for k in views[cuts[1]][1]}
    assert sorted(kicks) == ["AB", "AC", "AD", "BD"] and kicks["AB"].kick == "2026-08-15T1800Z"
    assert kicks["AD"].kick == "2026-08-23T1200Z" and views[cuts[1]][2] == ()
    lock_day = views[cuts[3]]
    assert {k.home + k.away: k.kick for k in lock_day[1]}["AB"] == "2026-08-15T1800Z"
    assert [(b.home, b.jornada, b.seen) for b in lock_day[2]] == [("C", 1, "2026-08-16T1000Z")]
    assert [(c.jornada, c.lock, c.state) for c in lock_day[3]] == [
        (1, None, "done"), (2, "2026-08-22T1900Z", "ahead"), (3, None, "done")]
    assert [r.jornada for r in lock_day[4]] == [2]
    assert lock_day[5] == NextDeadline("2026-08-22T1900Z", stamp_jd("2026-08-22T1900Z"))
    assert [f.opp for f in lock_day[7] if f.club == "A"] == ["C", "D"]
    assert lock_day[8] == (1, 3) and not lock_day[6]
    assert [(s.player, s.jornada, s.pts, s.id) for s in lock_day[10]] == [("idb", 1, 2.0, 6), ("idc", 2, 3.0, 7)]
    assert {(c.club, c.jornada) for c in lock_day[9] if c.club in ("C", "D")} == {("C", 3), ("D", 3), ("C", 2), ("D", 2)}, \
        "a match whose jornada changed after its result was first seen is a game of its current jornada only"
    end = views[cuts[-1]]
    assert end[5] == NextDeadline(None, None) and [c.state for c in end[3]] == ["done", "under way", "done"]
    assert {k.home + k.away: k.kick for k in end[1]}["BD"] == "2026-08-22T2000Z"
    assert [(s.player, s.jornada, s.pts) for s in end[10] if s.at > "2026-08-16T1000Z"] == [
        ("ida", 1, 4.0), ("idb", 2, 2.0), ("idc", 2, 3.0)]
    assert [(r.player, r.pts, r.apps, r.squads) for r in end[14]] == [
        ("ida", 4.0, 2.0, 2.0), ("idb", 4.0, 1.0, 2.0), ("idc", 6.0, 0.0, 2.0)]
    ida_club = next(c.club for c in player_club(worlds[cuts[-1]]) if c.player == "ida")
    ida_credit = [s.jornada for s in end[10] if s.player == "ida"]
    assert ida_credit and all(j in {g.jornada for g in club_games(worlds[cuts[-1]]) if g.club == ida_club}
                              for j in ida_credit), "scored_club_is_player_club"
    assert {(m.player_slug, m.mins) for m in end[11] if m.player is None} == {("pz", 80.0)}
    assert max(m.mins for m in end[11]) == 200.0 and min(m.mins for m in end[11]) == 0.0
    assert end[12] == (Appearance("ida", 1), Appearance("ida", 2), Appearance("idb", 1))
    assert last_season(worlds[cuts[0]]) == () and end[15] == [
        LastSeason("", 1.0, 1.0), LastSeason("ida", 12.0, 5.0), LastSeason("idb", 7.0, 3.0)]
    assert all(0.0 < pick(r, 60.0, 4.0) < 1.0 for r in end[14])
    assert pick(SeasonRecord("x", 5.0, 2.0, 2.0), 60.0, 4.0) == (4.0 * 0.6 + 2.0) / 6.0 and pick(
        SeasonRecord("x", None, 0.0, 0.0), 60.0, 4.0) == 0.6, "pick_pulls_toward_neutral"
    twice = {(f.jornada, f.club) for f in views[cuts[1]][7]}
    assert len(views[cuts[1]][7]) == len(set(views[cuts[1]][7])) and ("A", 2) not in twice
    assert sum(f.club == "A" and f.jornada == 2 for f in views[cuts[1]][7]) == 2

    def listing(mid: str, app_id: str, price: float | None, seller: str, expires: str) -> ob.ApiMarket:
        return ob.ApiMarket("2026-08-20T1000Z", "s", 1.0, price, None, 0, app_id, mid, app_id, app_id, seller, "", "",
                            expires, "", "")

    league, team = "marketPlayerLeague", "marketPlayerTeam"
    close_rows = [listing("m1", "api-x", 5.0, league, "2026-08-22T10:00:00+00:00"),
                  listing("m2", "api-x", 7.0, league, "2026-08-21T10:00:00+02:00"),
                  listing("m3", "api-z", 0.0, league, "2026-08-22T10:00:00+00:00"),
                  listing("m4", "api-n", None, league, "2026-08-22T10:00:00+00:00"),
                  listing("m5", "api-s", 3.0, league, "soon"),
                  listing("m6", "api-t", 3.0, team, "2026-08-22T10:00:00+00:00"),
                  listing("m7", "api-u", 3.0, league, ""),
                  listing("m8", "api-q", 3.0, league, "2026-08-22T10:00:00+00:00")]
    close_ids = Identity(ff={}, app={"api-x": "px", "api-z": "pz", "api-n": "pn", "api-s": "ps", "api-t": "pt", "api-u": "pu"})
    closes = listing_close(st.world_at(ob.of({"api_market": close_rows}), "2026-08-23T1000Z"), close_ids)
    assert {c.player: c.t for c in closes} == {"px": julian_day("2026-08-22T10:00:00+00:00"), "ps": None}, \
        "league_listings_only and close_group_keeps_unparseable"

    ids_end = Identity(ff=SCRATCH_IDENTITY_FF, app={})
    played = played_points(worlds[cuts[-1]], ids_end)
    scored_keys = {(s.player, s.jornada) for s in end[10]}
    apps_keys = {(a.player, a.jornada) for a in end[12]}
    assert {(r.player, r.jornada) for r in played} == scored_keys & apps_keys, "played_is_scored_and_appeared"
    assert len({(r.player, r.jornada) for r in played}) == len(played), "one row per (player, jornada)"
    for r in played:
        held = [s.pts for s in end[10] if (s.player, s.jornada) == (r.player, r.jornada)]
        assert r.pts == (sum(v for v in held if v is not None) if any(v is not None for v in held) else None), \
            "the sum of his scored rows"
    d1, d2, d3 = "2026-08-14T1000Z", "2026-08-16T1000Z", "2026-08-20T1000Z"
    none_obs = ob.of({"matches": [_m(d2, "m1", 1, "A", "B", "1-0", "")], "points": [_p(d2, "ida", None, 1.0)],
                      "market": [_mk(d1, "ida", "A")], "starters": [_st(d2, "m1", "A", "pa", "starter", None)]})
    none_played = played_points(st.world_at(none_obs, d3), ids_end)
    assert [(r.player, r.jornada, r.pts) for r in none_played] == [("ida", 1, None)], "an all-None scored row gives pts None"
    _selftest_counts()
    _selftest_known()
    print("ffcore.season_facts self-test OK")


if __name__ == "__main__":
    _selftest()
