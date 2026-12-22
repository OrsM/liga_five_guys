"""The run-status record (#173): one record of a run's progress and result, the same shape whatever started it (timer, button, look,
by hand); only its trigger differs. Published as run.json in the fantasy directory, which the report page reads; a finished run
adds its record and peak memory as one line of store/runs.jsonl, beside data/. Stamps are UTC
YYYY-MM-DDTHH:MM:SSZ, seconds are wall seconds. A stage is pending, running, done or failed (STATES). A run that is "running" and was
last stamped less than LIVE_SECONDS ago is live (the report page's 15 minutes); an older "running" is a run that was killed.

A run whose own record says done but whose wrapper then exits non-zero (the report commit or push step of lfg-run) shows done: the
record is the run's, and the wrapper's failure after the report is out is in the journal.

Commands, with the standard library only: `abandoned TRIGGER SINCE` (record_abandoned), `due` (exit 0 when lfg-watch is to start lfg.service
for a lock) and `failed` (lfg.service ended badly: say so unless its run got as far as its message)."""
from __future__ import annotations

import json
import os
import resource
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

import publish

__all__ = ["Live", "abandoned", "record_abandoned", "RunStatus", "StageStatus", "begun", "decode", "destination", "encode", "finished", "history", "last_start", "spoke", "staged", "stamp", "tell_failed"]

STATES = ("pending", "running", "done", "failed")
LIVE_SECONDS = 15 * 60


class StageStatus(NamedTuple):
    """A stage of the run: its name, its state (STATES) and the seconds it took (none until it ends)."""
    name: str
    state: str
    seconds: float | None


class RunStatus(NamedTuple):
    """trigger: what asked for the run; started, finished (none while running): stamps; outcome: "running" while
    finished is none, then "done" if every stage was, else "failed"; commit: the code commit; stages: every stage of the run, in
    order; at: the stamp of the last change, by which a reader ages a "running" it no longer believes."""
    trigger: str
    started: str
    finished: str | None
    outcome: str
    commit: str
    stages: tuple[StageStatus, ...]
    at: str


def begun(trigger: str, commit: str, names: Sequence[str], at: str) -> RunStatus:
    """The status of a run started at `at`, every stage of names pending."""
    return RunStatus(trigger, at, None, "running", commit, tuple(StageStatus(n, "pending", None) for n in names), at)


def staged(status: RunStatus, name: str, state: str, seconds: float | None, at: str) -> RunStatus:
    """status with the stage `name` in `state` (STATES) after `seconds` and stamped at; a name the run does not have changes only the stamp."""
    assert state in STATES, state
    return status._replace(stages=tuple(StageStatus(name, state, seconds) if s.name == name else s for s in status.stages), at=at)


def finished(status: RunStatus, ok: bool, at: str) -> RunStatus:
    """status when the run has finished at `at`: done if ok, else failed; the stages as they stand."""
    return status._replace(finished=at, outcome="done" if ok else "failed", at=at)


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

    def __init__(self, trigger: str, commit: str, names: Sequence[str], now: Callable[[], str]) -> None:
        self._now = now
        self._status = begun(trigger, commit, names, now())
        self._write()

    def stage(self, name: str, state: str, seconds: float | None) -> None:
        """Record that stage `name` is in `state` after `seconds`."""
        self._status = staged(self._status, name, state, seconds, self._now())
        self._write()

    def end(self, ok: bool) -> None:
        """Record that the run has finished, and log it."""
        self._status = finished(self._status, ok, self._now())
        self._write()
        _log(self._status)

    def _write(self) -> None:
        _publish(self._status)


def _publish(status: RunStatus) -> None:
    """status written whole to destination()/run.json through a temporary name renamed over it; nothing under LFG_NO_PUBLISH=1."""
    if os.environ.get("LFG_NO_PUBLISH") == "1":
        return
    path = destination() / "run.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".run.json.")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(encode(status))
        os.replace(tmp, path)
    except OSError as e:
        print("  run status not written: %s" % e, file=sys.stderr)


def _published() -> RunStatus | None:
    """The record in destination()/run.json, None when there is none to read."""
    try:
        return decode((destination() / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def history() -> Path:
    """The log of finished runs, one JSON object a line, beside the data directory FF_ROOT names (default ./data)."""
    return Path(os.environ.get("FF_ROOT", "./data")).parent / "store/runs.jsonl"


def _log(status: RunStatus) -> None:
    """status and the process's peak memory appended to history(); a write that fails is noted, never raised."""
    line = json.dumps({**json.loads(encode(status)), "peak_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)})
    try:
        history().parent.mkdir(parents=True, exist_ok=True)
        with history().open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError as e:
        print("  run not logged: %s" % e, file=sys.stderr)


def stamp() -> str:
    """Now, as a status is stamped."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _seconds_between(earlier: str, later: str) -> float:
    return (datetime.strptime(later, "%Y-%m-%dT%H:%M:%SZ") - datetime.strptime(earlier, "%Y-%m-%dT%H:%M:%SZ")).total_seconds()


def record_abandoned(trigger: str, since: str, now: Callable[[], str]) -> bool:
    """For the caller of a run of `trigger` asked for at `since` that exited with an error: publish abandoned(trigger, since, now()), unless
    the published record is the run's own (the same trigger, started at or after `since`: it got as far as its own record) or another
    run's that is live (running, stamped less than LIVE_SECONDS before now(); lfg-run waits for the run lock, so a run already going
    is not this one). A finished record of another run, a killed run's or an unreadable one is replaced: this failure is the latest
    event. True if it published."""
    seen, at = _published(), now()
    if seen is not None:
        if seen.trigger == trigger and seen.started >= since:
            return False
        if seen.outcome == "running" and _seconds_between(seen.at, at) < LIVE_SECONDS:
            return False
    _publish(abandoned(trigger, since, at))
    return True


def last_start() -> datetime | None:
    """When lfg.service was last started, None if not since the box did."""
    got = subprocess.run(["systemctl", "--user", "show", "lfg.service", "-p", "ExecMainStartTimestamp", "--value", "--timestamp=unix"],
                         capture_output=True, text=True, check=False).stdout.strip()
    return datetime.fromtimestamp(int(got[1:]), timezone.utc) if got.startswith("@") and got != "@0" else None


def spoke(status: RunStatus | None, started: datetime) -> bool:
    """Whether the run of the service that began at `started` got as far as its message, `status` being the record published: then what the
    board says stands, and if the message was not sent the run's failure is the sign of it."""
    return status is not None and status.trigger == "service" and datetime.fromisoformat(status.started) >= started and \
        any(s.name == "message" and s.state != "pending" for s in status.stages)


def tell_failed(now: datetime, started: datetime, say: Callable[[str], None] = publish.say) -> None:
    """Say that the service's run begun at `started` failed, unless it spoke."""
    if spoke(_published(), started):
        print("  the run failed after its message: nothing to add")
    else:
        say(publish.failure(publish.last_board(), now, started))


def _selftest() -> None:
    def clock(stamp: str) -> Callable[[], str]:
        def now() -> str:
            return stamp
        return now

    def blanked(r: RunStatus) -> RunStatus:
        return r._replace(trigger="", started="", finished=None, commit="", at="", stages=tuple(s._replace(seconds=None) for s in r.stages))

    names = ["parse", "board", "publish"]
    first = begun("service", "abc1234", names, "2026-12-16T10:00:01Z")
    assert first.outcome == "running" and first.finished is None and first.trigger == "service" and first.commit == "abc1234"
    assert [(s.name, s.state, s.seconds) for s in first.stages] == [(n, "pending", None) for n in names], \
        "every stage of the run is listed from the start, pending"
    mid = staged(first, "board", "running", None, "2026-12-16T10:00:05Z")
    assert [s.state for s in mid.stages] == ["pending", "running", "pending"] and mid.at == "2026-12-16T10:00:05Z", \
        "a stage change touches that stage and the stamp, nothing else"
    assert mid._replace(stages=first.stages, at=first.at) == first
    done = finished(staged(mid, "board", "done", 2.5, "t"), True, "2026-12-16T10:03:00Z")
    assert (done.outcome, done.finished) == ("done", "2026-12-16T10:03:00Z"), "done iff the run is ok"
    assert finished(mid, False, "t").outcome == "failed"
    assert finished(mid, False, "t").stages == mid.stages, "a stage that never ran stays pending"
    assert staged(first, "parse", "running", None, "t").stages[0].state == "running", "a stage is found by name"
    assert staged(first, "nope", "done", 1.0, "t") == first._replace(at="t"), "an unknown stage changes nothing"

    shape = json.loads(encode(done))
    assert sorted(shape) == ["at", "commit", "finished", "outcome", "stages", "started", "trigger"], shape
    assert shape["stages"][0] == {"name": "parse", "state": "pending", "seconds": None}
    assert decode(encode(done)) == done, "what is written reads back as the record"

    timer = finished(begun("service", "abc1234", names, "t"), True, "t")
    button = finished(begun("button", "def5678", names, "u"), True, "u")
    assert timer != button and button.trigger == "button" and blanked(timer) == blanked(button), \
        "a timer run and a button run differ only in trigger (and the times and commit)"

    gone = abandoned("button", "2026-12-16T12:00:00Z", "2026-12-16T12:01:00Z")
    assert (gone.outcome, gone.finished, gone.stages, gone.trigger) == ("failed", "2026-12-16T12:01:00Z", (), "button"), \
        "a run that failed before its stages is the same record, failed, with no stages"
    assert sorted(json.loads(encode(gone))) == sorted(shape), "one shape"

    saved = {k: os.environ.pop(k, None) for k in ("LFG_NO_PUBLISH", "LFG_PUBLISH_DEST", "LIST_DATA_DIR", "FF_ROOT")}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "fantasy"
            os.environ["LFG_PUBLISH_DEST"] = str(dest)
            os.environ["FF_ROOT"] = str(Path(tmp) / "data")
            live = Live("service", "abc1234", names, now=clock("2026-12-16T10:00:09Z"))
            assert decode((dest / "run.json").read_text()).outcome == "running", "written at the start, the directory made"
            live.stage("parse", "running", None)
            assert [s.state for s in decode((dest / "run.json").read_text()).stages] == ["running", "pending", "pending"]
            live.stage("parse", "done", 1.5)
            assert not history().exists(), "a run is logged when it ends"
            live.end(True)
            logged = json.loads(history().read_text())
            assert logged.pop("peak_mb") > 0 and logged == json.loads((dest / "run.json").read_text()), "the log line is the record and the peak"
            got = decode((dest / "run.json").read_text())
            assert got.outcome == "done" and got.stages[0] == StageStatus("parse", "done", 1.5) and got.at == "2026-12-16T10:00:09Z"
            assert sorted(p.name for p in dest.iterdir()) == ["run.json"], "written through a temporary name that is renamed away"
            def saved_record() -> RunStatus:
                return decode((dest / "run.json").read_text())

            def put(trigger: str, started: str, stamp: str, ended: bool) -> RunStatus:
                stamps = iter([started])
                made = Live(trigger, "abc1234", names, now=lambda: next(stamps, stamp))
                made.stage("parse", "running", None)
                if ended:
                    made.end(True)
                return saved_record()

            since = "2026-12-16T10:30:00Z"
            fail_at = clock("2026-12-16T10:31:00Z")
            own = put("button", "2026-12-16T10:30:05Z", "2026-12-16T10:30:06Z", False)
            assert not record_abandoned("button", since, fail_at) and saved_record() == own, "the run's own record, even running, is kept"
            put("button", "2026-12-16T10:30:05Z", "2026-12-16T10:30:30Z", True)
            assert not record_abandoned("button", since, fail_at), "the run's own finished record is kept"
            timer_live = put("service", "2026-12-16T10:20:00Z", "2026-12-16T10:30:50Z", False)
            assert not record_abandoned("button", since, fail_at) and saved_record() == timer_live, \
                "another trigger's live run, started before the wait, is not overwritten"
            timer_new = put("service", "2026-12-16T10:30:40Z", "2026-12-16T10:30:50Z", False)
            assert not record_abandoned("button", since, fail_at) and saved_record() == timer_new, \
                "another trigger's live run, started after the wait began, does not hide a failure by being taken for the run's own"
            put("service", "2026-12-16T10:30:40Z", "2026-12-16T10:30:50Z", True)
            assert record_abandoned("button", since, fail_at), "another run's finished record is replaced: this failure is the latest event"
            assert (saved_record().trigger, saved_record().outcome, saved_record().stages) == ("button", "failed", ())
            put("service", "2026-12-16T09:00:00Z", "2026-12-16T09:05:00Z", False)
            assert record_abandoned("button", since, fail_at), "a killed run's old running record is replaced"
            assert not record_abandoned("button", since, fail_at), "an abandoned record is the run's own: written once"
            begun_at = datetime.fromisoformat("2026-12-16T10:30:00Z")
            said: list[str] = []

            def after(trigger: str, started: str, state: str) -> int:
                """How many failures are told of when the published run had its message in `state`."""
                run = Live(trigger, "abc1234", [*names, "message"], now=clock(started))
                run.stage("message", state, None)
                said.clear()
                tell_failed(begun_at, begun_at, said.append)
                return len(said)
            soon = "2026-12-16T10:30:05Z"
            assert [after("service", soon, state) for state in STATES] == [1, 0, 0, 0], "silent once the run got to its message, sent or not"
            assert after("service", "2026-12-16T09:00:00Z", "done") == 1 and after("button", soon, "done") == 1, "the record of another run says nothing of this one"
            assert said == ["The 11:30 run failed: no advice from it. Look in the app."]
            (dest / "run.json").write_text("not json")
            tell_failed(begun_at, begun_at, said.append)
            assert len(said) == 2, "no record: the run failed before its stages"
            assert record_abandoned("button", since, fail_at), "an unreadable record is none"
            assert sorted(p.name for p in dest.iterdir()) == ["run.json"], "no temporary file is left"
            os.environ["LFG_NO_PUBLISH"] = "1"
            (dest / "run.json").unlink()
            Live("service", "abc1234", names, now=clock("t")).end(True)
            assert not dest.joinpath("run.json").exists(), "LFG_NO_PUBLISH=1 writes nothing"
            del os.environ["LFG_NO_PUBLISH"]
            (Path(tmp) / "blocked").write_text("a file, not a directory")
            os.environ["LFG_PUBLISH_DEST"] = str(Path(tmp) / "blocked" / "fantasy")
            Live("service", "abc1234", names, now=clock("t")).end(True)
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
        record_abandoned(sys.argv[2], sys.argv[3], stamp)
    elif sys.argv[1:] == ["due"]:
        last = publish.last_board()
        raise SystemExit(0 if last and publish.due(last, datetime.now(timezone.utc), last_start()) else 1)
    elif sys.argv[1:] == ["failed"]:
        tell_failed(datetime.now(timezone.utc), last_start() or datetime.now(timezone.utc))
    else:
        _selftest()
