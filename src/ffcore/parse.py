
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from datetime import date, datetime, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

__all__ = ["INSTANTS", "MADRID", "Row", "ratio", "count", "text", "snapshot_stamp"]

MADRID = ZoneInfo("Europe/Madrid")

_CLEAN = str.maketrans({"\u00a0": "", " ": "", "\u202f": ""})


# A row as a parser builds it, before it is written to a table.
Row = dict[str, Any]


def _strip(v: object) -> tuple[str, bool]:
    if v is None:
        return "", False
    t = str(v).strip().translate(_CLEAN)
    t = t.replace("\u20ac", "").replace("EUR", "").replace("eur", "")
    if not t:
        return "", False
    neg = t.startswith("-") or (t.startswith("(") and t.endswith(")"))
    t = t.lstrip("+-").strip("()")
    return t, neg


def ratio(v: object) -> float | None:
    t, neg = _strip(v)
    if not t:
        return None
    t = t.replace("%", "").replace(",", ".")
    if t in {"-", "\u2014", ".", ""}:
        return None
    try:
        x = float(t)
    except ValueError:
        return None
    return -x if neg else x


def text(row: Mapping[str, Any], col: str, default: str = "") -> str:
    v = row.get(col) or ""
    v = v.strip() if isinstance(v, str) else str(v).strip()
    return v if v else default


def count(v: object) -> int | None:
    """A whole number as a table cell holds it ("8", "8.0"), or None."""
    x = ratio(v)
    return None if x is None or x != int(x) else int(x)


INSTANTS = 1 << 17


@lru_cache(maxsize=INSTANTS)
def snapshot_stamp(s: str) -> datetime | None:
    """The instant (UTC) of the digits of a snapshot stamp (2026-11-01T2224Z, seconds optional): every non-digit, a zone
    offset included, is dropped and the wall time read as UTC; None when the digits are not a date. A pure function of its
    text: memoised, at most INSTANTS texts held."""
    digits = re.sub(r"\D", "", s or "")
    if len(digits) < 8:
        return None
    try:
        return datetime(
            int(digits[:4]), int(digits[4:6]), int(digits[6:8]),
            int(digits[8:10]) if len(digits) >= 10 else 0,
            int(digits[10:12]) if len(digits) >= 12 else 0,
            tzinfo=timezone.utc)
    except ValueError:
        return None


def year_for(month: int, seen: date, start: int) -> int:
    """The year of a month named on a page seen on `seen`, read inside the
    twelve months that begin at month `start`: July for a season's fixtures,
    last month for a date still to come."""
    return seen.year - (seen.month < start) + (month < start)


def stamp(when: datetime) -> str:
    """A time as the tables stamp it, in UTC, to the second, so that two reads in one minute are two: snapshot_stamp reads it back."""
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H%M%SZ")


def _selftest() -> None:
    first, next_ = (datetime(2026, 12, 23, 21, 27, s, tzinfo=timezone.utc) for s in (5, 6))
    assert stamp(first) < stamp(next_) and snapshot_stamp(stamp(next_)) == next_.replace(second=0), "a second read in the same minute has its own stamp, in order"
    row = {"s": "  x ", "blank": " ", "num": 7}
    for col, default, out in [("s", "", "x"), ("blank", "d", "d"), ("missing", "", ""),
                              ("num", "", "7")]:
        assert text(row, col, default) == out, (col, out)
    assert count("8") == count("8.0") == 8 and count("8.5") is None and count("") is None
    cases_ratio = {"2.37": 2.37, "4,59": 4.59, "72%": 72.0, "-3.5": -3.5,
                   "\u2014": None, "": None}
    for raw, want in cases_ratio.items():
        got = ratio(raw)
        assert got == want or (want is None and got is None), \
            f"ratio({raw!r}) -> {got!r}, wanted {want!r}"

    print("ffcore.parse self-test OK")


if __name__ == "__main__":
    _selftest()
