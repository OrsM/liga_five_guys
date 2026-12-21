"""The observation log as columns: one dict of numpy arrays per table, rows in observed_at order, a text column holding each distinct string once. The log only grows, so the columns are kept
in `cache` with the byte offset they cover, and a run reads the lines after it; a cache of other tables or columns is rebuilt."""
from typing import Any
import json
import os
import pickle
import sys
import numpy as np

def load(path: str, tables: dict[str, tuple[str, ...]], cache: str, history: tuple[str, ...] = ()) -> dict[str, dict[str, Any]]:
    """The columns of `tables` ({table: columns kept}); only the tables in `history` keep every snapshot, the others the latest."""
    stamp = {p[0]: p[1] for s in json.load(open(path.replace("parsed.jsonl", "snapindex.json")))["snaps"].values() for p in s["pages"].values()}
    cols, offset, *kept = pickle.load(open(cache, "rb")) if os.path.exists(cache) else ({}, 0)
    if offset > os.path.getsize(path) or kept != [tables, history]:
        cols, offset = {}, 0
    new: dict[str, dict[str, list[str]]] = {}
    with open(path, "rb") as f:
        f.seek(offset)
        for line in f:
            if not line.endswith(b"\n"):
                break
            offset += len(line)
            o = json.loads(line)
            t = o["k"].split(":")[0]
            t = t.rsplit("_", 1)[0] if t[-1].isdigit() else t
            t = "team" if t.startswith("team_") else "match" if t.startswith("match_") else t
            if t in tables:
                at = {"observed_at": stamp.get(o["k"].rsplit(":", 1)[0], "")}
                for c, v in new.setdefault(t, {c: [] for c in ("observed_at", *tables[t])}).items():
                    v += ["" if x is None else sys.intern(str(x)) for x in (r.get(c, at.get(c)) for r in o["r"])]
    for t, r in new.items():
        order = sorted(range(len(r["observed_at"])), key=r["observed_at"].__getitem__)
        cols[t] = {c: _column(c, [v[i] for i in order], cols.get(t, {}).get(c)) for c, v in r.items()}
        if t not in history:
            cols[t] = {c: v[cols[t]["observed_at"] == cols[t]["observed_at"][-1]] for c, v in cols[t].items()}
    if new:
        pickle.dump((cols, offset, tables, history), open(cache + ".tmp", "wb"), protocol=5)
        os.replace(cache + ".tmp", cache)
    return dict(cols)

def _column(name: str, new: list[str], old: Any) -> Any:
    """Column `old` (None at first) with `new` after it: numbers, blank as nan, when every value is one and it is not an id; else text."""
    if not name.endswith("id") and (old is None or old.dtype != object):
        try:
            add = np.array([float(x) if x != "" else np.nan for x in new])
            return add if old is None else np.concatenate([old, add])
        except ValueError:
            pass
    return np.array([sys.intern(x) for x in ([] if old is None else old.tolist()) + new], object)
