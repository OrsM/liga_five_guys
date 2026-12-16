"""The observations (ingest) read from the parse cache: Paths.cache (parsed.jsonl: a document's rows by content key) and
Paths.snaps (snapindex.json: which document each page had at each snapshot stamp), typed by tidy.cell and deduped as
the tables dedupe on insert (observations.keeper).

read(paths, names, until) gives an Observations of the rows of each page's documents at each snapshot stamp; a
page whose document is not in the cache has no rows. A document is typed once, each distinct raw value of a column
once. Selectors: Paths, paths_in, typed_file.

The typed cache (TYPED beside the parse cache) is what read(paths) of every table gave, as plain tuples in the order
of ob.of: a derived file, written only by parse() and never trusted unless its key (what the rows are a function of,
see key_of) is the key of the inputs read now and each table's bytes match their digest; anything else, and every read
bounded by until, is the one construction, from the parse cache."""
from __future__ import annotations

import ast
import contextlib
import functools
import gc
import hashlib
import importlib.util
import io
import itertools
import json
import marshal
import os
import sys
import tempfile
import time
import traceback
import types
import typing
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from ffcore import observations as ob
from ffcore.laliga_api import ROW_TABLE
from ffcore.tidy import cell
import ingest
from ingest import fingerprint
from sources import source, source_for


class Paths(NamedTuple):
    cache: Path
    snaps: Path


def paths_in(home: Path | None = None) -> Paths:
    """The parse cache and the snapshot index in home (ingest.TIDY when None)."""
    where = ingest.TIDY if home is None else home
    return Paths(where / ingest._CACHE, where / ingest._INDEX)  # noqa: SLF001 -- the file names are ingest's, not repeated here


TYPED = "typed.marshal"


def typed_file(paths: Paths) -> Path:
    """The typed cache of paths, beside its parse cache."""
    return paths.cache.with_name(TYPED)


class Doc(NamedTuple):
    page: str
    key: str


def _text(value: Any) -> str:
    return value if isinstance(value, str) else str(value or "")


def _real(value: Any) -> float | None:
    return None if value is None else float(value)


def _whole(value: Any) -> int | None:
    return None if value is None else int(value)


def _coercion(hint: Any) -> Callable[[Any], Any]:
    """How a column of the type hint is stored: text never None, a number as its declared type."""
    kinds = [a for a in typing.get_args(hint) if a is not type(None)] or [hint]
    return {str: _text, float: _real, int: _whole}[kinds[0]]


class Column(dict[Any, Any]):
    """The stored value of each raw value of one column, found once (a str or None raw value is remembered; every str
    result is the pooled object of ob.POOL)."""

    def __init__(self, store: Callable[[Any], Any]) -> None:
        super().__init__()
        self.store = store

    def convert(self, raw: Any) -> Any:
        got = self.store(raw)
        return ob.POOL.setdefault(got, got) if type(got) is str else got

    def __missing__(self, raw: Any) -> Any:
        got = self.convert(raw)
        if raw is None or type(raw) is str:
            self[raw] = got
        return got

    def of(self, raws: Iterable[Any]) -> list[Any]:
        """The stored values of raws, in order."""
        held = list(raws)
        try:
            return list(map(self.__getitem__, held))
        except TypeError:
            return list(map(self.convert, held))


@functools.cache
def _column(to: Callable[[Any], Any], coerce: Callable[[Any], Any]) -> Column:
    return Column(lambda raw: coerce(to(raw)))


@functools.cache
def column(table: str, name: str) -> Column:
    """The Column of table's column name, as tidy.cell and the table's declared type store it; columns stored alike
    share one."""
    coerce = _coercion(typing.get_type_hints(ob.TABLES[table].row)[name])
    return _column(cell(table, name), coerce)


def stored(table: str, rows: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    """The columns of rows (a document's, as parse emitted them) after observed_at, exactly as the table of ob.TABLES
    keeps them: text stripped, numbers typed (tidy.NUMBERS), a missing text column empty, a missing number None."""
    names = ob.TABLES[table].row._fields[1:]
    return list(zip(*(column(table, n).of(map(dict.get, rows, itertools.repeat(n))) for n in names)))


def documents(snaps_file: Path, until: str | None) -> Iterator[tuple[str, list[Doc]]]:
    """Each snapshot stamp (at most until) in order, with the documents its pages had, in the order parse routes them
    (pages sorted); a page no source reads is left out."""
    snaps = json.loads(snaps_file.read_text(encoding="utf-8"))["snaps"]
    prints: dict[str, str | None] = {}
    docs: dict[tuple[str, str], Doc] = {}

    def print_of(page: str) -> str | None:
        if page not in prints:
            prints[page] = fingerprint(source(page).parse) if source_for(page) else None
        return prints[page]

    def doc_of(page: str, ck: str, fp: str) -> Doc:
        return docs.setdefault((page, ck), Doc(page, "%s:%s" % (ck, fp)))
    for stamp in sorted(snaps):
        if until is not None and stamp > until:
            return
        pages = snaps[stamp]["pages"]
        yield stamp, [doc_of(page, ck, fp)
                      for page, (ck, _origin) in sorted(pages.items()) if (fp := print_of(page))]


def routed(doc: Doc, rows: list[dict[str, Any]], names: Iterable[str]) -> dict[str, ob.Part]:
    """A document's rows per table of names: each row goes to its own table (laliga_api.ROW_TABLE) or its page's."""
    home = source(doc.page).table
    parts: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if any(map(dict.get, rows, itertools.repeat(ROW_TABLE))):
        for r in rows:
            parts[r.get(ROW_TABLE) or home].append(r)
    else:
        parts[home] = rows
    return {t: ob.part(t, stored(t, parts[t])) for t in names if t in parts}


def contents(cache: Path, docs: Mapping[str, Doc], names: Iterable[str]) -> dict[str, dict[str, ob.Part]]:
    """The routed rows of each wanted document key of docs in cache (the last record of a key wins)."""
    wanted = list(names)
    out: dict[str, dict[str, ob.Part]] = {}
    with cache.open(encoding="utf-8") as fh:
        for line in fh:
            key = line[7:line.find('"', 7)]
            if key in docs:
                out[key] = routed(docs[key], json.loads(line)["r"], wanted)
    return out


@contextlib.contextmanager
def _steady() -> Iterator[None]:
    """The cyclic collector paused (it only finds cycles, and the rows read are all kept), as it was after."""
    was = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if was:
            gc.enable()


def read(paths: Paths, names: Iterable[str] = tuple(ob.TABLES), until: str | None = None) -> ob.Observations:
    """The named tables from paths: rows of the snapshots at most until (all when None), deduped as the tables
    dedupe on insert (the whole of a stamp's rows of a table at once), in the order of ob.of: the Observations are
    the same whatever order the documents hold their rows in. From the typed cache when it is valid for paths and
    until is None, else from the parse cache; equal Observations either way (restored strings are not the pooled objects of
    ob.POOL: that saves memory only)."""
    with _steady():
        wanted = list(names)
        walk = list(documents(paths.snaps, until))
        got = _restored(paths, wanted, key_of(paths, walk)) if until is None and set(wanted) <= set(ob.TABLES) else None
        return _built(paths, wanted, walk) if got is None else got


def _built(paths: Paths, wanted: list[str], walk: list[tuple[str, list[Doc]]]) -> ob.Observations:
    """The named tables made from the parse cache over walk (the documents of paths.snaps)."""
    made = contents(paths.cache, {d.key: d for _stamp, ds in walk for d in ds}, wanted)
    keeps = {t: ob.keeper(t) for t in wanted}
    shapes = {t: itertools.repeat(ob.TABLES[t].row) for t in wanted}
    got: dict[str, list[Any]] = {t: [] for t in wanted}
    ends: dict[int, list[str]] = defaultdict(list)
    for key, last in {d.key: i for i, (_stamp, ds) in enumerate(walk) for d in ds}.items():
        ends[last].append(key)
    for i, (stamp, ds) in enumerate(walk):
        at = ob.POOL.setdefault(stamp, stamp)
        head = (at,)
        held: dict[str, list[ob.Part]] = defaultdict(list)
        for d in ds:
            for t, p in made.get(d.key, {}).items():
                held[t].append(p)
        for t, parts in held.items():
            got[t].extend(map(tuple.__new__, shapes[t], map(head.__add__, keeps[t](ob.merged(parts)))))
        for key in ends[i]:
            made.pop(key, None)
    return ob.of(got)


@functools.cache
def _modules() -> tuple[Path, ...]:
    """The source files of the project modules this one imports, directly or not (every import statement of a file counts,
    a lazy one too): the code the rows are a function of, as far as the parsers' own fingerprints do not cover it."""
    root = Path(str(ingest.__file__)).parent
    found: dict[str, Path] = {}
    todo = [__name__ if __name__ != "__main__" else "ffcore.parsed"]
    while todo:
        name = todo.pop()
        try:
            spec = importlib.util.find_spec(name)
        except (ImportError, ValueError, AttributeError):
            continue
        if name in found or spec is None or not spec.origin or not Path(spec.origin).is_relative_to(root):
            continue
        found[name] = Path(spec.origin)
        for node in ast.walk(ast.parse(found[name].read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                todo.extend(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                todo.extend([node.module, *("%s.%s" % (node.module, a.name) for a in node.names)])
    return tuple(sorted(found.values()))


@functools.cache
def _code() -> str:
    """The digest of the source of _modules()."""
    h = hashlib.blake2b(digest_size=16)
    for path in _modules():
        h.update(path.name.encode() + path.read_bytes())
    return h.hexdigest()


def key_of(paths: Paths, walk: list[tuple[str, list[Doc]]]) -> str:
    """What the rows of read(paths) are a function of: the code (_code, the interpreter and marshal format), the tables,
    which documents (page and key, the parser's fingerprint included) each snapshot stamp has, and every byte of the
    parse cache. Equal keys, equal Observations."""
    h = hashlib.blake2b(digest_size=16)
    h.update(repr((sys.version_info[:3], marshal.version, _code(), tuple(ob.TABLES))).encode())
    h.update(repr(walk).encode())
    with paths.cache.open("rb") as fh:
        h.update(hashlib.file_digest(fh, "blake2b").digest())
    return h.hexdigest()


def _digest(body: bytes | memoryview) -> str:
    return hashlib.blake2b(body, digest_size=16).hexdigest()


def _verified(file: Path, key: str, names: Iterable[str]) -> dict[str, memoryview] | None:
    """The bytes of each of the named tables of the typed cache file when it is whole, made for key, and each of those
    tables matches its digest; None for a file missing, damaged, of another key or without one of them. A digest guards
    against damage, not against a writer of the data directory, who could also write the parse cache."""
    wanted = set(names)
    try:
        raw = file.read_bytes()
        end = raw.index(b"\n")
        meta = json.loads(raw[:end])
        body = memoryview(raw)[end + 1:]
        if meta["key"] != key or len(body) != sum(size for _name, size, _sum in meta["tables"]):
            return None
        out: dict[str, memoryview] = {}
        at = 0
        for name, size, digest in meta["tables"]:
            if name in wanted:
                out[name] = body[at:at + size]
                if _digest(out[name]) != digest:
                    return None
            at += size
        return out if wanted <= set(out) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _restored(paths: Paths, wanted: list[str], key: str) -> ob.Observations | None:
    """The Observations of the wanted tables from the typed cache of paths, None unless it is valid for key."""
    held = _verified(typed_file(paths), key, wanted)
    if held is None:
        return None
    tables: dict[str, ob.Table] = {}
    try:
        for name in wanted:
            rows = marshal.loads(held[name])
            if type(rows) is not list:
                return None
            tables[name] = ob.tabled(map(tuple.__new__, itertools.repeat(ob.TABLES[name].row), rows))
    except (ValueError, EOFError, TypeError):
        return None
    return ob.Observations(tables)


def _written(file: Path, key: str, obs: ob.Observations) -> None:
    """The typed cache of obs (every table) for key, in file, atomically: a temp file beside it, flushed to disk, then
    renamed over it; a reader sees the old file or the whole new one."""
    blobs = [(name, marshal.dumps(list(map(tuple, ob.rows_of(obs, name))))) for name in ob.TABLES]
    meta = {"key": key, "tables": [[name, len(blob), _digest(blob)] for name, blob in blobs]}
    fd, tmp = tempfile.mkstemp(dir=file.parent, prefix=file.name + ".", suffix=".tmp")
    try:
        os.fchmod(fd, 0o644)
        with os.fdopen(fd, "wb") as fh:
            fh.write(json.dumps(meta).encode() + b"\n")
            for _name, blob in blobs:
                fh.write(blob)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, file)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    dirfd = os.open(file.parent, os.O_RDONLY)
    try:
        os.fsync(dirfd)
    finally:
        os.close(dirfd)


def refresh(paths: Paths) -> bool:
    """The typed cache of paths valid for the inputs now: left alone when it is, else made from the parse cache by the
    one construction (_built) and written, unless the inputs moved meanwhile (the next refresh does it). Whether it was
    written. Temp files of a writer that died, an hour old, are removed."""
    file = typed_file(paths)
    with _steady():
        walk = list(documents(paths.snaps, None))
        key = key_of(paths, walk)
        if _verified(file, key, ob.TABLES) is not None:
            return False
        obs = _built(paths, list(ob.TABLES), walk)
        if key_of(paths, list(documents(paths.snaps, None))) != key:
            return False
        _written(file, key, obs)
    for old in file.parent.glob(file.name + ".*.tmp"):
        with contextlib.suppress(OSError):
            if time.time() - old.stat().st_mtime > 3600:
                old.unlink()
    return True


def parse() -> dict[str, int]:
    """The parse stage: ingest.parse (the parse cache up to the snapshots; its counts are returned), then the typed
    cache valid for it. A typed cache that cannot be written is no failure: reads take the parse cache."""
    counts = ingest.parse()
    try:
        refresh(paths_in())
    except Exception:
        traceback.print_exc()
        print("  warn: typed cache not refreshed; reads take the parse cache")
    return counts


def _selftest() -> None:
    """The typed cache: whatever the documents (random pages, duplicate and changed rows, a document reused by many
    stamps), read from it is read from the parse cache, whole or any tables of it, and a valid file is what is read; a file
    of another key (one byte of the parse cache, the snapshot index, the code), damaged, cut short, of another version
    or missing is never trusted (the parse cache is read) and refresh makes it again; reads bounded by until never use
    it; a write is atomic (a failed one leaves the old file whole), a refresh that sees the inputs move writes nothing,
    and readers racing writers see the Observations or the parse cache's, nothing else."""
    import random
    import threading
    from unittest import mock

    def make(home: Path, rng: random.Random) -> Paths:
        paths = paths_in(home)
        stamps = ["2026-11-%02dT%04dZ" % (rng.randint(1, 28), rng.randint(0, 2359)) for _ in range(rng.randint(1, 6))]
        docs: dict[str, list[dict[str, str]]] = {}
        snaps: dict[str, dict[str, Any]] = {}
        for at in sorted(set(stamps)):
            pages = {}
            for page, make_row in (("market", lambda: {"source": rng.choice("ab"), "ff_id": rng.choice("xyz"), "value": rng.choice(
                    ["", "5", " 7.5 ", "1.5"]), "position": rng.choice(["DEL", ""]), "club": "RMA", "name": rng.choice([" N ", "M"])}),
                                   ("points", lambda: {"source": "ff", "season": "2627", "ff_id": rng.choice("xyz"), "points": rng.choice(
                                       ["", "3", "4"]), "games": rng.choice(["", "1"]), "avg": ""})):
                ck = "%s%d" % (page, rng.randint(0, 3))
                docs.setdefault("%s:%s" % (ck, fingerprint(source(page).parse)),
                                [make_row() for _ in range(rng.randint(0, 6))])
                if rng.random() < 0.9:
                    pages[page] = [ck, at]
            snaps[at] = {"size": 0, "pages": pages}
        paths.cache.write_text("".join(json.dumps({"k": k, "r": r}) + "\n" for k, r in docs.items()), encoding="utf-8")
        paths.snaps.write_text(json.dumps({"snaps": snaps}), encoding="utf-8")
        return paths

    def plain(paths: Paths, names: list[str] | None = None) -> ob.Observations:
        with mock.patch.object(sys.modules[__name__], "_restored", lambda *a, **k: None):
            return read(paths, ob.TABLES if names is None else names)

    def shaped(obs: ob.Observations) -> dict[str, tuple[Any, ...]]:
        return {n: (t.rows, t.stamps, [(type(r), tuple(map(type, r))) for r in t.rows]) for n, t in obs.tables.items()}

    rng = random.Random(5)
    with tempfile.TemporaryDirectory() as tmp:
        for trial in range(25):
            home = Path(tmp) / str(trial)
            home.mkdir()
            paths = make(home, rng)
            want = plain(paths)
            assert not typed_file(paths).exists() and refresh(paths) and not refresh(paths), "made once, then left alone"
            assert read(paths) == want and read(paths).tables == want.tables
            for names in (["market"], ["points", "market"], ["matches"], []):
                assert read(paths, names) == plain(paths, names), names
            assert shaped(read(paths)) == shaped(want), "the same rows of the same classes and column types, the same stamps"

        paths = make(Path(tmp), rng)
        want = plain(paths)
        refresh(paths)
        file = typed_file(paths)
        good = file.read_bytes()
        poisoned = ob.of({"market": [ob.Market("2026-01-01T0000Z", "z", 1.0, "zz", "DEL", "RMA")]})

        def trusted() -> bool:
            return read(paths, ["market"]).tables["market"].rows[:1] == poisoned.tables["market"].rows
        file.unlink()
        _written(file, key_of(paths, list(documents(paths.snaps, None))), ob.Observations({**want.tables, **poisoned.tables}))
        assert trusted(), "a valid file is what is read"
        assert read(paths, ["market"], until="9999") == plain(paths, ["market"]) != poisoned, "until does not read the typed cache"
        walk = list(documents(paths.snaps, None))
        base = key_of(paths, walk)
        raw = paths.cache.read_bytes()
        paths.cache.write_bytes(raw + b'{"k": "unused:0", "r": []}\n')
        assert key_of(paths, walk) != base and not trusted(), "one byte of the parse cache is another key"
        paths.cache.write_bytes(raw)
        assert key_of(paths, walk) == base and trusted()
        with mock.patch.object(sys.modules[__name__], "_code", lambda: "another"):
            assert not trusted(), "a file of other code is not trusted"
        for owner, name, other in ((sys.modules[__name__], "_code", lambda: "another"), (marshal, "version", 99),
                                   (sys, "version_info", (3, 0, 0, "final", 0)), (ob, "TABLES", dict(list(ob.TABLES.items())[1:]))):
            with mock.patch.object(owner, name, other):
                assert key_of(paths, walk) != base, "%s is in the key" % name
        here = Path(str(ingest.__file__)).parent
        homes = [v if isinstance(v, types.ModuleType) else sys.modules.get(getattr(v, "__module__", "")) for v in globals().values()]
        imported = {Path(str(m.__file__)) for m in homes if m is not None and Path(str(getattr(m, "__file__", "/"))).is_relative_to(here)}
        assert imported >= {here / "ffcore" / "observations.py", here / "ingest.py", here / "sources.py"}
        assert imported - {Path(str(sys.modules[__name__].__file__))} <= set(_modules()) and {
            here / "ffcore" / n for n in ("source.py", "futbolfantasy.py", "laliga_api.py", "tidy.py", "parse.py")} <= set(_modules()), \
            "every project module this one takes a name from, and what they import, is hashed into the code digest"
        assert not {m.stem for m in _modules()} & {"run", "runstatus", "act", "bidlimit", "bidcall"}, \
            "no module of the run layer is hashed into the code digest: editing one leaves the parse cache key alone"
        assert key_of(paths, walk[:-1]) != base and key_of(paths, [(walk[0][0], [])] + walk[1:]) != base, "the documents are in the key"
        start = good.index(b"\n") + 1
        ends = list(itertools.accumulate(size for _name, size, _sum in json.loads(good[:start])["tables"]))
        flips = [bytes(b ^ 1 if i == start + end - 2 else b for i, b in enumerate(good)) for end in ends]
        for damaged in (good[:-5], good[:40], b"", b"garbage", good[:start] + good[start:][::-1], *flips,
                        good.replace(b'"key": "', b'"key": "0', 1)):
            file.write_bytes(damaged)
            assert read(paths) == plain(paths) == want and not trusted(), "damaged: the parse cache is read"
            assert refresh(paths) and read(paths) == want, "damaged: refresh makes it again"
        file.unlink()
        assert read(paths) == want, "missing: the parse cache is read"

        file.write_bytes(good)
        try:
            with mock.patch("os.replace", side_effect=OSError("disk")):
                _written(file, "other", want)
        except OSError:
            pass
        else:
            raise AssertionError("a failed rename is raised")
        assert file.read_bytes() == good and not list(file.parent.glob(file.name + ".*.tmp")), "a failed write leaves the old file"
        file.unlink()
        def built_while_moving(*_a: Any) -> ob.Observations:
            with paths.cache.open("a", encoding="utf-8") as fh:
                fh.write("\n")
            return want
        with mock.patch.object(sys.modules[__name__], "_built", built_while_moving):
            assert not refresh(paths) and not file.exists(), "inputs moved during the build: nothing written"
        paths.cache.write_bytes(raw)
        stale = file.parent / (file.name + ".1.tmp")
        stale.write_bytes(b"x")
        os.utime(stale, (0, 0))
        fresh = file.parent / (file.name + ".2.tmp")
        fresh.write_bytes(b"x")
        assert refresh(paths) and not stale.exists() and fresh.exists(), "an old temp file is removed, a young one is not"
        fresh.unlink()

        stop = threading.Event()
        errors: list[str] = []
        now = key_of(paths, list(documents(paths.snaps, None)))
        _written(file, now, want)

        def writer() -> None:
            try:
                while not stop.is_set():
                    _written(file, now, want)
            except Exception as e:
                errors.append("writer: %r" % e)

        def reader() -> None:
            for _ in range(15):
                if read(paths) != want:
                    errors.append("a read differs")
                if _verified(file, now, ob.TABLES) is None:
                    errors.append("the file seen was not whole")
        threads = [threading.Thread(target=writer) for _ in range(2)]
        for t in threads:
            t.start()
        reader()
        stop.set()
        for t in threads:
            t.join()
        assert not errors, "racing two writers, every file seen is whole and every read is the Observations"
        with mock.patch.object(sys.modules[__name__], "refresh", side_effect=OSError("disk")), \
                mock.patch.object(ingest, "parse", return_value={"rows": 1}), \
                contextlib.redirect_stderr(io.StringIO()):
            assert parse() == {"rows": 1}, "a typed cache that cannot be written is no failure of the parse stage"
    print("ffcore.parsed self-test OK")


if __name__ == "__main__":
    _selftest()
