"""A page to fetch: where it lives and what parses it."""
from __future__ import annotations

from typing import Any, Callable, NamedTuple

__all__ = ["Source"]


def _once(seen: set[str], key: str | None) -> bool:
    if not key or key in seen:
        return False
    seen.add(key)
    return True


class Source(NamedTuple):
    """follow(text) returns the pages a fetched page points to, queued in the same run."""
    key: str
    url: str
    parse: Callable[..., Any]
    cadence: str = "every_run"
    enabled: bool = True
    auth: bool = False
    follow: Callable[[str], list[Source]] | None = None


def _selftest() -> None:
    seen: set[str] = set()
    assert _once(seen, "a") and not _once(seen, "a") and not _once(seen, "")
    assert Source("k", "u", str).follow is None, "a page follows nothing unless it says so"
    print("ffcore.source self-test OK")


if __name__ == "__main__":
    _selftest()
