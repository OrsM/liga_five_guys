from __future__ import annotations

import collections
import csv
from collections.abc import Iterable, Iterator
import functools
import hashlib
import io
import itertools
import json
import lzma
import os
import random
import sys
import tarfile
import time
import types
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse


from ffcore.auth import API_BASE, TokenStore
from ffcore.tidy import TIDY, csv_string, root
from ffcore.futbolfantasy import MATCH_KEY_RE
from sources import source, source_for, sources

from ffcore.parse import Row, snapshot_stamp
from ffcore.parse import stamp as to_stamp
from ffcore.source import Source
from ffcore.store import Store, number, table

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # core/ sits beside src/
from core.state import NUMBERS, TABLES  # noqa: E402

__all__ = ["snapshots", "state", "due", "fetch", "parse"]

RAW = root() / "raw"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "es-ES,es;q=0.9,en;q=0.5",
}

DELAY = (1.0, 2.0)


def _by_host(srcs: Iterable[Source]) -> list[Source]:
    lanes: dict[str, list[Source]] = {}
    for s in srcs:
        lanes.setdefault(urlparse(s.url).netloc, []).append(s)
    return [s for row in itertools.zip_longest(*lanes.values())
            for s in row if s is not None]
TIMEOUT = 30.0

MANIFEST = "MANIFEST.csv"
MANIFEST_FIELDS = ["page", "sig", "stored", "seen"]


def _stamp_of(path: Path) -> str:
    return path.name.removeprefix("dt=").removesuffix(".tar.xz")


def snapshots() -> list[Path]:
    return sorted(RAW.glob("dt=*.tar.xz"), key=_stamp_of)


def latest_stamp() -> str | None:
    """The stamp (2026-11-27T2135Z) of the newest raw snapshot, the last look or fetch, or None."""
    got = snapshots()
    return _stamp_of(got[-1]) if got else None


def _read(path: Path, only: set[str] | None = None) -> dict[str, str]:
    want = None if only is None else set(only) | {MANIFEST}
    with tarfile.open(path, "r:xz") as tf:
        return {m.name: f.read().decode("utf-8", "replace")
                for m in tf.getmembers()
                if (want is None or m.name in want) and (f := tf.extractfile(m))}


def _write(path: Path, members: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with lzma.open(tmp, "wb", preset=3) as xz:
        with tarfile.open(fileobj=xz, mode="w", format=tarfile.USTAR_FORMAT) as tf:
            for name in sorted(members):
                blob = members[name].encode("utf-8")
                info = tarfile.TarInfo(name)
                info.size = len(blob)
                info.mtime = 0
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                tf.addfile(info, io.BytesIO(blob))
    tmp.replace(path)


def _manifest(members: dict[str, str]) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(members.get(MANIFEST, ""))))


def state() -> dict[str, dict[str, str]]:
    snaps = snapshots()
    if not snaps:
        return {}
    return {r["page"]: r for r in _manifest(_read(snaps[-1]))}


TWICE_DAILY_HOURS = 6.0


def page_sig(src: Source, text: str) -> str | None:
    try:
        rows = src.parse(text, "", src.key)
    except Exception:
        rows = []
    if not rows:
        return None
    return hashlib.sha1("\n".join(sorted(json.dumps(r, sort_keys=True,
                                                     default=str)
                                          for r in rows)).encode("utf-8")
                        ).hexdigest()[:16]


def due(src: Source, prev: dict[str, dict[str, str]], now: str) -> bool:

    if src.cadence == "once":
        return src.key not in prev
    seen = prev.get(src.key, {}).get("seen", "")
    if src.cadence == "twice_daily":
        a, b = snapshot_stamp(seen), snapshot_stamp(now)
        gap = None if a is None or b is None else (b - a).total_seconds() / 3600.0
        return gap is None or gap >= TWICE_DAILY_HOURS
    if src.cadence != "daily":
        return True
    return not (seen[:10] == now[:10])


def carry_matches(rows: list[dict[str, str]], prev: dict[str, dict[str, str]]
                  ) -> list[dict[str, str]]:
    have = {r["page"] for r in rows}
    return rows + [dict(r) for page, r in prev.items()
                   if MATCH_KEY_RE.match(page) and page not in have]


def requested(src: Source, prev: dict[str, dict[str, str]], now: str,
              look: bool = False) -> bool:
    """Whether fetch asks for this source now: it is due and, at a look, a page of the app."""
    return (src.auth or not look) and due(src, prev, now)


SILENT = 3


def fetch(look: bool = False) -> Path:
    """Ask for every page that is due (at a `look`, of the app's alone) and store what came as one raw snapshot. A page that fails is asked for once more,
    after the others; a host that refuses us (403, 429) or leaves SILENT requests without an answer is asked for nothing more, and the other
    hosts go on. A page that never came is not in the snapshot, so the board shows it as not read."""
    import httpx

    now = datetime.now(timezone.utc)
    stamp = to_stamp(now)
    dest = RAW / f"dt={stamp}.tar.xz"
    if dest.exists():
        print(f"{dest} already exists; nothing to do.")
        return dest

    prev = state()
    store: dict[str, str] = {}
    rows: list[dict[str, str]] = []
    unchanged = skipped = rotted = 0
    timing: list[tuple[float, str, object]] = []
    fails: dict[str, str] = {}

    bearer = None
    try:
        bearer = TokenStore().bearer()
    except FileNotFoundError:
        print("  note: no league token; API sources will be skipped.")
    except Exception as e:                              # noqa: BLE001
        print(f"  warn: league token unusable ({e}); API sources skipped.")

    with httpx.Client(headers=HEADERS, timeout=TIMEOUT, follow_redirects=True) as c:
        queue = _by_host(sources())
        last: dict[str, float] = {}
        down: collections.Counter[str] = collections.Counter()
        again: set[str] = set()
        while queue:
            src = queue.pop(0)
            if not requested(src, prev, stamp, look):
                if src.key in prev:
                    rows.append(dict(prev[src.key]))
                skipped += 1
                continue
            url = src.url.format(date=stamp[:10], base=API_BASE)
            host = urlparse(url).netloc
            if down[host] >= SILENT:
                print(f"  warn: {src.key} not asked for: {host} refused or did not answer")
                continue
            extra = {}
            if src.auth:
                if bearer is None:
                    print(f"  warn: {src.key} needs the league token and "
                          f"there is none — skipping. "
                          f"Run `python -m ffcore.auth --login`.")
                    continue
                extra["Authorization"] = f"Bearer {bearer}"
            if not src.auth:
                time.sleep(max(0.0, last.get(host, -1e9) - time.monotonic()
                               + random.uniform(*DELAY)))
                last[host] = time.monotonic()
            t0 = time.monotonic()
            r = None
            try:
                r = c.get(url, headers=extra or None)
                why = "" if r.status_code == 200 else str(r.status_code)
            except httpx.RequestError as e:
                why = type(e).__name__
            timing.append((time.monotonic() - t0, src.key, why or 200))
            if r is None or why:
                down[host] += SILENT if why in ("403", "429") else r is None
                fails[src.key] = why
                print(f"  warn: {why} on {src.key}")
                if src.key not in again:
                    again.add(src.key)
                    queue.append(src)
                continue
            fails.pop(src.key, None)
            if src.follow:
                more = src.follow(r.text)
                queue += more
                if more:
                    print(f"  {src.key}: leads to {len(more)} page(s)")

            sig = page_sig(src, r.text)
            was = prev.get(src.key, {})
            if sig is None:
                print(f"  warn: {src.key} matched no known markup — stored "
                      f"unconditionally. Check the selectors.")
                rotted += 1
                store[src.key] = r.text
                rows.append({"page": src.key, "sig": "", "stored": stamp,
                             "seen": stamp})
            elif was.get("sig") == sig:
                unchanged += 1
                rows.append({"page": src.key, "sig": sig,
                             "stored": was.get("stored") or "", "seen": stamp})
            else:
                store[src.key] = r.text
                rows.append({"page": src.key, "sig": sig, "stored": stamp,
                             "seen": stamp})
                print(f"  {src.key}: {len(r.text) // 1024}KB")

    rows = carry_matches(rows, prev)

    if not rows:
        sys.exit("ERROR: no page fetched — nothing written.")

    members = {f"{k}.html": v for k, v in store.items()}
    members[MANIFEST] = csv_string(rows, MANIFEST_FIELDS)
    _write(dest, members)
    print(f"snapshot: {dest} ({dest.stat().st_size // 1024}KB) — "
          f"{len(store)} stored, {unchanged} unchanged, {skipped} not due"
          + (f", {rotted} ROTTED" if rotted else ""))
    if timing:
        slow = sorted(timing, reverse=True)[:5]
        print("  slowest: " + ", ".join(
            "%s %.1fs%s" % (k, t, "" if st == 200 else " [%s]" % st)
            for t, k, st in slow))
        print("  fetch %.0fs over %d requests%s"
              % (sum(t for t, _k, _s in timing), len(timing),
                 (" — FAILED: " + ", ".join("%s (%s)" % kv
                                            for kv in fails.items()))
                 if fails else ""))
    return dest


def look() -> Path:
    """Fetch the app's pages, which are quick and tell what the last minutes changed, into one raw snapshot; every other source carries forward unrequested."""
    return fetch(look=True)


def public_stamp(pages: dict[str, dict[str, str]] | None = None) -> str:
    """The snapshot that last asked for the public pages: the last one or, at a look, which asks only for the app's, the one that last read any of them."""
    if os.environ.get("LFG_TRIGGER") != "look":
        return latest_stamp() or ""
    return max((r["seen"] for k, r in (state() if pages is None else pages).items() if not k.startswith("api_")), default="")


LOG = "log.bin"


def parse() -> dict[str, int]:
    """Bring the log (LOG, a `Store` of the columns the engine reads) up to the raw snapshots: the pages stored in the snapshots it does not cover are parsed and shown to it in time order; a table whose
    parser or columns have changed is read again from the first snapshot, the others are not. Without a log, or when the snapshots it covers are not the first ones here, all is read. The log is replaced
    once it is whole, and left as it is when there is nothing new. How many snapshots were read, how many pages parsed and how many rows they had."""
    walk = {_stamp_of(p): p for p in snapshots()}
    log = Store(TIDY / LOG, TABLES, NUMBERS)
    if any((s, n) != (t, p.stat().st_size) for (s, n), (t, p) in itertools.zip_longest(log.snaps.items(), itertools.islice(walk.items(), len(log.snaps)), fillvalue=("", RAW))):
        log = Store(TIDY / LOG, TABLES, NUMBERS, anew=True)
    from_nothing = not log.snaps
    again = dict[str, set[str]]()
    for t, seen in list(log.versions.items()):
        if t in TABLES and log.prints.get(t) != made_by(seen[0][1]):
            log.forget(t)
            for stamp, page in seen:
                again.setdefault(stamp, set()).add(page)
    need: dict[str, set[str] | None] = {**again, **dict.fromkeys(list(walk)[len(log.snaps):])}
    if not need:
        print("  nothing new to parse (%d snapshots)" % len(walk))
        return {"snapshots": 0, "documents": 0, "rows": 0}
    pages = rows = market = 0
    for stamp, docs in _read_all([(walk[s], only) for s, only in sorted(need.items())]):
        if stamp not in log.snaps:
            log.cover(stamp, walk[stamp].stat().st_size)
        for page, (sig, got) in sorted(docs.items()):
            log.show(stamp, page, sig, got)
            if table(page) in TABLES:
                log.prints[table(page)] = made_by(page)
                pages, rows, market = pages + 1, rows + len(got), market + (len(got) if page == "market" else 0)
    print("  %d snapshot(s): %d page(s) parsed, %d row(s)" % (len(need), pages, rows))
    if from_nothing and not market:
        sys.exit("ERROR: market parse produced 0 rows — the markup changed.")
    log.save()
    return {"snapshots": len(need), "documents": pages, "rows": rows}


def made_by(page: str) -> str:
    """What the rows of a page's table are made by: its parser and the columns kept."""
    return fingerprint(source(page).parse) + ":" + ",".join(c + "#" * (c in NUMBERS) for c in TABLES[table(page)])


def _parsed(task: tuple[Path, set[str] | None]) -> tuple[str, dict[str, tuple[str, list[Row]]]]:
    """(stamp, {page: (hash of its text, its rows)}) of the pages a snapshot stores, or of `only` those; a page of no table of the engine has no rows, nor one its parser fails on or whose numbers are none."""
    path, only = task
    out: dict[str, tuple[str, list[Row]]] = {}
    for name, text in _read(path, None if only is None else {p + ".html" for p in only}).items():
        page = name.removesuffix(".html")
        if name == page or not (src := source_for(page)):
            continue
        rows: list[Row] = []
        try:
            keep = TABLES.get(table(page), ())
            rows = [{c: number(r.get(c)) if c in NUMBERS else r.get(c) for c in keep} for r in (src.parse(text, _stamp_of(path), page) if keep else [])]
        except Exception as e:
            print(f"  warn: {_stamp_of(path)}/{page}: {type(e).__name__}: {e}")
        out[page] = hashlib.blake2b(text.encode("utf-8", "replace"), digest_size=12).hexdigest(), rows
    return _stamp_of(path), out


def _read_all(tasks: list[tuple[Path, set[str] | None]]) -> Iterator[tuple[str, dict[str, tuple[str, list[Row]]]]]:
    """`_parsed` of each task, in order; many are shared among processes."""
    if len(tasks) < 8:
        yield from map(_parsed, tasks)
        return
    import multiprocessing as mp
    with mp.get_context("fork").Pool(max(1, (os.cpu_count() or 2) // 2)) as pool:
        yield from pool.imap(_parsed, tasks, chunksize=4)


def _leaf(x: object) -> str:
    if isinstance(x, (set, frozenset)):
        return repr(sorted(map(repr, x)))
    if isinstance(x, types.ModuleType):
        return "module " + x.__name__
    r = repr(x)
    return type(x).__qualname__ if " at 0x" in r else r


@functools.cache
def fingerprint(fn: object) -> str:
    seen: set[int] = set()
    h = hashlib.blake2b(digest_size=8)
    todo: list[tuple[bool, object]] = [(True, fn)]
    while todo:
        is_obj, obj = todo.pop()
        if not is_obj:
            h.update(_leaf(obj).encode())
            continue
        obj = getattr(obj, "__wrapped__", obj)
        if id(obj) in seen:
            continue
        seen.add(id(obj))
        code = obj if isinstance(obj, types.CodeType) else getattr(
            obj, "__code__", None)
        if code is None:
            h.update(_leaf(obj).encode())
            continue
        h.update(code.co_code)
        glb = getattr(obj, "__globals__", {})
        todo.extend(reversed(
            [(isinstance(c, types.CodeType), c) for c in code.co_consts]
            + [(True, glb[name]) for name in code.co_names if name in glb]))
    return h.hexdigest()


def _fetch_selftest() -> None:
    """With stubs and no network, a look asks for exactly the app's pages and writes one raw snapshot, nothing else."""
    import re
    import tempfile
    from unittest import mock

    import httpx
    from ffcore.laliga_api import _API_LEAGUES_FIXTURE, league_sources

    saw: list[str] = []
    broken: int | httpx.RequestError | None = None
    leagues = next(s.url for s in sources() if s.key == "api_leagues").format(
        date="D", base=API_BASE)

    class Client:
        def __init__(self, **_kw: object) -> None:
            pass

        def __enter__(self) -> Client:
            return self

        def __exit__(self, *_exc: object) -> None:
            pass

        def get(self, url: str, headers: object = None) -> types.SimpleNamespace:
            page = re.sub(r"\d{4}-\d{2}-\d{2}", "D", url)
            saw.append(page)
            if broken is not None and (not page.startswith(API_BASE) or saw.count(page) == 1):
                if isinstance(broken, httpx.RequestError):
                    raise broken
                return types.SimpleNamespace(status_code=broken if not page.startswith(API_BASE) else 500, text="")
            if page == leagues:
                return types.SimpleNamespace(status_code=200, text=_API_LEAGUES_FIXTURE)
            return types.SimpleNamespace(status_code=500, text="")

    class Tokens:
        def bearer(self) -> str:
            return "stub"

    with tempfile.TemporaryDirectory() as tmp, \
            mock.patch.object(sys.modules[__name__], "RAW", Path(tmp) / "raw"), \
            mock.patch.object(sys.modules[__name__], "TokenStore", Tokens), \
            mock.patch.object(httpx, "Client", Client), \
            mock.patch.object(time, "sleep", lambda _s: None):
        import contextlib
        prev = [{"page": s.key, "sig": "", "stored": "t", "seen": "t"}
                for s in sources()]
        _write(RAW / "dt=2026-11-12T2200Z.tar.xz",
               {MANIFEST: csv_string(prev, MANIFEST_FIELDS)})
        with contextlib.redirect_stdout(io.StringIO()):
            fetch(look=True)
        look_saw = list(saw)
        written = sorted(str(p.relative_to(tmp)) for p in Path(tmp).rglob("*")
                         if p.is_file())
        want = {re.sub(r"\d{4}-\d{2}-\d{2}", "D",
                       s.url.format(date="D", base=API_BASE))
                for s in [*sources(), *league_sources(_API_LEAGUES_FIXTURE)]
                if s.auth}
        _write(RAW / "dt=2026-11-12T2200Z.tar.xz", {MANIFEST: csv_string([], MANIFEST_FIELDS)})
        public = "https://www.futbolfantasy.com/"
        for bad, most in ((403, 1), (httpx.ReadTimeout("slow"), SILENT), (500, 99)):
            for f in RAW.glob("dt=*"):
                if not f.name.startswith("dt=2026-11-12"):
                    f.unlink()
            saw.clear()
            broken = bad
            with contextlib.redirect_stdout(io.StringIO()):
                got = {r["page"] for r in _manifest(_read(fetch()))}
            asked = [u for u in saw if u.startswith(public)]
            assert len(asked) <= most and all(asked.count(u) <= 2 for u in asked), ("a host that fails is left alone", bad, asked)
            assert got == {"api_leagues"}, ("the other hosts go on, and what did not come is not said to have been seen", got)
            assert saw.count(leagues) == 2, "a page that failed is asked for again"
    assert look_saw and set(look_saw) == want, (look_saw, want)
    assert len(written) == 2 and all(f.startswith("raw/dt=") for f in written), written


def _selftest_parse() -> None:
    """parse adds what the new snapshots store to the log, reads the same whether they come at once or one by one, reads a table whose parser changed again and no other, and leaves the file whole when cut off."""
    import contextlib
    import tempfile
    from unittest import mock

    from core import data
    from ffcore.futbolfantasy import _FIXTURE, _MARKET_FIXTURE

    def manifest(*pages: str) -> str:
        return csv_string([{"page": p, "sig": "s", "stored": "t", "seen": "t"} for p in pages], MANIFEST_FIELDS)

    def run() -> dict[str, int]:
        with contextlib.redirect_stdout(io.StringIO()):
            return parse()

    def held() -> dict[str, dict[str, list[str]]]:
        """The log as text, whatever the order its words were met in."""
        return {t: {c: [str(x) for x in v.tolist()] for c, v in cols.items()} for t, cols in data.load(str(TIDY / LOG)).items()}

    other = _FIXTURE.replace("70%%", "60%")
    days = [{"team_celta.html": _FIXTURE, "market.html": _MARKET_FIXTURE}, {}, {"team_celta.html": other}, {"team_celta.html": _FIXTURE}]
    with tempfile.TemporaryDirectory() as tmp, \
            mock.patch.object(sys.modules[__name__], "RAW", Path(tmp) / "raw"), \
            mock.patch.object(sys.modules[__name__], "TIDY", Path(tmp) / "tidy"):
        def snap(n: int, pages: dict[str, str]) -> None:
            _write(RAW / ("dt=2026-01-0%dT0000Z.tar.xz" % (n + 1)), {**pages, MANIFEST: manifest("team_celta", "market")})
        snap(0, {"team_celta.html": _FIXTURE})
        with contextlib.suppress(SystemExit):
            run()
            raise AssertionError("a log made from nothing that holds no market rows is refused")
        assert not (TIDY / LOG).exists(), "and not written"
        for n, pages in enumerate(days):
            snap(n, pages)
            assert run()["snapshots"] == 1 and run()["snapshots"] == 0, "only the new snapshot is read, and once"
        step, whole = held(), (TIDY / LOG).read_bytes()
        assert sorted(set(step["team"]["observed_at"])) == ["2026-01-01T0000Z", "2026-01-03T0000Z", "2026-01-04T0000Z"] and "2026-01-04T0000Z" in step["team"]["until"], "a page back to what it showed shows it again"
        with mock.patch("os.fsync", side_effect=OSError("full")), contextlib.suppress(OSError):
            snap(4, {"team_celta.html": other})
            run()
        assert (TIDY / LOG).read_bytes() == whole, "a run cut off leaves the log as it was"
        (RAW / "dt=2026-01-05T0000Z.tar.xz").unlink()
        made = made_by
        with mock.patch.object(sys.modules[__name__], "made_by", lambda page: made(page) + "new" * (page == "team_celta")):
            again = run()
            assert (again["snapshots"], again["documents"], run()["snapshots"]) == (3, 3, 0) and held() == step, "a changed parser reads its own pages again and no other"
        (TIDY / LOG).unlink()
        assert run()["snapshots"] == 4 and held() == step, "at once or one by one, the same log"
        snap(1, {"team_celta.html": other})
        assert run()["snapshots"] == 4, "a snapshot that is not the one read before: all is read"


def _selftest() -> None:
    uses = compile("mod.thing", "<fp>", "eval")
    at = {}
    for where in ("/repo/.venv", "/elsewhere/.venv"):
        mod = types.ModuleType("somelib")
        mod.__file__ = where + "/somelib/__init__.py"
        at[where] = fingerprint(types.FunctionType(uses, {"mod": mod}))
    assert len(set(at.values())) == 1, \
        "a module is fingerprinted by name, not by where it is installed"
    import subprocess
    other = subprocess.run([sys.executable, "-c", "import ingest; print(ingest.made_by('market'))"],
                           capture_output=True, text=True, check=True).stdout.strip()
    assert other == made_by("market"), "a parser is known by the same print in every process"
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "dt=2026-01-01T0000Z.tar.xz"
        members = {"market.html": "<html>a</html>",
                   "team_celta.html": "<html>b</html>",
                   MANIFEST: csv_string(
                       [{"page": "market", "sig": "s1",
                         "stored": "2026-01-01T0000Z", "seen": "2026-01-01T0000Z"},
                        {"page": "team_celta", "sig": "s2",
                         "stored": "2026-01-01T0000Z", "seen": "2026-01-01T0000Z"}],
                       MANIFEST_FIELDS)}
        _write(p, members)
        assert _read(p) == members, _read(p)

        q = Path(tmp) / "dt=2026-01-02T0000Z.tar.xz"
        _write(q, members)
        assert p.read_bytes() == q.read_bytes(), "archive not reproducible"

    rows = [{"page": "market", "sig": "s1", "stored": "t0", "seen": "t1"}]
    assert _manifest({MANIFEST: csv_string(rows, MANIFEST_FIELDS)}) == rows


    from ffcore.futbolfantasy import parse_market
    from ffcore.source import Source
    every = Source("m", "u", parse_market, cadence="every_run")
    daily = Source("m", "u", parse_market, cadence="daily")
    seen_today = {"m": {"seen": "2026-08-15T0940Z"}}
    assert due(every, seen_today, "2026-08-15")
    assert not due(daily, seen_today, "2026-08-15")
    assert due(daily, seen_today, "2026-08-16")
    assert due(daily, {}, "2026-08-15")

    twice = Source("m", "u", parse_market, cadence="twice_daily")
    assert not due(twice, {"m": {"seen": "2026-08-15T0940Z"}},
                   "2026-08-15T1200Z")
    assert due(twice, {"m": {"seen": "2026-08-15T0940Z"}},
               "2026-08-15T1600Z")
    assert due(twice, {}, "2026-08-15T0000Z")

    order = [x.key for x in _by_host([
        Source(k, "https://%s/%s" % (k[0], k), lambda *_: [])
        for k in ("a1", "a2", "a3", "b1", "b2")])]
    assert order == ["a1", "b1", "a2", "b2", "a3"], order
    assert not due(twice, {"m": {"seen": "2026-08-15T2340Z"}},
                   "2026-08-16T0005Z")

    from ffcore.futbolfantasy import match_source
    once = match_source("match_22421-alaves-getafe")
    assert once is not None
    assert due(once, {}, "2026-08-15")
    assert not due(once, {once.key: {"seen": "2026-08-15T0940Z"}}, "2026-08-16")

    prev = {"market": {"page": "market", "sig": "s", "stored": "t0",
                       "seen": "t0"},
            once.key: {"page": once.key, "sig": "s", "stored": "t0",
                       "seen": "t0"}}
    carried = carry_matches(
        [{"page": "market", "sig": "s2", "stored": "t1", "seen": "t1"}], prev)
    assert [r["page"] for r in carried] == ["market", once.key], carried
    assert carried[1]["stored"] == "t0" and carried[0]["sig"] == "s2"
    assert len(carry_matches(carried, prev)) == 2

    assert _stamp_of(Path("data/raw/dt=2026-08-15T0940Z.tar.xz")) \
        == _stamp_of(Path("data/raw/dt=2026-08-15T0940Z")) == "2026-08-15T0940Z"

    from ffcore.futbolfantasy import _FIXTURE
    team = source("team_celta")
    base = page_sig(team, _FIXTURE)
    assert base and page_sig(team, "<html></html>") is None
    assert page_sig(team, _FIXTURE.replace(
        'data-probabilidad=', 'data-posicionalternativa1-x="52%" data-probabilidad=')) == base
    for before, after in [("70%%", "60%"),
                          ("Owen Bosch", "Owen Bosche"),
                          ('alt="Duda"', 'alt="Lesionado"'),
                          ("/jugadores/pedri", "/jugadores/pedri-gonzalez")]:
        assert page_sig(team, _FIXTURE.replace(before, after)) != base, after

    from ffcore.laliga_api import _API_LEAGUES_FIXTURE, league_sources
    feeds = [*sources(), *league_sources(_API_LEAGUES_FIXTURE)]
    assert {"api_leagues", "api_market", "api_teams"} <= {s.key for s in feeds if requested(s, {}, "2026-08-15T2219Z", look=True)}, "a look reads the squad with the cash and the market"
    for cadence in ("once", "every_run", "daily", "twice_daily"):
        for s in feeds:
            if not s.auth:
                assert not requested(s._replace(cadence=cadence), {},
                                     "2026-08-15T2219Z", look=True), s.key
    from unittest import mock
    with mock.patch.dict(os.environ, {"LFG_TRIGGER": "look"}):
        assert public_stamp({"market": {"seen": "2"}, "points": {"seen": "1"}, "api_market": {"seen": "3"}}) == "2", "points was not read by the run before the look, and stays old"
    _fetch_selftest()
    _selftest_parse()

    print("ingest.py selftest OK")


if __name__ == "__main__":
    argv = sys.argv[1:]
    cmd = argv[0] if argv else "fetch"
    if cmd in ("--selftest", "selftest"):
        _selftest()
    elif cmd in ("fetch", "look", "parse"):
        {"fetch": fetch, "look": look, "parse": parse}[cmd]()
    else:
        sys.exit("usage: ingest.py fetch | look | parse | --selftest")
