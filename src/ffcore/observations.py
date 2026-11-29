"""The observations (ingest): every source table's rows as typed rows, sorted by (observed_at, storage order).

TABLES names the sources (the tables of the parse cache); each has a NamedTuple (its needed columns) and a
grain: () for a snapshot table (every fetch repeats the whole table) or the key columns of a table that keeps a
row per key, and the columns that with observed_at hold a row once (unique). of(rows) gives an Observations: for each table its rows in (observed_at, storage)
order, their stamps, and refolds, the number of rows that arrived with a stamp before an earlier row of their
source (storage order is not time order there, so a fold that already passed them must start again). Selectors:
rows_of, stamps_of, refolds_of, key_of. kept(table, rows) and keeper(table) are the rule parsed.read (which builds the
Observations from the parse cache) applies: the dedupe the tables do on insert.
The newest snapshot of a snapshot table at a cut is defined once, here: as_of(obs, table, cut) gives, for each source, the
stamp of its newest snapshot at or before the cut and that snapshot's rows; advance(seen, row) is the same rule one row
at a time (the form a fold takes); newest_rows flattens either in the order of rows_of. until(obs, table, cut) and
count_until are the rows at or before a cut. Nothing else reads a snapshot table by a rule of its own."""
from __future__ import annotations

import bisect
import itertools
import operator
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any, NamedTuple


class Market(NamedTuple):
    observed_at: str
    source: str
    value: float | None
    ff_id: str
    position: str
    club: str
    name: str = ""


class Lineups(NamedTuple):
    observed_at: str
    source: str
    start_pct: float | None
    player_slug: str
    player_name: str
    team_slug: str
    status: str
    note: str


class Matches(NamedTuple):
    observed_at: str
    source: str
    jornada: int | None
    match_id: str
    path: str
    home: str
    away: str
    score: str
    kickoff: str


class Points(NamedTuple):
    observed_at: str
    source: str
    points: float | None
    games: float | None
    avg: float | None
    ff_id: str
    player_name: str
    player_name_full: str
    team: str
    season: str


class ApiTeams(NamedTuple):
    observed_at: str
    source: str
    market_value: float | None
    buyout: float | None
    points: float | None
    player_id: str
    team_id: str
    manager: str
    player_name: str
    player_name_full: str
    player_status: str
    player_team_id: str


class ApiStandings(NamedTuple):
    observed_at: str
    source: str
    position: int | None
    team_points: float | None
    fixture_points: float | None
    team_value: float | None
    team_money: float | None
    team_id: str
    user_id: str
    manager: str


class ApiMarket(NamedTuple):
    observed_at: str
    source: str
    market_value: float | None
    sale_price: float | None
    bid_money: float | None
    bids: int | None
    player_id: str
    market_id: str
    player_name: str
    player_name_full: str
    seller: str
    status: str
    player_status: str
    expires_at: str
    bid_id: str
    bid_status: str


class ApiOffers(NamedTuple):
    observed_at: str
    source: str
    money: float | None
    player_team_id: str
    offer_id: str
    status: str
    created_at: str
    expires_at: str
    from_market: str


class ApiLineup(NamedTuple):
    observed_at: str
    source: str
    market_value: float | None
    points: float | None
    player_id: str
    slot: str
    formation: str
    player_name: str
    player_name_full: str


class ApiLeagues(NamedTuple):
    observed_at: str
    source: str
    managers: int | None
    money: float | None
    team_value: float | None
    team_points: float | None
    league_id: str
    league_name: str
    team_id: str


class ApiPlayersAll(NamedTuple):
    observed_at: str
    source: str
    market_value: float | None
    player_id: str
    team_id: str
    player_name: str
    player_name_full: str
    player_status: str


class ResultsHistory(NamedTuple):
    observed_at: str
    source: str
    home_goals: float | None
    away_goals: float | None
    season: str
    date: str
    home_name: str
    away_name: str
    home: str
    away: str


class Starters(NamedTuple):
    observed_at: str
    source: str
    minute: float | None
    player_slug: str
    player_name: str
    team_slug: str
    match_id: str
    role: str


class ApiActivity(NamedTuple):
    observed_at: str
    source: str
    amount: float | None
    player_id: str
    activity_id: str
    at: str
    kind: str
    user_id: str
    counterparty: str


class Source(NamedTuple):
    row: Any
    grain: tuple[str, ...]
    unique: tuple[str, ...]


TABLES: dict[str, Source] = {
    "market": Source(Market, (), ("source", "ff_id")),
    "lineups": Source(Lineups, (), ("source", "player_slug", "player_name", "team_slug")),
    "matches": Source(Matches, ("match_id",), ("match_id",)),
    "points": Source(Points, ("season", "ff_id"), ("season", "ff_id")),
    "api_teams": Source(ApiTeams, (), ("source", "team_id", "player_id")),
    "api_standings": Source(ApiStandings, (), ("source", "team_id")),
    "api_market": Source(ApiMarket, (), ("source", "market_id", "bid_id")),
    "api_offers": Source(ApiOffers, (), ("source", "player_team_id", "offer_id")),
    "api_lineup": Source(ApiLineup, (), ("source", "player_id")),
    "api_leagues": Source(ApiLeagues, (), ("source", "league_id")),
    "api_players_all": Source(ApiPlayersAll, ("player_id",), ("player_id",)),
    "results_history": Source(ResultsHistory, ("season", "date", "home_name", "away_name"),
                              ("season", "date", "home_name", "away_name")),
    "starters": Source(Starters, ("match_id", "team_slug", "player_slug"), ("match_id", "team_slug", "player_slug")),
    "api_activity": Source(ApiActivity, ("activity_id",), ("activity_id",)),
}


class Table(NamedTuple):
    rows: tuple[Any, ...]
    stamps: tuple[str, ...]
    refolds: int


EMPTY = Table((), (), 0)

POOL: dict[str, str] = {}


def pooled(values: Iterable[Any]) -> tuple[Any, ...]:
    """values with every str replaced by its one object in POOL (the pool is shared by every read): equal strings
    are the same object, the values are unchanged."""
    return tuple(POOL.setdefault(v, v) if type(v) is str else v for v in values)


class Observations:
    """The tables of a read, and `registered`: the value identity.registered(obs) computes on first use from these
    tables and keeps here (None until then), so one Observations computes it once and two never share it."""
    __slots__ = ("tables", "registered")

    def __init__(self, tables: Mapping[str, Table]) -> None:
        self.tables = tables
        self.registered: tuple[Any, ...] | None = None

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Observations) and self.tables == other.tables

    __hash__ = None  # type: ignore[assignment]


def key_of(table: str, row: Any) -> tuple[str, ...]:
    """The grain key of a row of table (empty for a snapshot table)."""
    return tuple(getattr(row, c) for c in TABLES[table].grain)


class Stamped(NamedTuple):
    observed_at: str
    body: tuple[Any, ...]


class Part(NamedTuple):
    bodies: list[tuple[Any, ...]]
    marks: list[Any]
    distinct: bool


def _picker(table: str, cols: tuple[str, ...]) -> Callable[[tuple[Any, ...]], Any]:
    fields = TABLES[table].row._fields[1:]
    return operator.itemgetter(*(fields.index(c) for c in cols))


def part(table: str, bodies: list[tuple[Any, ...]]) -> Part:
    """The bodies of table (the fields after observed_at) with what keeper reads of them once: marks, the grain key of
    each body (its unique columns in a snapshot table), and whether no two marks are equal."""
    spec = TABLES[table]
    marks = list(map(_picker(table, spec.grain or spec.unique), bodies))
    return Part(bodies, marks, len(set(marks)) == len(marks))


def keeper(table: str) -> Callable[[str, Part], Iterable[tuple[Any, ...]]]:
    """A function that, given a stamp (not decreasing from call to call) and the next Part in storage order, returns the
    bodies of table that its storage keeps: a body is dropped when a kept body has the same unique columns (TABLES)
    and stamp, and, in a table with a grain, when it equals the last kept body of its grain key (None equals None). A
    body dropped is never the last of its key; one that changed, or came back to an earlier value after another, is
    kept. A Part that adds nothing new is answered without looking at its bodies one by one."""
    spec = TABLES[table]
    unique = _picker(table, spec.unique)
    grain = _picker(table, spec.grain) if spec.grain else None
    last: dict[Any, tuple[Any, ...]] = {}
    seen: set[Any] = set()
    at = None

    def keep(stamp: str, held: Part) -> Iterable[tuple[Any, ...]]:
        nonlocal at, seen
        if stamp != at:
            at, seen = stamp, set()
        if grain is None:
            if held.distinct and seen.isdisjoint(held.marks):
                seen.update(held.marks)
                return held.bodies
        elif list(map(last.get, held.marks)) == held.bodies:
            return ()
        out = []
        for body in held.bodies:
            u = unique(body)
            if u in seen:
                continue
            if grain is not None:
                k = grain(body)
                if last.get(k) == body:
                    continue
                last[k] = body
            seen.add(u)
            out.append(body)
        return out
    return keep


def kept(table: str, rows: Iterable[Stamped]) -> Iterator[Stamped]:
    """The rows of table that its storage keeps (keeper's rule), from rows in storage order with observed_at not
    decreasing (body: the fields after observed_at, in the order of the table's row type)."""
    keep = keeper(table)
    for at, group in itertools.groupby(rows, operator.attrgetter("observed_at")):
        for body in keep(at, part(table, [r.body for r in group])):
            yield Stamped(at, body)


class Newest(NamedTuple):
    """One source's newest snapshot: its stamp, the rows of the table with that source and stamp, and the place of each
    among the rows taken in (the place it has in rows_of)."""
    stamp: str
    rows: list[Any]
    places: list[int]


class Seen:
    """What advance has taken in: by source its Newest, how many rows in all, and (flat) newest_rows kept until the next advance. Built empty (Seen()) for a fold's start."""
    __slots__ = ("sources", "taken", "flat")

    def __init__(self) -> None:
        self.sources: dict[str, Newest] = {}
        self.taken = 0
        self.flat: tuple[Any, ...] | None = None


def advance(seen: Seen, row: Any) -> Seen:
    """seen with row taken in, in place: the row's source holds the snapshot of the row's stamp (a stamp not the held one
    replaces it, an equal one adds the row to it). Rows must come in rows_of order (stamps not decreasing); the
    rows of a Newest are the caller's to read, not to change."""
    held = seen.sources.get(row.source)
    if held is None or held.stamp != row.observed_at:
        seen.sources[row.source] = Newest(row.observed_at, [row], [seen.taken])
    else:
        held.rows.append(row)
        held.places.append(seen.taken)
    seen.taken += 1
    seen.flat = None
    return seen


def count_until(obs: Observations, table: str, cut: str) -> int:
    """How many rows of rows_of(obs, table) are observed at or before cut."""
    return bisect.bisect_right(stamps_of(obs, table), cut)


def until(obs: Observations, table: str, cut: str) -> tuple[Any, ...]:
    """The rows of table observed at or before cut, in rows_of order."""
    return rows_of(obs, table)[:count_until(obs, table, cut)]


def as_of(obs: Observations, table: str, cut: str) -> Seen:
    """The newest snapshot at or before cut of each source of the snapshot table: the greatest stamp of the source not
    after cut and every row of that stamp. A source with no row at or before cut is absent, so is every source of a
    table not read. A table with a grain keeps a row per key, not a snapshot: ValueError. The order of the sources in
    .sources is not promised; the order of the rows is newest_rows's."""
    if TABLES[table].grain:
        raise ValueError("as_of: %s keeps a row per key, it has no snapshots" % table)
    seen = Seen()
    for row in until(obs, table, cut):
        advance(seen, row)
    return seen


def newest_rows(seen: Seen) -> tuple[Any, ...]:
    """The rows of every source's newest snapshot in seen (an as_of or a fold's state), in rows_of order restricted to
    them: by stamp, rows of one stamp in the order the table holds them. That order is load-bearing (a reader that keeps
    the first row of a key, a tie going to the first in observation order, reads it) until it is made a non-input."""
    if seen.flat is None:
        held = [(n.stamp, i, r) for n in seen.sources.values() for i, r in zip(n.places, n.rows)]
        held.sort(key=lambda p: p[:2])
        seen.flat = tuple(r for _stamp, _i, r in held)
    return seen.flat


def arranged(rows: Iterable[Any]) -> Table:
    """rows (in storage order) as a Table: stably sorted by observed_at; refolds counts the rows whose stamp
    is before an earlier row's of the same source."""
    held = list(rows)
    stamps = tuple(map(operator.attrgetter("observed_at"), held))
    if all(map(operator.le, stamps, stamps[1:])):
        return Table(tuple(held), stamps, 0)
    last: dict[str, str] = {}
    refolds = 0
    for r in held:
        if r.observed_at < last.get(r.source, ""):
            refolds += 1
        else:
            last[r.source] = r.observed_at
    held.sort(key=operator.attrgetter("observed_at"))
    return Table(tuple(held), tuple(r.observed_at for r in held), refolds)


def of(tables: Mapping[str, Iterable[Any]]) -> Observations:
    """The Observations of rows given per table name, each in storage order."""
    return Observations({name: arranged(rows) for name, rows in tables.items()})


def rows_of(obs: Observations, table: str) -> tuple[Any, ...]:
    """The rows of table in (observed_at, rowid) order (none for a table not read)."""
    return obs.tables.get(table, EMPTY).rows


def stamps_of(obs: Observations, table: str) -> tuple[str, ...]:
    """The observed_at of each row of rows_of(obs, table), in the same order."""
    return obs.tables.get(table, EMPTY).stamps


def refolds_of(obs: Observations) -> int:
    """How many rows, over all tables, arrived out of time order."""
    return sum(t.refolds for t in obs.tables.values())


def _selftest_parsed() -> None:
    """From a parsed fixture: a snapshot table keeps every fetch and drops a key repeated within one; a keyed table
    drops a repeated row, keeps a changed one, treats None as equal to None, and keeps a row that went back to an
    earlier value; until and latest bound the rows as parsed.read does."""
    import json
    import tempfile
    from pathlib import Path

    from ffcore import parsed
    from ingest import fingerprint
    from sources import source

    def doc(page: str, name: str, rows: list[dict[str, str]]) -> tuple[str, str, list[dict[str, str]]]:
        ck = "%s:%s" % (page, name)
        return page, ck, rows

    def pt(ff: str, points: str, games: str = "") -> dict[str, str]:
        return {"source": "ff", "season": "2627", "ff_id": ff, "points": points, "games": games, "avg": ""}

    def mk(ff: str) -> dict[str, str]:
        return {"source": "ff", "ff_id": ff, "value": "", "position": "DEL", "club": "RMA", "name": " X "}
    one = doc("points", "one", [pt("p1", "10"), pt("p1", "10"), pt("p2", "7")])
    two = doc("points", "two", [pt("p1", "11"), pt("p2", "7")])
    fetch = doc("market", "m", [mk("a"), mk("a"), mk("b")])
    stamps = {"s1": [one, fetch], "s2": [one, fetch], "s3": [two, fetch], "s4": [one, fetch]}
    with tempfile.TemporaryDirectory() as tmp:
        paths = parsed.Paths(Path(tmp) / "parsed.jsonl", Path(tmp) / "snapindex.json")
        docs = {(page, ck): rows for entries in stamps.values() for page, ck, rows in entries}
        paths.cache.write_text("".join(
            json.dumps({"k": "%s:%s" % (ck, fingerprint(source(page).parse)), "r": rows}) + "\n"
            for (page, ck), rows in docs.items()), encoding="utf-8")
        paths.snaps.write_text(json.dumps({"snaps": {at: {"size": 0, "pages": {
            page: [ck, at] for page, ck, flat in entries}} for at, entries in stamps.items()}}), encoding="utf-8")

        def seen(table: str, **kw: Any) -> list[tuple[str, str, float | None, float | None]]:
            return [(r.observed_at, r.ff_id, r.points, r.games)
                    for r in rows_of(parsed.read(paths, [table], **kw), table)]
        assert seen("points") == [("s1", "p1", 10.0, None), ("s1", "p2", 7.0, None),
                                  ("s3", "p1", 11.0, None), ("s4", "p1", 10.0, None)], \
            "repeats dropped, a change kept, None equals None, gone-and-back kept"
        assert seen("points", until="s3") == seen("points")[:3]
        market = rows_of(parsed.read(paths, ["market"]), "market")
        assert [(r.observed_at, r.ff_id) for r in market] == [(at, ff) for at in stamps for ff in "ab"], \
            "a snapshot keeps every fetch once per key"
        assert {r.name for r in market} == {"X"} and all(r.value is None for r in market), "text stripped, numbers typed"
        assert all(a.ff_id is b.ff_id for a, b in zip(market[::2], market[2::2])), "strings are pooled"
    twice = [Stamped("t", ("s", None, "a", "", "", "")), Stamped("t", ("s", 1.0, "a", "", "", ""))]
    assert [r.body[1] for r in kept("market", twice)] == [None], "the first of two rows with one unique key and stamp is kept"
    keep = keeper("points")
    rows = [("s", 1.0, 1.0, 1.0, "a", "", "", "", "2026"), ("s", 2.0, 1.0, 1.0, "b", "", "", "", "2026")]
    assert [list(keep(at, part("points", rows))) for at in ("t", "u")] == [rows, []], "a Part the table holds adds nothing"
    again = [Stamped(at, b) for at in ("t", "u") for b in rows]
    assert [r.body for r in kept("points", again)] == rows, "keeper over Parts and kept over rows give the same rows"


def _selftest_as_of() -> None:
    """as_of is, for every cut, the brute-force newest snapshot of each source at or before it, over random snapshot
    sequences (rows in any storage order, equal stamps, sources of unequal cadence, a table of one snapshot, a cut before
    all data or after all of it, a cut between snapshots or on one); newest_rows is the rows of that snapshot in rows_of
    order, as the rule it replaced (the rows of rows_of up to the cut whose stamp is their source's greatest) gives them,
    sources interleaved; advance over the rows up to a cut gives as_of at it; a table not read has no snapshots; a table
    with a grain is refused."""
    import random

    def old_rule(held: Iterable[Market]) -> list[Market]:
        rows = list(held)
        top: dict[str, str] = {}
        for r in rows:
            if r.observed_at > top.get(r.source, ""):
                top[r.source] = r.observed_at
        return [r for r in rows if r.observed_at == top[r.source]]

    def brute(rows: list[Market], cut: str) -> dict[str, tuple[str, list[Market]]]:
        out: dict[str, tuple[str, list[Market]]] = {}
        for src in {r.source for r in rows}:
            stamps = [r.observed_at for r in rows if r.source == src and r.observed_at <= cut]
            if stamps:
                out[src] = (max(stamps), sorted(r for r in rows if r.source == src and r.observed_at == max(stamps)))
        return out

    def view(seen: Seen) -> dict[str, tuple[str, list[Market]]]:
        return {src: (n.stamp, sorted(n.rows)) for src, n in seen.sources.items()}

    rng = random.Random(7)
    for trial in range(200):
        stamps = ["%02d" % t for t in range(rng.choice([1, 1, 3, 8]))]
        rows = [Market(at, src, float(rng.randint(0, 3)), "p%d" % k, "DEL", "RMA")
                for src in ("a", "b", "c")[:rng.randint(1, 3)] for at in stamps if rng.random() < 0.7
                for k in range(rng.randint(0, 4))]
        rng.shuffle(rows)
        obs = of({"market": rows})
        for cut in ["", *stamps, "99", *("%02d" % t + "x" for t in range(len(stamps)))]:
            want = brute(rows, cut)
            got = as_of(obs, "market", cut)
            assert view(got) == want, (trial, cut)
            assert newest_rows(got) == tuple(old_rule(r for r in rows_of(obs, "market") if r.observed_at <= cut)), (trial, cut)
            assert until(obs, "market", cut) == tuple(r for r in rows_of(obs, "market") if r.observed_at <= cut)
            seen = Seen()
            for r in until(obs, "market", cut):
                advance(seen, r)
            assert view(seen) == want and newest_rows(seen) == newest_rows(got), "advance over the rows up to a cut is as_of at it"
    ordered = of({"market": [Market(at, src, 1.0, ff, "DEL", "RMA") for at, src, ff in
                             [("01", "a", "a1"), ("02", "b", "b1"), ("02", "b", "b2"), ("03", "a", "a3")]]})
    assert [r.ff_id for r in newest_rows(as_of(obs=ordered, table="market", cut="03"))] == ["b1", "b2", "a3"], \
        "sources interleave by stamp, as rows_of does"
    assert [r.ff_id for r in newest_rows(as_of(ordered, "market", "02"))] == ["a1", "b1", "b2"]
    assert not as_of(Observations({}), "market", "99").sources and not as_of(of({"market": []}), "market", "99").sources
    try:
        as_of(of({}), "matches", "99")
    except ValueError as e:
        assert "matches" in str(e)
    else:
        raise AssertionError("a table with a grain has no snapshots")


def _selftest() -> None:
    """Rows come back in (observed_at, storage) order whatever the storage order; refolds counts exactly the rows
    behind their source's clock; every table's fields are the stored columns."""
    def m(at: str, ff: str, source: str = "ff") -> Market:
        return Market(at, source, 1.0, ff, "DEL", "RMA")
    stored = [m("2026-11-02", "a"), m("2026-11-01", "b"), m("2026-11-02", "c"), m("2026-11-01", "d", "other"),
              m("2026-11-03", "e")]
    obs = of({"market": stored})
    assert [r.ff_id for r in rows_of(obs, "market")] == ["b", "d", "a", "c", "e"]
    assert list(stamps_of(obs, "market")) == sorted(stamps_of(obs, "market"))
    assert refolds_of(obs) == 1
    assert refolds_of(of({"market": sorted(stored, key=lambda r: r.observed_at)})) == 0
    assert refolds_of(of({"market": stored[::-1]})) >= 1
    _selftest_as_of()
    assert key_of("matches", Matches("t", "s", 1, "m1", "", "", "", "", "")) == ("m1",)
    assert key_of("market", stored[0]) == ()
    first, second = pooled(("a" + "b", 1.0)), pooled(("".join("ab"), 2.0))
    assert first[0] is second[0] and first[1] == 1.0, "pooled: equal strings are one object, other values unchanged"
    for name, source in TABLES.items():
        assert set(source.grain) <= set(source.row._fields) and source.row._fields[:2] == ("observed_at", "source")
        assert refolds_of(of({name: []})) == 0
    _selftest_parsed()
    print("ffcore.observations self-test OK")


if __name__ == "__main__":
    _selftest()
