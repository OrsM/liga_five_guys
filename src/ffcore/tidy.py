from __future__ import annotations

import csv
import io
import os
from pathlib import Path
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

__all__ = ["ROOT", "TIDY", "REPORTS", "input_path", "csv_string"]

ROOT = Path(os.environ.get("FF_ROOT", "./data"))
TIDY = ROOT / "tidy"
REPORTS = Path(os.environ.get("LFG_REPORTS", "reports"))


def input_path(name: str) -> Path:
    p = Path("inputs") / name
    return p if p.exists() else Path(name)


def csv_string(rows: Iterable[Mapping[str, Any]], fieldnames: Sequence[str]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()
