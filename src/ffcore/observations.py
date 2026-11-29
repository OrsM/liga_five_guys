"""The observations (ingest): every source table's rows as typed rows, in one canonical order.

TABLES names the sources (the tables of the parse cache); each has a NamedTuple (its needed columns) and a
grain: () for a snapshot table (every fetch repeats the whole table) or the key columns of a table that keeps a
row per key, and the columns that with observed_at hold a row once (unique).
Row order is not an input: the rows of a table are a set, and of(rows) is the one constructor of an Observations, which
puts them in the order of order_of(table) (observed_at, then the unique columns), rows of one key by their whole row (whole:
a None before any number), whatever order they were stored or given in. rows_of gives that order, the one a fold reads.
refolds, the number of rows that arrived with a stamp before an earlier row of their source, is the one thing the order
given still says (a fold that already passed them must start again). Selectors: rows_of, stamps_of, refolds_of, key_of,
order_of, ordered. kept(table, rows) and keeper(table) are the rule parsed.read (which builds the Observations from
the parse cache) applies: the dedupe the tables do on insert, over all of the rows of a stamp at once, so that of rows with
one key the least is kept.
The newest snapshot of a snapshot table at a cut is defined once, here: as_of(obs, table, cut) gives, for each source, the
stamp of its newest snapshot at or before the cut and that snapshot's rows; advance(seen, row) is the same rule one row
at a time (the form a fold takes); newest_rows flattens either. Neither promises an order of sources or of rows, and no reader
relies on one (state.latest orders what it hands out). until(obs, table, cut) and count_until are the rows at or before a
cut. Nothing else reads a snapshot table by a rule of its own."""
from __future__ import annotations

import bisect
import functools
import itertools
import operator
import random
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


@functools.cache
def order_of(table: str) -> Callable[[Any], tuple[str, ...]]:
    """The key a row of table is ordered by: (observed_at, then its unique columns), all text. The one definition of
    where a row stands among the rows of its table."""
    fields = TABLES[table].row._fields
    return operator.itemgetter(0, *(fields.index(c) for c in TABLES[table].unique))


def whole(body: tuple[Any, ...]) -> tuple[tuple[bool, Any], ...]:
    """A total order of the columns of a row or a body: a None before any number or text, the others as they compare."""
    return tuple((v is not None, 0 if v is None else v) for v in body)


def ordered(table: str, rows: Iterable[Any]) -> list[Any]:
    """The rows of table in order_of(table), rows of one key by their whole row (`whole`): the same list whatever order
    the rows are given in."""
    held = list(rows)
    keys = list(map(order_of(table), held))
    if all(map(operator.lt, keys, keys[1:])):
        return held
    place = sorted(range(len(held)), key=keys.__getitem__)
    held, keys = [held[i] for i in place], [keys[i] for i in place]
    if not any(map(operator.eq, keys, keys[1:])):
        return held
    out: list[Any] = []
    for _key, run in itertools.groupby(zip(keys, held), operator.itemgetter(0)):
        out.extend(sorted((r for _k, r in run), key=whole))
    return out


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


def _by_marks(bodies: list[tuple[Any, ...]], marks: list[Any]) -> Part:
    """The Part of bodies with their marks, in the order of the marks (bodies with one mark in the order given)."""
    if all(map(operator.lt, marks, marks[1:])):
        return Part(bodies, marks, True)
    place = sorted(range(len(marks)), key=marks.__getitem__)
    marks = [marks[i] for i in place]
    return Part([bodies[i] for i in place], marks, all(map(operator.lt, marks, marks[1:])))


def part(table: str, bodies: list[tuple[Any, ...]]) -> Part:
    """The bodies of table (the fields after observed_at) with what keeper reads of them once: marks, the grain key of
    each body (its unique columns in a snapshot table), and whether no two marks are equal. The bodies are in the order
    of their marks, the order of order_of within a stamp."""
    spec = TABLES[table]
    return _by_marks(bodies, list(map(_picker(table, spec.grain or spec.unique), bodies)))


def merged(parts: list[Part]) -> Part:
    """The Part of the bodies of parts together (a single Part is its own), in the order of the marks."""
    if len(parts) == 1:
        return parts[0]
    return _by_marks([b for p in parts for b in p.bodies], [m for p in parts for m in p.marks])


def keeper(table: str) -> Callable[[Part], Iterable[tuple[Any, ...]]]:
    """A function that, given the Part of all the bodies of table of one stamp (stamps not decreasing from call to call),
    returns the bodies that its storage keeps: of bodies with the same unique columns (TABLES) the least (`whole`), and,
    in a table with a grain, none that equals the last kept body of its grain key (None equals None). A body dropped is
    never the last of its key; one that changed, or came back to an earlier value after another, is kept. The bodies
    kept are a set the order of the Part does not change. A Part that adds nothing new is answered without looking at
    its bodies one by one."""
    spec = TABLES[table]
    unique = _picker(table, spec.unique)
    grain = _picker(table, spec.grain) if spec.grain else None
    last: dict[Any, tuple[Any, ...]] = {}

    def keep(held: Part) -> Iterable[tuple[Any, ...]]:
        if grain is None:
            if held.distinct:
                return held.bodies
        elif list(map(last.get, held.marks)) == held.bodies:
            return ()
        out = []
        seen: set[Any] = set()
        for body in held.bodies if held.distinct else sorted(held.bodies, key=whole):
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
    """The rows of table that its storage keeps (keeper's rule), from rows with observed_at not decreasing, the rows of a
    stamp in any order (body: the fields after observed_at, in the order of the table's row type)."""
    keep = keeper(table)
    for at, group in itertools.groupby(rows, operator.attrgetter("observed_at")):
        for body in keep(part(table, [r.body for r in group])):
            yield Stamped(at, body)


class Newest(NamedTuple):
    """One source's newest snapshot: its stamp and the rows of the table with that source and stamp."""
    stamp: str
    rows: list[Any]


class Seen:
    """What advance has taken in: by source its Newest, and (flat) newest_rows kept until the next advance. Built empty for a
    fold start."""
    __slots__ = ("sources", "flat")

    def __init__(self) -> None:
        self.sources: dict[str, Newest] = {}
        self.flat: tuple[Any, ...] | None = None


def advance(seen: Seen, row: Any) -> Seen:
    """seen with row taken in, in place: the row's source holds the snapshot of the row's stamp (a stamp not the held one
    replaces it, an equal one adds the row to it). Rows must come with their stamps not decreasing, the rows of one stamp
    in any order; the rows of a Newest are the caller's to read, not to change."""
    held = seen.sources.get(row.source)
    if held is None or held.stamp != row.observed_at:
        seen.sources[row.source] = Newest(row.observed_at, [row])
    else:
        held.rows.append(row)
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
    table not read. A table with a grain keeps a row per key, not a snapshot: ValueError. The snapshots are a set: neither
    the order of the sources in .sources nor that of the rows of one is promised."""
    if TABLES[table].grain:
        raise ValueError("as_of: %s keeps a row per key, it has no snapshots" % table)
    seen = Seen()
    for row in until(obs, table, cut):
        advance(seen, row)
    return seen


def newest_rows(seen: Seen) -> tuple[Any, ...]:
    """The rows of every source's newest snapshot in seen (an as_of or a fold's state), as a set: no order is promised, and
    none is relied on. A reader that needs a first row or a tie reads state.latest (in key order) or says its own key."""
    if seen.flat is None:
        seen.flat = tuple(itertools.chain.from_iterable(n.rows for n in seen.sources.values()))
    return seen.flat


def arranged(table: str, rows: Iterable[Any]) -> Table:
    """The rows of table, in any order, as a Table: rows_of order (`ordered`); refolds counts the rows whose stamp is
    before an earlier row's of the same source in the order given."""
    held = list(rows)
    stamps = tuple(map(operator.attrgetter("observed_at"), held))
    refolds = 0
    if not all(map(operator.le, stamps, stamps[1:])):
        last: dict[str, str] = {}
        for r in held:
            if r.observed_at < last.get(r.source, ""):
                refolds += 1
            else:
                last[r.source] = r.observed_at
    placed = ordered(table, held)
    return Table(tuple(placed), stamps if placed == held else tuple(map(operator.attrgetter("observed_at"), placed)), refolds)


def of(tables: Mapping[str, Iterable[Any]]) -> Observations:
    """The Observations of rows given per table name, each in any order: the same Observations whatever the order of the rows
    of a stamp."""
    return Observations({name: arranged(name, rows) for name, rows in tables.items()})


def rows_of(obs: Observations, table: str) -> tuple[Any, ...]:
    """The rows of table in order_of order, (observed_at, unique columns): none for a table not read."""
    return obs.tables.get(table, EMPTY).rows


def stamps_of(obs: Observations, table: str) -> tuple[str, ...]:
    """The observed_at of each row of rows_of(obs, table), in the same order."""
    return obs.tables.get(table, EMPTY).stamps


def reordered(obs: Observations, rng: random.Random) -> Observations:
    """obs with the rows of each stamp of every table in a random order, the Tables built as they are, not through `of`: the
    rows a fold would be fed by a store that kept another order. For the tests of what reads a snapshot (state.latest and
    the selectors over it): a reader of rows_of is given the order of `of`, and is tested through `of`."""
    tables = {}
    for name, t in obs.tables.items():
        rows: list[Any] = []
        for _at, run in itertools.groupby(t.rows, operator.attrgetter("observed_at")):
            group = list(run)
            rng.shuffle(group)
            rows.extend(group)
        tables[name] = Table(tuple(rows), t.stamps, t.refolds)
    return Observations(tables)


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
            page: [ck, at] for page, ck, _rows in entries}} for at, entries in stamps.items()}}), encoding="utf-8")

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
    assert [r.body[1] for r in kept("market", twice)] == [None] == [r.body[1] for r in kept("market", twice[::-1])], \
        "the least of two rows with one unique key and stamp is kept, whatever their order"
    keep = keeper("points")
    rows = [("s", 1.0, 1.0, 1.0, "a", "", "", "", "2026"), ("s", 2.0, 1.0, 1.0, "b", "", "", "", "2026")]
    assert [list(keep(part("points", rows))) for _at in ("t", "u")] == [rows, []], "a Part the table holds adds nothing"
    again = [Stamped(at, b) for at in ("t", "u") for b in rows]
    assert [r.body for r in kept("points", again)] == rows, "keeper over Parts and kept over rows give the same rows"


def _selftest_as_of() -> None:
    """as_of is, for every cut, the brute-force newest snapshot of each source at or before it, over random snapshot
    sequences (rows in any storage order, equal stamps, sources of unequal cadence, a table of one snapshot, a cut before
    all data or after all of it, a cut between snapshots or on one); newest_rows is the set of rows of those snapshots, as
    the rule it replaced (the rows of rows_of up to the cut whose stamp is their source's greatest) gives them, in any
    order of the rows of a stamp; advance over the rows up to a cut gives as_of at it; a table not read has no snapshots; a
    table with a grain is refused."""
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
            assert sorted(newest_rows(got)) == sorted(old_rule(r for r in rows_of(obs, "market") if r.observed_at <= cut)), (trial, cut)
            assert until(obs, "market", cut) == tuple(r for r in rows_of(obs, "market") if r.observed_at <= cut)
            seen = Seen()
            for r in until(obs, "market", cut):
                advance(seen, r)
            assert view(seen) == want and sorted(newest_rows(seen)) == sorted(newest_rows(got)), "advance over the rows up to a cut is as_of at it"
    two_sources = of({"market": [Market(at, src, 1.0, ff, "DEL", "RMA") for at, src, ff in
                             [("01", "a", "a1"), ("02", "b", "b1"), ("02", "b", "b2"), ("03", "a", "a3")]]})
    assert sorted(r.ff_id for r in newest_rows(as_of(obs=two_sources, table="market", cut="03"))) == ["a3", "b1", "b2"], \
        "each source's own newest stamp"
    assert sorted(r.ff_id for r in newest_rows(as_of(two_sources, "market", "02"))) == ["a1", "b1", "b2"]
    assert not as_of(Observations({}), "market", "99").sources and not as_of(of({"market": []}), "market", "99").sources
    try:
        as_of(of({}), "matches", "99")
    except ValueError as e:
        assert "matches" in str(e)
    else:
        raise AssertionError("a table with a grain has no snapshots")


def _selftest_order() -> None:
    """Row order is not an input: for every table, random rows (stamps and keys repeating, so that rows of one key and one
    stamp occur, columns none or not) of any order make the same Observations, in order_of order, rows of one key by their
    whole row; keeper keeps the same bodies of a stamp whatever their order (of equal keys the least), kept the same rows;
    as_of and advance give the same snapshots; reordered changes the order of a stamp and nothing else."""
    import random
    import typing

    def draw(table: str, rng: random.Random) -> Any:
        fields = typing.get_type_hints(TABLES[table].row)
        values: dict[str, Any] = {"observed_at": rng.choice(["01", "02", "03"])}
        for name, hint in list(fields.items())[1:]:
            kinds = [k for k in typing.get_args(hint) if k is not type(None)] or [hint]
            values[name] = rng.choice(["a", "b", ""] if kinds[0] is str else [None, 0, 1] if kinds[0] is int else [None, 0.0, 1.5])
        return TABLES[table].row(**values)

    rng = random.Random(11)
    for table, spec in TABLES.items():
        for _ in range(20):
            rows = [draw(table, rng) for _ in range(rng.randint(0, 25))]
            want = of({table: rows}).tables[table]
            assert [order_of(table)(r) for r in want.rows] == sorted(order_of(table)(r) for r in rows), table
            assert want.stamps == tuple(r.observed_at for r in want.rows)
            for _again in range(3):
                rng.shuffle(rows)
                got = of({table: rows}).tables[table]
                assert got.rows == want.rows and got.stamps == want.stamps, "of: the same rows in the same order"
            for _key, run in itertools.groupby(want.rows, order_of(table)):
                held = list(run)
                assert held == sorted(held, key=whole), "rows of one key are in the order of their whole row"
            stamped = [Stamped(r.observed_at, tuple(r[1:])) for r in sorted(rows, key=lambda r: r.observed_at)]
            mixed = list(stamped)
            for _again in range(3):
                shuffled = sorted(mixed, key=lambda r: (r.observed_at, rng.random()))
                assert sorted(kept(table, shuffled), key=lambda r: (r.observed_at, whole(r.body))) == \
                    sorted(kept(table, stamped), key=lambda r: (r.observed_at, whole(r.body))), (table, "keeper: a set")
            if not spec.grain:
                seen = [r for r in of({table: rows}).tables[table].rows]
                snapshot = as_of(of({table: rows}), table, "02")
                assert sorted(newest_rows(snapshot), key=whole) == sorted(
                    (r for r in seen if r.observed_at <= "02" and r.observed_at == max(
                        (x.observed_at for x in seen if x.source == r.source and x.observed_at <= "02"))), key=whole)
    twins = [("s", 1.0, "a", "x"), ("s", None, "a", "x"), ("s", 0.5, "a", "x")]
    assert list(keeper("market")(part("market", [twin + ("", "") for twin in twins]))) == [("s", None, "a", "x", "", "")], \
        "of bodies with one key the least is kept, a none before any number"
    base = of({"market": [Market(at, "", float(k), "p%d" % k, "DEL", "RMA") for at in ("01", "02", "03") for k in range(6)]})
    for _again in range(5):
        moved = reordered(base, rng)
        assert moved.tables["market"].stamps == base.tables["market"].stamps
        assert sorted(moved.tables["market"].rows) == sorted(base.tables["market"].rows)
    assert any(reordered(base, rng).tables["market"].rows != base.tables["market"].rows for _again in range(5))
    assert of({"market": reordered(base, rng).tables["market"].rows}) == base, "of puts the rows of a stamp in order again"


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
    _selftest_order()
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
