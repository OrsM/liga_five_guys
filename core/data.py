"""The observation log as columns: one dict of numpy arrays per table. A row is held once for as long as its page showed it: from `observed_at` until the first version of the page without it
(`until`, OPEN while it is still there), so any past snapshot can be read back (`at`) and none is stored. The table `fetch` has one row per page version seen. The log only grows, so the rows are
kept in `cache` with the byte offset they cover, and a run reads the lines after it; a cache of other tables, or of a log written anew (a parser changed), is rebuilt."""
from typing import Any
import json
import os
import pickle
import sys
import numpy as np

OPEN = "9"

def load(path: str, tables: dict[str, tuple[str, ...]], cache: str) -> dict[str, dict[str, Any]]:
    """The columns of `tables` ({table: columns kept}) and of `fetch` (observed_at, table, page)."""
    stamp = {p[0]: p[1] for s in json.load(open(path.replace("parsed.jsonl", "snapindex.json")))["snaps"].values() for p in s["pages"].values()}
    mark = (tables, os.stat(path).st_ino)
    rows, offset, kept = pickle.load(open(cache, "rb")) if os.path.exists(cache) else ({}, 0, mark)
    rows, offset = ({}, 0) if kept != mark or offset > os.path.getsize(path) else (rows, offset)
    new: list[Any] = []
    with open(path, "rb") as f:
        f.seek(offset)
        for line in f:
            if not line.endswith(b"\n"):
                break
            offset += len(line)
            o = json.loads(line)
            page = o["k"].split(":")[0]
            t = "team" if page.startswith("team_") else page.rstrip("0123456789").rstrip("_")
            if t in tables and o["r"]:
                new.append((o["r"][0].get("observed_at", stamp.get(o["k"].rsplit(":", 1)[0], "")), page, t, [tuple("" if r.get(c) is None else sys.intern(str(r[c])) for c in tables[t]) for r in o["r"]]))
    if new and rows and min(new)[0] < rows["fetch"][-1][0]:
        os.remove(cache)
        return load(path, tables, cache)
    live: dict[str, dict[Any, Any]] = {}
    for x in [x for t in {n[2] for n in new} for x in rows.setdefault(t, []) if x[1] == OPEN]:
        live.setdefault(x[2], {})[tuple(x[3:])] = x
    for when, page, t, got in sorted(new, key=lambda n: n[:2]):
        was = live.get(page, {})
        live[page] = {r: was.get(r) or [when, OPEN, page, *r] for r in got}
        rows[t] += [x for r, x in live[page].items() if r not in was]
        for r in was.keys() - live[page].keys():
            was[r][1] = when
        rows.setdefault("fetch", []).append([when, t, page])
    if new:
        pickle.dump((rows, offset, mark), open(cache + ".tmp", "wb"), protocol=5)
        os.replace(cache + ".tmp", cache)
    names = {t: ("observed_at", "until", "page", *c) for t, c in tables.items()} | {"fetch": ("observed_at", "table", "page")}
    return {t: {c: _column(c, v) for c, v in zip(names[t], zip(*r))} for t, r in rows.items()}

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
    """Table t as it stood at stamp `when`; by default its last fetch, only the pages seen in that fetch."""
    x, f, end = d[t], d["fetch"], when or fetches(d, t)[-1]
    m = (x["observed_at"] <= end) & (x["until"] > end)
    if when is None:
        m &= np.isin(x["page"].astype(str), f["page"][(f["table"] == t) & (f["observed_at"] == end)].astype(str))
    return {c: v[m] for c, v in x.items()}

def upto(d: dict[str, Any], when: str) -> dict[str, Any]:
    """The log as it stood at stamp `when`: the rows seen by then, those that left later still there."""
    cut = {t: {c: v[x["observed_at"] <= when] for c, v in x.items()} for t, x in d.items()}
    return {t: x if t == "fetch" else {**x, "until": np.where(x["until"] <= when, x["until"], OPEN)} for t, x in cut.items()}
