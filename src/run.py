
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
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, NamedTuple

from runstatus import Live, RunStatus, decode, history, stamp


class Stage(NamedTuple):
    """A stage of a run: its name, the function (module:name) that does it and whether it makes the report (a failure
    ends the run)."""
    name: str
    spec: str
    makes: bool


# Every run, in order. A stage that makes the report stops the run when it fails; one after it (the report is out)
# is noted and the run goes on.
STAGES = [
    Stage("parse", "ingest:parse", True),
    Stage("board", "corestage:main", True),
    Stage("publish", "publish:main", False),
    Stage("message", "publish:tell", False),
]


LATE = 3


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
    and end, and at its end, when it is logged: done only if every stage was. 1 if a stage that makes the report
    failed, LATE if only one after it did (the report is made, to be committed before the caller fails)."""
    live = Live(os.environ.get("LFG_TRIGGER", "service"), _commit(), [s.name for s in _selected(argv, every)], stamp)
    failed: list[tuple[str, bool]] = [("", True)]
    try:
        failed = _stages(argv, every, live.stage)
    finally:
        live.end(not failed)
    return 1 if any(made for _n, made in failed) else LATE if failed else 0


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
                             Stage("quiet", "fake_stages:quiet", False)]) == LATE, \
                "a stage after the report failing lets the rest go on, and is told apart"
            ended_status = last_status()
            assert (ended_status.trigger, ended_status.outcome, [(s.name, s.state) for s in ended_status.stages]) == (
                "button", "failed", [("boom", "failed"), ("quiet", "done")]), "the run's status says what failed, and it is the run's"
            assert main([], [Stage("killed", "fake_stages:killed", False)]) == LATE and last_status().outcome == "failed"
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


def _selftest_account() -> None:
    """Of two standing offers for a player the higher counts, whichever is listed last."""
    import corestage  # noqa: F401 -- puts core/ on the path
    import numpy as np
    from core import state

    def table(page: str, **cols: list[Any]) -> dict[str, Any]:
        n = len(next(iter(cols.values())))
        text: Any = object
        return {k: np.array(v, text if isinstance(v[0], str) else float) for k, v in {"observed_at": ["1"] * n, "until": ["9"] * n, "page": [page] * n, **cols}.items()}
    pages = ("api_teams", "api_leagues", "api_offer", "api_market", "api_lineup", "calendario")
    log = {"fetch": {"observed_at": np.array(["1"] * 6, object), "table": np.array(pages, object), "page": np.array(pages, object)},
           "api_teams": table("api_teams", manager=[state.ME], player_id=["1"], player_name_full=["A"], market_value=[1.0], player_team_id=["7"]),
           "api_leagues": table("api_leagues", money=[5.0]), "api_lineup": table("api_lineup", player_id=["1"]), "calendario": table("calendario", jornada=[1.0], score=[""]),
           "api_offer": table("api_offer", player_team_id=["7", "7", "7", "8"], money=[3e6, 4e6, 2e6, 9e6], status=["pending"] * 4, expires_at=["x"] * 4),
           "api_market": table("api_market", player_id=["2"], player_name_full=["B"], market_value=[1.0], sale_price=[1.0], seller=["s"], status=["sold"], expires_at=["x"], bid_money=[0.0])}
    account = state.account(log)
    assert [o["money"] for o in account["offers"]] == [4e6] and account["eleven"] == ["A"], account


def _selftest_board() -> None:
    """The board of a small plan: one row a move, whether a bid stands, one meaning of gain, and the swaps only once the squad can no longer change."""
    import corestage  # noqa: F401 -- puts core/ on the path
    from datetime import datetime, timedelta, timezone
    import numpy as np
    from core import board, decide

    close = datetime(2026, 12, 22, 21, 24, tzinfo=timezone.utc)
    places = ["POR"] + ["DEF"] * 4 + ["MED"] * 4 + ["DEL"] * 3
    squad = [dict(name="%s%d" % (pos, i), pos=pos, e=np.array([5.0 - i / 10, 5.0])) for i, pos in enumerate(places)]
    names = [str(r["name"]) for r in squad]
    offers = [dict(name=names[1], money=8e6, expires_at=close.isoformat()), dict(name=names[2], money=1e6, expires_at=close.isoformat())]

    def on_sale(name: str, placed: float, chance: float | None) -> dict[str, object]:
        return dict(name=name, pos="MED", e=np.array([6.0, 6.0]), price=3642440.0, ask=3642259.0, win=0.879, placed=placed, placed_win=chance, expires_at=close.isoformat())
    market = [on_sale("same", 3.65e6, 0.876), on_sale("low", 3.65e6, 0.874), on_sale("none", 0.0, None), on_sale("off", 3.7e6, 0.9)]
    search = decide.Search([(r["name"], r["pos"], r["e"]) for r in squad], offers, market, 5e6, {}, 0.1, {}, 0.0)
    chosen = (frozenset({names[1]}), frozenset({"same", "low", "none"}))

    def made(lock: datetime, eleven: list[str]) -> dict[str, list[dict[str, object]]]:
        return board.make(dict(acc=dict(cash=5e6, eleven=eleven), search=search, chosen=(search.worths([chosen])[0], chosen), squad=squad, offers=offers, market=market, close=close, lock=lock, jornada=18.0))
    def debt(cash: float, offered: dict[str, float], chosen: tuple[frozenset[str], frozenset[str]]) -> dict[str, list[dict[str, object]]]:
        """The board of a squad of 14 when no close is left before the lock, its eleven the best one."""
        men = [*squad, *(dict(name="spare%d" % i, pos="MED", e=np.array([1.0, 1.0])) for i in range(2))]
        up = [dict(name=n, money=m, expires_at=close.isoformat()) for n, m in offered.items()]
        bank = decide.Search([(r["name"], r["pos"], r["e"]) for r in men], up, [], cash, {}, 0.1, {}, 0.0)
        return board.make(dict(acc=dict(cash=cash, eleven=names[:11]), search=bank, chosen=(bank.worths([chosen])[0], chosen), squad=men, offers=up, market=[], close=close, lock=close - timedelta(hours=9), jornada=18.0))
    first = made(close + timedelta(days=9), names[1:11])
    rows = {str(r["name"]): r for r in first["buys"]}
    assert {n: r["settled"] for n, r in rows.items()} == {"same": True, "low": False, "none": False, "off": True}, "88% is not below 88%, 87% is; no bid stands for nothing"
    assert rows["none"]["amount"] == 3650000, "rounded up to 0.01 million, never under the price"
    assert [r["what"] for r in first["do"]] == ["sell", "bid", "bid", "bid", "withdraw"] and first["do"][-1]["name"] == "off", "no swap while a close is left"
    assert all(any(r is x for x in (*first["buys"], *first["sells"])) for r in first["do"][:-1]), "a move is one row"
    for r in (*first["buys"], *first["sells"]):
        sold, bought = chosen
        other = (sold ^ {str(r["name"])}, bought) if r["what"] == "sell" else (sold, bought ^ {str(r["name"])})
        gap = search.worths([chosen])[0] - search.worths([other])[0]
        assert r["gain"] == ((gap if r["plan"] else -gap) if search.allowed(other) else None), "the plan with the move less without it"
    assert first["sells"][0]["gain"] is None, "without that sale the bids cannot be paid"
    sale = (frozenset({names[1], names[2]}), frozenset[str]())
    calm = debt(1.0, {names[1]: 9e6, names[2]: 9e6}, sale)
    assert not [r for r in calm["do"] if r["what"] == "field"] and all(r["xi"] for r in calm["squad"][:11]), "nothing owed: a sale can wait for after the lock, so nobody leaves the best eleven"
    owing = debt(-5e6, {names[1]: 9e6, names[2]: 9e6, "spare0": 6e6}, sale)
    assert [r["name"] for r in owing["do"] if r.get("pays")] == ["spare0"] and not [r for r in owing["do"] if r["what"] == "field"], "a debt is paid by the sale that costs least, though the plan makes others"
    owing = debt(-5e6, {names[1]: 9e6}, (frozenset({names[1]}), frozenset()))
    assert [(r["name"], r["out"]) for r in owing["do"] if r["what"] == "field"] == [(names[11], names[1])], "the swaps are for the sales that pay"
    assert [r["label"] for r in owing["do"] if r["what"] == "field"] == ["Field %s for %s" % (names[11], names[1])]
    assert not [r for r in debt(-5e6, {names[1]: 1e6}, (frozenset(), frozenset()))["sells"] if r["pays"]], "offers that do not cover it pay nothing"

    last = made(close - timedelta(hours=9), names[1:11])
    swaps = [r for r in last["do"] if r["what"] == "field"]
    best = {str(r["name"]) for r in last["squad"] if r["xi"]}
    assert (set(names[1:11]) - {r["out"] for r in swaps}) | {r["name"] for r in swaps} == best, "the swaps lead from the eleven set to the best"
    assert [(r["name"], r["out"], r["label"]) for r in swaps] == [(names[0], None, "Field " + names[0])], "a man missing is only put in"
    assert not [r for r in made(close, sorted(best))["do"] if r["what"] == "field"], "the best is set"


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest_runs()
        _selftest_account()
        _selftest_board()
        for _stage in STAGES:
            assert callable(call(_stage.spec)), _stage.name
        assert [st.name for st in STAGES] == ["parse", "board", "publish", "message"], "the board goes out once it is made, then its message"
        _script = Path.home() / ".local/bin/lfg-publish"
        assert not _script.is_file() or "decisions.json" in _script.read_text(), "lfg-publish copies the board"
        assert [st.makes for st in STAGES] == sorted((st.makes for st in STAGES), reverse=True), \
            "the stages that make the report come first"
        print("run.py selftest OK (%d stages)" % len(STAGES))
        raise SystemExit(0)
    raise SystemExit(main(sys.argv[1:]))
