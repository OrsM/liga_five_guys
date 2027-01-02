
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
    Stage("message", "act:tell", False),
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
    """The last commit that changed the code: the report and data
    commits every run makes do not count."""
    try:
        return subprocess.run(
            ["git", "-C", str(repo), "log", "-1", "--format=%h", "--", ".",
             ":!data", ":!reports"],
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
    from unittest import mock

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
        for f in ("src/a.py", "reports/b.json", "data/c.csv"):
            (Path(tmp) / f).parent.mkdir(parents=True, exist_ok=True)
            (Path(tmp) / f).write_text(f)
            subprocess.run([*git, "add", f], check=True)
            subprocess.run([*git, "commit", "-qm", f], check=True)
            if f == "src/a.py":
                code = _commit(Path(tmp))
        assert code != "?" and _commit(Path(tmp)) == code, \
            "the code's commit: a report or data commit does not change it"
    with mock.patch.dict(os.environ):
        os.environ.pop("LFG_TRIGGER", None)  # the phone's button sets it: say what we want
        os.environ.pop("LFG_NO_PUBLISH", None)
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


def _log(folder: Path, days: dict[str, dict[str, list[dict[str, Any]]]], tables: dict[str, tuple[str, ...]] | None = None) -> Any:
    """The log of made-up days ({stamp: {page: rows}}), written and read as the real one is."""
    import corestage  # noqa: F401 -- puts core/ on the path
    from core import data, state
    from ffcore.store import Store
    made = Store(folder / "log.bin", tables or state.TABLES, state.NUMBERS, anew=True)
    for when, pages in days.items():
        made.cover(when, 1)
        for page, rows in sorted(pages.items()):
            made.show(when, page, when, rows)
    made.save()
    return data.load(str(made.path))


def _selftest_account() -> None:
    """Of two standing offers for a player the higher counts, whichever is listed last."""
    import corestage  # noqa: F401 -- puts core/ on the path
    import tempfile
    from core import state

    def men(**cols: list[Any]) -> list[dict[str, Any]]:
        return [dict(zip(cols, r)) for r in zip(*cols.values())]
    with tempfile.TemporaryDirectory() as tmp:
        log = _log(Path(tmp), {"2026-12-22T0900Z": {
            "api_teams": men(manager=[state.ME, "rival"], player_id=["1", "2"], player_name=["A.", "B."], player_name_full=["A", "B"], market_value=[1.0] * 2, player_team_id=["7", "8"]),
            "api_leagues": men(money=[5.0]), "api_lineup": men(player_id=["1"]),
            "api_offer": men(player_team_id=["7", "7", "7", "8"], money=[3e6, 4e6, 2e6, 9e6], status=["pending"] * 4, expires_at=["x"] * 4),
            "api_market": men(player_id=["1", "2", "3"], player_name=["A.", "B.", "C."], player_name_full=["A", "B", "C"], market_value=[1.0] * 3, sale_price=[1.0] * 3, seller=[*["marketPlayerTeam"] * 2, state.GAME], status=["on_sale"] * 3, expires_at=["x"] * 3, bid_money=[0.0] * 3)}})
    account = state.account(log)
    assert [o["money"] for o in account["offers"]] == [4e6] and account["eleven"] == ["A"], account
    assert [r["player_id"] for r in account["market"]] == ["3"], "only what the game sells can be bought, not what a manager lists"
    assert [r["player_id"] for r in state.account(log, who="rival")["squad"]] == ["2"], "any manager's squad is read the same way"


def _selftest_log() -> None:
    """The offers on the board are those the pages show: one page changed leaves the others as they stand, a page back to what it showed before shows it again, whether the rows are read at once or a snapshot at a time."""
    import corestage  # noqa: F401 -- puts core/ on the path
    import tempfile
    from core import data
    from ffcore.store import Store
    docs: dict[str, list[dict[str, Any]]] = {"none": [{"money": ""}], "low": [{"money": 1}], "high": [{"money": "2"}], "broken": []}
    shown = [("2026-01-01T0000Z", {"api_offer_1": "none", "api_offer_2": "low"}), ("2026-01-02T0000Z", {"api_offer_1": "high"}), ("2026-01-03T0000Z", {"api_offer_1": "none", "api_offer_2": "broken"})]
    want = [["", "1"], ["1", "2"], ["", "1"]]
    with tempfile.TemporaryDirectory() as tmp:
        whole, path = Store(Path(tmp) / "whole", {"api_offer": ("money",)}, {"money"}), Path(tmp) / "kept"
        for (when, pages), money in zip(shown, want):
            kept = Store(path, {"api_offer": ("money",)}, {"money"})
            for log in (kept, whole):
                log.cover(when, 1)
                for page, doc in pages.items():
                    log.show(when, page, doc, docs[doc])
                log.save()
                got = data.at(data.load(str(log.path)), "api_offer")["money"].tolist()
                assert sorted("" if x != x else "%.0f" % x for x in got) == money, (when, got)
        assert [data.at(data.load(str(path)), "api_offer", when)["page"].tolist() for when, _ in shown] == [["api_offer_1", "api_offer_2"], ["api_offer_2", "api_offer_1"], ["api_offer_2", "api_offer_1"]], "every moment is read back"
        assert data.fetches(data.load(str(path)), "api_offer") == [when for when, _ in shown], "a page that could not be read was not seen"


def _selftest_unlike() -> None:
    """A table that goes on as before is like itself; one that loses a word, a column, a club or some rows, that changes unit or stops moving is not, the next day too, and a change as large as those of the season is."""
    import corestage  # noqa: F401 -- puts core/ on the path
    import tempfile
    from datetime import date, timedelta
    from unlike import WARM, unlike
    days = [(date(2026, 9, 1) + timedelta(n)).isoformat() + "T0900Z" for n in range(WARM + 10)]
    folder = tempfile.TemporaryDirectory()

    def log(change: dict[str, Any], since: int, keep: int = 24, stop: int = 99) -> Any:
        """A page of 24 players a day whose values wander, showing `change` and its first `keep` rows from day `since` on, and not moving after day `stop`; another table is read every day."""
        def page(i: int) -> list[dict[str, Any]]:
            full = {"ff_id": list(range(24)), "club": ["a", "b", "c", "d"] * 6, "status": ["ok"] * (22 + i % 2) + ["injured"] * (2 - i % 2), "value": [n * 1e6 * (1 + i % 3 / 10) for n in range(1, 25)], **(change if i >= since else {})}
            return [dict(zip(full, r)) for r in zip(*full.values())][:keep if i >= since else 24]
        return _log(Path(folder.name), {day: {"other": [{"club": "x"}], **({"market": page(i)} if i <= stop else {})} for i, day in enumerate(days)}, {"market": ("ff_id", "club", "status", "value"), "other": ("club",)})
    last = len(days) - 1
    assert not unlike(log({}, 99), ("market",)) and not unlike(log({}, 99, stop=last - 1), ("market",)), "as before, and not read yet today"
    wrong: list[dict[str, Any]] = [{"status": [""] * 24}, {"status": ["fit"] * 24}, {"value": [0] * 24}, {"value": [n * 1e3 for n in range(1, 25)]}, {"value": [n * 1e9 for n in range(1, 25)]}, {"club": ["a", "b", "c", "e"] * 6}]
    for since in (last, last - 1, last - 5):
        assert all(unlike(log(x, since), ("market",)) for x in wrong) and unlike(log({}, since, keep=12), ("market",)), since
    assert unlike(log({}, 99, stop=last - 2), ("market",)), "a page that moved every day has not for a whole one"
    assert not unlike(log({"value": [n * 1.25e6 for n in range(1, 25)]}, last), ("market",)), "no more than the season's own ups and downs"


def _account(squad: list[tuple[Any, ...]], offers: list[dict[str, Any]], market: list[dict[str, Any]], cash: float, ends: dict[str, float], beta: float, dues: dict[str, float], credit: float, later: bool) -> dict[str, Any]:
    """An account as `decide.Table` takes it: each man with his value at the horizon, of `ends`, and at the lock, of `dues`."""
    def valued(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [dict(r, end=ends.get(r["name"], 0.0), due=dues.get(r["name"], 0.0)) for r in rows]
    return dict(squad=valued([dict(name=n, pos=pos, e=e) for n, pos, e in squad]), market=valued(market), offers=offers, cash=cash, beta=beta, credit=credit, later=later)


def _selftest_board() -> None:
    """The board of a small plan: one row a move, whether a bid stands, one meaning of gain, and the swaps only once the squad can no longer change."""
    import corestage  # noqa: F401 -- puts core/ on the path
    from datetime import datetime, timedelta, timezone
    import numpy as np
    import publish
    from core import board, decide, lineup, state

    assert publish.PAGES.keys() | publish.NEWS.keys() == state.TABLES.keys(), "every table the board rests on has its name in the message, and no other"
    close = datetime(2026, 12, 22, 21, 24, tzinfo=timezone.utc)
    places = ["POR"] + ["DEF"] * 4 + ["MED"] * 4 + ["DEL"] * 3
    squad = [dict(name="%s%d" % (pos, i), pos=pos, e=np.array([5.0 - i / 10, 5.0])) for i, pos in enumerate(places)]
    names = [str(r["name"]) for r in squad]
    offers = [dict(name=names[1], money=8e6, expires_at=close.isoformat()), dict(name=names[2], money=1e6, expires_at=close.isoformat())]

    def account(cash: float, eleven: list[str], men: list[dict[str, Any]], market: list[dict[str, Any]]) -> dict[str, object]:
        """An account whose players the app shows with the case of their names swapped."""
        return dict(cash=cash, eleven=eleven, **{k: [dict(player_name_full=r["name"], player_name=str(r["name"]).swapcase(), player_id="id " + str(r["name"])) for r in rows] for k, rows in (("squad", men), ("market", market))})
    def on_sale(name: str, placed: float, chance: float | None, value_win: float = 0.41) -> dict[str, Any]:
        return dict(name=name, pos="MED", e=np.array([6.0, 6.0]), price=3642440.0, ask=3642259.0, win=0.879, placed=placed, placed_win=chance, value=3642259.0, value_win=value_win, expires_at=close.isoformat(), ways=[(3642259.0, 0.41), (3.9e6, 0.99)])
    market = [on_sale("same", 3.65e6, 0.876), on_sale("low", 3.65e6, 0.5, 0.874), on_sale("none", 0.0, None, 0.876), dict(on_sale("off", 3.7e6, 0.9, 0.9), value=3.66e6, e=np.array([1.0, 1.0]))]

    def hunt(market: list[dict[str, Any]]) -> dict[str, Any]:
        return _account([(r["name"], r["pos"], r["e"]) for r in squad], offers, market, 5e6, {}, 0.1, {}, 0.0, False)
    search = hunt(market)
    chosen = (frozenset({names[1]}), frozenset({"same", "low", "none"}))
    assert decide.Table([search]).best()[0][1] == chosen, "the best plan of this market"

    def made(lock: datetime, eleven: list[str]) -> dict[str, list[dict[str, object]]]:
        return board.make(dict(search, acc=account(5e6, eleven, squad, market), chosen=(decide.worth(search, chosen), chosen), close=close, lock=lock, jornada=18.0))
    def debt(cash: float, offered: dict[str, float], chosen: tuple[frozenset[str], frozenset[str]]) -> dict[str, list[dict[str, object]]]:
        """The board of a squad of 14 when no close is left before the lock, its eleven the best one."""
        men = [*squad, *(dict(name="spare%d" % i, pos="MED", e=np.array([1.0, 1.0])) for i in range(2))]
        up = [dict(name=n, money=m, expires_at=close.isoformat()) for n, m in offered.items()]
        bank = _account([(r["name"], r["pos"], r["e"]) for r in men], up, [], cash, {}, 0.1, {}, 0.0, False)
        return board.make(dict(bank, acc=account(cash, names[:11], men, []), chosen=(decide.worth(bank, chosen) or 0.0, chosen), close=close, lock=close - timedelta(hours=9), jornada=18.0))
    first = made(close + timedelta(days=9), names[1:11])
    assert [r["name"] for r in first["squad"]] == [n.swapcase() for n in names] and first["lineup"]["set"] == [n.swapcase() for n in names[1:11]], "every player as the app shows him"  # type: ignore[call-overload]
    rows = {str(r["name"]).swapcase(): r for r in first["buys"]}
    near = dict(search, acc=account(5e6, names[:11], squad, [on_sale("low", 3.65e6, 0.874)]), market=hunt([on_sale("low", 3.65e6, 0.874)])["market"], chosen=(0.0, (frozenset[str](), frozenset({"low"}))), close=close, lock=close + timedelta(days=9), jornada=18.0)
    assert [r["settled"] for r in board.make(near)["buys"]] == [True], "a raise that adds next to nothing is not asked for"
    assert {n: r["settled"] for n, r in rows.items()} == {"same": True, "low": False, "none": False, "off": True}, "88% is not below 88%, 50% is; no bid stands for nothing"
    assert [n for n, r in rows.items() if r["at_value"]] == ["none"], "his value does as well by the same rule, and costs no more than the bid"
    assert [r["what"] for r in first["do"]] == ["sell", "withdraw", "bid", "bid", "bid"] and first["do"][1]["name"] == "OFF", "money is freed before it is bid; no swap while a close is left"
    assert all(any(r is x for x in (*first["buys"], *first["sells"])) for r in first["do"] if r["what"] != "withdraw"), "a move is one row"
    whole = decide.worth(search, chosen) or 0.0
    for r in first["do"][:1] + first["do"][2:]:
        name = str(r["name"]).swapcase()
        barred = dict(search, offers=[o for o in offers if o["name"] != name], market=[dict(m, price=3.65e6, win=0.5) if m["name"] == "low" == name else m for m in search["market"] if m["name"] != name or name == "low"])
        assert r["gain"] == whole - decide.Table([barred]).best()[0][0], "the plan less the best one without the move, whose other moves may differ; without a raise the bid stands as placed"
    kept = (chosen[0], chosen[1] | {"off"})
    assert first["do"][1]["gain"] is None and decide.worth(hunt([dict(m, price=3.7e6, win=0.9) if m["name"] == "off" else m for m in market]), kept) is None, "that bid cannot stand beside the others"
    sale = (frozenset({names[1], names[2]}), frozenset[str]())
    calm = debt(1.0, {names[1]: 9e6, names[2]: 9e6}, sale)
    assert not [r for r in calm["do"] if r["what"] == "field"] and all(r["xi"] for r in calm["squad"][:11]), "nothing owed: a sale can wait for after the lock, so nobody leaves the best eleven"
    owing = debt(-5e6, {names[1]: 9e6, names[2]: 9e6, "spare0": 6e6}, sale)
    assert [r["name"] for r in owing["do"] if r.get("pays")] == ["SPARE0"] and not [r for r in owing["do"] if r["what"] == "field"], "a debt is paid by the sale that costs least, though the plan makes others"
    owing = debt(-5e6, {names[1]: 9e6}, (frozenset({names[1]}), frozenset()))
    assert [(r["name"], r["out"]) for r in owing["do"] if r["what"] == "field"] == [(names[11].swapcase(), names[1].swapcase())], "the swaps are for the sales that pay"
    assert not [r for r in debt(-5e6, {names[1]: 1e6}, (frozenset(), frozenset()))["sells"] if r["pays"]], "offers that do not cover it pay nothing"

    short = [r for r in squad if r["name"] not in (names[0], names[8], names[11])]
    pending = [dict(on_sale("keeper", 3.65e6, 0.876), pos="POR"), on_sale("placed", 3.65e6, 0.876)]
    after = _account([(r["name"], r["pos"], r["e"]) for r in short], offers, pending, 8e6, {}, 0.1, {}, 0.0, False)
    assert decide.Table([after]).best()[0][1] == (frozenset(), frozenset({"keeper", "placed"})), "the sales made, the bids placed that complete the eleven stand, though neither does it alone"
    ten: list[tuple[Any, ...]] = [(r["name"], r["pos"], r["e"]) for r in squad if r["name"] not in names[2:4]]
    nobody = (frozenset[str](), frozenset[str]())
    now, then = (decide.worth(_account(ten, [], [], 0.0, {}, 0.1, {}, 1.0, later), nobody) or 0.0 for later in (False, True))
    assert 49 < now <= 50 and abs(then - now - sum(float(e[0]) for _, _, e in ten)) < 1, "a man short loses the first round only when no later close comes before its lock, and never the rounds after"

    dice = np.random.default_rng(1)
    pos, e, has = dice.choice(lineup.PLACES, 22, p=[0.4, 0.3, 0.2, 0.1]), dice.integers(1, 9, (22, 2)).astype(float), dice.random((60, 22)) < 0.8
    for later in (False, True):
        for squad_has in has:
            tops = [{p: sorted(e[squad_has & (pos == p), j].tolist())[::-1] for p in lineup.PLACES} for j in (0, 1)]
            legal = [[sum(sum(t[p][:n]) for p, n in zip(lineup.PLACES, f)) for f in lineup.FORMATIONS.tolist() if later or j or all(len(t[p]) >= n for p, n in zip(lineup.PLACES, f))] for j, t in enumerate(tops)]
            brings = decide.worth(_account([(str(n), pos[n], e[n]) for n in np.flatnonzero(squad_has)], [], [], 0.0, {}, 0.0, {}, 0.0, later), nobody)
            assert brings is not None and 0 <= sum(max(x, default=0.0) for x in legal) - brings < 2, "the best of the formations in each round, a man short a little less"
            got, eleven = lineup.best(pos[squad_has], e[squad_has, 0])
            assert later or got == max(legal[0], default=0.0) == sum(e[squad_has, 0][eleven]), "the points of the first round and the men who make them"

    last = made(close - timedelta(hours=9), names[1:11])
    swaps = [r for r in last["do"] if r["what"] == "field"]
    best = {str(r["name"]) for r in last["squad"] if r["xi"]}
    assert ({n.swapcase() for n in names[1:11]} - {r["out"] for r in swaps}) | {r["name"] for r in swaps} == best, "the swaps lead from the eleven set to the best"
    assert (last["lineup"]["formation"], last["lineup"]["set_formation"]) == ("4-4-2", "4-4-2")  # type: ignore[call-overload]
    assert [(r["name"], r["out"]) for r in swaps] == [(names[0].swapcase(), None)], "a man missing is only put in"
    assert not [r for r in made(close, [n.swapcase() for n in sorted(best)])["do"] if r["what"] == "field"], "the best is set"


def _selftest_search() -> None:
    """The plan keeps no move that it is better without, on made-up squads where adding moves alone ends in one that does."""
    import corestage  # noqa: F401 -- puts core/ on the path
    from random import Random
    import numpy as np
    from core import decide

    for seed in (53, 233, 234):
        r = Random(seed)
        squad = [("%s%d" % (p, i), p, np.array([r.uniform(2, 7), r.uniform(2, 7)])) for i, p in enumerate(["POR"] + ["DEF"] * 5 + ["MED"] * 5 + ["DEL"] * 3)]
        offers = {x[0]: r.uniform(5, 40) * 1e6 for x in squad[1:]}
        market = [dict(name="new%d" % i, pos=p, e=np.array([r.uniform(3, 9), r.uniform(3, 9)]), price=r.uniform(5, 60) * 1e6, win=r.uniform(.3, 1))
                  for i, p in enumerate(["DEF", "MED", "DEL", "MED", "DEF", "DEL", "MED"])]
        ends = offers | {str(m["name"]): float(str(m["price"])) * .95 for m in market}
        search = _account(squad, [dict(name=n, money=m) for n, m in offers.items()], market, 2e6, ends, .1, ends, 40e6, True)
        worth, (sold, bids) = decide.Table([search]).best()[0]
        less = [w for n in sold | bids for w in [decide.worth(search, (sold - {n}, bids - {n}))] if w is not None]
        assert less and max(less) <= worth + 1e-9, "a move that the plan is better without is dropped"
        small = dict(market[0], name="small", e=np.array([0.0, 0.0]), price=1e6, win=1.0)
        for placed in (0.0, 1e6):
            again = _account(squad, [dict(name=n, money=m) for n, m in offers.items()], [*market, dict(small, placed=placed)], 2e6, ends | {"small": 1.2e6}, .1, ends, 40e6, True)
            _, (sold, bids) = decide.Table([again]).best()[0]
            assert ("small" in bids) == (placed > 0) or placed and decide.worth(again, (sold, bids | {"small"})) is None, "a gain too small to ask for is no reason to withdraw the bid that has it, unless its money is wanted"


def _made_up_season(folder: Path, last: str = "9") -> Any:
    """The log up to the stamp `last` of a season of 12 jornadas, one a week from 15 August, six clubs of twelve men, seen every day at 20:45 UTC, an hour after the kickoffs. One match of jornada 7 never gets its score; one of
    jornada 9 is moved to December on 20 September; one of jornada 10 is played ahead of its time, on 23 September, and one of jornada 11 has no date from then on."""
    import corestage  # noqa: F401 -- puts core/ on the path
    from datetime import date, datetime, timedelta, timezone
    from random import Random
    from core import state

    men = [(c, i) for c in range(6) for i in range(12)]
    places = ["portero"] * 2 + ["defensa"] * 4 + ["mediocampista"] * 4 + ["delantero"] * 2
    mine = [(0, 0), (0, 2), (0, 6), (1, 2), (1, 6), (1, 10), (2, 3), (2, 7), (2, 10), (3, 3), (3, 7), (4, 2), (4, 10), (5, 6)]
    first, off, moved = datetime(2026, 8, 15, 19, tzinfo=timezone.utc), date(2026, 9, 20), datetime(2026, 9, 23, 19, tzinfo=timezone.utc)
    days = dict[str, dict[str, list[dict[str, Any]]]]()
    for day in (first - timedelta(days=20) + timedelta(days=n) for n in range(110)):
        now = day.strftime("%Y-%m-%dT2045Z")
        matches, weeks = [], dict[tuple[int, int], dict[int, int]]()
        for j in range(1, 13):
            wheel = [0, *(1 + (n + j) % 5 for n in range(5))]
            for n in range(3):
                kick: datetime | None = first + timedelta(weeks=j - 1)
                if n == 0 and day.date() >= off:
                    kick = {9: datetime(2026, 12, 20, 19, tzinfo=timezone.utc), 10: moved, 11: None}.get(j, kick)
                played = kick is not None and kick <= day
                sides = wheel[n], wheel[5 - n]
                matches.append(dict(match_id="%d-%d" % (j, n), jornada=j, home="club%d" % sides[0], away="club%d" % sides[1],
                                    score="1-0" if played and (j, n) != (7, 0) else "", kickoff="" if played and (j, n) != (7, 0) or kick is None else kick.isoformat()))
                if played:
                    for m in men:
                        if m[0] in sides:
                            weeks.setdefault(m, {})[j] = Random("%s %d" % (m, j)).randrange(12)
        worth = {m: 4000000 + 100000 * n + n + 1000 * ((7 * n + 3 * day.toordinal()) % 11) for n, m in enumerate(men)}
        name = {m: "Man%s%s Of%s" % (chr(97 + m[0]), chr(97 + m[1]), chr(97 + m[0])) for m in men}
        end = day.strftime("%Y-%m-%dT21:24:00+00:00")
        free = [m for m in men if m not in mine]
        sale = [free[(day.toordinal() * 5 + n) % len(free)] for n in range(4)]
        pages: dict[str, list[dict[str, Any]]] = {"calendario": matches,
                 "market": [dict(ff_id="f%d-%d" % m, name=name[m], position=places[m[1]], value=worth[m], club="club%d" % m[0]) for m in men],
                 "points": [dict(ff_id="f%d-%d" % m, points=sum(weeks.get(m, {}).values()), games=len(weeks.get(m, {})), season="2026/27", player_name_full=name[m]) for m in men],
                 "api_players_all": [dict(player_id="%d%02d" % m, team_id=str(m[0]), market_value=worth[m], weeks=" ".join("%d:%d" % w for w in weeks.get(m, {}).items())) for m in men],
                 "api_teams": [dict(manager=state.ME, player_id="%d%02d" % m, player_name=name[m], player_name_full=name[m], market_value=worth[m], player_team_id="7%d%02d" % m) for m in mine],
                 "api_leagues": [dict(money=5e6)], "api_lineup_38": [dict(player_id="%d%02d" % m) for m in mine[:11]],
                 "api_offer_7000": [dict(player_team_id="7%d%02d" % mine[-1], money=worth[mine[-1]], status="pending", expires_at=end)],
                 "api_activity_0": [dict(kind="buy", player_id="%d%02d" % sale[0], at=end, amount=worth[sale[0]] * 1.1)],
                 "api_market": [dict(market_id=now + str(n), player_id="%d%02d" % m, player_name=name[m], player_name_full=name[m], market_value=worth[m], sale_price=worth[m] * (0.99 + 0.01 * n), seller="marketPlayerLeague", status="on_sale", expires_at=end,
                                     bids=int(n == 0), bid_money=0.0) for n, m in enumerate(sale)],
                 **{"team_club%d" % c: [dict(team_slug="club%d" % c, player_slug="s%d-%d" % m, player_name=name[m], role="starter", start_pct=80, status="ok") for m in men if m[0] == c] for c in range(6)}}
        days[now] = pages
    return _log(folder, {when: pages for when, pages in days.items() if when <= last})


def _selftest_season() -> None:
    """The plan through a made-up season to the days after it: which jornada comes next, what each match pays, what money is worth at the end, and silence once it is over."""
    import tempfile
    import corestage  # noqa: F401 -- puts core/ on the path
    from datetime import datetime, timezone
    import numpy as np
    from core import board, data, forecast, plan, state
    from publish import message

    with tempfile.TemporaryDirectory() as tmp:
        log = _made_up_season(Path(tmp))
        looks = plan.looks(log)
        before = _made_up_season(Path(tmp), looks[70])

    def points(p: dict[str, Any], club: int, jornada: int) -> list[float]:
        """What the plan expects of the men of a club in a jornada."""
        return [float(p["e"]["f%d-%d" % (club, i)][jornada - int(p["jornada"])]) for i in range(12)]
    season = forecast.Season(log)

    def plan_at(when: str, **change: float) -> dict[str, Any]:
        return plan.make(next(plan.walk(season, [when])), [{**state.account(log, when), **change}])[0]
    early = plan_at("2026-09-30T2045Z")
    assert (early["jornada"], len(early["squad"][0]["e"]), early["beta"]) == (8, 5, 0.0), "five jornadas left: all are planned and no money is worth keeping for after them"
    assert looks == log.stamps, "an evening for each close, the last one now"
    whole = dict(zip(looks[60:80], plan.walk(season, looks[60:80])))
    apart = next(plan.walk(forecast.Season(before), looks[70:71]))
    assert all(np.allclose([*whole[looks[70]][x].values()], [*apart[x].values()]) and whole[looks[70]][x].keys() == apart[x].keys() for x in ("ends", "due")) and all(np.allclose(whole[looks[70]]["e"][k], x) for k, x in apart["e"].items()), \
        "an evening knows nothing of what came after it, and is the same alone or on the way"
    ahead, late, dateless = ((0, 1 + (4 + j) % 5) for j in (10, 9, 11))
    known = {r: dict(w.split(":") for w in ws.split()).get("10") for r, ws in zip(*(data.at(log, "api_players_all", "2026-09-30T2045Z")[c] for c in ("player_id", "weeks")))}
    assert all(points(early, c, 10) == [float(known["%d%02d" % (c, i)] or 0) for i in range(12)] for c in ahead), "a match played ahead of its jornada pays what it gave"
    assert not any(sum(points(early, c, 9)) for c in late), "a match moved after its jornada pays nothing"
    assert all(sum(points(early, c, j)) > 0 for c, j in ((late[1], 8), (dateless[1], 11))), "a match without a date is still expected"
    assert all(m["value"] == m["ask"] <= m["price"] for m in early["market"]), "the app takes no bid under a player's value, whatever the sale price says"
    assert all(m["price"] == m["ask"] for m in early["market"][1:]), "with closes to come nobody is bid far over the least that is likely to win: the money saved buys points later"
    assert [j for j, _ in season.rounds(data.minute("2026-10-12T2045Z"))] == [1, 2, 3, 4, 5, 6, 7, 8, 9], "neither a score that never comes nor a match moved away holds a jornada back"
    end = plan_at("2026-10-30T2045Z")
    assert (end["jornada"], len(end["squad"][0]["e"]), end["beta"]) == (12, 1, 0.0) and sum(points(end, 0, 12)) > 0, "the last jornada"
    assert all(m["price"] == m["ask"] or m["price"] % 10000 == 0 and m["price"] > m["ask"] for m in end["market"]) and any(m["price"] > m["ask"] for m in end["market"]), "at the last close money is good for nothing else"
    over = plan_at("2026-11-01T2045Z")
    made = {"generated_at": "2026-11-01T20:46Z", "unread": [], "sources": [], **board.make(over)}
    assert over["chosen"] == (0.0, (frozenset(), frozenset())) and made["do"] == [], "the season over, nothing to do"
    assert message(made, datetime(2026, 11, 1, 20, 47, tzinfo=timezone.utc)) == "", "nor to say"


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest_runs()
        _selftest_log()
        _selftest_unlike()
        _selftest_account()
        _selftest_board()
        _selftest_search()
        _selftest_season()
        for _stage in STAGES:
            assert callable(call(_stage.spec)), _stage.name
        assert [st.name for st in STAGES] == ["parse", "board", "publish", "message"], "the board goes out once it is made, then its message"
        assert [st.makes for st in STAGES] == sorted((st.makes for st in STAGES), reverse=True), \
            "the stages that make the report come first"
        print("run.py selftest OK (%d stages)" % len(STAGES))
        raise SystemExit(0)
    raise SystemExit(main(sys.argv[1:]))
