"""The world as of a cut (ingest): the composition of independent per-fact folds over the observations.

A Fold is one fact's: the table it reads, start() its empty state, and step(state, row) -> state, applied to
the table's rows in rows_of order (observed_at, then the unique columns), so a state, floats included, is a function of
the set of rows and not of the order they were stored in. A step may update its state in place. register(fold) adds it
(one fold per fact name); a new fact is a new module that registers, nothing here is edited. A World is the
cut and each fact's state. sweep(obs, cuts, read) folds forward once through the sorted cuts and returns
read(world) for each cut in the order given: the result at a cut is the same alone, in any subset, in any
order, and does not change when rows with observed_at after it are appended. world_at(obs, cut) is the
World at one cut. Rows with observed_at <= cut count.
Shared folds (rule folds_are_shared_by_content): inside run_scope() a sweep of one cut takes each fold's state from the
registry when the same fold has been folded over equal rows of its table to the same cut, and puts it there when not;
outside a scope nothing is shared. The registry (SHARED) is the only holder of a folded state beyond the World that
read it, and is dropped when the scope ends. Equal is ==, never an id, mtime or digest: a changed row, table, cut or
fold is a miss. A shared state is read only after its fold (a reader's memo is a deterministic function of the state,
see the sweep contract above; a reader's memo keyed by its own argument, as ledger.squad_snapshots', is a function of both), so a stage that reads a state it did not fold sees what it would have folded itself.

The first facts: latest_<table> for every table, the table's live rows: each source's
newest snapshot (snapshot tables) or each key's newest row, a key with an empty part excluded (keyed tables).
Selectors: fact, latest."""
from __future__ import annotations

import random
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any, NamedTuple, TypeVar

from ffcore import observations as ob

T = TypeVar("T")


class Fold(NamedTuple):
    fact: str
    table: str
    start: Callable[[], Any]
    step: Callable[[Any, Any], Any]


class World(NamedTuple):
    """The facts at a cut: the state of each fold, and `memo`, where the selectors marked per_cut keep what they computed in this world (None: none
    is kept). A world is one cut's: its memo is empty when it is made and dies with it."""
    cut: str
    facts: Mapping[str, Any]
    memo: dict[tuple[Any, ...], Any] | None = None


F = TypeVar("F", bound=Callable[..., Any])


def per_cut(f: F) -> F:
    """f(world, *args) computed once in each world that has a memo, for the same args (the same objects): a selector that is a pure function of the
    world, so asked again in the cut it gives the one value, which must not be changed by a caller (a tuple, say). The args are kept with the value,
    so an object's id is not another's while the world lives."""
    def once(world: World, *args: Any) -> Any:
        if world.memo is None:
            return f(world, *args)
        key = (f.__qualname__, *map(id, args))
        got = world.memo.get(key)
        if got is None:
            got = world.memo[key] = (args, f(world, *args))
        return got[1]
    once.__name__, once.__qualname__, once.__doc__ = f.__name__, f.__qualname__, f.__doc__
    return once  # type: ignore[return-value]


FOLDS: dict[str, Fold] = {}


def register(fold: Fold) -> Fold:
    """fold, added to FOLDS: one per fact name."""
    assert fold.fact not in FOLDS, "fact %s is registered twice" % fold.fact
    FOLDS[fold.fact] = fold
    return fold


def fact(world: World, name: str) -> Any:
    """The state of fact name in world."""
    return world.facts[name]


class Shared(NamedTuple):
    """One folded state: the fold, the rows of its table it folded, the state."""
    fold: Fold
    table: ob.Table
    state: Any


SHARED: dict[tuple[str, str], list[Shared]] | None = None  # (fact, cut) -> the folds done; None outside a run_scope
FOLDS_RUN = {"folded": 0, "shared": 0}  # how many single-cut folds ran and how many were taken from SHARED, this process


@contextmanager
def run_scope() -> Iterator[None]:
    """A scope in which sweeps of one cut share their folded states (rule folds_are_shared_by_content); the registry is
    empty at its start and dropped at its end. A scope inside a scope is the outer one."""
    global SHARED
    if SHARED is not None:
        yield
        return
    SHARED = {}
    try:
        yield
    finally:
        SHARED = None


def forget() -> None:
    """Empty the registry of the scope in force (none: nothing); a stage that replaces the observations calls it."""
    if SHARED is not None:
        SHARED.clear()


def _fold_to(obs: ob.Observations, f: Fold, state: Any, done: int, cut: str) -> tuple[Any, int]:
    """state after the rows of f's table at positions done on that are observed at or before cut, and how many rows are now in it."""
    end = ob.count_until(obs, f.table, cut)
    for row in ob.rows_of(obs, f.table)[done:end]:
        state = f.step(state, row)
    return state, max(done, end)


def _shared_fold(obs: ob.Observations, f: Fold, cut: str) -> Any:
    """The state of f over the rows of its table in obs at cut: the one SHARED holds for equal inputs, else folded now and kept."""
    table = obs.tables.get(f.table, ob.EMPTY)
    assert SHARED is not None
    held = SHARED.setdefault((f.fact, cut), [])
    for h in held:
        if h.fold == f and (h.table is table or h.table == table):
            FOLDS_RUN["shared"] += 1
            return h.state
    FOLDS_RUN["folded"] += 1
    state, _ = _fold_to(obs, f, f.start(), 0, cut)
    held.append(Shared(f, table, state))
    return state


def sweep(obs: ob.Observations, cuts: Iterable[str], read: Callable[[World], T],
          folds: Mapping[str, Fold] | None = None) -> list[T]:
    """read(world at c) for each cut c in cuts, in the order given; the folds (all registered by default) run
    forward once over the sorted distinct cuts."""
    folds = FOLDS if folds is None else folds
    asked = list(cuts)
    if SHARED is not None and len(set(asked)) == 1:
        got = read(World(asked[0], {name: _shared_fold(obs, f, asked[0]) for name, f in folds.items()}, {}))
        return [got] * len(asked)
    states = {name: f.start() for name, f in folds.items()}
    done = dict.fromkeys(folds, 0)
    out: dict[str, T] = {}
    for cut in sorted(set(asked)):
        for name, f in folds.items():
            states[name], done[name] = _fold_to(obs, f, states[name], done[name], cut)
        out[cut] = read(World(cut, states, {}))
    return [out[c] for c in asked]


def world_at(obs: ob.Observations, cut: str, folds: Mapping[str, Fold] | None = None) -> World:
    """The World at cut: each fold's state after the rows with observed_at <= cut."""
    return sweep(obs, [cut], lambda w: World(w.cut, dict(w.facts), {}), folds)[0]


def latest_fact(table: str) -> str:
    """The name of the fact holding the live rows of table."""
    return "latest_" + table


def _keyed_step(table: str) -> Callable[[dict[Any, Any], Any], dict[Any, Any]]:
    def step(state: dict[Any, Any], row: Any) -> dict[Any, Any]:
        key = ob.key_of(table, row)
        if "" not in key:
            state[key] = row
        return state
    return step


def latest(world: World, table: str) -> tuple[Any, ...]:
    """The live rows of table at the world's cut, in ob.order_of order (the key: observed_at, then the unique columns),
    whatever order the fold took them in: the one order a rule that keeps a first row or breaks a tie reads."""
    state = fact(world, latest_fact(table))
    return tuple(ob.ordered(table, state.values() if ob.TABLES[table].grain else ob.newest_rows(state)))


for _table, _source in ob.TABLES.items():
    register(Fold(latest_fact(_table), _table, dict if _source.grain else ob.Seen, _keyed_step(_table) if _source.grain else ob.advance))


def _selftest() -> None:
    """Appending rows after a cut leaves the world at it unchanged; any subset or order of cuts gives each
    cut the same world; a cut alone equals the cut inside a sweep; a snapshot table holds each source's
    newest snapshot only and a keyed table each key's newest row, both in key order whatever the order the rows of a stamp
    were folded in; the order of the rows given is no trace."""
    def mk(at: str, ff: str, v: float, source: str = "ff") -> ob.Market:
        return ob.Market(at, source, v, ff, "DEL", "RMA")

    def mt(at: str, mid: str, score: str) -> ob.Matches:
        return ob.Matches(at, "s", 1, mid, "", "a", "b", score, "")
    market = [mk("01", "a", 1), mk("01", "b", 2), mk("02", "a", 3), mk("02", "b", 4), mk("03", "a", 5),
              mk("02", "z", 9, "other")]
    matches = [mt("01", "m1", ""), mt("02", "m1", "1-0"), mt("02", "", "x"), mt("03", "m2", "")]
    obs = ob.of({"market": market, "matches": matches})
    only = {n: f for n, f in FOLDS.items() if n in ("latest_market", "latest_matches")}

    def snap(w: World) -> Any:
        return w.cut, sorted(latest(w, "market")), sorted(latest(w, "matches"))
    cuts = ["00", "01", "02", "03", "04"]
    alone = {c: world_at(obs, c, only) for c in cuts}
    assert {c: snap(w) for c, w in alone.items()} == {c: s for c, s in zip(cuts, sweep(obs, cuts, snap, only))}
    for order in (cuts[::-1], ["02", "00", "03", "02"], ["03"], ["01", "03"]):
        assert sweep(obs, order, snap, only) == [snap(alone[c]) for c in order]
    later = ob.of({"market": market + [mk("04", "a", 7), mk("05", "q", 1)], "matches": matches + [mt("04", "m1", "2-0")]})
    assert all(snap(world_at(later, c, only)) == snap(alone[c]) for c in cuts[:4])
    assert snap(alone["02"])[1] == sorted([mk("02", "a", 3), mk("02", "b", 4), mk("02", "z", 9, "other")])
    assert snap(alone["03"])[1] == sorted([mk("03", "a", 5), mk("02", "z", 9, "other")])
    assert snap(alone["03"])[2] == sorted([mt("02", "m1", "1-0"), mt("03", "m2", "")])
    assert snap(alone["00"])[1:] == ([], [])
    rng = random.Random(5)
    for _again in range(5):
        moved = ob.reordered(obs, rng)
        assert all(latest(world_at(moved, c, only), t) == latest(alone[c], t) and list(latest(alone[c], t)) == ob.ordered(
            t, latest(alone[c], t)) for c in cuts for t in ("market", "matches")), "latest is in key order, whatever order the rows came in"
    assert ob.of({"market": market[::-1], "matches": matches}) == ob.of({"market": market, "matches": matches}) == obs
    try:
        register(FOLDS["latest_market"])
    except AssertionError:
        pass
    else:
        raise AssertionError("a fact registered twice")
    _selftest_shared(obs, only, mk, cuts)
    print("ffcore.state self-test OK")


def _selftest_shared(obs: ob.Observations, only: Mapping[str, Fold], mk: Callable[..., ob.Market], cuts: list[str]) -> None:
    """Rule folds_are_shared_by_content: inside a scope equal inputs fold once and the shared World reads as a fresh one;
    a changed row, cut or fold, or no scope, never shares; the registry is gone with the scope."""
    def snap(w: World) -> Any:
        return w.cut, sorted(latest(w, "market")), sorted(latest(w, "matches"))
    cut = "02"
    fresh = sweep(obs, [cut], snap, only)
    assert SHARED is None and FOLDS_RUN == {"folded": 0, "shared": 0}, "outside a scope nothing is kept"
    same = ob.of({t: list(ob.rows_of(obs, t)) for t in ob.TABLES if ob.rows_of(obs, t)})
    assert same == obs and same.tables["market"] is not obs.tables["market"]
    with run_scope():
        for o in (obs, obs, same):
            assert sweep(o, [cut], snap, only) == fresh
        assert FOLDS_RUN == {"folded": 2, "shared": 4}, "equal rows (the same object or an equal copy) fold once per fold: %s" % FOLDS_RUN
        world = world_at(obs, cut, only)
        assert snap(world) == fresh[0] and FOLDS_RUN["shared"] == 6
        other = ob.of({"market": [*ob.rows_of(obs, "market")[:-1], mk("02", "z", 8, "other")], "matches": ob.rows_of(obs, "matches")})
        assert sweep(other, [cut], snap, only) != fresh and FOLDS_RUN == {"folded": 3, "shared": 7}, \
            "a changed row of one table refolds that fold only: %s" % FOLDS_RUN
        before = dict(FOLDS_RUN)
        sweep(obs, [cuts[1]], snap, only)
        news = Fold("latest_market", "market", ob.Seen, lambda seen, row: ob.advance(seen, row))
        sweep(obs, [cut], lambda w: latest(w, "market"), {"latest_market": news})
        assert FOLDS_RUN["shared"] == before["shared"] and FOLDS_RUN["folded"] == before["folded"] + 3, "another cut or another fold is a miss"
        assert sweep(obs, [cut, cut], snap, only) == [fresh[0], fresh[0]]
        forget()
        assert not SHARED and sweep(obs, [cut], snap, only) == fresh and FOLDS_RUN["folded"] > before["folded"] + 3, "forget empties the registry"
        with run_scope():
            assert SHARED is not None
        assert SHARED is not None, "a scope inside a scope leaves the outer one"
        assert sweep(obs, cuts, snap, only) == [snap(world_at(obs, c, only)) for c in cuts], "a sweep of many cuts folds forward as before"
    assert SHARED is None
    FOLDS_RUN.update(folded=0, shared=0)


if __name__ == "__main__":
    _selftest()
