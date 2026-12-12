"""What the sources say about a player's fitness, normalised (ingest): one Signal per player and source, read from the
live rows of the World (state.latest) and named through current.Identity (no second matching).

Sources (SOURCES): "app", the three app tables api_teams, api_market and api_players_all merged into one source, and "ff",
the futbolfantasy line-ups. A Signal is (player, source, state, pct, observed_at, note). The state is one of STATES, listed
from least to most severe: unknown (a token this module does not know: a row was seen and cannot be read, no information),
ok, doubt, injured, suspended, out (ff unavailable), gone (app out_of_league). The vocabularies are closed here (APP_WORDS,
FF_WORDS); a blank word is ok; any other word is unknown and is counted by unknown_tokens.
observed_at is the stamp of the row read: the snapshot's fetch time for the snapshot tables (api_teams, api_market, lineups),
the time the player's status changed for api_players_all (the one table that keeps a row per key and so dedupes). It is
"last seen", never "state since": how long a state has held, and flapping, are a separate history selector, not a Signal field.
Severity (STATES) is a tie-break order only, not a ranking to weight by. Rows of the tables are read by readings, whose Reading
names its table: the one place a row is matched to a player, for every reader (a reader that needs one table's word, as the
app's gone from api_players_all, selects on Reading.table). A reader that merges rows into one status must use the single
tie-break of newest_row_wins.
Named rules, each tested:
  absence_is_no_information: a player with no live row of a source has no Signal of that source; no row is never ok.
  readable_beats_unreadable: of a player's rows of one source, a row whose word is known beats any row whose word is not,
    whatever the stamps; the Signal is unknown only when no row of his is readable (a drift in a source's vocabulary never
    hides a known injury).
  newest_row_wins: among rows equally readable, the Signal is the row with the greatest (observed_at, severity of state,
    has pct, pct, table, note): the newest stamp, at it the most severe state, then the listed and higher pct, then the table
    and note, so a tie never depends on the order the rows were stored in. Across the app's tables the newest stamp is mostly
    the table fetched last (snapshots share a stamp per fetch); within ff a player's rows share a stamp, so severity decides.
  signal_is_the_row_read: observed_at, pct and note are the chosen row's, verbatim; the note is not parsed here.
  one_signal_per_player_and_source: the result is sorted by (player, source), at most one each, never after the cut.
  rows_without_identity_are_dropped: a row whose player the identity does not name gives no Signal, and is not counted unknown.
A result is a function of the set of rows read, never of the order they were stored in. Selectors: signals, readings, unknown_tokens."""
from __future__ import annotations

import random
from collections.abc import Iterator
from typing import Any, NamedTuple

from ffcore import observations as ob
from ffcore import state
from ffcore.current import LIST_SOURCE, OUT_OF_LEAGUE, Identity

SOURCES = ("app", "ff")
STATES = ("unknown", "ok", "doubt", "injured", "suspended", "out", "gone")
APP_TABLES = ("api_teams", "api_market", "api_players_all")
FF_TABLE = "lineups"
FACT_NAMES = tuple(state.latest_fact(t) for t in (*APP_TABLES, FF_TABLE))
APP_WORDS = {"": "ok", "ok": "ok", "doubtful": "doubt", "injured": "injured", "suspended": "suspended", OUT_OF_LEAGUE: "gone"}
FF_WORDS = {"": "ok", "ok": "ok", "doubt": "doubt", "injured": "injured", "suspended": "suspended", "unavailable": "out"}


class Signal(NamedTuple):
    player: str
    source: str
    state: str
    pct: float | None
    observed_at: str
    note: str


class Unknown(NamedTuple):
    source: str
    token: str
    rows: int


class Reading(NamedTuple):
    """One live row, normalised: whom it names (the identity's answer, None when none), the table, the word it said."""
    source: str
    player: str | None
    table: str
    word: str
    state: str
    pct: float | None
    observed_at: str
    note: str


def severity(name: str) -> int:
    """The place of state name in STATES: 0 for the least severe."""
    return STATES.index(name)


def readings(world: state.World, identity: Identity) -> Iterator[Reading]:
    """Every live row of the app tables and of the futbolfantasy line-ups of the world, as a Reading, in the order of the
    tables then of state.latest; Reading.player is the identity's answer for the row."""
    for table in APP_TABLES:
        for r in state.latest(world, table):
            word = r.player_status
            yield Reading("app", identity.app.get(r.player_id), table, word, APP_WORDS.get(word, "unknown"), None, r.observed_at, "")
    for r in state.latest(world, FF_TABLE):
        if r.source == LIST_SOURCE:
            yield Reading("ff", identity.ff.get((r.player_slug, r.player_name, r.team_slug)), FF_TABLE, r.status,
                          FF_WORDS.get(r.status, "unknown"), r.start_pct, r.observed_at, r.note)


def _rank(r: Reading) -> tuple[bool, str, int, bool, float, str, str]:
    return r.state != "unknown", r.observed_at, severity(r.state), r.pct is not None, r.pct or 0.0, r.table, r.note


def signals(world: state.World, identity: Identity) -> tuple[Signal, ...]:
    """The Signal of each (player, source) the live rows name, sorted by (player, source) (newest_row_wins)."""
    best: dict[tuple[str, str], Reading] = {}
    for r in readings(world, identity):
        if r.player is None:
            continue
        held = best.get((r.player, r.source))
        if held is None or _rank(r) > _rank(held):
            best[(r.player, r.source)] = r
    return tuple(Signal(p, s, r.state, r.pct, r.observed_at, r.note) for (p, s), r in sorted(best.items()))


def unknown_tokens(world: state.World, identity: Identity) -> tuple[Unknown, ...]:
    """The words of the live rows this module cannot read, with how many rows said each, sorted by (source, token); a row
    whose player the identity does not name is not counted."""
    seen: dict[tuple[str, str], int] = {}
    for r in readings(world, identity):
        if r.player is not None and r.state == "unknown":
            seen[(r.source, r.word)] = seen.get((r.source, r.word), 0) + 1
    return tuple(Unknown(s, w, n) for (s, w), n in sorted(seen.items()))


def _selftest() -> None:
    """The named rules and the properties of the merge hold on generated rows: any order of the rows gives the same
    Signals, each is one of STATES at or before the cut, an injured word is never ok, the merge equals the brute-force
    maximum of the rows, rereading is the same, and a source or table with no row adds no Signal."""
    Fake = tuple[str, str, str, str, float | None]
    stranger, other_source = "6", -1.0
    ident = Identity({("s%d" % i, "n%d" % i, "t"): "p%d" % i for i in range(1, 6)}, {"a%d" % i: "p%d" % i for i in range(1, 6)})
    stamps = ["2026-12-%02dT0000Z" % d for d in range(1, 6)]
    app_words = list(APP_WORDS) + ["mystery"]
    ff_words = list(FF_WORDS) + ["mystery"]

    def note_of(at: str, word: str) -> str:
        return "note %s %s" % (at, word)

    def tables_of(rows: list[Fake]) -> dict[str, list[Any]]:
        out: dict[str, list[Any]] = {t: [] for t in (*APP_TABLES, FF_TABLE)}
        for table, who, at, word, pct in rows:
            if table == "api_teams":
                out[table].append(ob.ApiTeams(at, "laliga", None, None, None, "a" + who, "", "m", "", "", word, ""))
            elif table == "api_market":
                out[table].append(ob.ApiMarket(at, "laliga", None, None, None, None, "a" + who, "m" + who, "", "", "", "", word, "", "", ""))
            elif table == "api_players_all":
                out[table].append(ob.ApiPlayersAll(at, "laliga", None, "a" + who, "", "", "", word))
            else:
                out[table].append(ob.Lineups(at, LIST_SOURCE if pct != other_source else "other", None if pct is None or pct < 0 else pct,
                                             "s" + who, "n" + who, "t", word, note_of(at, word)))
        return out

    def read(rows: list[Fake], cut: str) -> tuple[state.World, tuple[Signal, ...]]:
        only = {n: state.FOLDS[n] for n in FACT_NAMES}
        w = state.world_at(ob.of(tables_of(rows)), cut, only)
        return w, signals(w, ident)

    def brute(rows: list[Fake], cut: str) -> dict[tuple[str, str], tuple[str, str, float | None, str]]:
        """(player, source) -> (observed_at, state, pct, note) the long way: the rows live at the cut, then the best by the rule."""
        live: dict[tuple[str, str], list[tuple[str, str, float | None, str, str]]] = {}
        for table, who, at, word, pct in rows:
            if at > cut or pct == other_source or who == stranger:
                continue
            if table != "api_players_all" and at != max(a for t, _w, a, _, p in rows if t == table and a <= cut and p != other_source):
                continue
            if table == "api_players_all" and any(t == table and w == who and a > at and a <= cut for t, w, a, _, _ in rows):
                continue
            source = "ff" if table == FF_TABLE else "app"
            state_ = (FF_WORDS if source == "ff" else APP_WORDS).get(word, "unknown")
            live.setdefault(("p" + who, source), []).append((at, state_, pct, note_of(at, word) if source == "ff" else "", table))
        best = {}
        for key, cands in live.items():
            readable = [c for c in cands if c[1] != "unknown"] or cands
            top = max(c[0] for c in readable)
            worst = max(severity(c[1]) for c in readable if c[0] == top)
            tied = [c for c in readable if c[0] == top and severity(c[1]) == worst]
            pick = max(tied, key=lambda c: (c[2] is not None, c[2] or 0.0, c[4], c[3]))
            best[key] = pick[:4]
        return best

    rng = random.Random(167)
    for _round in range(300):
        rows: list[Fake] = []
        for _ in range(rng.randrange(0, 18)):
            table = rng.choice((*APP_TABLES, FF_TABLE))
            word = rng.choice(ff_words if table == FF_TABLE else app_words)
            pct = rng.choice((None, 0.0, 40.0, 80.0, other_source)) if table == FF_TABLE else None
            who, at = str(rng.randrange(1, 7)), rng.choice(stamps)
            if table == FF_TABLE or not any(t == table and w == who and a == at for t, w, a, _, _ in rows):
                rows.append((table, who, at, word, pct))
        cut = rng.choice(stamps)
        world, got = read(rows, cut)
        shuffled = rows[:]
        rng.shuffle(shuffled)
        again_world, again = read(shuffled, cut)
        assert got == again, "the order of the rows is no trace"
        assert signals(world, ident) == got and unknown_tokens(world, ident) == unknown_tokens(again_world, ident), "reading again is the same"
        assert all(s.state in STATES and s.source in SOURCES and s.observed_at <= cut for s in got), "closed states and sources, never after the cut"
        assert len({(s.player, s.source) for s in got}) == len(got) and list(got) == sorted(got, key=lambda s: (s.player, s.source))
        assert all(s.player != "p" + stranger for s in got), "a row with no identity gives no Signal"
        for s in got:
            if s.source == "app":
                assert s.pct is None and s.note == ""
        want = brute(rows, cut)
        assert {(s.player, s.source): (s.observed_at, s.state, s.pct, s.note) for s in got} == want, (rows, cut, got, want)
        fresh = [r for r in rows if not (r[0] == "api_players_all" and r[1] == "1" and r[2] == cut)] + [("api_players_all", "1", cut, "injured", None)]
        worse = [x for x in read(fresh, cut)[1] if x.player == "p1" and x.source == "app"]
        assert len(worse) == 1 and severity(worse[0].state) >= severity("injured") and worse[0].observed_at == cut, "an injured row at the cut is never read as ok"
        counted = {(u.source, u.token): u.rows for u in unknown_tokens(world, ident)}
        assert all(t == "mystery" for _s, t in counted) and sum(counted.values()) <= len(rows)
        _, without_ff = read([r for r in rows if r[0] != FF_TABLE], cut)
        assert not any(s.source == "ff" for s in without_ff), "absence_is_no_information: no ff row, no ff Signal"
        _, only_ff = read([r for r in rows if r[0] == FF_TABLE], cut)
        assert [s for s in got if s.source == "ff"] == list(only_ff), "a source's Signals do not depend on the other's rows"
    ties: list[Fake] = [("api_teams", "1", stamps[0], "ok", None), ("api_players_all", "1", stamps[0], "injured", None)]
    assert read(ties, stamps[0])[1] == (Signal("p1", "app", "injured", None, stamps[0], ""),), "at one stamp the most severe state"
    mixed: list[Fake] = [("api_players_all", "1", stamps[0], "injured", None), ("api_teams", "1", stamps[1], "ok", None)]
    assert read(mixed, stamps[1])[1][0].state == "ok" and read(mixed, stamps[0])[1][0].state == "injured", "the newest stamp wins, and a cut hides later rows"
    assert read([("lineups", "1", stamps[0], "ok", 50.0), ("lineups", "1", stamps[0], "doubt", 90.0)], stamps[0])[1][0].state == "doubt"
    drift: list[Fake] = [("api_teams", "1", stamps[1], "mystery", None), ("api_players_all", "1", stamps[0], "injured", None)]
    assert read(drift, stamps[1])[1][0].state == "injured", "a newer unreadable word never hides an older known injury"
    assert read(drift[:1], stamps[1])[1][0].state == "unknown", "an unreadable word alone is unknown"
    assert read([("api_teams", "1", stamps[0], "mystery", None), ("api_market", "1", stamps[0], "ok", None)], stamps[0])[1][0].state == "ok"
    assert read([], stamps[0])[1] == () and unknown_tokens(read([], stamps[0])[0], ident) == ()
    assert set(APP_WORDS.values()) | set(FF_WORDS.values()) <= set(STATES) and "ok" not in (APP_WORDS["injured"], FF_WORDS["injured"])
    print("ffcore.signals self-test OK")


if __name__ == "__main__":
    _selftest()
