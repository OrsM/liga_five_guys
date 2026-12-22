"""The observation log as columns: one dict of numpy arrays per table. A row is held once for as long as its page showed it: from `observed_at` until the first version of the page without it
(`until`, OPEN while it is still there), so any past snapshot can be read back (`at`) and none is stored. The table `fetch` has one row per page version seen. The log only grows, so the rows are
kept in `cache` with the byte offset they cover, and a run reads the lines after it; a cache of other tables, or of a log written anew (a parser changed), or one that lacks the document a page went back to, is rebuilt."""
from typing import Any
import json
import os
import pickle
import sys
import numpy as np

OPEN = "9"

class Log(dict[str, dict[str, Any]]):
    """The columns of each table; it does not change once made and is known by its identity, so what is worked out from it can be kept."""
    __hash__ = object.__hash__  # type: ignore[assignment]

def load(path: str, tables: dict[str, tuple[str, ...]], cache: str) -> Log:
    """The columns of `tables` ({table: columns kept}) and of `fetch` (observed_at, table, page). Which document a page showed at each snapshot is the index's to say: a page back to an earlier one shows it again."""
    def table(page: str) -> str:
        return "team" if page.startswith("team_") else page.rstrip("0123456789").rstrip("_")
    shown, turns = dict[str, str](), list[tuple[str, str, str]]()
    for when, snap in sorted(json.load(open(path.replace("parsed.jsonl", "snapindex.json")))["snaps"].items()):
        turns += sorted((when, p, x[0]) for p, x in snap["pages"].items() if table(p) in tables and shown.get(p) != x[0])
        shown |= {p: x[0] for p, x in snap["pages"].items()}
    mark = (tables, os.stat(path).st_ino)
    rows, offset, past, kept = pickle.load(open(cache, "rb")) if os.path.exists(cache) else ({}, 0, [], mark)
    rows, offset, past = ({}, 0, []) if kept != mark or offset > os.path.getsize(path) or turns[:len(past)] != past else (rows, offset, past)
    docs, new = dict[str, list[Any]](), turns[len(past):]
    with open(path, "rb") as f:
        f.seek(offset)
        for line in f:
            if not line.endswith(b"\n"):
                break
            offset += len(line)
            o = json.loads(line)
            if (t := table(o["k"].split(":")[0])) in tables:
                docs[o["k"].rsplit(":", 1)[0]] = [tuple("" if r.get(c) is None else sys.intern(str(r[c])) for c in tables[t]) for r in o["r"]]
    if past and any(doc not in docs for _, _, doc in new):
        os.remove(cache)
        return load(path, tables, cache)
    live: dict[str, dict[Any, Any]] = {}
    for x in [x for t in {table(page) for _, page, _ in new} for x in rows.setdefault(t, []) if x[1] == OPEN]:
        live.setdefault(x[2], {})[tuple(x[3:])] = x
    for when, page, t, got in ((when, page, table(page), docs[doc]) for when, page, doc in new if docs[doc]):
        was = live.get(page, {})
        live[page] = {r: was.get(r) or [when, OPEN, page, *r] for r in got}
        rows[t] += [x for r, x in live[page].items() if r not in was]
        for r in was.keys() - live[page].keys():
            was[r][1] = when
        rows.setdefault("fetch", []).append([when, t, page])
    if new:
        pickle.dump((rows, offset, turns, mark), open(cache + ".tmp", "wb"), protocol=5)
        os.replace(cache + ".tmp", cache)
    names = {t: ("observed_at", "until", "page", *c) for t, c in tables.items()} | {"fetch": ("observed_at", "table", "page")}
    return Log({t: {c: _column(c, v) for c, v in zip(names[t], zip(*r))} for t, r in rows.items()})

def _column(name: str, v: tuple[str, ...]) -> Any:
    """Numbers, blank as nan, when every value is one and it is no id or stamp; else text."""
    try:
        return np.array(v, object) if name.endswith("id") or name == "until" else np.array([float(x or "nan") for x in v])
    except ValueError:
        return np.array(v, object)

def fetches(d: dict[str, Any], t: str) -> list[str]:
    """The stamps at which table t was seen, in order."""
    return sorted(set(d["fetch"]["observed_at"][d["fetch"]["table"] == t]))

def at(d: dict[str, Any], t: str, when: str | None = None) -> dict[str, Any]:
    """Table t as it stood at stamp `when`; by default at the end of the log."""
    x, end = d[t], when or fetches(d, t)[-1]
    return {c: v[m] for m in [(x["observed_at"] <= end) & (x["until"] > end)] for c, v in x.items()}

def upto(d: Log, when: str) -> Log:
    """The log as it stood at stamp `when`: the rows seen by then, those that left later still there."""
    cut = {t: {c: v[x["observed_at"] <= when] for c, v in x.items()} for t, x in d.items()}
    return Log({t: x if t == "fetch" else {**x, "until": np.where(x["until"] <= when, x["until"], OPEN)} for t, x in cut.items()})
