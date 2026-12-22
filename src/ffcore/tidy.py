from __future__ import annotations

import csv
import io
import os
from pathlib import Path
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

__all__ = ["TIDY", "root", "csv_string"]


def root() -> Path:
    """The data directory, FF_ROOT or else data/ of the tree this file is in; reports/ and store/ are beside it."""
    return Path(os.environ.get("FF_ROOT") or Path(__file__).resolve().parents[2] / "data")


TIDY = root() / "tidy"


def csv_string(rows: Iterable[Mapping[str, Any]], fieldnames: Sequence[str]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()
