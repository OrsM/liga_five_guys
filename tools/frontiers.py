"""Layer check (CLAUDE.md, principle 2: a layer reads only what an earlier layer exports), read-only.
Parses every .py under src/ and src/ffcore with ast and maps each module to its layer through OWNS (layers in order: rules, ingest, run). An
import of a module of a LATER layer, anywhere in the file (lazy imports inside functions and in self-tests counted: a self-test's import is
hashed into the parse cache key like any other), is a crossing, printed grouped by the importing layer with file:line. Every module of src/ is
assigned: one in no layer fails the check, and so does a name in OWNS that is no module.
Exit 1 if there is one."""
import ast
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parent.parent
ORDER = ["rules", "ingest", "run"]
OWNS = {**dict.fromkeys(["parse", "text", "names", "source", "store", "auth", "tidy", "publish"], "rules"),
        **dict.fromkeys(["ingest", "sources", "futbolfantasy", "laliga_api"], "ingest"),
        **dict.fromkeys(["act", "odds", "unlike", "corestage", "run", "runstatus"], "run")}


class Crossing(NamedTuple):
    file: str
    line: int
    layer: str
    what: str


def imported(tree: ast.AST, modules: set[str]) -> list[tuple[int, str]]:
    """The (line, module stem) of every import in tree of a module in modules, whether written `import a.b`,
    `from a import b` or `from ffcore import b`."""
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            names = [a.name for a in n.names]
        elif isinstance(n, ast.ImportFrom) and n.module and not n.level:
            names = [n.module] + [n.module + "." + a.name for a in n.names]
        else:
            continue
        for name in names:
            parts = name.split(".")
            stem = parts[1] if parts[0] == "ffcore" and len(parts) > 1 else parts[0]
            if stem in modules:
                out.append((n.lineno, stem))
    return sorted(set(out))


def crossings(sources: Mapping[str, str]) -> list[Crossing]:
    """The crossings of the modules whose text is given, by module stem: each import of a later layer's module by a
    module in an earlier one."""
    stems = set(sources)
    found = []
    for stem, text in sorted(sources.items()):
        layer = OWNS.get(stem)
        if layer is None:
            continue
        for line, other in imported(ast.parse(text), stems):
            if ORDER.index(OWNS.get(other, layer)) > ORDER.index(layer):
                found.append(Crossing(stem, line, layer, "imports %s, of the later layer %s" % (other, OWNS[other])))
    return found


def tree_sources() -> dict[str, Path]:
    """Each module stem under src/ and src/ffcore and its file."""
    return {f.stem: f for f in sorted((ROOT / "src").glob("*.py")) + sorted((ROOT / "src/ffcore").glob("*.py"))
            if f.stem != "__init__"}


def import_graph(files: Mapping[str, Path]) -> dict[str, set[str]]:
    """For each key of files (a path under ROOT, as a string) the keys it imports, by `imported`, over the whole file
    (self-tests and lazy imports included). A module stem shared by several files stands for all of them, so the graph
    may name too many dependencies, never too few."""
    by_stem: dict[str, list[str]] = {}
    for key in files:
        by_stem.setdefault(Path(key).stem, []).append(key)
    return {key: {k for _, stem in imported(ast.parse(f.read_text()), set(by_stem)) for k in by_stem[stem]} - {key}
            for key, f in files.items()}


def dependents(graph: Mapping[str, set[str]], changed: set[str]) -> set[str]:
    """The keys of graph that import, directly or through others, a key of changed, and the changed keys themselves."""
    out = set(changed)
    grew = True
    while grew:
        more = {k for k, uses in graph.items() if uses & out} - out
        out |= more
        grew = bool(more)
    return out


def _selftest() -> None:
    """A later layer's import is a crossing, in any form and lazily; an earlier or same layer's is not; a clean graph has none."""
    clean = {"parse": "x = 1\n", "text": "from ffcore import parse\n", "laliga_api": "from ffcore.text import f\n", "ingest": "import ffcore.laliga_api\nfrom ffcore import parse\n",
             "run": "import ingest\n", "mystery": "import run\n"}
    assert crossings(clean) == [], "earlier and same layers, and a module in no layer, cross nothing"
    seeded = {**clean, "parse": "def f():\n    from ffcore import laliga_api\n", "text": "import ffcore.laliga_api\n", "laliga_api": "from run import g\n"}
    assert {(c.file, c.layer, c.line) for c in crossings(seeded)} == {("parse", "rules", 2), ("text", "rules", 1), ("laliga_api", "ingest", 1)}, "a lazy import is found, at its line"
    assert [(c.file, c.line) for c in crossings({**clean, "laliga_api": "def _selftest():\n    import run\n\nX = 1\n"})] == [("laliga_api", 2)], \
        "a self-test's import of a later layer is a crossing, at its line"
    assert crossings({**clean, "parse": "import mystery\n"}) == [], "a module in no layer is not a crossing"
    graph = {"a": {"b"}, "b": {"c"}, "c": set(), "d": {"c"}, "e": set()}
    assert dependents(graph, {"c"}) == {"a", "b", "c", "d"} and dependents(graph, {"e"}) == {"e"}, "importers, transitively, and the module itself"
    assert dependents(graph, set()) == set()
    graph = import_graph({key: ROOT / key for key in ("tools/frontiers.py", "src/ffcore/text.py")})
    assert graph["src/ffcore/text.py"] == set(), "real imports, by file"
    assert main() == 0, "the tree has crossings (listed above)"
    print("frontiers selftest ok")


def main() -> int:
    files = tree_sources()
    found = crossings({stem: f.read_text() for stem, f in files.items()})
    for layer in ORDER:
        mine = sorted(c for c in found if c.layer == layer)
        if mine:
            print(f"== {layer}: {len(mine)} crossings")
            print("\n".join(f"  {files[c.file].relative_to(ROOT)}:{c.line}  {c.what}" for c in mine))
    print(f"crossings: {len(found)}")
    odd = sorted(files.keys() ^ OWNS.keys())
    print("in no layer, or no module:", " ".join(odd) or "none")
    return 1 if found or odd else 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
    else:
        sys.exit(main())
