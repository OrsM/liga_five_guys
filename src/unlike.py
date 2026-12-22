"""Whether what a source shows still looks like what it has shown all season. A page can be read whole and yet be wrong: a word renamed, a column gone blank, values in another unit, a
club missing, a page that no longer moves. Nothing here knows what a table means, and the season says what is usual."""
from __future__ import annotations

import collections
import sys
from pathlib import Path
from typing import Any

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # core/ sits beside src/
from core import data, forecast  # noqa: E402

__all__ = ["unlike"]

WORDS = {"team_slug", "role", "status", "position", "club", "seller", "kind", "season"}
WARM = 21


def _measures(x: dict[str, Any], still: int) -> tuple[dict[Any, float], dict[Any, float]]:
    """(the shares, the sizes) of the rows x of one table, by name or (column, word): how many rows say anything but whose they are, the days it has stood `still`, negated, the share of those
    rows that each column fills and the share of these that hold each of its WORDS; the typical size of each number, on a log scale, with both signs. Of each, too low is what is wrong."""
    filled = {c: x[c] != "" if x[c].dtype == object else np.nan_to_num(x[c]) != 0 for c in x.keys() - {"observed_at", "until", "page"}}
    says = np.sum(list(filled.values()), 0) > 1
    shares: dict[Any, float] = {"rows": float(says.sum()), "still": -still}
    sizes: dict[Any, float] = {}
    for c, some in filled.items() if says.any() else ():
        held = x[c][some & says]
        shares[c] = len(held) / shares["rows"]
        if c in WORDS:
            shares |= {(c, w): k / len(held) for w, k in collections.Counter(held.tolist()).items()}
        elif held.dtype != object and len(held):
            size = float(np.log(np.median(np.abs(held))))
            sizes |= {(c, 1): size, (c, -1): -size}
    return shares, sizes


def _known(m: tuple[dict[Any, float], dict[Any, float]], i: int, k: Any) -> bool:
    """Whether the measures m say anything of k, one of their i-th kind: the share of a word only when its column is not blank, else only what is there."""
    return m[0].get(k[0], 0.0) > 0 if i == 0 and isinstance(k, tuple) else k in m[i]


def unlike(d: dict[str, Any], tables: tuple[str, ...]) -> set[str]:
    """Those of `tables` that have, as they stand at the end of the log d, a measure under all those of the days up to a WEEK before, by more than these differ among themselves: what is wrong
    is said for a week before it is taken for usual. A table with fewer than WARM such days is not judged."""
    days = {day: i for i, day in enumerate(sorted({s[:10] for s in d["fetch"]["observed_at"].tolist()}))}
    out, today = set(), len(days) - 1
    for t in tables:
        last = [(days[day], s) for day, s in {s[:10]: s for s in data.fetches(d, t)}.items()]
        past = [_measures(data.at(d, t, s), max(0, i - before - 1)) for (before, _), (i, s) in zip([(last[0][0], ""), *last], last) if i <= today - forecast.WEEK]
        now = _measures(data.at(d, t), max(0, today - last[-1][0] - 1))
        for i in (0, 1):
            for k in {k for m in past for k in m[i]}:
                seen = [m[i].get(k, 0.0) for m in past if _known(m, i, k)]
                if len(past) >= WARM and _known(now, i, k) and now[i].get(k, 0.0) < 2 * min(seen) - max(seen) - 1e-9:
                    out.add(t)
    return out
