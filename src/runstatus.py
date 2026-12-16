"""The run-status record (#173): one record of a run's progress and result, the same shape whatever started it (timer, button, look,
by hand); only its trigger differs. Published as run.json in the fantasy directory, which the report page reads. Stamps are UTC
YYYY-MM-DDTHH:MM:SSZ, seconds are wall seconds."""
from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import NamedTuple

from ffcore.records import Run

__all__ = ["Live", "abandoned", "record_abandoned", "RunStatus", "StageStatus", "begun", "decode", "destination", "encode", "finished", "staged"]

STATES = ("pending", "running", "done", "failed")  # a stage's state


class StageStatus(NamedTuple):
    """A stage of the run: its name, its state (STATES) and the seconds it took (none until it ends)."""
    name: str
    state: str
    seconds: float | None


class RunStatus(NamedTuple):
    """trigger: what asked for the run (the Run row's); started, finished (none while running): stamps; outcome: "running" while
    finished is none, then "done" if the run row is ok, else "failed"; commit: the code commit; stages: every stage of the run, in
    order; at: the stamp of the last change, by which a reader ages a "running" it no longer believes."""
    trigger: str
    started: str
    finished: str | None
    outcome: str
    commit: str
    stages: tuple[StageStatus, ...]
    at: str


def begun(run: Run, names: Sequence[str], at: str) -> RunStatus:
    """The status of the run row `run` just started, every stage of names pending."""
    return RunStatus(run.trigger, run.started, None, "running", run.commit_sha, tuple(StageStatus(n, "pending", None) for n in names), at)


def staged(status: RunStatus, name: str, state: str, seconds: float | None, at: str) -> RunStatus:
    """status with the stage `name` in `state` (STATES) after `seconds` and stamped at; a name the run does not have changes only the stamp."""
    assert state in STATES, state
    return status._replace(stages=tuple(StageStatus(name, state, seconds) if s.name == name else s for s in status.stages), at=at)


def finished(status: RunStatus, run: Run, at: str) -> RunStatus:
    """status when the run row `run` has finished: its finish stamp, done if the row is ok, else failed; the stages as they stand."""
    assert run.finished is not None, run
    return status._replace(finished=run.finished, outcome="done" if run.ok else "failed", at=at)


def abandoned(trigger: str, since: str, at: str) -> RunStatus:
    """The status of a run asked for at `since` that failed before its first stage (the fetch, the self-tests): failed at `at`, no stages."""
    return RunStatus(trigger, since, at, "failed", "?", (), at)


def encode(status: RunStatus) -> str:
    """status as the JSON text that is published."""
    return json.dumps({**status._asdict(), "stages": [s._asdict() for s in status.stages]}) + "\n"


def decode(text: str) -> RunStatus:
    """The status that encode wrote as text."""
    got = json.loads(text)
    return RunStatus(**{**got, "stages": tuple(StageStatus(**s) for s in got["stages"])})


def destination() -> Path:
    """The fantasy directory the page's API serves: LFG_PUBLISH_DEST, else $LIST_DATA_DIR/fantasy, else ~/list-data/fantasy (the one
    lfg-publish copies the board to)."""
    return Path(os.environ.get("LFG_PUBLISH_DEST") or Path(os.environ.get("LIST_DATA_DIR") or Path.home() / "list-data") / "fantasy")


class Live:
    """The status of the run now in progress, written to destination()/run.json at its start and at every change, whole through a
    temporary name renamed over it; nothing is written under LFG_NO_PUBLISH=1, and a write that fails is noted, never raised (the
    status is not the report). Holds the run's one status; `now` gives the stamp of a change."""

    def __init__(self, run: Run, names: Sequence[str], now: Callable[[], str]) -> None:
        self._now = now
        self._status = begun(run, names, now())
        self._write()

    def stage(self, name: str, state: str, seconds: float | None) -> None:
        """Record that stage `name` is in `state` after `seconds`."""
        self._status = staged(self._status, name, state, seconds, self._now())
        self._write()

    def end(self, run: Run) -> None:
        """Record that the run row `run` has finished."""
        self._status = finished(self._status, run, self._now())
        self._write()

    def _write(self) -> None:
        _publish(self._status)


def _publish(status: RunStatus) -> None:
    """status written whole to destination()/run.json through a temporary name renamed over it; nothing under LFG_NO_PUBLISH=1."""
    if os.environ.get("LFG_NO_PUBLISH") == "1":
        return
    path = destination() / "run.json"
    tmp = path.with_name(".run.json.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(encode(status), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as e:
        print("  run status not written: %s" % e, file=sys.stderr)


def record_abandoned(trigger: str, since: str, now: Callable[[], str]) -> bool:
    """For the caller of a run that exited with an error: publish abandoned(trigger, since, now()) unless the published record is of a
    run started at or after `since` (the run got as far as its own record). True if it published."""
    try:
        if decode((destination() / "run.json").read_text(encoding="utf-8")).started >= since:
            return False
    except (OSError, ValueError, KeyError, TypeError):
        pass
    _publish(abandoned(trigger, since, now()))
    return True



def _selftest() -> None:
    import json
    import os
    import tempfile
    from pathlib import Path

    from ffcore.records import Run

    row = Run(3, "2026-12-16T10:00:00Z", "2026-12-16T10:00:00Z", "service", "abc1234", None, None, None)
    names = ["parse", "board", "publish"]
    first = begun(row, names, "2026-12-16T10:00:01Z")
    assert first.outcome == "running" and first.finished is None and first.trigger == "service" and first.commit == "abc1234"
    assert [(s.name, s.state, s.seconds) for s in first.stages] == [(n, "pending", None) for n in names], \
        "every stage of the run is listed from the start, pending"
    mid = staged(first, "board", "running", None, "2026-12-16T10:00:05Z")
    assert [s.state for s in mid.stages] == ["pending", "running", "pending"] and mid.at == "2026-12-16T10:00:05Z", \
        "a stage change touches that stage and the stamp, nothing else"
    assert mid._replace(stages=first.stages, at=first.at) == first
    ended = row._replace(finished="2026-12-16T10:03:00Z", ok=1)
    done = finished(staged(mid, "board", "done", 2.5, "t"), ended, "2026-12-16T10:03:00Z")
    assert (done.outcome, done.finished) == ("done", "2026-12-16T10:03:00Z"), "done iff the run row is ok"
    assert finished(mid, ended._replace(ok=0), "t").outcome == "failed", "a run row that is not ok is failed, the one truth"
    assert finished(mid, ended._replace(ok=0), "t").stages == mid.stages, "a stage that never ran stays pending"
    assert staged(first, "parse", "running", None, "t").stages[0].state == "running", "a stage is found by name"
    assert staged(first, "nope", "done", 1.0, "t") == first._replace(at="t"), "an unknown stage changes nothing"

    shape = json.loads(encode(done))
    assert sorted(shape) == ["at", "commit", "finished", "outcome", "stages", "started", "trigger"], shape
    assert shape["stages"][0] == {"name": "parse", "state": "pending", "seconds": None}
    assert decode(encode(done)) == done, "what is written reads back as the record"

    def same_but(a: RunStatus, b: RunStatus) -> bool:
        blank = {"trigger": "", "started": "", "finished": None, "commit": "", "at": ""}
        wipe = lambda r: r._replace(**blank, stages=tuple(s._replace(seconds=None) for s in r.stages))  # noqa: E731
        return wipe(a) == wipe(b)
    timer = finished(begun(row, names, "t"), ended, "t")
    button = finished(begun(row._replace(trigger="button", started="2026-12-16T11:00:00Z", commit_sha="def5678"), names, "u"),
                      ended._replace(finished="2026-12-16T11:03:00Z", trigger="button"), "u")
    assert timer != button and button.trigger == "button" and same_but(timer, button), \
        "a timer run and a button run differ only in trigger (and the times and commit)"

    gone = abandoned("button", "2026-12-16T12:00:00Z", "2026-12-16T12:01:00Z")
    assert (gone.outcome, gone.finished, gone.stages, gone.trigger) == ("failed", "2026-12-16T12:01:00Z", (), "button"), \
        "a run that failed before its stages is the same record, failed, with no stages"
    assert sorted(json.loads(encode(gone))) == sorted(shape), "one shape"

    saved = {k: os.environ.pop(k, None) for k in ("LFG_NO_PUBLISH", "LFG_PUBLISH_DEST", "LIST_DATA_DIR")}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "fantasy"
            os.environ["LFG_PUBLISH_DEST"] = str(dest)
            live = Live(row, names, now=lambda: "2026-12-16T10:00:09Z")
            assert decode((dest / "run.json").read_text()).outcome == "running", "written at the start, the directory made"
            live.stage("parse", "running", None)
            assert [s.state for s in decode((dest / "run.json").read_text()).stages] == ["running", "pending", "pending"]
            live.stage("parse", "done", 1.5)
            live.end(ended)
            got = decode((dest / "run.json").read_text())
            assert got.outcome == "done" and got.stages[0] == StageStatus("parse", "done", 1.5) and got.at == "2026-12-16T10:00:09Z"
            assert sorted(p.name for p in dest.iterdir()) == ["run.json"], "written through a temporary name that is renamed away"
            assert not record_abandoned("button", "2026-12-16T10:00:00Z", lambda: "x"), "a record of this run (started since) is kept"
            assert decode((dest / "run.json").read_text()) == got
            assert record_abandoned("button", "2026-12-16T10:30:00Z", lambda: "2026-12-16T10:31:00Z"), "none since: a failed one is written"
            assert decode((dest / "run.json").read_text()).outcome == "failed"
            (dest / "run.json").write_text("not json")
            assert record_abandoned("button", "2026-12-16T10:30:00Z", lambda: "x"), "an unreadable record is none"
            os.environ["LFG_NO_PUBLISH"] = "1"
            (dest / "run.json").unlink()
            Live(row, names, now=lambda: "t").end(ended)
            assert not dest.joinpath("run.json").exists(), "LFG_NO_PUBLISH=1 writes nothing"
            del os.environ["LFG_NO_PUBLISH"]
            (Path(tmp) / "blocked").write_text("a file, not a directory")
            os.environ["LFG_PUBLISH_DEST"] = str(Path(tmp) / "blocked" / "fantasy")
            Live(row, names, now=lambda: "t").end(ended)
            del os.environ["LFG_PUBLISH_DEST"]
            os.environ["LIST_DATA_DIR"] = tmp
            assert destination() == Path(tmp) / "fantasy", "the same directory lfg-publish copies the board to"
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v
    print("runstatus self-test OK")


if __name__ == "__main__":
    if sys.argv[1:2] == ["abandoned"]:
        from datetime import datetime, timezone
        record_abandoned(sys.argv[2], sys.argv[3], lambda: datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    else:
        _selftest()
