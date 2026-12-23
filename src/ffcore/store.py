"""The tidy log on disk: every fact once. A row of a page is held from the snapshot that first showed it (`observed_at`) to the first version of the page without it (`until`, OPEN while it is
still there), so any past page can be read back and none is stored. A number is held as a number, a text once, in `words`, and a row has its place there. `fetch` has a row for each version of a page
that could be read. The file is the columns, each in the smallest type that holds it, then json that says where each lies, then the length of that, so core/data.py maps it and reads
only what it uses; ingest.parse is the only one that writes it."""
from __future__ import annotations

import json
import os
from array import array
from bisect import bisect_left
from collections.abc import Iterable, Mapping, Set
from pathlib import Path
from typing import Any

import numpy as np

__all__ = ["OPEN", "Store", "table"]

OPEN = 2 ** 31 - 1
KINDS = ("u1", "<u2", "<i4", "<f4", "<f8")
Rows = Iterable[Mapping[str, Any]]


def table(page: str) -> str:
    """The table a page belongs to: a table is one page, or one for each club, player or part."""
    return "team" if page.startswith("team_") else "match" if page.startswith("match_") else page.rstrip("0123456789").rstrip("_")


def _small(x: Any) -> Any:
    """The numbers x in the smallest of KINDS that holds them all exactly."""
    with np.errstate(invalid="ignore", over="ignore"):
        return next(y for kind in KINDS for y in [x.astype(kind)] if np.array_equal(y, x, equal_nan=True))


class Store:
    """The log in the file `path` (empty when there is none, or `anew`) for `tables` ({table: columns}, those in `numbers` held as numbers), to be added to in time order and saved whole. `snaps` is the size of each
    snapshot it covers, `prints` what the rows of each table were made by, `last` the version each page showed last and `versions` ({table: [(stamp, page)]}) every one seen, in time order."""

    def __init__(self, path: Path, tables: Mapping[str, tuple[str, ...]], numbers: Set[str], anew: bool = False) -> None:
        self.path, self.tables, self.numbers = path, tables, numbers
        file = path.read_bytes() if path.exists() and not anew else b""
        head: dict[str, Any] = json.loads(file[-8 - int.from_bytes(file[-8:], "little"):-8]) if file else {}
        def part(kind: str, start: int, size: int) -> Any:
            return np.frombuffer(file[start:start + size], kind)
        state: dict[str, Any] = json.loads(part(*head["state"]).tobytes()) if head else {"snaps": {}, "prints": {}, "last": {}, "versions": {}}
        self.snaps, self.prints, self.last = dict[str, int](state["snaps"]), dict[str, str](state["prints"]), dict[str, str](state["last"])
        self.versions: dict[str, list[tuple[str, str]]] = {t: [(when, page) for when, page in x] for t, x in state["versions"].items()}
        self.stamps = list(self.snaps)
        self.words = {w: i for i, w in enumerate(part(*head["words"]).tobytes().decode().split("\n"))} if head else {"": 0}
        self.columns = {t: self._blank(t) for t in ("fetch", *tables)}
        for t, cs in head.get("tables", {}).items():
            if t in self.columns:
                self.columns[t] = {c: array(kind, part(*at).astype(kind).tobytes()) for c, (at, _) in cs.items() for kind in [self._kind(c)]}
        self.live: dict[int, dict[tuple[float | None, ...], int]] = {}
        for t in tables:
            _, until, page, *rest = self.columns[t].values()
            for i in np.flatnonzero(np.array(until) == len(self.stamps)).tolist():
                until[i] = OPEN
                self.live.setdefault(page[i], {})[tuple(None if x[i] != x[i] else x[i] for x in rest)] = i

    def _kind(self, c: str) -> str:
        return "d" if c in self.numbers else "i"

    def _blank(self, t: str) -> dict[str, array[Any]]:
        """The columns of table t, with no rows."""
        return {c: array(self._kind(c)) for c in (("observed_at", "table", "page") if t == "fetch" else ("observed_at", "until", "page", *self.tables[t]))}

    def _word(self, x: object) -> int:
        return self.words.setdefault("" if x is None else str(x).replace("\n", " "), len(self.words))

    def cover(self, stamp: str, size: int) -> None:
        """The log goes on to the snapshot `stamp`."""
        self.snaps[stamp] = size
        self.stamps.append(stamp)

    def forget(self, t: str) -> None:
        """Takes the rows and the versions of table t out, to be shown again from the first."""
        for p in {p for _, p in self.versions.pop(t)}:
            self.last.pop(p, None)
            self.live.pop(self._word(p), None)
        keep = np.array(self.columns["fetch"]["table"]) != self._word(t)
        self.columns["fetch"] = {c: array("i", np.array(x)[keep].tobytes()) for c, x in self.columns["fetch"].items()}
        self.columns[t] = self._blank(t)

    def show(self, stamp: str, page: str, sig: str, rows: Rows) -> None:
        """The page read `rows` at `stamp`, a snapshot it covers, in a version known by `sig`; nothing when that is the version it showed last. One without rows leaves those before it standing."""
        if self.last.get(page) == sig:
            return
        when, p, t = bisect_left(self.stamps, stamp), self._word(page), table(page)
        got = dict.fromkeys(tuple(number(r.get(c)) if c in self.numbers else self._word(r.get(c)) for c in self.tables[t]) for r in rows) if t in self.tables else {}
        self.last[page] = sig
        self.versions.setdefault(t, []).append((stamp, page))
        if got:
            for x, v in zip(self.columns["fetch"].values(), (when, self._word(t), p)):
                x.append(v)
            was, into = self.live.get(p, {}), self.columns[t]
            self.live[p] = now = dict[tuple[float | None, ...], int]()
            for r in got:
                if r not in was:
                    for x, y in zip(into.values(), (when, OPEN, p, *r)):
                        x.append(np.nan if y is None else y)
                now[r] = was.get(r, len(into["until"]) - 1)
            for r in was.keys() - now.keys():
                into["until"][was[r]] = when

    def save(self) -> None:
        """Puts the whole log in the place of the file at once: a run cut off leaves the one before. Pages told again out of turn (`forget`) go back to their place in time."""
        order = np.argsort(np.array(self.columns["fetch"]["observed_at"]), kind="stable")
        columns = {t: {c: np.array(x)[order] if t == "fetch" else np.array(x) for c, x in cs.items()} for t, cs in self.columns.items() if len(cs["page"])}
        parts, head, at = list[bytes](), dict[str, Any](), 0
        def put(x: Any) -> tuple[str, int, int]:
            """Where x lies: its type, its start and its bytes, at a multiple of 8."""
            nonlocal at
            raw = x.tobytes()
            parts.append(raw + bytes(-len(raw) % 8))
            at += len(parts[-1])
            return x.dtype.str, at - len(parts[-1]), len(raw)
        head["tables"] = {t: {c: (put(_small(np.minimum(x, len(self.stamps)) if c == "until" else x)), c not in self.numbers | {"observed_at", "until"}) for c, x in cs.items()} for t, cs in columns.items()}
        for k, v in (("words", "\n".join(self.words)), ("stamps", "\n".join(self.stamps)), ("state", json.dumps({"snaps": self.snaps, "prints": self.prints, "last": self.last, "versions": self.versions}))):
            head[k] = put(np.frombuffer(v.encode(), np.uint8))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        with tmp.open("wb") as f:
            end = json.dumps(head).encode()
            f.writelines([*parts, end, len(end).to_bytes(8, "little")])
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(self.path)


def number(x: object) -> float | None:
    """The number x is, None when blank; what is neither is an error of the page."""
    return None if x is None or x == "" else float(str(x))
