"""The season's facts as of a cut (ingest): the calendar, the games, the points credited and the squads, each a fold
over the observations or a selector over the World's folds (state.py). Reads only matches, points, starters and the
market's club of a player; every selector is a pure function of the World (and, for players, of an identity).

Folds (registered): kickoffs, first_results, points_changes, season_last. Selectors: kickoffs, blind_results,
jornada_calendar, unclear_blocks, round_locks, effective_deadline, next_deadline, clubs_played, club_fixture, jornadas_done, club_games, counts, scored, counted,
squad_minutes, appearances, player_jornadas, played_points, season_record, pick, last_season, listing_close. An Identity (current.py) maps a starter's
(player_slug, player_name, team_slug), through its ff map, to his player id.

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
                                  such a match is no fixture or club played of that jornada and has no points or squad in player_jornadas
                                  (`counted`); scored, season_record and played_points still read it: what a player did teaches his rate.
  played_is_scored_and_appeared   played_points has a row only for a (player, jornada) with BOTH a scored row and an
                                  appearance; its pts is the sum of his scored rows only (None if all are None)."""
from __future__ import annotations

import bisect
import random
import sys
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta, timezone
from typing import Any, NamedTuple

from ffcore import observations as ob
from ffcore import state as st
from ffcore.current import Identity, listings, player_club
from ffcore.parse import snapshot_stamp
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


def _utc(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        t = datetime.fromisoformat(text)
    except ValueError:
        return None
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)


def utc_stamp(text: str | None) -> str | None:
    """The stamp YYYY-MM-DDTHHMMZ (UTC) of an instant's text, None when it is not one."""
    t = _utc(text)
    return None if t is None else t.strftime(STAMP)


def julian_day(text: str | None) -> float | None:
    """The julian day of an instant's text (rounded to the millisecond), None when it is not one."""
    t = _utc(text)
    if t is None:
        return None
    millis = ((t - UNIX_EPOCH) // timedelta(microseconds=1) + 500) // 1000
    return (millis + JULIAN_EPOCH_MS) / 86400000.0


def stamp_jd(s: str | None) -> float | None:
    """A snapshot stamp (2026-11-01T2224Z, or with seconds or a zone as snapshot_stamp reads them) as a julian day,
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


class Game(NamedTuple):
    jornada: int
    match_id: str
    home: str
    away: str
    score: str


def _matches(world: st.World) -> tuple[Game, ...]:
    return tuple(Game(m.jornada, m.match_id, m.home, m.away, m.score) for m in st.latest(world, "matches")
                 if m.jornada is not None)


def counts(c: Calendar, kick: str) -> bool:
    """Whether a match kicking off at `kick` (a stamp) counts for the jornada of the calendar row `c`: it does unless the
    jornada's credit is paid before it (`kick` after `c.end`); a jornada with no end counts every match. The one definition:
    the points a jornada is credited, its squads and the fixtures forecast for it read it, and a match that does not count
    is in none of them (it scores for no one)."""
    return c.end is None or kick <= c.end


def _counting(world: st.World, calendar: Mapping[int, Calendar]) -> tuple[Game, ...]:
    kicks = st.fact(world, KICKOFFS)
    return tuple(m for m in _matches(world) if (m.home, m.away) not in kicks or counts(calendar[m.jornada], kicks[(m.home, m.away)].kick))


def jornada_calendar(world: st.World) -> tuple[Calendar, ...]:
    """One row a jornada of the current matches, by jornada: its lock (the first kickoff of its main block, rules.main_block; None
    with a blind result: the freeze of the eleven and the valuation read it), its deadline (the earliest known kickoff, so not after
    the lock; None with a blind result: when cash must be >= 0 and a buy is late; the loss is asymmetric, a jornada voided by cash
    below 0 when the app locks earlier than the block rule says, so the deadline is the earlier moment), its end (the last kickoff
    of the block, None with a blind result: some kickoffs unknown; a moved match sets neither), the next kickoff of a match to
    play (None with none, a moved match included), and its state: done (every match scored), behind (started before the latest
    start at or before the cut, a match left), under way (started, a match left), ahead."""
    kicks = st.fact(world, KICKOFFS)
    blind = {b.jornada for b in blind_results(world)}
    stamps: dict[int, dict[float, str]] = {}
    times: dict[int, list[float]] = {}
    unplayed: dict[int, list[str]] = {}
    left: dict[int, int] = {}
    for m in _matches(world):
        found = kicks.get((m.home, m.away))
        stamps.setdefault(m.jornada, {})
        times.setdefault(m.jornada, [])
        left[m.jornada] = left.get(m.jornada, 0) + (m.score == "")
        if found is not None:
            stamps[m.jornada][found.t] = found.kick
            times[m.jornada].append(found.t)
            if m.score == "":
                unplayed.setdefault(m.jornada, []).append(found.kick)
    span = {j: main_block(ts) for j, ts in times.items()}
    first = {j: stamps[j][b[0]] for j, b in span.items() if b is not None}
    last = max((k for k in first.values() if k <= world.cut), default=None)
    out = []
    for jornada in sorted(stamps):
        start = first.get(jornada)
        if left[jornada] == 0:
            state = "done"
        elif start is not None and last is not None and start < last:
            state = "behind"
        elif start is not None and start <= world.cut:
            state = "under way"
        else:
            state = "ahead"
        block = span[jornada]
        end = None if block is None else stamps[jornada][block[1]]
        known = jornada not in blind
        out.append(Calendar(jornada, start if known else None, min(stamps[jornada].values(), default=None) if known else None,
                            end if known else None, min(unplayed.get(jornada, ()), default=None), state))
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


def _unfinished(world: st.World) -> tuple[Mapping[int, Calendar], tuple[Game, ...]]:
    calendar = {c.jornada: c for c in jornada_calendar(world)}
    return calendar, tuple(m for m in _counting(world, calendar) if calendar[m.jornada].state != "done")


def clubs_played(world: st.World) -> tuple[ClubPlayed, ...]:
    """The clubs with a scored match that counts (`counts`) in each jornada not done, by jornada then club."""
    _, open_matches = _unfinished(world)
    pairs = {ClubPlayed(m.jornada, club) for m in open_matches if m.score != "" for club in (m.home, m.away) if club != ""}
    return tuple(sorted(pairs))


def club_fixture(world: st.World) -> tuple[Fixture, ...]:
    """Each club's match still to play that counts (`counts`: not one put back past its jornada's credit) in each jornada not
    done: its opponent and kickoff (None if unknown); one row a fixture (rule one_per_fixture)."""
    kicks = st.fact(world, KICKOFFS)
    _, open_matches = _unfinished(world)
    rows = set()
    for m in open_matches:
        if m.score != "":
            continue
        found = kicks.get((m.home, m.away))
        kick = None if found is None else found.kick
        if m.home != "":
            rows.add(Fixture(m.jornada, m.home, m.away, kick))
        if m.away != "":
            rows.add(Fixture(m.jornada, m.away, m.home, kick))
    return tuple(sorted(rows, key=lambda f: (f.jornada, f.club, f.opp, f.kick or "")))


def jornadas_done(world: st.World) -> tuple[int, ...]:
    """The jornadas every match of which has a score, ascending."""
    return tuple(c.jornada for c in jornada_calendar(world) if c.state == "done")


def club_games(world: st.World) -> tuple[ClubGame, ...]:
    """When each club's games count as played: the kickoff, else when the result was first seen; a row a club and
    fixture."""
    rows = [(k.home, k.away, k.jornada, k.kick) for k in kickoffs(world)]
    rows += [(b.home, b.away, b.jornada, b.seen) for b in blind_results(world)]
    out = [ClubGame(home, j, at) for home, _, j, at in rows if home != ""]
    return tuple(out + [ClubGame(away, j, at) for _, away, j, at in rows if away != ""])


class Credited(NamedTuple):
    scored: Scored
    counts: bool


class Played(NamedTuple):
    at: str
    jornada: int


def _credit(games: list[Played], at: str, first: str) -> Played | None:
    if not games:
        return None
    if at == first:
        return min(games, key=lambda g: g.jornada)
    i = bisect.bisect_right(games, Played(at, sys.maxsize))
    return games[i - 1] if i else None


def _credited(world: st.World) -> tuple[Credited, ...]:
    seen = st.fact(world, POINTS_CHANGES)
    if not seen.first:
        return ()
    season = max(seen.first)
    games: dict[str, list[Played]] = defaultdict(list)
    for g in club_games(world):
        games[g.club].append(Played(g.at, g.jornada))
        games[ANY_CLUB].append(Played(g.at, g.jornada))
    for held in games.values():
        held.sort()
    calendar = {c.jornada: c for c in jornada_calendar(world)}
    clubs = {r.player: r.club for r in player_club(world)}
    credited: dict[tuple[str, str], Played | None] = {}
    out = []
    for c in seen.changes.get(season, ()):
        key = (clubs.get(c.player) or ANY_CLUB, c.at)
        if key not in credited:
            credited[key] = _credit(games.get(key[0], []), c.at, seen.first[season])
        game = credited[key]
        if game is not None:
            out.append(Credited(Scored(c.player, game.jornada, c.pts, c.at, c.id), counts(calendar[game.jornada], game.at)))
    return tuple(out)


def scored(world: st.World) -> tuple[Scored, ...]:
    """The points changes of the latest season at the cut, credited to a jornada (rules first_fetch, last_game), in the
    order stored: what each player did in each match played, whenever it was."""
    return tuple(c.scored for c in _credited(world))


def counted(world: st.World) -> tuple[Scored, ...]:
    """The `scored` changes that count for their jornada (`counts`): a change of a match played after its jornada's credit
    is credited to no one (it stays out of the jornada, not moved to the club's earlier game)."""
    return tuple(c.scored for c in _credited(world) if c.counts)


def _squads(world: st.World, identity: Identity, only_counting: bool = False) -> list[tuple[str, str, str, str | None, int, float]]:
    ff = identity.ff
    jornada = {m.match_id: m.jornada for m in (_counting(world, {c.jornada: c for c in jornada_calendar(world)}) if only_counting else _matches(world))}
    out = []
    for s in st.latest(world, "starters"):
        role, minute = s.role, s.minute
        if (role != "starter" and role != "sub") or s.match_id not in jornada:
            continue
        if role == "starter":
            mins = MATCH_LEN if minute is None else minute
        else:
            mins = 0.0 if minute is None else MATCH_LEN - minute
        out.append((s.match_id, s.team_slug, s.player_slug, ff.get((s.player_slug, s.player_name, s.team_slug)),
                    jornada[s.match_id], mins if mins > 0.0 else 0.0))
    return out


def squad_minutes(world: st.World, identity: Identity) -> tuple[SquadMinutes, ...]:
    """Each starter or sub of a current starters row of a match with a jornada, and his minutes: a starter the
    whole match unless he came off, a sub none unless he came on."""
    return tuple(map(SquadMinutes._make, _squads(world, identity)))


def _played(squads: Iterable[tuple[str, str, str, str | None, int, float]]) -> set[tuple[str, int]]:
    return {(s[3], s[4]) for s in squads if s[3] is not None and s[5] > 0}


def appearances(world: st.World, identity: Identity) -> tuple[Appearance, ...]:
    """Each jornada a known player started or came on in, once, by player and jornada."""
    return tuple(map(Appearance._make, sorted(_played(_squads(world, identity)))))


def _total(values: Iterable[float | None]) -> float | None:
    held = [v for v in values if v is not None]
    return sum(held) if held else None


def _jornadas(rows: Iterable[Scored], squads: Iterable[tuple[str, str, str, str | None, int, float]]) -> dict[tuple[str, int], list[float | None]]:
    points: dict[tuple[str, int], list[float | None]] = defaultdict(list)
    for s in rows:
        points[(s.player, s.jornada)].append(s.pts)
    scorers = {player for player, _ in points}
    for q in squads:
        if q[3] in scorers:
            points[(q[3], q[4])].append(0.0)
    return points


def player_jornadas(world: st.World, identity: Identity) -> tuple[PlayerJornada, ...]:
    """Each scoring player's jornadas (scored in, or in the matchday squad) of the matches that count for them (`counted`) and
    his points there, by player and jornada: what the jornada's credit paid."""
    points = _jornadas(counted(world), _squads(world, identity, only_counting=True))
    return tuple(PlayerJornada(p, j, _total(v)) for (p, j), v in sorted(points.items()))


def played_points(world: st.World, identity: Identity) -> tuple[PlayedPoints, ...]:
    """Each (player, jornada) with a scored row and an appearance: his scored rows' points summed, by player and
    jornada (rule played_is_scored_and_appeared)."""
    played = _played(_squads(world, identity))
    points: dict[tuple[str, int], list[float | None]] = defaultdict(list)
    for s in scored(world):
        points[(s.player, s.jornada)].append(s.pts)
    return tuple(PlayedPoints(p, j, _total(v)) for (p, j), v in sorted(points.items()) if (p, j) in played)


def season_record(world: st.World, identity: Identity) -> tuple[SeasonRecord, ...]:
    """Each scoring player's season so far: points, appearances and matchday squads (jornadas scored in or
    squadded), by player."""
    squads = _squads(world, identity)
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


def _scratch() -> ob.Observations:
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
            season_record(world, ids), sorted(last_season(world)))


def _selftest_counts() -> None:
    """counts_is_before_the_credit over random calendars: a jornada of a block of matches (some advanced or inside it) and
    matches put back past its end: the points, the squads and the fixtures of a put-back match are in no fact for the jornada
    whatever its date (the performance is still scored and in season_record), a match inside the block counts, scaling every point scales the jornada's points, and the order the rows
    are stored in changes nothing."""
    def hours(h: float) -> datetime:
        return datetime(2026, 9, 1, tzinfo=timezone.utc) + timedelta(hours=h)

    def seen(h: float) -> str:
        return hours(h).strftime(STAMP)

    for seed in range(10):
        gen = random.Random(seed)
        block = sorted(gen.uniform(0, 80) for _ in range(gen.randint(4, 8)))
        back = sorted(block[-1] + gen.uniform(5 * 24, 40 * 24) for _ in range(gen.randint(1, 3)))
        kicks = block + back
        names = [("H%d" % i, "V%d" % i) for i in range(len(kicks))]
        pts = [float(gen.randint(-2, 12)) for _ in kicks]
        before, after = seen(block[-1] + 12), seen(back[-1] + 12)
        ids = Identity(ff={("s%d" % i, "S%d" % i, h): "id%d" % i for i, (h, _) in enumerate(names)}, app={})
        end = seen(block[-1])

        def world(scale: float, cut: str, order: int) -> st.World:
            matches = [_m(seen(-48), "m%d" % i, 1, h, v, "", hours(k).isoformat()) for i, ((h, v), k) in enumerate(zip(names, kicks))]
            matches += [_m(before, "m%d" % i, 1, h, v, "1-0", "") for i, (h, v) in enumerate(names[:len(block)])]
            matches += [_m(after, "m%d" % i, 1, h, v, "1-0", "") for i, (h, v) in enumerate(names[len(block):], len(block))]
            points = [_p(seen(-24), "id%d" % i, 0.0, 0.0) for i in range(len(kicks))]
            points += [_p(before, "id%d" % i, scale * x, 1.0) for i, x in enumerate(pts[:len(block)])]
            points += [_p(after, "id%d" % i, scale * x, 1.0) for i, x in enumerate(pts[len(block):], len(block))]
            market = [_mk(seen(-24), "id%d" % i, h) for i, (h, _) in enumerate(names)]
            starters = [_st(before if i < len(block) else after, "m%d" % i, h, "s%d" % i, "starter", None) for i, (h, _) in enumerate(names)]
            rows: dict[str, list[Any]] = {"matches": matches, "points": points, "market": market, "starters": starters}
            if order:
                gen2 = random.Random(order)
                for r in rows.values():
                    gen2.shuffle(r)
            return st.world_at(ob.of(rows), cut)

        credit = {"id%d" % i: x for i, x in enumerate(pts[:len(block)])}
        for scale in (1.0, 3.0):
            for order in (0, 1, 2):
                late = world(scale, after, order)
                assert {s.player: s.pts for s in counted(late)} == {k: scale * v for k, v in credit.items()}, \
                    "a match played after the credit contributes 0, one inside the block counts"
                assert len(scored(late)) == len(kicks) and {s.player for s in scored(late)} - set(credit), "what was done stays a fact"
                assert {r.player for r in season_record(late, ids)} == {"id%d" % i for i in range(len(kicks))}, "and teaches the rates"
                assert {p.player: p.pts for p in player_jornadas(late, ids)} == {k: scale * v for k, v in credit.items()}, "nor its squad"
        wait = world(1.0, before, 0)
        assert {f.club for f in club_fixture(wait)} == set() and {c.club for c in clubs_played(wait)} == {h for h, _ in names[:len(block)]} | \
            {v for _, v in names[:len(block)]}, "a put-back match is no fixture of the jornada and its clubs have not played"
        assert not counts(jornada_calendar(wait)[0], seen(block[-1] + 1)) and counts(jornada_calendar(wait)[0], end)
        assert counts(jornada_calendar(wait)[0], seen(block[0] - 100)), "an advanced match counts"
    blind = st.world_at(ob.of({"matches": [_m(seen(0), "b0", 1, "B0", "C0", "1-0", ""), _m(seen(0), "b1", 1, "B1", "C1", "", hours(900).isoformat())]}), seen(1))
    assert {f.club for f in club_fixture(blind)} == {"B1", "C1"}, "a jornada with no end counts every match"


def _selftest() -> None:
    """The named rules on a small league; later rows leave a cut unchanged, any subset or order of cuts gives each
    the same view, and a cut alone equals the cut inside a sweep."""
    assert utc_stamp("2026-08-15T20:00:00+02:00") == "2026-08-15T1800Z"
    assert utc_stamp("2026-08-15T20:00:00") == "2026-08-15T2000Z" and utc_stamp("") is None and utc_stamp("soon") is None
    assert stamp_jd("1970-01-01T0000Z") == 2440587.5 and stamp_jd("x") is None and stamp_jd(None) is None
    assert julian_day("1970-01-01T00:00:00Z") == 2440587.5 and julian_day("x") is None
    assert julian_day("2026-01-01T00:00:00.0006Z") == julian_day("2026-01-01T00:00:00.001Z") != julian_day("2026-01-01T00:00:00Z")
    obs = _scratch()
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
    assert [(s.player, s.jornada, s.pts, s.id) for s in lock_day[10]] == [("idb", 1, 2.0, 6), ("idc", 1, 3.0, 7)]
    assert {(c.club, c.jornada) for c in lock_day[9] if c.club in ("C", "D")} == {("C", 1), ("D", 1), ("C", 2), ("D", 2)}
    end = views[cuts[-1]]
    assert end[5] == NextDeadline(None, None) and [c.state for c in end[3]] == ["done", "under way", "done"]
    assert {k.home + k.away: k.kick for k in end[1]}["BD"] == "2026-08-22T2000Z"
    assert [(s.player, s.jornada, s.pts) for s in end[10] if s.at > "2026-08-16T1000Z"] == [
        ("ida", 1, 4.0), ("idc", 2, 3.0), ("idb", 2, 2.0)]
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
    print("ffcore.season_facts self-test OK")


if __name__ == "__main__":
    _selftest()
