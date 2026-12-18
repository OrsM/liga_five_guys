"""Process hygiene, read-only (docs/notes/lfg.md "Processes"): what runs or is written must have a consumer, and say when it is reviewed.
Its selftest is the gate's check that (1) every unit file in tools/systemd names a row of the Processes table, and no review date in the
table has passed; (2) every record kind (ffcore.records.KINDS) and every top-level key of the decisions document (the document `board.board_of` returns) has a reader in src/ or tools/ (outside records, store, peek, board for its own keys, and the selftests), or an entry in EXEMPT
(name: 'YYYY-MM-DD reason'; one past its date fails: delete the thing, give it a reader, or renew the date with a reason);
(3a) a name of ONE_PLACE (wilson) is defined in its owner file only, or its copy is dated in PENDING_COPIES;
(3) every name of ffcore.rules.PRIORS has a writer that resolves: a world name's `module.function` is defined in src/, a store name has a Param row written by production code or an entry in PENDING_WRITERS (same dated reason;
one written meanwhile, or past its date, fails); every numeric module-level constant of rules.py is named in its PRIORS assignment (measured) or is in RULES (a game rule): a new measured constant without a Prior fails."""
import ast
import re
import sys
from collections.abc import Mapping
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import frontiers  # noqa: E402
from ffcore.rules import Prior  # noqa: E402

ROOT = frontiers.ROOT
NOT_READERS = ("src/ffcore/records.py", "src/ffcore/store.py", "tools/peek.py", "tools/hygiene.py")
KIND_READS = {"runs": r"\bruns\(\)", "grade_cell": r"\bgrade_cells\("}
EXEMPT = {
    "place_dry": "2026-12-29 the raise experiment's rows; act.py reads its own file, nothing reads the store kind (sunset rule: Processes)",
    "ping": "2027-03-01 read by the website server (server/index.js), outside this repo",
    **dict.fromkeys(["sources", "cash", "cash_locked", "alerts", "plans", "sells", "targets"],
                    "2027-03-01 read by the phone page (website Fantasy.jsx), outside this repo"),
}
RULES = {"MATCH_LEN", "XI_SIZE", "DEBT_SHARE", "OFF_SE", "BLOCK_GAP", "SQUAD_MAX"}  # the game's own numbers and the gate's thresholds: nothing measures them; declared here, not in rules.py, which U7 does not own
PENDING_WRITERS = {
    ("offer", "exists"): "2026-12-29 the params writer of the offer existence (graded by grading.offer_grade) is parked (#168 U5b)",
    ("recourse", "reliability"): "2026-12-29 conduct.reliability does not exist yet (#165)",
}

ONE_PLACE = {"wilson": "src/ffcore/fitted.py", "WILSON_Z": "src/ffcore/fitted.py"}  # a procedure or constant defined in one file only (principle 3)
PENDING_COPIES = {
    "src/grading.py": "2026-12-29 grading.wilson and WILSON_Z are the temporary second copy of fitted's: #152 U10c deletes them and calls fitted.wilson",
}
OFFER_OWNERS = ("src/offers.py", "src/ffcore/rules.py")
RETIRED_OFFER_NAMES = {"OfferDistribution", "NO_OFFERS", "offer_ratio_distribution", "offer_percentile", "offer_price", "offers_at"}
OFFER_NAMES = {"SALE_ESTIMATE", "SALE_SD", "OFFER_EXISTS"} | RETIRED_OFFER_NAMES
OFFER_LITERALS = {0.997, 0.057, 0.93}
PENDING_READERS: dict[str, str] = {}


def prod_sources() -> dict[str, str]:
    """The production code (selftests blanked) of every .py under src/ and tools/ that is not in NOT_READERS."""
    return {str(f.relative_to(ROOT)): frontiers.prod(f.read_text()) for d in ("src", "tools") for f in sorted((ROOT / d).rglob("*.py"))
            if "__pycache__" not in f.parts and str(f.relative_to(ROOT)) not in NOT_READERS}


def exists_positions(code: dict[str, str]) -> dict[str, int]:
    """The position of the parameter named `exists` of each module-level function name of code, for the names every definition of which has it at that position (a name another
    function of code also defines without it is ambiguous and left out)."""
    found: dict[str, set[int | None]] = {}
    for text in code.values():
        for n in ast.parse(text).body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                names = [a.arg for a in n.args.posonlyargs + n.args.args]
                found.setdefault(n.name, set()).add(names.index("exists") if "exists" in names else None)
    return {name: next(iter(at)) for name, at in found.items() if len(at) == 1 and None not in at}  # type: ignore[misc]


def _one(node: ast.expr) -> bool:
    """Whether node is the literal 1.0 (or 1)."""
    return isinstance(node, ast.Constant) and not isinstance(node.value, bool) and node.value == 1.0


def offer_spellings(text: str, positions: dict[str, int] | None = None) -> list[str]:
    """What a source text spells of the offer model's own numbers: a name of rules.SALE_ESTIMATE, SALE_SD or OFFER_EXISTS, or a retired name of the old offer API (RETIRED_OFFER_NAMES; imported, read, defined or attribute), the literal 0.997, 0.057 or 0.93,
    or the literal 1.0 as the assumed existence (offers.ASSUMED): an `exists=1.0` argument, an `exists = 1.0` assignment, an `exists: float = 1.0` parameter default, or a positional 1.0
    where `positions` (function name -> index of its parameter named exists, exists_positions) says the callee's exists is. A positional 1.0 to a method, a lambda or a callee not
    named in `positions` is not seen. Docstrings are not read."""
    positions = positions or {}
    out: list[str] = []
    for n in ast.walk(ast.parse(text)):
        if isinstance(n, ast.Name) and n.id in OFFER_NAMES:
            out.append(n.id)
        elif isinstance(n, ast.Attribute) and n.attr in OFFER_NAMES:
            out.append(n.attr)
        elif isinstance(n, ast.alias) and n.name in OFFER_NAMES:
            out.append(n.name)
        elif isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name in RETIRED_OFFER_NAMES:
            out.append(n.name)
        elif isinstance(n, ast.Constant) and isinstance(n.value, float) and n.value in OFFER_LITERALS:
            out.append(repr(n.value))
        elif isinstance(n, ast.keyword) and n.arg == "exists" and _one(n.value):
            out.append("exists=1.0")
        elif isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value is not None and _one(n.value) \
                and any(isinstance(t, ast.Name) and t.id == "exists" for t in (n.targets if isinstance(n, ast.Assign) else [n.target])):
            out.append("exists = 1.0")
        elif isinstance(n, ast.arguments):
            params = n.posonlyargs + n.args
            defaults = dict(zip(params[len(params) - len(n.defaults):], n.defaults)) | {a: d for a, d in zip(n.kwonlyargs, n.kw_defaults) if d is not None}
            out += ["def exists=1.0" for a, d in defaults.items() if a.arg == "exists" and _one(d)]
        elif isinstance(n, ast.Call):
            callee = n.func.id if isinstance(n.func, ast.Name) else n.func.attr if isinstance(n.func, ast.Attribute) else ""
            at = positions.get(callee)
            if at is not None and at < len(n.args) and _one(n.args[at]):
                out.append("%s(.., 1.0)" % callee)
    return out


def offer_reader_problems(code: dict[str, str], owners: tuple[str, ...], pending: dict[str, str], today: date) -> list[str]:
    """The files of `code` outside `owners` that spell the offer model's numbers (offer_spellings) and are not pending, the pending files past their date or no longer spelling
    them, and the pending names that are no file: the model is the one place that says what an offer is. A file migrated to read offers.py is any not pending."""
    where = exists_positions(code)
    spells = {f: offer_spellings(t, where) for f, t in code.items() if f not in owners}
    out = ["%s spells %s" % (f, sorted(set(x))) for f, x in sorted(spells.items()) if x and f not in pending]
    out += ["%s is pending but spells nothing: remove it from PENDING_READERS" % f for f in sorted(pending) if f in spells and not spells[f]]
    out += ["%s is not a file" % f for f in sorted(pending) if f not in code]
    return out + ["%s: %s" % (f, d) for f, d in sorted(pending.items()) if f in due(pending, today)]


def doc_keys() -> list[str]:
    """The top-level keys of the document `board.board_of` returns (the first argument of its Board)."""
    tree = ast.parse((ROOT / "src/board.py").read_text())
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "board_of")
    last = [n.value.args[0] for n in ast.walk(fn) if isinstance(n, ast.Return) and isinstance(n.value, ast.Call) and n.value.args and isinstance(n.value.args[0], ast.Dict)][-1]
    assert isinstance(last, ast.Dict)
    return [str(k.value) for k in last.keys if isinstance(k, ast.Constant)]


def unread(kinds: list[str], keys: list[str], code: dict[str, str]) -> list[str]:
    """The kinds and the doc keys (as `kind X` / `key X`) that no file of code reads."""
    every = "\n".join(code.values())
    boardless = "\n".join(t for f, t in code.items() if f != "src/board.py")
    return ([f"kind {k}" for k in kinds if not re.search(KIND_READS.get(k, r'(?:(?:records|rows)\(\s*|run_records\([^,()]*,\s*)"%s"' % k), every)]
            + [f"key {k}" for k in keys if not re.search(r'[\w\])]\["%s"\]|\.get\("%s"' % (k, k), boardless)])


def due(exempt: dict[str, str], today: date) -> list[str]:
    """The exemptions whose date is not after today, or that carry no date and reason."""
    return [n for n, why in exempt.items() if not re.match(r"\d{4}-\d\d-\d\d \S", why) or date.fromisoformat(why[:10]) <= today]


def defined(code: dict[str, str]) -> set[str]:
    """The `module.function` of every function (sync or async) defined at any depth in code (path -> text), module being the path without `src/` and `.py`, dots for slashes (`ffcore.current.offer_ratios`) and, for a file directly under src/, its stem."""
    return {"%s.%s" % (".".join(Path(f).with_suffix("").parts[1:]), n.name) for f, t in code.items() for n in ast.walk(ast.parse(t)) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _name_of(node: ast.expr, consts: Mapping[str, tuple[str, str]]) -> tuple[str, str] | None:
    """The (component, term) a name argument spells: a literal pair of strings, or a constant of consts (a bare or attribute name, `rules.EXISTS`)."""
    if isinstance(node, ast.Tuple) and len(node.elts) == 2 and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in node.elts):
        return (str(node.elts[0].value), str(node.elts[1].value))  # type: ignore[attr-defined]
    key = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else None
    return consts.get(key) if key else None


def rules_names() -> dict[str, tuple[str, str]]:
    """The module-level constants of ffcore.rules that are a (component, term) pair of strings (EXISTS, RELIABILITY...)."""
    from ffcore import rules
    return {k: v for k, v in vars(rules).items() if k.isupper() and isinstance(v, tuple) and len(v) == 2 and all(isinstance(e, str) for e in v)}


def param_names(code: dict[str, str], consts: Mapping[str, tuple[str, str]] | None = None) -> set[tuple[str, str]]:
    """The (component, term) of every literal `Param(run, "component", "term", ...)` call of code and of every `measured_row(run, NAME, ...)` call (fitted.measured_row, the one
    writer of a measured row) whose NAME is a literal pair of strings or a constant of consts (rules_names by default). It proves a writer occurs in the code, not that it runs; a writer that builds the names
    from variables or another constructor is not seen: call measured_row with a literal or a rules constant, or extend this."""
    consts = rules_names() if consts is None else consts
    out: set[tuple[str, str]] = set()
    for t in code.values():
        for c in ast.walk(ast.parse(t)):
            if not isinstance(c, ast.Call):
                continue
            callee = c.func.id if isinstance(c.func, ast.Name) else c.func.attr if isinstance(c.func, ast.Attribute) else ""
            if callee == "Param" and isinstance(c.func, ast.Name) and len(c.args) > 2 and all(isinstance(a, ast.Constant) and isinstance(a.value, str) for a in c.args[1:3]):
                out.add((c.args[1].value, c.args[2].value))  # type: ignore[attr-defined]
            elif callee == "measured_row" and len(c.args) > 1 and (name := _name_of(c.args[1], consts)):
                out.add(name)
    return out


def stray_measured(code: dict[str, str], priors: Mapping[tuple[str, str], Prior], owner: str = "src/ffcore/fitted.py") -> list[str]:
    """The files of code other than owner that build a `Param(..., "measured", ...)` of a name of priors by hand (the kind as a literal second string after the value, or as `kind="measured"`):
    a measured row is made by fitted.measured_row only, so the reader and the writer agree on kind and rev."""
    out = []
    for f, t in code.items():
        if f == owner:
            continue
        for c in ast.walk(ast.parse(t)):
            if isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id == "Param" and len(c.args) > 2:
                kind = c.args[4] if len(c.args) > 4 else next((k.value for k in c.keywords if k.arg == "kind"), None)
                name = (c.args[1].value, c.args[2].value) if all(isinstance(a, ast.Constant) and isinstance(a.value, str) for a in c.args[1:3]) else None  # type: ignore[attr-defined]
                if name is not None and isinstance(kind, ast.Constant) and kind.value == "measured" and name in priors:
                    out.append("%s builds a measured row of %s.%s by hand: use fitted.measured_row" % (f, name[0], name[1]))
    return out


def copy_problems(code: dict[str, str], owners: Mapping[str, str], pending: dict[str, str], today: date) -> list[str]:
    """The files of code other than the owner of a name of owners (name -> file) that define it (a function at any depth or a module-level assignment) and are not in pending, the files of pending
    past their date or defining none, and those that are no file: a name defined in one file only, a copy being temporary and dated."""
    spells = {f: sorted(n for n in owners if f != owners[n] and n in _defs(t)) for f, t in code.items()}
    out = ["%s defines %s, owned by %s" % (f, got, owners[got[0]]) for f, got in sorted(spells.items()) if got and f not in pending]
    out += ["%s is pending but defines no copy: remove it from PENDING_COPIES" % f for f in sorted(pending) if f in spells and not spells[f]]
    out += ["%s is not a file" % f for f in sorted(pending) if f not in code]
    return out + ["%s: %s" % (f, d) for f, d in sorted(pending.items()) if f in due(pending, today)]


def _defs(text: str) -> set[str]:
    """The names of the functions (any depth) and of the module-level assignments of text."""
    tree = ast.parse(text)
    return ({n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
            | {t.id for n in tree.body for t in (n.targets if isinstance(n, ast.Assign) else [n.target] if isinstance(n, ast.AnnAssign) else []) if isinstance(t, ast.Name)})


def writer_problems(priors: Mapping[tuple[str, str], Prior], code: dict[str, str], pending: dict[tuple[str, str], str], today: date) -> list[str]:
    """What is wrong with the writers of priors (name -> Prior): a name with an empty writer; a world name whose `module.function` is not defined in code (a writer names its module by the trailing part of the dotted path); a store name that no Param row of code
    writes and that is not in pending; a name in pending that is written, is not a store name of priors, or whose date is not after today."""
    fns, written = defined(code), param_names(code)
    out = []
    for name, p in priors.items():
        label = "%s.%s" % name
        if not p.writer:
            out.append("%s has no writer" % label)
        elif p.source != "store" and not any(f == p.writer or f.endswith("." + p.writer) for f in fns):
            out.append("%s: writer %s is not defined" % (label, p.writer))
        elif p.source == "store" and name not in written and name not in pending:
            out.append("%s: no Param row is written and it is not pending" % label)
    for name, why in pending.items():
        label = "%s.%s" % name
        if name in written or name not in priors or priors[name].source != "store":
            out.append("%s: pending but written, or not a store name" % label)
        if due({label: why}, today):
            out.append("%s: pending past its date" % label)
    return out


def unclassified(rules_text: str, game_rules: set[str]) -> list[str]:
    """The module-level numeric constants of rules_text (Assign or AnnAssign of an int or float literal) that are neither named inside the `PRIORS = ...` assignment (a measured constant) nor in game_rules,
    and the names of game_rules that are not such constants or are named in PRIORS (a stale declaration)."""
    tree = ast.parse(rules_text)
    consts = {t.id: v for n in tree.body if isinstance(n, (ast.Assign, ast.AnnAssign)) and (v := n.value) is not None
              for t in (n.targets if isinstance(n, ast.Assign) else [n.target]) if isinstance(t, ast.Name)}
    numeric = {k for k, v in consts.items() if isinstance(v, ast.Constant) and type(v.value) in (int, float)}
    built = next((v for k, v in consts.items() if k == "PRIORS"), None)
    measured = {n.id for n in ast.walk(built) if isinstance(n, ast.Name)} & numeric if built else set()
    return sorted(numeric - measured - game_rules) + sorted(game_rules - (numeric - measured))


def processes(doc: str) -> dict[str, str]:
    """The rows of the Processes table of the notes: process name -> its review date (the fifth column)."""
    cells = (line.split("|")[1:-1] for line in doc.splitlines() if line.startswith("| `"))
    return {c[0].strip(" `"): c[4].strip() for c in cells if len(c) >= 6}


def _selftest() -> None:
    """Every unit file is a row, no review has passed, every kind and key is read or exempt, and the exempt are not due."""
    today = date.today()
    rows = processes((ROOT / "docs/notes/lfg.md").read_text())
    units = {p.stem for p in (ROOT / "tools/systemd").iterdir()}
    assert units <= rows.keys(), "a unit file with no row in the Processes table: %s" % sorted(units - rows.keys())
    assert all(re.fullmatch(r"\d{4}-\d\d-\d\d", d) and date.fromisoformat(d) > today for d in rows.values()), "a review date has passed: %s" % rows
    from ffcore.records import KINDS
    found = unread(list(KINDS), doc_keys(), prod_sources())
    assert sorted(f.split()[1] for f in found) == sorted(EXEMPT), "unread and not exempt, or exempt and now read: %s" % found
    assert not due(EXEMPT, today), "an exemption has come due: %s" % due(EXEMPT, today)
    assert due({"a": "2026-01-01 x", "b": "2999-01-01 x", "c": "no date"}, today) == ["a", "c"], "past and undated exemptions are due"
    code = {"src/a.py": 'store.records("seen")\nd["used"]', "src/board.py": 'doc["mine"]'}
    assert unread(["seen", "lost"], ["used", "mine"], code) == ["kind lost", "key mine"], "a reader is found, a board's own read does not count"
    assert unread(["seen", "lost"], [], {"src/a.py": 'store.run_records(r.run_id, "seen", b"x")'}) == ["kind lost"], "a per-run reader counts"
    from ffcore import fitted, rules
    store_names = {n for n, p in rules.PRIORS.items() if p.source == "store"}
    assert all(p.writer for p in rules.PRIORS.values()) and store_names, "every name has a writer"
    assert set(fitted.fitted_before((), (), "2000-01-01T0000Z")) == store_names, "the names read from the store are the store names of PRIORS"
    code = prod_sources()
    assert not writer_problems(rules.PRIORS, code, PENDING_WRITERS, today), writer_problems(rules.PRIORS, code, PENDING_WRITERS, today)
    assert not stray_measured(code, rules.PRIORS), stray_measured(code, rules.PRIORS)
    assert not copy_problems(code, ONE_PLACE, PENDING_COPIES, today), copy_problems(code, ONE_PLACE, PENDING_COPIES, today)
    assert not unclassified((ROOT / "src/ffcore/rules.py").read_text(), RULES), unclassified((ROOT / "src/ffcore/rules.py").read_text(), RULES)
    mk = lambda writer, source="store": Prior(1.0, 0.1, 0.0, 2.0, 1, 1.0, 1, False, writer, "streaming", source)  # noqa: E731
    wrote = {"src/m.py": 'def f():\n    return Param(1, "a", "x", 0.5, "measured", 3)\n'}
    none = {"src/m.py": "def f():\n    pass\n"}
    x, later, late = {("a", "x"): mk("m.f")}, {("a", "x"): "2999-01-01 later"}, {("a", "x"): "2026-01-01 late"}
    assert not writer_problems(x, wrote, {}, today), "a written store name passes"
    seen = {"src/m.py": 'def f(run, r):\n    return [fitted.measured_row(run, ("a", "x"), 1.0, 0.1, 3), measured_row(run, rules.EXISTS, 1, 0, 1), measured_row(run, NAME, 1, 0, 1), measured_row(run, name, 1, 0, 1), Param(run, "b", "y", 1, "constant", 1)]\n'}
    assert param_names(seen, {"EXISTS": ("o", "e"), "NAME": ("n", "m")}) == {("a", "x"), ("o", "e"), ("n", "m"), ("b", "y")}, "measured_row sees a literal pair and a rules constant, not a variable"
    assert ("offer", "exists") in rules_names().values() and all(isinstance(k, str) for k in rules_names()), "rules_names reads the Name constants of rules"
    hand = {"src/m.py": 'Param(1, "a", "x", 0.5, "measured", 3)\nParam(1, "a", "y", 0.5, "measured", 3)\nParam(1, "a", "x", 0.5, kind="measured", n=3)\nParam(1, "a", "x", 0.5, "constant", 3)\n',
            "src/ffcore/fitted.py": 'Param(1, "a", "x", 0.5, "measured", 3)\n'}
    assert len(stray_measured(hand, x)) == 2, "a hand-built measured row of a PRIORS name fails, other kinds, other names and the owner do not"
    twin, own = {"src/a.py": "def wilson(h, n): pass\nZ = 1\n", "src/b.py": "class C:\n    def wilson(self): pass\n", "src/own.py": "WILSON_Z = 1.96\ndef wilson(): pass\n", "src/c.py": "x = 1\n"}, {"wilson": "src/own.py", "WILSON_Z": "src/own.py"}
    assert len(copy_problems(twin, own, {}, today)) == 2, "a second definition fails, the owner and a file that defines none do not"
    assert not copy_problems(twin, own, {"src/a.py": "2999-01-01 later", "src/b.py": "2999-01-01 later"}, today), "a dated copy passes"
    assert len(copy_problems(twin, own, {"src/a.py": "2026-01-01 late", "src/b.py": "2999-01-01 later"}, today)) == 1, "a copy past its date fails"
    assert len(copy_problems(twin, own, {"src/a.py": "2999-01-01 later", "src/b.py": "2999-01-01 later", "src/c.py": "2999-01-01 later"}, today)) == 1, "a pending file with no copy fails"
    assert len(writer_problems(x, none, {}, today)) == 1, "a store name nothing writes fails"
    assert not writer_problems(x, none, later, today), "a pending name passes"
    assert len(writer_problems(x, wrote, later, today)) == 1, "a pending name that is written fails"
    assert len(writer_problems(x, none, late, today)) == 1, "a pending name past its date fails"
    assert len(writer_problems(x, none, {**later, ("b", "y"): "2999-01-01 later"}, today)) == 1, "a pending name that is not a name fails"
    assert not writer_problems({("a", "w"): mk("m.f", "world")}, none, {}, today), "a world name whose writer is defined passes"
    assert len(writer_problems({("a", "w"): mk("m.g", "world")}, none, {}, today)) == 1, "a dangling world writer fails"
    assert len(writer_problems({("a", "w"): mk("")}, none, {}, today)) == 1, "an empty writer fails"
    text = "A = 0.5\nB: int = 2\nC = 'x'\nPRIORS = priors([(('a', 'x'), Prior(A, 0.1))])\n"
    assert unclassified(text, {"B"}) == [], "a measured constant and a declared rule pass, a string is no constant"
    assert unclassified(text, set()) == ["B"], "a numeric constant that is neither measured nor declared fails"
    assert unclassified(text + "D = 1.0\n", {"B"}) == ["D"], "a new measured-looking constant with no Prior fails, whatever its value"
    assert unclassified(text, {"B", "A", "Z"}) == ["A", "Z"], "a declaration of a measured or missing constant is stale"
    assert not offer_reader_problems(code, OFFER_OWNERS, PENDING_READERS, today), offer_reader_problems(code, OFFER_OWNERS, PENDING_READERS, today)
    assert all(not offer_spellings(code[f]) for f in ("src/worth.py", "src/hurdle.py")), "worth and hurdle read the model"
    assert sorted(offer_spellings("from ffcore.rules import SALE_SD\nx = rules.OFFER_EXISTS + 0.997\ny = 0.057\nz = 0.93\n")) == ["0.057", "0.93", "0.997", "OFFER_EXISTS", "SALE_SD"], "names, attributes, literals"
    assert sorted(offer_spellings("import worth\nworth.NO_OFFERS\ndef offer_price(): pass\nclass OfferDistribution: pass\nfrom worth import offers_at\n")) == ["NO_OFFERS", "OfferDistribution", "offer_price", "offers_at"], "a retired name is a spelling wherever it appears"
    assert offer_spellings("f(x, exists=1.0)\ng(exists=offers.ASSUMED)\nh(exists=0.5)\n") == ["exists=1.0"], "a literal assumed existence is a spelling, a named or other one is not"
    spelt = offer_spellings("def f(a, exists: float = 1.0): pass\ndef g(*, exists=1.0): pass\nexists = 1.0\nk(2, 1.0)\nw.k(2, 1.0)\nk(1.0, 2)\nk(2, 0.5)\nk(2, A)\ndef m(exists=A, b=1.0): pass\n", {"k": 1})
    assert sorted(spelt) == ["def exists=1.0", "def exists=1.0", "exists = 1.0", "k(.., 1.0)", "k(.., 1.0)"], spelt
    assert exists_positions({"a": "def f(x, exists=2): pass\nclass C:\n    def g(self, exists): pass\n"}) == {"f": 1}, "module-level functions only"
    assert exists_positions({"a": "def f(x, exists): pass\n", "b": "def f(x, y): pass\ndef g(exists): pass\n", "c": "def g(exists): pass\n"}) == {"g": 0}, "an ambiguous name is left out"
    assert offer_spellings('def f():\n    """0.997 SALE_SD"""\n    return 0.5\n') == [], "a docstring and other numbers are not spellings"
    bad, ok = {"src/a.py": "x = 0.997\n", "src/offers.py": "x = 0.997\n"}, {"src/a.py": "x = 1\n"}
    soon_, late_ = {"src/a.py": "2999-01-01 later"}, {"src/a.py": "2026-01-01 late"}
    assert len(offer_reader_problems(bad, OFFER_OWNERS, {}, today)) == 1, "a file spelling it fails, an owner does not"
    assert not offer_reader_problems(bad, OFFER_OWNERS, soon_, today), "a pending file passes"
    assert len(offer_reader_problems(bad, OFFER_OWNERS, late_, today)) == 1, "a pending file past its date fails"
    assert len(offer_reader_problems(ok, OFFER_OWNERS, soon_, today)) == 1, "a pending file that is clean fails"
    assert len(offer_reader_problems(ok, OFFER_OWNERS, {"src/b.py": "2999-01-01 later"}, today)) == 1, "a pending name that is no file fails"
    print("hygiene selftest ok")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
