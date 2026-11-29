
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from datetime import date, datetime, timezone
from functools import lru_cache

__all__ = ["INSTANTS", "Row", "money", "ratio", "pct100", "count", "text", "snapshot_stamp"]

_DOT_GROUPED = re.compile(r"\d{1,3}(?:\.\d{3})+$")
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


def money(v: object) -> float | None:
    t, neg = _strip(v)
    if not t:
        return None
    mult = 1.0
    if t[-1:].upper() in ("M", "K"):
        mult = 1e6 if t[-1].upper() == "M" else 1e3
        t = t[:-1]
    dot, com = "." in t, "," in t
    if dot and com:
        degrouped = (t.replace(".", "").replace(",", ".")
                    if t.rfind(",") > t.rfind(".") else t.replace(",", ""))
    elif com:
        degrouped = t.replace(",", "") if t.count(",") > 1 else t.replace(",", ".")
    elif dot and _DOT_GROUPED.fullmatch(t):
        degrouped = t.replace(".", "")
    else:
        degrouped = t
    try:
        x = float(degrouped) * mult
    except ValueError:
        return None
    return -x if neg else x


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


def pct100(v: object) -> float | None:
    x = ratio(v)
    if x is None:
        return None
    return x * 100.0 if 0.0 <= x <= 1.0 else x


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
    """A time as the tables stamp it, in UTC: snapshot_stamp reads it back."""
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H%MZ")


def _selftest() -> None:
    row = {"s": "  x ", "blank": " ", "num": 7}
    for col, default, out in [("s", "", "x"), ("blank", "d", "d"), ("missing", "", ""),
                              ("num", "", "7")]:
        assert text(row, col, default) == out, (col, out)
    assert count("8") == count("8.0") == 8 and count("8.5") is None and count("") is None
    cases_money = {
        "2.050.000": 2050000, "35.276.000": 35276000, "700.000": 700000,
        "49.991.863\u20ac": 49991863, "6892898": 6892898, "80.000.000": 80000000,
        "1.5M": 1500000, "700K": 700000, "-468693": -468693,
        "(468693)": -468693, "-12345.0": -12345.0, "1.234,56": 1234.56,
        "1,234,567": 1234567, "": None, None: None, "n/a": None,
    }
    for raw, want in cases_money.items():
        got = money(raw)
        assert got == want or (want is None and got is None), \
            f"money({raw!r}) -> {got!r}, wanted {want!r}"

    cases_ratio = {"2.37": 2.37, "4,59": 4.59, "72%": 72.0, "-3.5": -3.5,
                   "\u2014": None, "": None}
    for raw, want in cases_ratio.items():
        got = ratio(raw)
        assert got == want or (want is None and got is None), \
            f"ratio({raw!r}) -> {got!r}, wanted {want!r}"

    for raw, want in {"0.72": 72.0, "72": 72.0, "1": 100.0, "0": 0.0,
                      "95.5": 95.5}.items():
        got = pct100(raw)
        assert got == want, f"pct100({raw!r}) -> {got!r}, wanted {want!r}"

    print("ffcore.parse self-test OK")


if __name__ == "__main__":
    _selftest()
