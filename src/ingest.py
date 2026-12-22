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
import statistics
import sys
import tarfile
import time
import types
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


from ffcore.auth import API_BASE, TokenStore
from ffcore.league import load_config
from ffcore.tidy import ROOT, TIDY, csv_string
from ffcore.futbolfantasy import MATCH_KEY_RE
from sources import source, source_for, sources

from ffcore.parse import Row, snapshot_stamp
from ffcore.parse import stamp as to_stamp
from ffcore.source import Source
__all__ = ["snapshots", "state", "doc_keys", "documents", "due",
          "fetch", "parse"]

RAW = ROOT / "raw"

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


_INDEX = "snapindex.json"


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, obj: object) -> None:
    TIDY.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(obj), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def doc_keys() -> list[tuple[str, dict[str, tuple[str, str]]]]:
    idx = _read_json(TIDY / _INDEX, {}).get("snaps", {})
    out: list[tuple[str, dict[str, tuple[str, str]]]] = []
    carried: dict[str, tuple[str, str]] = {}
    keys = Sigs()
    fresh: dict[str, dict[str, Any]] = {}
    opened = 0
    for snap in snapshots():
        stamp = _stamp_of(snap)
        size = snap.stat().st_size
        have = idx.get(stamp)
        if have is not None and have.get("size") == size:
            resolved = {p: (v[0], v[1]) for p, v in have["pages"].items()}
        else:
            opened += 1
            members = _read(snap)
            carried.update({
                k.removesuffix(".html"): (keys.of(k.removesuffix(".html"), v),
                                          stamp)
                for k, v in members.items() if k.endswith(".html")})
            present = [r["page"] for r in _manifest(members)]
            resolved = {p: carried[p] for p in present if p in carried}
        carried.update(resolved)
        fresh[stamp] = {"size": size,
                        "pages": {p: list(v) for p, v in resolved.items()}}
        out.append((stamp, resolved))
    if fresh != idx:
        _write_json(TIDY / _INDEX, {"snaps": fresh})
    if opened:
        print("  read %d of %d snapshots from disk" % (opened, len(out)))
    return out


def documents(need: dict[str, set[str]]) -> Iterator[tuple[str, str, str]]:
    for snap in snapshots():
        stamp = _stamp_of(snap)
        want = need.get(stamp)
        if not want:
            continue
        for name, html in _read(snap, {"%s.html" % p for p in want}).items():
            if name.endswith(".html"):
                yield stamp, name.removesuffix(".html"), html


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


LOOK_KEYS = ("api_leagues", "api_market")


def requested(src: Source, prev: dict[str, dict[str, str]], now: str,
              only: tuple[str, ...] | None) -> bool:
    """Whether fetch asks for this source now: it is in `only` (None means any) and due."""
    return (only is None or src.key in only) and due(src, prev, now)


SILENT = 3


def fetch(only: tuple[str, ...] | None = None) -> Path:
    """Ask for every page that is due (of `only`, when given) and store what came as one raw snapshot. A page that fails is asked for once more,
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
        context = {"me": load_config().me}
        while queue:
            src = queue.pop(0)
            if not requested(src, prev, stamp, only):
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
                more = src.follow(r.text, context)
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
    """Fetch only LOOK_KEYS into one raw snapshot; every other source carries forward unrequested."""
    return fetch(only=LOOK_KEYS)


def parse() -> dict[str, int]:
    """Bring the parse cache (_CACHE: one record per document, its key and the rows the page's parser emits, and
    _INDEX, which document each page had at each snapshot) up to the raw snapshots: every document of every
    snapshot whose key (the document's hash and its parser's fingerprint) the cache lacks is parsed and appended, a
    record the snapshots no longer use is dropped, and nothing else is written. A cache emptied is rebuilt whole,
    one that has all keys is left as it is. How many snapshots had a document parsed, how many documents and how
    many rows."""
    walk = doc_keys()
    held = _keys_held()
    cached = set(held)
    used: set[str] = set()
    origins: set[str] = set()
    parsed = rows_out = market_rows = 0
    for i in range(0, len(walk), CHUNK):
        need: dict[str, set[str]] = {}
        home: dict[str, str] = {}
        for _stamp, docs in walk[i:i + CHUNK]:
            for page, (ck, origin) in docs.items():
                if not source_for(page):
                    continue
                key = _parsed_key(page, ck)
                used.add(key)
                if key not in cached:
                    cached.add(key)
                    need.setdefault(origin, set()).add(page)
                    home[key] = source(page).table
        fresh = _parse_all(need)
        origins.update(origin for origin, pages in need.items() if pages)
        parsed += len(fresh)
        rows_out += sum(len(rows) for rows in fresh.values())
        market_rows += sum(len(rows) for key, rows in fresh.items() if home[key] == "market")
        TIDY.mkdir(parents=True, exist_ok=True)
        with (TIDY / _CACHE).open("a", encoding="utf-8") as fh:
            for key, rows in fresh.items():
                fh.write(json.dumps({"k": key, "r": rows}) + "\n")
    if cached - used:
        _keep_cache(used)
    if not parsed:
        print("  nothing new to parse (%d snapshots)" % len(walk))
        return {"snapshots": 0, "documents": 0, "rows": 0}
    print("  %d snapshot(s): %d document(s) parsed, %d row(s)" % (len(origins), parsed, rows_out))
    if not held and not market_rows:
        sys.exit("ERROR: market parse produced 0 rows — the markup changed.")
    return {"snapshots": len(origins), "documents": parsed, "rows": rows_out}


CHUNK = 25
_CACHE = "parsed.jsonl"


def _keys_held() -> list[str]:
    """The key of each record of the parse cache, in order (none without one). A last record left half written, by a run that was killed or a
    full disk, is cut off: the next would be written onto it."""
    keys, whole = [], 0
    try:
        with (TIDY / _CACHE).open("rb+") as fh:
            for line in fh:
                if line.endswith(b"\n"):
                    keys.append(line[7:line.find(b'"', 7)].decode())
                    whole += len(line)
            fh.truncate(whole)
    except FileNotFoundError:
        pass
    return keys


USUAL = 21


def thin() -> set[str]:
    """The public pages whose newest version gave under half the rows usual for it, the median of its USUAL versions before, five at least:
    read, but not whole, as when the site changes its markup. The app's own pages are left out, as their length goes up and down by itself."""
    rows: dict[str, int] = {}
    with (TIDY / _CACHE).open(encoding="utf-8") as log:
        for line in log:
            rows[line[7:line.find('"', 7)].rsplit(":", 1)[0]] = 0 if line.endswith('"r": []}\n') else line.count("}, {") + 1
    versions: dict[str, list[int]] = {}
    newest: dict[str, str] = {}
    for _stamp, docs in doc_keys():
        for page, (ck, _origin) in docs.items():
            if newest.get(page) != ck and ck in rows:
                newest[page] = ck
                versions.setdefault(page, []).append(rows[ck])
    return {page for page, n in versions.items() if len(n) > 5 and n[-1] < statistics.median(n[-1 - USUAL:-1]) / 2 and (s := source_for(page)) and not s.auth}


def _keep_cache(keys: set[str]) -> None:
    path = TIDY / _CACHE
    tmp = path.with_suffix(".tmp")
    with path.open(encoding="utf-8") as src, tmp.open("w", encoding="utf-8") as dst:
        dst.writelines(line for line in src
                       if line[7:line.find('"', 7)] in keys)
    tmp.replace(path)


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


def _parsed_key(page: str, ck: str) -> str:
    return "%s:%s" % (ck, fingerprint(source(page).parse))


def _parse_origin(task: tuple[str, set[str]]) -> dict[str, list[Row]]:
    origin, want = task
    out: dict[str, list[Row]] = {}
    for stamp, page, html in documents({origin: want}):
        try:
            rows = source(page).parse(html, stamp, page)
        except Exception as e:
            print(f"  warn: {stamp}/{page}: {type(e).__name__}: {e}")
            rows = []
        out[_parsed_key(page, Sigs().of(page, html))] = rows
    return out


def _parse_all(need: dict[str, set[str]]) -> dict[str, list[Row]]:
    tasks = sorted(need.items())
    if sum(len(v) for v in need.values()) < 24:
        return {k: v for t in tasks for k, v in _parse_origin(t).items()}
    import concurrent.futures as cf
    import multiprocessing as mp
    out: dict[str, list[Row]] = {}
    with cf.ProcessPoolExecutor(max(1, (os.cpu_count() or 2) // 2),
                                mp_context=mp.get_context("fork")) as ex:
        for part in ex.map(_parse_origin, tasks):
            out.update(part)
    return out


class Sigs:

    def __init__(self) -> None:
        self._at: dict[tuple[str, int, int], str] = {}

    def of(self, page: str, html: str) -> str:
        k = (page, len(html), hash(html))
        ck = self._at.get(k)
        if ck is None:
            ck = self._at[k] = "%s:%s" % (page, hashlib.blake2b(
                html.encode("utf-8", "replace"), digest_size=12).hexdigest())
        return ck


def _fetch_selftest() -> None:
    """With stubs and no network, fetch(only=LOOK_KEYS) asks for exactly the look sources and writes one raw snapshot, nothing else."""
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

    me = types.SimpleNamespace(me="stub")
    with tempfile.TemporaryDirectory() as tmp, \
            mock.patch.object(sys.modules[__name__], "RAW", Path(tmp) / "raw"), \
            mock.patch.object(sys.modules[__name__], "TokenStore", Tokens), \
            mock.patch.object(sys.modules[__name__], "load_config", lambda: me), \
            mock.patch.object(httpx, "Client", Client), \
            mock.patch.object(time, "sleep", lambda _s: None):
        import contextlib
        prev = [{"page": s.key, "sig": "", "stored": "t", "seen": "t"}
                for s in sources()]
        _write(RAW / "dt=2026-11-12T2200Z.tar.xz",
               {MANIFEST: csv_string(prev, MANIFEST_FIELDS)})
        with contextlib.redirect_stdout(io.StringIO()):
            fetch(only=LOOK_KEYS)
        look_saw = list(saw)
        written = sorted(str(p.relative_to(tmp)) for p in Path(tmp).rglob("*")
                         if p.is_file())
        want = {re.sub(r"\d{4}-\d{2}-\d{2}", "D",
                       s.url.format(date="D", base=API_BASE))
                for s in [*sources(), *league_sources(_API_LEAGUES_FIXTURE)]
                if s.key in LOOK_KEYS}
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
    """parse leaves exactly one record per document the snapshots use, rebuilds what is missing to the same bytes,
    drops what is not used, and parses nothing when the cache has every key."""
    import contextlib
    import tempfile
    from unittest import mock

    from ffcore.futbolfantasy import _FIXTURE

    def manifest(*pages: str) -> str:
        return csv_string([{"page": p, "sig": "s", "stored": "t", "seen": "t"} for p in pages], MANIFEST_FIELDS)

    def run() -> tuple[dict[str, int], str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            counts = parse()
        return counts, out.getvalue()
    with tempfile.TemporaryDirectory() as tmp, \
            mock.patch.object(sys.modules[__name__], "RAW", Path(tmp) / "raw"), \
            mock.patch.object(sys.modules[__name__], "TIDY", Path(tmp) / "tidy"):
        _write(RAW / "dt=2026-01-01T0000Z.tar.xz", {"team_celta.html": _FIXTURE, MANIFEST: manifest("team_celta")})
        _write(RAW / "dt=2026-01-02T0000Z.tar.xz", {MANIFEST: manifest("team_celta")})
        _write(RAW / "dt=2026-01-03T0000Z.tar.xz", {"team_celta.html": _FIXTURE.replace("70%%", "60%"),
                                                    MANIFEST: manifest("team_celta")})
        cache = TIDY / _CACHE
        try:
            run()
        except SystemExit:
            pass
        else:
            raise AssertionError("a cache built from nothing that holds no market rows is refused")
        counts, said = run()
        full = cache.read_bytes()
        assert counts["documents"] == 0 and "nothing new" in said, "a cache that has every key is left alone"
        assert len(full.splitlines()) == 2 and counts["snapshots"] == 0, "one record per distinct document"
        cache.write_bytes(full.splitlines(keepends=True)[0])
        counts, _ = run()
        assert (counts["documents"], counts["snapshots"]) == (1, 1) and cache.read_bytes() == full, \
            "the missing record is parsed again and appended: the same bytes"
        first = full.index(b"\n") + 1
        for cut in (first + 60, len(full) - 1):
            cache.write_bytes(full[:cut])
            counts, _ = run()
            assert counts["documents"] == 1 and cache.read_bytes() == full, "a record half written is parsed again, not written onto"
        assert thin() == set(), "two versions are too few to know the usual"
        for day, share in enumerate((90, 91, 92, 93, 94), 4):
            _write(RAW / ("dt=2026-01-%02dT0000Z.tar.xz" % day), {"team_celta.html": _FIXTURE.replace("80%", "%d%%" % share), MANIFEST: manifest("team_celta")})
        run()
        assert thin() == set(), "whole pages"
        _write(RAW / "dt=2026-01-09T0000Z.tar.xz", {"team_celta.html": _FIXTURE.replace("tipo_campo", "tipo_otro"), MANIFEST: manifest("team_celta")})
        run()
        assert thin() == {"team_celta"}, "a page that gives nothing any more"
        for day in range(4, 10):
            (RAW / ("dt=2026-01-%02dT0000Z.tar.xz" % day)).unlink()
        run()
        assert cache.read_bytes() == full
        cache.write_bytes(full + b'{"k": "team_celta:gone", "r": []}\n')
        run()
        assert cache.read_bytes() == full, "a record no snapshot uses is dropped"
        cache.unlink()
        with contextlib.suppress(SystemExit):
            run()
        assert cache.read_bytes() == full, "an empty cache is rebuilt whole, to the same bytes"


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
    other = subprocess.run([sys.executable, "-c", "import ingest; print(ingest._parsed_key('market', 'k'))"],
                           capture_output=True, text=True, check=True).stdout.strip()
    assert other == _parsed_key("market", "k"), "a document's parsed key is the same in every process"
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

    import io as _io
    import contextlib

    global RAW, TIDY
    _raw, _tidy = RAW, TIDY
    with tempfile.TemporaryDirectory() as tmp:
        RAW, TIDY = Path(tmp) / "raw", Path(tmp) / "tidy"
        RAW.mkdir(parents=True)
        man = csv_string([{"page": "market", "sig": "s", "stored": "t",
                           "seen": "t"}], MANIFEST_FIELDS)
        _write(RAW / "dt=2026-01-01T0000Z.tar.xz",
               {"market.html": "<html>a</html>", MANIFEST: man})
        _write(RAW / "dt=2026-01-02T0000Z.tar.xz", {MANIFEST: man})

        cold = doc_keys()
        assert [st for st, _ in cold] == ["2026-01-01T0000Z",
                                          "2026-01-02T0000Z"], cold
        assert cold[1][1]["market"] == cold[0][1]["market"], "carry-forward lost"
        assert cold[1][1]["market"][1] == "2026-01-01T0000Z", "wrong origin"

        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            warm = doc_keys()
        assert warm == cold, (warm, cold)
        assert "read" not in buf.getvalue(), "archives re-read on a warm index"

        _write(RAW / "dt=2026-01-02T0000Z.tar.xz",
               {"market.html": "<html>bb</html>", MANIFEST: man})
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            again = doc_keys()
        assert "read 1 of 2" in buf.getvalue(), buf.getvalue()
        assert again[1][1]["market"] != cold[1][1]["market"], again

        got = list(documents({"2026-01-01T0000Z": {"market"}}))
        assert got == [("2026-01-01T0000Z", "market", "<html>a</html>")], got
    RAW, TIDY = _raw, _tidy

    rows = [{"page": "market", "sig": "s1", "stored": "t0", "seen": "t1"}]
    assert _manifest({MANIFEST: csv_string(rows, MANIFEST_FIELDS)}) == rows


    from ffcore.futbolfantasy import parse_market
    from ffcore.source import Source
    every = Source("m", "market", "u", parse_market, cadence="every_run")
    daily = Source("m", "market", "u", parse_market, cadence="daily")
    seen_today = {"m": {"seen": "2026-08-15T0940Z"}}
    assert due(every, seen_today, "2026-08-15")
    assert not due(daily, seen_today, "2026-08-15")
    assert due(daily, seen_today, "2026-08-16")
    assert due(daily, {}, "2026-08-15")

    twice = Source("m", "market", "u", parse_market, cadence="twice_daily")
    assert not due(twice, {"m": {"seen": "2026-08-15T0940Z"}},
                   "2026-08-15T1200Z")
    assert due(twice, {"m": {"seen": "2026-08-15T0940Z"}},
               "2026-08-15T1600Z")
    assert due(twice, {}, "2026-08-15T0000Z")

    order = [x.key for x in _by_host([
        Source(k, "t", "https://%s/%s" % (k[0], k), lambda *_: [])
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
    assert set(LOOK_KEYS) <= {s.key for s in feeds}, {s.key for s in feeds}
    for cadence in ("once", "every_run", "daily", "twice_daily"):
        for s in feeds:
            if s.key not in LOOK_KEYS:
                assert not requested(s._replace(cadence=cadence), {},
                                     "2026-08-15T2219Z", LOOK_KEYS), s.key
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
