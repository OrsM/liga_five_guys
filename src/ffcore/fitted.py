"""The one reader of measured parameters (ingest): fitted_before turns the params rows of the runs before a cut into
what each named estimate reads. Contract: a pure function of (rows, runs, cut, table), no store, no clock; the result
has one Read for every name of the table whose source is "store" (rules.PRIORS by default) and none for any other name,
a "world" name being a function of the facts at the cut and never a params row. The evidence of a name
is its newest row among those with kind "measured", the table's rev for that name, an se that is stated, finite and 0
or more, of a run in runs whose as_of is strictly before the cut, whatever its ok (a failed run's published rows count, as in
loader.daily_opportunities) (newest by as_of, then run_id, then the row's numbers, so
the result is the same in any order of rows and runs, duplicates included). as_of is the run's pinned clock, not the order of publication, so a run published later with an earlier as_of (a backfill)
is evidence for every cut after that as_of. The newest row of the accepted rev is the evidence even when it is thin or stale:
it does not give way to an older usable one. A row measured at or after the cut, of a
run not in runs, of another kind or rev, or of a name with no Prior is never read. Read.value is rules.shrunk of that
evidence (the Prior's value exactly unless the name is live and streaming and the evidence counts), Read.state is
rules.state_of, Read.measured/se/n/age the evidence whatever its state (None with none; age in days from its as_of to
the cut). A streaming name reads rows before the cut only, so its value is a function of (store, cut): a store grown
after the cut gives the same result. Nothing else reads the params kind."""
from __future__ import annotations

import math
import random
import sys
from collections.abc import Iterable, Mapping
from typing import NamedTuple

from ffcore import rules
from ffcore.parse import snapshot_stamp
from ffcore.records import Param, Run
from ffcore.rules import PRIORS, Measurement, Name, Prior

__all__ = ["Read", "fitted_before"]


class Read(NamedTuple):
    """What one name reads (value, with its state from rules.STATES) beside its prior, the evidence behind it (the run it came
    from, None with none) and how it was read: w the weight of the measurement in value, live and mode the Prior's."""
    value: float
    state: str
    prior: float
    measured: float | None
    se: float | None
    n: int | None
    age: float | None
    run_id: int | None
    w: float
    live: bool
    mode: str


def fitted_before(rows: Iterable[Param], runs: Iterable[Run], cut: str, *, table: Mapping[Name, Prior] = PRIORS) -> dict[Name, Read]:
    """What each name of table reads at cut, from rows of runs with as_of strictly before it."""
    cut_at = snapshot_stamp(cut)
    if cut_at is None:
        raise ValueError("cut %r is not a stamp" % cut)
    before = {r.run_id: at for r in runs if (at := snapshot_stamp(r.as_of)) is not None and at < cut_at}
    newest: dict[Name, tuple[tuple[float, int, float, float, int], Param]] = {}
    for p in rows:
        name = (p.component, p.term)
        prior = table.get(name)
        if (prior is None or p.kind != "measured" or p.rev != prior.rev or p.run_id not in before or p.se is None
                or not (math.isfinite(p.se) and p.se >= 0 and math.isfinite(p.value))):
            continue
        key = (before[p.run_id].timestamp(), p.run_id, p.value, p.se, -1 if p.n is None else p.n)
        if name not in newest or key > newest[name][0]:
            newest[name] = (key, p)
    def read(prior: Prior, p: Param | None, at: float) -> Read:
        m = None if p is None or p.se is None else Measurement(p.value, p.se, p.n, (cut_at.timestamp() - at) / 86400.0)
        value, state = rules.shrunk(prior, m), rules.state_of(prior, m)
        w = rules.weight(prior, m) if prior.live and prior.mode == "streaming" else 0.0
        return Read(value, state, prior.value, None if m is None else m.value, None if m is None else m.se, None if m is None else m.n,
                    None if m is None else m.age_days, None if p is None else p.run_id, w, prior.live, prior.mode)

    return {name: read(prior, *(newest[name][1], newest[name][0][0]) if name in newest else (None, 0.0))
            for name, prior in table.items() if prior.source == "store"}


def _selftest() -> None:
    import copy
    import os
    import tempfile
    from pathlib import Path

    from ffcore import store

    rng = random.Random(7)
    cut = "2026-12-06T0904Z"
    days = {r: "2026-11-%02dT0900Z" % r for r in range(1, 29)}
    runs = [Run(i, days[i], days[i], "service", "x", None, 1, 1.0) for i in days]
    later = [Run(100 + i, "2026-12-0%dT0900Z" % (7 + i), "2026-12-0%dT0900Z" % (7 + i), "service", "x", None, 1, 1.0) for i in range(3)]
    exists, sale = ("offer", "exists"), ("sale", "estimate")
    live = rules.priors([(exists, Prior(0.93, 0.01, 0.0, 1.0, 30, 60.0, 1, True, "w1")),
                         (sale, Prior(0.997, 0.01, 0.5, 1.5, 30, 14.0, 1, False, "w2")),
                         (("slow", "w"), Prior(0.0, 0.5, -3.0, 0.0, 10, 400.0, 1, False, "w3", "blessed"))])

    def row(run: int, name: Name, value: float, se: float | None = 0.01, n: int | None = 100, kind: str = "measured", rev: int = 1) -> Param:
        return Param(run, name[0], name[1], value, kind, n, se, rev)

    def grown(vals: list[Param]) -> list[Param]:
        return [row(100 + i, exists, rng.random()) for i in range(3)] + [row(100, sale, 2.0), row(100, ("slow", "w"), -1.0)] + vals

    base = [row(i, exists, 0.8 + 0.001 * i) for i in range(1, 29)] + [row(5, sale, 1.1), row(9, ("slow", "w"), -1.0, n=500, se=0.6)]
    got = fitted_before(base, runs + later, cut, table=live)
    assert set(got) == set(live), "one Read for each name of the table and no other"
    newest = got[exists]
    assert newest.measured is not None and abs(newest.measured - 0.828) < 1e-12 and newest.state == "fitted" and newest.prior == 0.93 and newest.n == 100 and newest.age is not None and abs(newest.age - 8 - 4 / 1440) < 1e-9, "the newest run before the cut is the evidence"
    assert 0.828 < newest.value < 0.93, "a live name is pulled toward the measurement"
    assert got[sale].value == 0.997 and got[sale].measured == 1.1 and got[sale].state == "prior-stale", "a name whose evidence is stale reads its prior"
    assert got[("slow", "w")].value == 0.0 and got[("slow", "w")].measured == -1.0 and got[("slow", "w")].state == "shadow", "a blessed name reports the measurement and reads the prior"

    for _ in range(40):
        shuffled = rng.sample(base + base[:5], len(base) + 5)
        assert fitted_before(shuffled, rng.sample(runs + later, len(runs + later)), cut, table=live) == got, "order of rows and runs, and duplicates, change nothing"

    after = grown(base)
    assert fitted_before(after, runs + later, cut, table=live) == got, "replay: a store grown after the cut reads the same at the cut"
    assert fitted_before(after + [row(28, exists, 0.5, 0.001, 9999), row(1, exists, 0.1)], runs + later, cut, table=live)[exists].measured != 0.1
    assert fitted_before([row(100, exists, 0.1)], later, cut, table=live)[exists].state == "prior-absent", "a run at or after the cut is never read"
    assert fitted_before([row(100, exists, 0.1)], later, "2026-12-07T1000Z", table=live)[exists].measured == 0.1, "and is read from a later cut"
    equal = [Run(200, "2026-12-06T0904Z", "2026-12-06T0904Z", "service", "x", None, 1, 1.0)]
    assert fitted_before([row(200, exists, 0.1)], equal, cut, table=live)[exists].state == "prior-absent", "strictly before: as_of equal to the cut is out"

    only = [row(3, exists, 0.5)]
    assert fitted_before(only, runs, cut, table=live)[exists].value < 0.93, "one row counts"
    for bad, state in ((row(3, exists, 0.5, n=29), "prior-thin"), (row(3, exists, 0.5, n=None), "prior-thin")):
        read = fitted_before([bad], runs, cut, table=live)[exists]
        assert read.value == 0.93 and read.state == state and read.measured == 0.5, "thin: the prior exactly, the measurement still shown"
    stale = fitted_before([row(1, exists, 0.5)], [Run(1, "2026-09-01T0900Z", "2026-09-01T0900Z", "service", "x", None, 1, 1.0)], cut, table=live)[exists]
    assert stale.value == 0.93 and stale.state == "prior-stale" and stale.age is not None and stale.age > 60, "stale: the prior exactly"
    for ignored in (row(3, exists, 0.5, rev=0), row(3, exists, 0.5, rev=2), row(3, exists, 0.5, kind="fitted"), row(3, exists, 0.5, kind="constant"),
                    row(3, exists, 0.5, se=None), row(3, exists, 0.5, se=-1.0), row(3, exists, 0.5, se=math.nan), row(3, exists, math.nan),
                    row(3, ("odds", "theta:A"), 0.5), row(999, exists, 0.5)):
        assert fitted_before([ignored], runs, cut, table=live)[exists] == fitted_before([], runs, cut, table=live)[exists], "not evidence: %r" % (ignored,)
    assert fitted_before(only + [row(2, exists, 0.1, rev=2)], runs, cut, table=live)[exists].measured == 0.5, "a newer row of another rev does not hide an older of the rev"
    assert fitted_before(only, runs, cut, table=live | {exists: live[exists]._replace(rev=2)})[exists].state == "prior-absent", "bumping the rev returns the prior"
    assert fitted_before(only, runs, cut, table=live | {exists: live[exists]._replace(live=False)})[exists].value == 0.93, "shadow: the prior exactly"

    assert all(("sale", t) not in fitted_before([], [], cut) for t in ("estimate", "sd")), "a world name has no Read: it is no params row"
    assert fitted_before([row(1, sale, 1.0)], runs, cut, table=live | {sale: live[sale]._replace(source="world")}).keys() == {exists, ("slow", "w")}
    r = fitted_before(base, runs + later, cut, table=live)
    assert r[exists].run_id == 28 and r[exists].live and r[exists].mode == "streaming" and 0 < r[exists].w < 1, "the run, the weight and the flags are in the Read"
    assert r[sale].w == 0.0 and not r[sale].live and r[("slow", "w")].mode == "blessed" and r[("slow", "w")].w == 0.0
    assert fitted_before([], [], cut, table=live)[exists].run_id is None and fitted_before([], [], cut, table=live)[exists].w == 0.0
    failed = [Run(i, days[i], days[i], "service", "x", None, 0, 1.0) for i in (3, 4)]
    assert fitted_before([row(4, exists, 0.5)], failed, cut, table=live)[exists].measured == 0.5, "a run with ok 0 still published its rows: they are read"
    backfill = [Run(500, days[3], days[3], "backfill", "x", None, 1, 1.0)]
    assert fitted_before([row(500, exists, 0.5)], backfill, cut, table=live)[exists].measured == 0.5, "a high run_id with an early as_of is evidence for a later cut"
    assert fitted_before([row(500, exists, 0.5)], backfill, days[3], table=live)[exists].state == "prior-absent", "but not for a cut at or before its as_of"
    assert fitted_before([row(500, exists, 0.5), row(5, exists, 0.6)], backfill + runs, cut, table=live)[exists].run_id == 5, "the newer as_of wins over the higher run_id"
    assert fitted_before([row(2, exists, 0.5), row(28, exists, 0.6, n=3)], runs, cut, table=live)[exists].state == "prior-thin", \
        "a newest row that is thin is the evidence: it does not give way to an older usable one"

    empty = fitted_before([], [], cut)
    assert set(empty) == {n for n, p in PRIORS.items() if p.source == "store"} and all(r.value == PRIORS[n].value and r.state == "prior-absent" and r.measured is None for n, r in empty.items()), \
        "with no rows every name reads its prior bit for bit"
    assert all(r.value == PRIORS[n].value for n, r in fitted_before([row(1, n, 0.123) for n in PRIORS], runs, cut).items()), "none of today's names is live"
    ins = (copy.deepcopy(base), copy.deepcopy(runs))
    assert fitted_before(*ins, cut, table=live) == fitted_before(*ins, cut, table=live) and ins == (base, runs), "pure: same arguments, same result, none changed"
    try:
        fitted_before([], [], "nonsense")
    except ValueError:
        pass
    else:
        raise AssertionError("a cut that is no stamp is refused")

    with tempfile.TemporaryDirectory(dir=Path.home() / ".cache") as tmp:
        os.environ["FF_ROOT"] = str(Path(tmp) / "data")
        try:
            for one in runs[:5]:
                store.publish(one, params=[p for p in base if p.run_id == one.run_id] + [Param(one.run_id, "x", "t", 2.0, "constant", 5)])
            first = fitted_before(store.records("params"), store.runs(), cut, table=live)
            store.publish(later[0], params=[row(100, exists, 0.1)])
            assert fitted_before(store.records("params"), store.runs(), cut, table=live) == first, "a run published after the cut changes nothing at the cut"
            assert first[exists].measured == 0.805, "read from a store"
        finally:
            store.clear()
            os.environ.pop("FF_ROOT")
    print("fitted.py selftest OK")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
