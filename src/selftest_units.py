"""Gate units: a suite that is too long for one worker splits its `--selftest` into units that run as separate checks.

A suite declares them in one top-level literal, the only place that names them:

    UNITS = {"cut1": (560, {}), "again": (560, {"PYTHONHASHSEED": "1"})}      # unit -> (peak MB, extra environment)

and ends with `selftest_units.dispatch(__file__, {"cut1": _unit_cut1, ...})`. `python FILE --selftest --unit NAME` runs one
unit; `python FILE --selftest` runs every unit, each in its own process with its own environment, one after the other.
tools/gate.py reads the literal with `declared` (no import of the suite) and makes one check per unit, scheduled by peak
memory; a suite without UNITS stays one check, with the peak memory of its `PEAK_MB = n` literal if it has one. `partition` is how a unit takes its share of a list of cases."""
from __future__ import annotations

import ast
import os
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple, TypeVar

T = TypeVar("T")


class Unit(NamedTuple):
    name: str
    mb: int
    env: Mapping[str, str]


def literal(source: str, name: str) -> Any:
    """The value of the top-level `name = LITERAL` (annotated or not) of a source text, None if there is none."""
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and [t.id for t in node.targets if isinstance(t, ast.Name)] == [name]:
            return ast.literal_eval(node.value)
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == name and node.value is not None:
            return ast.literal_eval(node.value)
    return None


def declared(source: str) -> list[Unit]:
    """The units of a suite's source text, in declaration order; none if it has no top-level UNITS literal."""
    return [Unit(name, mb, env) for name, (mb, env) in (literal(source, "UNITS") or {}).items()]


def peak_mb(source: str) -> int | None:
    """The peak memory a suite that is not split declares in its top-level `PEAK_MB` literal, None if it does not."""
    return literal(source, "PEAK_MB")


def partition(items: Sequence[T], parts: int) -> list[list[T]]:
    """items dealt round-robin into `parts` lists: every item in exactly one of them, order kept within each."""
    return [list(items[i::parts]) for i in range(parts)]


def dispatch(path: str, run: Mapping[str, Callable[[], None]], argv: Sequence[str] | None = None) -> None:
    """The `--selftest` of the suite at path: `--unit NAME` runs that unit here; otherwise every unit in turn, each in a
    process of its own with its declared environment. The functions must be exactly the declared units."""
    args = list(sys.argv if argv is None else argv)
    units = declared(Path(path).read_text())
    assert [u.name for u in units] == list(run), "UNITS and the unit functions name the same units, in the same order"
    if "--unit" in args:
        run[args[args.index("--unit") + 1]]()
        return
    for u in units:
        done = subprocess.run([sys.executable, path, "--selftest", "--unit", u.name], env={**os.environ, **u.env})
        if done.returncode:
            raise SystemExit(done.returncode)


def _selftest() -> None:
    src = 'import x\nUNITS = {"a": (10, {}), "b": (20, {"PYTHONHASHSEED": "1"})}\n'
    assert declared(src) == [Unit("a", 10, {}), Unit("b", 20, {"PYTHONHASHSEED": "1"})], "units read from the literal, in order"
    assert declared("x = 1\n") == [], "a suite without UNITS has none"
    assert declared("UNITS: dict = {'a': (1, {})}\n") == [Unit("a", 1, {})], "an annotated literal is read as well"
    assert peak_mb("PEAK_MB = 5\n") == 5 and peak_mb(src) is None, "the peak of an unsplit suite"
    for n in range(0, 12):
        for k in (1, 3, 4):
            got = partition(list(range(n)), k)
            assert len(got) == k and sorted(i for g in got for i in g) == list(range(n)), "every item in exactly one part"
    here = Path(__file__)
    assert declared(here.read_text()) == [], "this module declares no units itself"
    print("selftest_units ok")


if __name__ == "__main__" and "--selftest" in sys.argv:
    _selftest()
