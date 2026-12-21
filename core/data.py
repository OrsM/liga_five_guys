"""The observation log as columns: one dict of numpy arrays per table, rows in observed_at order. The log only grows, so the columns are kept in `cache` with the
byte offset they cover, and a run reads the lines after it."""
from typing import Any
import json
import os
import pickle
import numpy as np

def load(path: str, tables: dict[str, tuple[str, ...]], cache: str, history: tuple[str, ...] = ()) -> dict[str, dict[str, Any]]:
    """The columns of `tables` ({table: columns kept}); only the tables in `history` keep every snapshot, the others the latest."""
    stamp = {p[0]: p[1] for s in json.load(open(path.replace("parsed.jsonl", "snapindex.json")))["snaps"].values() for p in s["pages"].values()}
    cols, offset = pickle.load(open(cache, "rb")) if os.path.exists(cache) else ({}, 0)
    if offset > os.path.getsize(path):
        cols, offset = {}, 0
    new: dict[str, Any] = {}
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
                at = stamp.get(o["k"].rsplit(":", 1)[0], "")
                new.setdefault(t, []).extend({"observed_at": r.get("observed_at", at), **{c: "" if r.get(c) is None else r[c] for c in tables[t]}} for r in o["r"])
    if new:
        def latest(d: dict[str, Any]) -> dict[str, Any]:
            return {c: v[d["observed_at"] == d["observed_at"][-1]] for c, v in d.items()}
        for t, r in new.items():
            add = _columns(sorted(r, key=lambda x: x["observed_at"]))
            old = cols.get(t, {})
            n_old, n_add = len(next(iter(old.values()), [])), len(next(iter(add.values())))
            cols[t] = {c: np.concatenate([old.get(c, np.full(n_old, np.nan)), add.get(c, np.full(n_add, np.nan))]) for c in dict.fromkeys([*old, *add])}
        cols = {t: d if t in history else latest(d) for t, d in cols.items()}
        pickle.dump((cols, offset), open(cache + ".tmp", "wb"), protocol=5)
        os.replace(cache + ".tmp", cache)
    return cols

def _columns(rows: list[dict[str, Any]]) -> dict[str, Any]:
    out = {}
    for c in dict.fromkeys(k for r in rows for k in r):
        v = [r.get(c, "") for r in rows]
        if c.endswith("id"):
            out[c] = np.array(v)
            continue
        try:
            out[c] = np.array([float(x) if x != "" else np.nan for x in v])
        except ValueError:
            out[c] = np.array(v)
    return out
