"""The wall clock (pinnable with LFG_NOW) and Madrid time."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone, tzinfo
from ffcore.parse import snapshot_stamp

__all__ = ["MADRID", "run_now"]

def _madrid() -> tzinfo:
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("Europe/Madrid")
    except Exception:                                    # pragma: no cover
        return timezone(timedelta(hours=2))


MADRID = _madrid()


def run_now() -> datetime:
    """The wall clock (LFG_NOW when pinned): what a live run sets t to."""
    pinned = os.environ.get("LFG_NOW", "").strip()
    when = snapshot_stamp(pinned) if pinned else datetime.now(timezone.utc)
    if when is None:
        raise ValueError("LFG_NOW=%r is not a time (2026-10-07T0934Z)" % pinned)
    return when


def _selftest() -> None:
    assert run_now().tzinfo is timezone.utc
    os.environ["LFG_NOW"] = "2026-08-20T0900Z"
    assert run_now() == snapshot_stamp("2026-08-20T0900Z")
    del os.environ["LFG_NOW"]
    assert run_now().year >= 2026
    print("ffcore.clock self-test OK")


if __name__ == "__main__":
    _selftest()
