
from __future__ import annotations

import collections
import importlib
import json
import os
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

from publish import PUBLISHED
from runstatus import Live, RunStatus, decode, history


class Stage(NamedTuple):
    """A stage of a run: its name, the function (module:name) that does it and whether it makes the report (a failure
    ends the run)."""
    name: str
    spec: str
    makes: bool


def with_publishes(stages: Sequence[Stage], published: Mapping[str, str] = PUBLISHED) -> list[Stage]:
    """stages with a publish stage after each stage that writes a published file (published: file -> writer stage): named
    "publish" after the first writer, "publish-<writer>" after any other. A later one repeats the earlier copy (idempotent)
    and adds what its writer made."""
    writers = set(published.values())
    out: list[Stage] = []
    for st in stages:
        out.append(st)
        if st.name in writers:
            first = not any(o.spec == "publish:main" for o in out)
            out.append(Stage("publish" if first else "publish-" + st.name, "publish:main", False))
    return out


# Every run, in order. A stage that makes the report stops the run when it fails; one after it (the report is out)
# is noted and the run goes on. The board goes out right after it is made and again after each later stage that writes
# a published file, so the site shows this run's files, none of them waiting on a slower stage.
STAGES: list[Stage] = with_publishes([
    Stage("parse", "ingest:parse", True),
    Stage("board", "corestage:main", True),
])



def call(spec: str) -> Callable[..., object]:
    mod, fn = spec.split(":")
    return getattr(importlib.import_module(mod), fn)


def _sample(hits: collections.Counter[str], stop: threading.Event, tid: int) -> None:
    while not stop.wait(0.25):
        f, at = sys._current_frames().get(tid), "(outside src/)"  # noqa: SLF001 -- the sampler needs another thread's frame
        while f is not None:
            if "/src/" in f.f_code.co_filename:
                at = "%s:%s" % (f.f_code.co_filename.rsplit("/src/", 1)[1],
                                f.f_code.co_name)
                break
            f = f.f_back
        hits[at] += 1


def _utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _commit(repo: Path = Path(".")) -> str:
    """The last commit that changed the code: the report, data and input
    commits every run makes do not count."""
    try:
        return subprocess.run(
            ["git", "-C", str(repo), "log", "-1", "--format=%h", "--", ".",
             ":!data", ":!reports", ":!inputs"],
            capture_output=True, text=True, check=True).stdout.strip() or "?"
    except (OSError, subprocess.CalledProcessError):
        return "?"


def main(argv: list[str], every: Sequence[Stage] = STAGES) -> int:
    """Run the stages argv names (all by default). The run's status (runstatus) is published at its start, at each stage's start
    and end, and at its end, when it is logged: done only if every stage was. 1 if a stage that makes the report failed."""
    live = Live(os.environ.get("LFG_TRIGGER", "service"), _commit(), [s.name for s in _selected(argv, every)], _utc)
    failed: list[tuple[str, bool]] = [("", True)]
    try:
        failed = _stages(argv, every, live.stage)
    finally:
        live.end(not failed)
    return 1 if any(made for _n, made in failed) else 0


def _selected(argv: list[str], every: Sequence[Stage]) -> list[Stage]:
    """The stages of every that argv names, in the order it names them (all, in order, when it names none)."""
    want = [a for a in argv if not a.startswith("-")]
    return sorted((s for s in every if s.name in want), key=lambda s: want.index(s.name)) if want else list(every)


def _stages(argv: list[str], every: Sequence[Stage],
            on_stage: Callable[[str, str, float | None], None] = lambda *_: None) -> list[tuple[str, bool]]:
    """The stages that failed, each with whether it makes the report (the first such ends the run). on_stage(name, state, seconds)
    is told when a stage starts ("running") and when it ends ("done" or "failed", with its seconds)."""
    stages = _selected(argv, every)

    started, times, failed = time.time(), [], []
    for name, spec, makes in stages:
        t0 = time.time()
        on_stage(name, "running", None)
        print("%s" % name, flush=True)
        hits: collections.Counter[str] = collections.Counter()
        stop = threading.Event()
        threading.Thread(target=_sample, daemon=True, args=(
            hits, stop, threading.get_ident())).start()
        try:
            call(spec)()
        except SystemExit as e:
            if e.code:
                print("  FAILED: %s exited %s" % (name, e.code))
                failed.append((name, makes))
        except Exception:
            traceback.print_exc()
            print("  FAILED: %s" % name)
            failed.append((name, makes))
        stop.set()
        on_stage(name, "failed" if failed and failed[-1][0] == name else "done", time.time() - t0)
        if failed and failed[-1][0] == name:
            if makes:
                return failed
            continue
        times.append((time.time() - t0, name))
        if times[-1][0] > float(os.environ.get("LFG_SLOW_S", 8)):
            print("  slow %s, where: %s" % (name, "  ".join(
                "%d%% %s" % (100 * v // sum(hits.values()), k)
                for k, v in hits.most_common(5))))

    print("  %s" % "  ".join("%s %.1fs" % (n, t) for t, n in times))
    print("  %d stages in %.1fs" % (len(times), time.time() - started))
    return failed


def _selftest_runs() -> None:
    import tempfile
    import types

    fake = types.ModuleType("fake_stages")

    def boom() -> None:
        raise RuntimeError("stage broke")

    def killed() -> None:
        raise SystemExit(1)
    fake.counted = lambda: {"rows": 7}  # type: ignore[attr-defined]
    fake.quiet = lambda: None  # type: ignore[attr-defined]
    fake.boom = boom  # type: ignore[attr-defined]
    fake.killed = killed  # type: ignore[attr-defined]
    sys.modules["fake_stages"] = fake
    with tempfile.TemporaryDirectory() as tmp:
        git = ["git", "-C", tmp, "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*git[:3], "init", "-q"], check=True)
        for f in ("src/a.py", "reports/b.json", "data/c.csv", "inputs/d.ini"):
            (Path(tmp) / f).parent.mkdir(parents=True, exist_ok=True)
            (Path(tmp) / f).write_text(f)
            subprocess.run([*git, "add", f], check=True)
            subprocess.run([*git, "commit", "-qm", f], check=True)
            if f == "src/a.py":
                code = _commit(Path(tmp))
        assert code != "?" and _commit(Path(tmp)) == code, \
            "the code's commit: a report, data or input commit does not change it"
    asked = os.environ.pop("LFG_TRIGGER", None)  # the phone's button sets it: say what we want
    root = os.environ.get("FF_ROOT")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["FF_ROOT"] = str(Path(tmp) / "data")
            os.environ["LFG_PUBLISH_DEST"] = str(Path(tmp) / "fantasy")
            statuses: list[RunStatus] = []
            def last_status() -> RunStatus:
                statuses.append(decode((Path(tmp) / "fantasy" / "run.json").read_text()))
                return statuses[-1]
            ok_stages = [Stage("count", "fake_stages:counted", True), Stage("quiet", "fake_stages:quiet", False)]
            assert main([], ok_stages) == 0
            timer_run = last_status()
            assert timer_run.outcome == "done" and [(s.name, s.state) for s in timer_run.stages] == [("count", "done"), ("quiet", "done")]
            assert all(s.seconds is not None for s in timer_run.stages) and timer_run.finished is not None
            assert main([], [Stage("count", "fake_stages:counted", True),
                             Stage("boom", "fake_stages:boom", True),
                             Stage("quiet", "fake_stages:quiet", False)]) == 1
            stopped = last_status()
            assert (stopped.trigger, stopped.outcome, [(s.name, s.state) for s in stopped.stages]) == (
                "service", "failed", [("count", "done"), ("boom", "failed"), ("quiet", "pending")]), \
                "a stage that makes the report failing ends the run: the later stages stay pending"
            os.environ["LFG_TRIGGER"] = "button"
            assert main([], [Stage("boom", "fake_stages:boom", False),
                             Stage("quiet", "fake_stages:quiet", False)]) == 0, \
                "a stage after the report failing does not fail the run's exit"
            ended_status = last_status()
            assert (ended_status.trigger, ended_status.outcome, [(s.name, s.state) for s in ended_status.stages]) == (
                "button", "failed", [("boom", "failed"), ("quiet", "done")]), "the run's status says what failed, and it is the run's"
            assert main([], [Stage("killed", "fake_stages:killed", False)]) == 0 and last_status().outcome == "failed"
            assert main([], ok_stages) == 0
            button_run = last_status()
            assert button_run.trigger == "button" and timer_run.trigger == "service" and \
                timer_run._replace(trigger="", started="", finished=None, commit="", at="", stages=()) == \
                button_run._replace(trigger="", started="", finished=None, commit="", at="", stages=()) and \
                [(s.name, s.state) for s in timer_run.stages] == [(s.name, s.state) for s in button_run.stages], \
                "a timer run and a button run of the same stages differ only in trigger, times and commit"
            runs = [json.loads(line) for line in history().read_text().splitlines()]
            assert [(r["outcome"], r["trigger"]) for r in runs] == [
                ("done", "service"), ("failed", "service"), ("failed", "button"), ("failed", "button"), ("done", "button")], \
                "every run is logged once, in order, with how it was asked for: LFG_TRIGGER, else the service"
            assert all(r["commit"] and r["peak_mb"] for r in runs), "commit and memory recorded"
    finally:
        os.environ.pop("LFG_PUBLISH_DEST", None)
        os.environ.pop("LFG_TRIGGER", None)
        if asked is not None:
            os.environ["LFG_TRIGGER"] = asked
        if root is None:
            os.environ.pop("FF_ROOT", None)
        else:
            os.environ["FF_ROOT"] = root


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest_runs()
        for _stage in STAGES:
            assert callable(call(_stage.spec)), _stage.name
        _names = [st.name for st in STAGES]
        assert len(_names) == len(set(_names)), "duplicate stage"
        assert {"parse", "board", "publish"} <= set(_names), _names
        _pubs = [i for i, st in enumerate(STAGES) if st.spec == "publish:main"]
        _writer = {st.name: i for i, st in enumerate(STAGES)}
        for _file, _w in PUBLISHED.items():
            assert any(_writer[_w] < i for i in _pubs), "%s: a publish stage runs after its writer %s" % (_file, _w)
            assert _writer[_w] < _pubs[-1], "%s: its writer %s does not run after the last publish" % (_file, _w)
        assert len({STAGES[i].name for i in _pubs}) == len(_pubs), "publish stages have distinct names"
        assert [st.name for st in with_publishes(STAGES[:1] + [Stage("x", "m:f", False)], {"a": "x", "b": "parse"})] == [
            "parse", "publish", "x", "publish-x"], "one publish stage after each writer, derived from the mapping"
        _script = Path.home() / ".local/bin/lfg-publish"
        assert not _script.is_file() or all(f in _script.read_text() for f in PUBLISHED), \
            "lfg-publish copies every file in PUBLISHED"
        assert [st.makes for st in STAGES] == sorted((st.makes for st in STAGES), reverse=True), \
            "the stages that make the report come first"
        print("run.py selftest OK (%d stages)" % len(STAGES))
        raise SystemExit(0)
    raise SystemExit(main(sys.argv[1:]))
