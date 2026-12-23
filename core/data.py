"""The observation log, as src/ffcore/store.py writes it: a table is columns of small numbers, mapped from the file and read when used; a text is the place of its word. A row is held once for as long as its page
showed it: from `observed_at` until the first version of the page without it (`until`, OPEN while it is still there), so any past snapshot can be read back (`at`) and none is stored. The table `fetch` has one row per page version seen."""
from bisect import bisect_right
from collections.abc import Iterator, Mapping
from typing import Any
import json
import numpy as np

OPEN = "9"

class Table(Mapping[str, Any]):
    """The columns of a table, each made of its places in `of` when asked for: numbers, blank as nan, or text."""
    def __init__(self, held: dict[str, Any], of: dict[str, Any]) -> None:
        self.held, self.of = held, of
    def __getitem__(self, c: str) -> Any:
        x, words = self.held[c], self.of.get(c)
        return x.astype(float) if words is None else words[np.minimum(x.astype(int), len(words) - 1) if c == "until" else x]
    def __iter__(self) -> Iterator[str]:
        return iter(self.held)
    def __len__(self) -> int:
        return len(self.held)
    def take(self, m: Any) -> Table:
        """The rows m."""
        return Table({c: x[m] for c, x in self.held.items()}, self.of)

class Log(dict[str, Table]):
    """The tables up to the last of `stamps`; it does not change once made and is known by its identity, so what is worked out from it can be kept."""
    __hash__ = object.__hash__  # type: ignore[assignment]
    def __init__(self, stamps: list[str], tables: Mapping[str, Table]) -> None:
        times = np.array([*stamps, OPEN], object)
        super().__init__({t: Table(x.held, {**x.of, "observed_at": times, **({"until": times} if "until" in x else {})}) for t, x in tables.items()})
        self.stamps = stamps

def load(path: str) -> Log:
    """The log in the file `path`."""
    file = np.memmap(path, np.uint8, "r")
    head = json.loads(file[-8 - int.from_bytes(file[-8:].tobytes(), "little"):-8].tobytes())
    def part(kind: str, start: int, size: int) -> Any:
        return file[start:start + size].view(kind)
    words, stamps = (part(*head[x]).tobytes().decode().split("\n") for x in ("words", "stamps"))
    said = np.array(words, object)
    return Log(stamps, {t: Table({c: part(*at) for c, (at, _) in cs.items()}, {c: said for c, (_, text) in cs.items() if text}) for t, cs in head["tables"].items()})

def fetches(d: Log, t: str) -> list[str]:
    """The stamps at which table t was seen, in order."""
    x = d["fetch"]
    return [d.stamps[i] for i in np.unique(x.held["observed_at"][x["table"] == t]).tolist()]

def at(d: Log, t: str, when: str = OPEN) -> Table:
    """Table t as it stood at stamp `when`; by default at the end of the log."""
    x, i = d[t], bisect_right(d.stamps, when) - 1
    return x.take(np.flatnonzero((x.held["observed_at"] <= i) & (x.held["until"] > i)))

def upto(d: Log, when: str) -> Log:
    """The log as it stood at stamp `when`: the rows seen by then, those that left later still there."""
    n = bisect_right(d.stamps, when)
    return Log(d.stamps[:n], {t: x.take(slice(int(np.searchsorted(x.held["observed_at"], n)))) for t, x in d.items()})
