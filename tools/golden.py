"""The permanent golden regression test of the sweep (#80 step 10b, #107): the decision documents (decisions.json) and
the key per-cut features the sweep makes at pinned cuts, stored under tools/golden/ and compared on every run.

    python tools/golden.py --selftest              # replay the fixture cuts, compare with tools/golden/ (UNITS: one process each, in turn)
    python tools/golden.py --selftest --unit NAME  # one unit of the self-test: what the gate runs (cut1, cut2, order, again, leak)
    python tools/golden.py check                   # the same, printing every difference
    python tools/golden.py bless                   # regenerate the fixture goldens: the only way a golden file changes
    python tools/golden.py --live [check|bless] [TIDY]   # the 5 live cuts from the parse cache in TIDY (default FF_ROOT/tidy), no database

--selftest and --live check end with their run time and the wait for the shared lock when started by tools/locked-run
(LFG_LOCK_WAIT_S), so a slow number says whether it ran slowly or waited.

Fixture goldens (decisions-<stamp>.json, features-<stamp>.json): the two latest api_teams snapshots of the real-data
fixture tools/cases/league.json.xz, each decided CUT_AFTER_MINUTES later, through loader.load, state.sweep,
decision.decision_at, decision.prospects and board.board. Live goldens (live-<stamp>.json): the features only
(the board document of a live cut holds the live account's sources and auction scoring), at LIVE_CUTS, read through
loader.load over the parse cache; they need the production files and are not part of selftests.sh.

Features (one document per cut): money, my squad, the 20 best opportunities, cash of every manager, the auction
rows, the cells of the cases.CASES players, price momentum (slope per horizon, carry), club ratings, offer ratio
quantiles, the ledger's row and inferred counts. Floats are compared to TOLERANCE relative; ids, strings and ints
exactly.

Provenance: the goldens are blessed from the sweep path as it stands (they are not checked against the SQL oracle:
auction numbers differ from it by design since #103). The fixed auction table ffcore/auction_table.py is an input of
every golden decision: after tools/auction_table.py regenerates it, bless in the same commit. A bless is a decision:
its commit says why the goldens changed. Nothing here reads tools/oracle.py or writes outside a bless.

Cash audit golden (audit-<stamp>.json): the last fixture cut decided again with its cash set to DEFICIT_CASH, so the bids
together leave a lock short and cashaudit.cash_audit drops one: the keys of the buys kept and the rejected rows of reason
cash_set (key, why with the joint net J with and without, net), so a change of the audit's kept set or figures shows.

Rules (one assertion each in the self-test):
golden_is_deterministic: two replays of one cut agree (agree: floats to TOLERANCE relative, all else equal), in any process and under any hash seed.
generated_at_is_pinned: the document's wall-clock field is the cut, whatever the clock says.
bless_is_explicit: check never writes; only bless changes a golden file.
order_is_not_an_input: the rows of every table of the fixture stored in another order (ob.of of a shuffle) give the same
features at every cut and the same decision document at the last, byte for byte (#99 phase 2)."""
from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import random
import sys
import tempfile
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, NamedTuple

import cases
import decision
import selftest_units
from board import board, stamped
from offers import prior_model
from ffcore import clock, current, ledger, loader, parsed, price_fold, state
from ffcore import observations as ob
from ffcore.league import Config, load_config
from ffcore.parse import snapshot_stamp, stamp
from stats import percentile

GOLDEN = Path(__file__).with_name("golden")
TOLERANCE = 1e-9
FIXTURE_CUTS = 2
LIVE_CUTS = ("2026-10-01T1945Z", "2026-10-22T1946Z", "2026-10-31T0339Z", "2026-11-07T0713Z", "2026-11-16T0905Z")
DEFICIT_CASH = 1e7
TOP_OPPORTUNITIES = 20
QUANTILES = (10, 50, 90)

Rendered = dict[str, str]
FIXTURE_KINDS = ("decisions", "features", "audit")
LIVE_KINDS = ("live",)


class Cut(NamedTuple):
    name: str
    at: str


class Replayed(NamedTuple):
    cut: Cut
    features: dict[str, Any]
    document: dict[str, Any] | None
    audit: dict[str, Any] | None = None


def plain(v: Any) -> Any:
    """v as JSON data: named rows as dicts, tuples as lists, sets sorted, dict keys as strings in sorted order."""
    if hasattr(v, "_asdict"):
        return {k: plain(x) for k, x in v._asdict().items()}
    if isinstance(v, dict):
        return {str(k): plain(v[k]) for k in sorted(v, key=str)}
    if isinstance(v, (set, frozenset)):
        return sorted((plain(x) for x in v), key=json.dumps)
    if isinstance(v, (list, tuple)):
        return [plain(x) for x in v]
    return v


def text_of(document: Any) -> str:
    return json.dumps(plain(document), ensure_ascii=False, indent=1) + "\n"


def same(a: Any, b: Any) -> bool:
    """Floats equal to TOLERANCE relative (NaN equals NaN); anything else equal and of one type."""
    if isinstance(a, float) or isinstance(b, float):
        if not isinstance(a, (int, float)) or not isinstance(b, (int, float)) or isinstance(a, bool) or isinstance(b, bool):
            return False
        if math.isnan(a) or math.isnan(b):
            return math.isnan(a) and math.isnan(b)
        return a == b or abs(a - b) <= TOLERANCE * max(abs(a), abs(b))
    return type(a) is type(b) and a == b


def differences(a: Any, b: Any, path: str = "") -> list[str]:
    """Where two JSON values differ, each as 'path: a != b' (a is the golden, b what was made)."""
    if isinstance(a, dict) and isinstance(b, dict):
        found = ["%s/%s: only in the golden" % (path, k) for k in sorted(a.keys() - b.keys())]
        found += ["%s/%s: only in what was made" % (path, k) for k in sorted(b.keys() - a.keys())]
        for k in sorted(a.keys() & b.keys()):
            found += differences(a[k], b[k], "%s/%s" % (path, k))
        return found
    if isinstance(a, list) and isinstance(b, list):
        found = [] if len(a) == len(b) else ["%s: %d rows in the golden, %d made" % (path, len(a), len(b))]
        for i, (x, y) in enumerate(zip(a, b)):
            found += differences(x, y, "%s[%d]" % (path, i))
        return found
    return [] if same(a, b) else ["%s: %r != %r" % (path, a, b)]


def stored_in(directory: Path, kinds: tuple[str, ...]) -> list[Path]:
    """The golden files of directory named <kind>-<stamp>.json for a kind of kinds."""
    return [p for k in kinds for p in sorted(directory.glob("%s-*.json" % k))] if directory.is_dir() else []


def agree(a: str, b: str) -> bool:
    """Whether two rendered documents are the same to TOLERANCE: the same structure, ids, strings and ints, floats equal to TOLERANCE relative."""
    return not differences(json.loads(a), json.loads(b))


def check(directory: Path, made: Rendered, kinds: tuple[str, ...] = FIXTURE_KINDS, whole: bool = True) -> list[str]:
    """The differences between the golden files of the kinds in directory and the texts made, each prefixed with its
    file; a missing or unexpected file is one (with whole False, a file nothing makes is not: `made` is one part of them). Reads only."""
    stored = {p.name for p in stored_in(directory, kinds)}
    found = ["%s: no golden file (bless it)" % n for n in sorted(made.keys() - stored)]
    found += ["%s: golden file that nothing makes" % n for n in sorted(stored - made.keys()) if whole]
    for name in sorted(made.keys() & stored):
        found += ["%s%s" % (name, d) for d in differences(json.loads((directory / name).read_text(encoding="utf-8")),
                                                          json.loads(made[name]))]
    return found


def bless(directory: Path, made: Rendered, kinds: tuple[str, ...] = FIXTURE_KINDS) -> None:
    """The golden files of the kinds in directory made exactly the texts: the only writer."""
    directory.mkdir(parents=True, exist_ok=True)
    for p in stored_in(directory, kinds):
        p.unlink()
    for name, text in made.items():
        (directory / name).write_text(text, encoding="utf-8")


def features(loaded: loader.Loaded, world: state.World, d: decision.Decided, got: Sequence[decision.Prospect]) -> dict[str, Any]:
    """The key facts of one cut: what the decision, the forecast, the price fold and the ledger say there."""
    inp = d.inputs
    wanted = set(cases.CASES.values())
    best = sorted(got, key=lambda r: (-r.gain, r.player))[:TOP_OPPORTUNITIES]
    prices = price_fold.price_momentum_of(price_fold.price_state(world))
    ratios = [r.ratio for r in current.offer_ratios(world)]
    entries = ledger.ledger(world, loaded.identity)
    return {
        "money": inp.money,
        "squad": sorted((p for p in inp.players if p.mine), key=lambda p: p.player),
        "opportunities": [{"player": r.player, "status": r.status, "gain": r.gain, "held": r.held} for r in best],
        "cash": sorted(d.seen.cash, key=lambda c: c.manager),
        "auctions": sorted(d.seen.auctions, key=lambda a: a.player),
        "cells": {name: sorted((c for c in inp.cells if c.player == k), key=lambda c: c.jornada)
                  for name, k in cases.CASES.items() if k in wanted},
        "price_momentum": {"slope": prices.slope, "carry": prices.carry},
        "club_rating": sorted(current.club_rating(world, loaded.knobs.fixture_k), key=lambda c: c.club),
        "offer_ratios": {"n": len(ratios), **{"p%d" % q: percentile(ratios, q) for q in QUANTILES}},
        "ledger": {"rows": len(entries), "inferred": sum(1 for e in entries if e.inferred)},
    }


def decided_at(loaded: loader.Loaded, world: state.World) -> decision.Decided:
    d = decision.decision_at(loaded, world)
    assert not isinstance(d, decision.Stale), d
    return d


@contextmanager
def empty_store() -> Iterator[None]:
    """FF_ROOT on an empty data root for the duration: the board document reads the latest auction scores from the
    store, and the fixture goldens must not depend on whichever store the environment has."""
    with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as tmp:
        before = os.environ.get("FF_ROOT")
        os.environ["FF_ROOT"] = str(Path(tmp) / "data")
        try:
            yield
        finally:
            if before is None:
                del os.environ["FF_ROOT"]
            else:
                os.environ["FF_ROOT"] = before


def audited(document: dict[str, Any]) -> dict[str, Any]:
    """What the cash audit of a board document made: the keys of the buys kept and the rows rejected as cash_set."""
    return {"kept": [b["key"] for b in document["buys"]], "cash_set": [x for x in document["rejected"] if x["reason"] == "cash_set"]}


def replayed(loaded: loader.Loaded, cuts: Sequence[Cut], with_document: bool, audit: bool = True) -> list[Replayed]:
    """Each cut decided in one state.sweep of the loaded observations, in the order given; the wall clock is set to
    the cut before anything reads it. With documents (and audit), the last cut also gets its audit: the board again
    with the cash set to DEFICIT_CASH."""
    by_at = {c.at: c for c in cuts}

    def read(world: state.World) -> Replayed:
        clock.set_now(snapshot_stamp(world.cut))
        d = decided_at(loaded, world)
        got = decision.prospects(d.inputs)
        health = loader.health_at(loaded, world.cut)
        document = board(d.inputs, got, (), d.extras, health, prior_model()) if with_document else None
        short = d.inputs._replace(money=d.inputs.money._replace(cash=DEFICIT_CASH))
        audit_doc = audited(board(short, got, (), d.extras, health, prior_model())) if with_document and audit and world.cut == cuts[-1].at else None
        return Replayed(by_at[world.cut], features(loaded, world, d, got), document, audit_doc)

    with empty_store() if with_document else contextlib.nullcontext():
        return state.sweep(loaded.obs, [c.at for c in cuts], read)


def after(at: str, delay: timedelta) -> str:
    when = snapshot_stamp(at)
    assert when is not None, at
    return stamp(when + delay)


def fixture_cuts(doc: dict[str, Any]) -> list[Cut]:
    """The latest FIXTURE_CUTS distinct api_teams snapshots of the fixture, each as the cut CUT_AFTER_MINUTES later."""
    t = doc["tables"]["api_teams"]
    i = t["columns"].index("observed_at")
    stamps = sorted({r[i] for r in t["rows"]})[-FIXTURE_CUTS:]
    return [Cut(s, after(s, timedelta(minutes=cases.CUT_AFTER_MINUTES))) for s in stamps]


def fixture_loaded(doc: dict[str, Any]) -> loader.Loaded:
    """The fixture's tables as Observations (cases.observations), loaded."""
    return loader.loaded(cases.observations(doc), Config())


def file_of(kind: str, cut: Cut) -> str:
    """The name of the golden file of a kind (decisions, features, audit) at a cut."""
    return "%s-%s.json" % (kind, cut.name)


def rendered(loaded: loader.Loaded, cuts: Sequence[Cut], audit: bool = True) -> Rendered:
    """The fixture goldens' texts: decisions-<stamp>.json and features-<stamp>.json of each of the cuts, audit-<stamp>.json of the last."""
    out: Rendered = {}
    for r in replayed(loaded, cuts, with_document=True, audit=audit):
        out[file_of("decisions", r.cut)] = text_of(r.document)
        out[file_of("features", r.cut)] = text_of(r.features)
        if r.audit is not None:
            out[file_of("audit", r.cut)] = text_of(r.audit)
    return out


def render_fixture(doc: dict[str, Any]) -> Rendered:
    return rendered(fixture_loaded(doc), fixture_cuts(doc))


def render_live(paths: parsed.Paths) -> Rendered:
    """The live goldens' texts: live-<stamp>.json of each LIVE_CUTS, from the parse cache at paths."""
    loaded = loader.load(load_config(), paths=paths)
    return {"live-%s.json" % r.cut.name: text_of(r.features)
            for r in replayed(loaded, [Cut(c, c) for c in LIVE_CUTS], with_document=False)}


def timing(run_s: float) -> str:
    """The wall time of a run split as 'R s run, W s lock wait' (the wait is 'unknown' outside tools/locked-run)."""
    waited = os.environ.get("LFG_LOCK_WAIT_S")
    return "%.1f s run, %s lock wait" % (run_s, "unknown" if waited is None else "%s s" % waited)


def report(found: list[str], what: str, first: int = 20) -> int:
    for line in found[:first]:
        print("  " + line)
    if len(found) > first:
        print("  ... %d more" % (len(found) - first))
    print("golden %s: %s" % (what, "%d differences" % len(found) if found else "equal"))
    return 1 if found else 0


# The self-test, in units (selftest_units): the gate runs each as its own check. Peak memory is the Side memo of one board
# (520 to 574 MB measured); "again" runs under another hash seed on purpose.
UNITS = {"cut1": (580, {}), "cut2": (580, {}), "order": (580, {}), "again": (580, {"PYTHONHASHSEED": "1"}),
         "leak": (580, {})}


def names_of(cut: Cut, audit: bool) -> set[str]:
    """The golden files a fixture cut makes: its decision and its features, and the cash audit if it has one."""
    return {file_of(k, cut) for k in ("decisions", "features") + (("audit",) if audit else ())}


def stored_texts() -> Rendered:
    """The fixture golden files as they are on disk, by name."""
    return {p.name: p.read_text(encoding="utf-8") for p in stored_in(GOLDEN, FIXTURE_KINDS)}


def fixture() -> tuple[loader.Loaded, list[Cut]]:
    doc = cases.load()
    cuts = fixture_cuts(doc)
    assert len(cuts) == FIXTURE_CUTS
    return fixture_loaded(doc), cuts


def done(unit: str, t0: float) -> None:
    print("golden unit %s OK (%s)" % (unit, timing(time.monotonic() - t0)))


def _selftest_cut1() -> None:
    """The earlier cuts make their golden files; the golden files are exactly those the cuts make, once each; and the
    mechanics of check, bless and differences."""
    t0 = time.monotonic()
    loaded, cuts = fixture()
    early, last = cuts[:-1], cuts[-1]
    made = rendered(loaded, early, audit=False)
    assert set(made) == set().union(*(names_of(c, False) for c in early)), "the earlier cuts make a decision and features each"
    assert {p.name for p in stored_in(GOLDEN, FIXTURE_KINDS)} == set(made) | names_of(last, True), \
        "the golden files are those of the cuts made here and of the last cut (unit cut2), no more and no fewer"
    found = check(GOLDEN, made, whole=False)
    assert not found, "the sweep no longer makes the goldens (tools/golden.py bless, if the change is meant):\n" + "\n".join(found[:20])

    stored = stored_texts()
    with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as tmp:
        d = Path(tmp)
        assert check(d, stored) == [f"{n}: no golden file (bless it)" for n in sorted(stored)] and not list(d.iterdir()), "bless_is_explicit"
        bless(d, stored)
        before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in d.iterdir()}
        assert check(d, stored) == [] and before == {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in d.iterdir()}, "bless_is_explicit"
        name = file_of("features", last)
        edited = json.loads(stored[name])
        edited["money"]["cash"] *= 1.001
        edited["squad"].pop()
        (d / name).write_text(text_of(edited), encoding="utf-8")
        found = check(d, stored)
        assert any(x.startswith(name + "/money/cash: ") and "!=" in x for x in found) and any("rows in the golden" in x for x in found), found
        bless(d, stored)
        assert check(d, stored) == []

    assert same(1.0, 1.0 + 1e-12) and not same(1.0, 1.0 + 1e-6) and same(float("nan"), float("nan"))
    assert not same(1, "1") and not same(True, 1) and same(5, 5) and not same(5, 6)
    assert differences({"a": [1, 2], "b": "x"}, {"a": [1, 3], "c": 1}) == [
        "/b: only in the golden", "/c: only in what was made", "/a[1]: 2 != 3"]
    assert plain({"s": frozenset({"b", "a"}), 2: (cases.Market("p", 1.0),)}) == {"2": [{"player": "p", "value": 1.0}], "s": ["a", "b"]}
    done("cut1", t0)


def _selftest_cut2() -> None:
    """The last cut makes its golden files, the cash audit among them, and its document is stamped with the cut."""
    t0 = time.monotonic()
    loaded, cuts = fixture()
    last = cuts[-1]
    made = rendered(loaded, [last])
    assert set(made) == names_of(last, True), "the last cut makes a decision, features and the cash audit"
    found = check(GOLDEN, made, whole=False)
    assert not found, "the sweep no longer makes the goldens (tools/golden.py bless, if the change is meant):\n" + "\n".join(found[:20])
    audit = json.loads(made[file_of("audit", last)])
    assert audit["cash_set"] and audit["kept"], "the deficit cut drops a bid to the cash audit and keeps one"
    assert json.loads(made[file_of("decisions", last)])["generated_at"] == stamped(last.at), "generated_at_is_pinned"
    done("cut2", t0)


def _selftest_order() -> None:
    """order_is_not_an_input: rows stored in another order give the features of every cut and the last cut's decision
    document unchanged (the document byte for byte against its golden file)."""
    t0 = time.monotonic()
    loaded, cuts = fixture()
    last = cuts[-1]
    rng = random.Random(1)
    shuffled = loader.loaded(ob.of({t: rng.sample(ob.rows_of(loaded.obs, t), len(ob.rows_of(loaded.obs, t))) for t in loaded.obs.tables}), Config())
    plain_order = replayed(loaded, cuts, with_document=False)
    mixed = replayed(shuffled, cuts, with_document=False)
    assert all(agree(text_of(m.features), text_of(o.features)) for m, o in zip(mixed, plain_order)) and len(mixed) == len(plain_order), \
        "order_is_not_an_input: the features of every cut are the same whatever order the stored rows were in"
    document = replayed(shuffled, [last], with_document=True, audit=False)[0].document
    assert agree(text_of(document), stored_texts()[file_of("decisions", last)]), \
        "order_is_not_an_input: the decision document of the last cut is the same, to TOLERANCE"
    done("order", t0)


def _selftest_again() -> None:
    """golden_is_deterministic: the last cut replayed in a process of its own, under hash seed 1 (the other units run
    under the gate's 0; by hand: PYTHONHASHSEED=1) and a wall clock years later, gives its golden files byte for byte."""
    t0 = time.monotonic()
    assert os.environ.get("PYTHONHASHSEED") == "1", "the unit runs under hash seed 1 (UNITS)"
    loaded, cuts = fixture()
    last = cuts[-1]
    os.environ["LFG_NOW"] = "2031-01-01T0000Z"
    try:
        again = replayed(loaded, [last], with_document=True)[0]
    finally:
        del os.environ["LFG_NOW"]
    stored = stored_texts()
    assert again.audit is not None and again.audit["cash_set"] and again.audit["kept"], "the deficit cut drops a bid to the cash audit and keeps one"
    for kind, made in (("decisions", again.document), ("audit", again.audit), ("features", again.features)):
        name = file_of(kind, last)
        assert agree(text_of(made), stored[name]), "golden_is_deterministic: %s differs from its golden file under another process and hash seed" % name
    done("again", t0)


def _selftest_leak() -> None:
    """No state leaks from one replay to the next: in one process the fixture cuts are replayed with documents, the
    first again after the last, each in a sweep of its own; every decision document and feature set is byte for byte
    its golden file, so a cache or memo that outlives a run (a shared World, an observation cache) shows."""
    t0 = time.monotonic()
    loaded, cuts = fixture()
    stored = stored_texts()
    for cut in [*cuts, cuts[0]]:
        r = replayed(loaded, [cut], with_document=True, audit=False)[0]
        for kind, made in (("decisions", r.document), ("features", r.features)):
            assert agree(text_of(made), stored[file_of(kind, cut)]), "no_leak_between_replays: %s differs from its golden file in a process that replayed before" % file_of(kind, cut)
    done("leak", t0)


def _selftest() -> None:
    selftest_units.dispatch(__file__, {"cut1": _selftest_cut1, "cut2": _selftest_cut2, "order": _selftest_order, "again": _selftest_again, "leak": _selftest_leak})


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--unit", help="with --selftest: one unit of UNITS only")
    p.add_argument("--live", action="store_true")
    p.add_argument("command", nargs="?", choices=("check", "bless"), default="check")
    p.add_argument("tidy", nargs="?", type=Path)
    args = p.parse_args()
    t0 = time.monotonic()
    if args.selftest:
        _selftest()
        return 0
    made = render_live(parsed.paths_in(args.tidy)) if args.live else render_fixture(cases.load())
    kinds = LIVE_KINDS if args.live else FIXTURE_KINDS
    if args.command == "bless":
        bless(GOLDEN, made, kinds)
        print("golden bless: wrote %d files to %s" % (len(made), GOLDEN))
        return 0
    status = report(check(GOLDEN, made, kinds), "live check" if args.live else "check")
    print("golden %s: %s" % ("live check" if args.live else "check", timing(time.monotonic() - t0)))
    return status


if __name__ == "__main__":
    sys.exit(main())
