# liga_five_guys

A forecasting-and-decision system for a LaLiga Fantasy league. State and open work live in the GitHub issues (`gh issue list --state open --limit 40`; milestones give the order); there is no handoff file. How it runs, the engine and the game's rules are in `README.md`.

## This tree is production

- The systemd timers run from this working tree and each run commits `report:` commits. Never leave it red or dirty.
- Code changes are made in a git worktree and merged when green. Verify on a copy of `data/tidy` with `FF_ROOT` and `LFG_PUBLISH_DEST` pointing at it (scratch under `~/.cache`, never `/tmp`, never `data/`). Delete scratch copies when done.
- Each finished run adds one line to `store/runs.jsonl` (`src/runstatus.py`). The log (`data/tidy/log.bin`, each fact once) is written by `ingest.parse` and read only by `core/data.py`. Nothing opens a database.
- Do not touch the account (bids, accepting offers) without Miguel's explicit go.

## Principles

1. **Discuss before code.** Build when told to go. On a mathematical problem, the formulation is written and agreed first.
2. **Structure and Interpretation of Computer Programs.**
   - Data has constructors and selectors. No reading a row by position (`r[1]`, `k, _, m, *_`); use a named type.
   - `core/` is the engine, capped at 600 lines with `src/corestage.py`; forecast, availability and decision stay separate and each is improvable alone. `src/` fetches, parses, publishes and acts (`tools/frontiers.py` checks its imports: a module may not import a later layer).
   - A procedure is a black box named for what it computes. Compose small general procedures.
   - A docstring states the contract (what goes in, what comes out, what must hold), nothing else. No other comments.
3. **One concept, one place.** Extend the canonical code; no second copy, no ad-hoc script with its own matching. Store a fact once. An optimisation has one objective in one place. No meta variables: what should be forecast is forecast, nothing is hand-picked.
4. **Simplest correct change.** Old code is not the spec; old numbers are a score to beat, not to match.
5. **Tests assert general behaviour and invariants**, not one fixture's wording. Untested changes do not go live.
6. **Profile before commit.** Time the board on a scratch copy; a slowdown is a regression.
7. **Judge by decisions**, on `tools/replay.py`: an idea is a line in `tools/ideas.py`, never a script of its own. A model change is for better buys, sales and elevens, not a narrower error.

## Working by issues

- One issue is one change with one owner of each file it touches. Every issue states Goal, Scope (files), Done when (a command and its expected result), Not in scope.
- Labels: `needs-discussion` means no code until Miguel has agreed the written formulation; `haiku-ready` means specified tightly enough for a small model.
- `waiting-on-miguel` means blocked on a decision or action only Miguel can take: ask, do not start. `gh issue list --label waiting-on-miguel` is the list.
- What a session learns goes on the issue it belongs to, as a dated comment with the evidence; something with no issue gets one.
- Milestones give the order. Within a milestone, lower numbers first unless "Depends on" says otherwise.
- A commit names what is now true, in the repo's style, and cites its issue. Close an issue only with the evidence its "Done when" asks for.

## Handing an issue to an agent

- The issue carries the brief: the file (one, or two) it may touch, numbered steps, the exact verify commands and the output expected. "Stop and report" is an accepted outcome.
- Scopes of agents running together do not overlap. Each has its own worktree and `TMPDIR` under `~/.cache` (`/tmp` is a small tmpfs).
- Agent worktrees start from `origin/main`: push main before spawning.
- The brief names these commands: `tools/gate --changed` per commit, `tools/gate --full` before the merge.
- On a copy, bring `data/tidy/log.bin` along: without it every raw snapshot is parsed again (minutes).
- Every heavy or long job that is not `lfg.service` runs bare through `tools/gate` or `tools/locked-run CMD` (the shared lock and `tools/capped`, `LFG_CAP`, default 1500M): never an uncapped job, and never your own `flock` or `capped` chain around the gate. The box has 3.8 GB: on 2026-11-17 an uncapped sweep run made the OOM killer take down the Remote Control server and archive the phone session. Run at most two heavy jobs at once.
- Report the lock wait apart from the run time (the gate and `tools/locked-run` print both): a slow run behind another job is not a slow change.
- Never run a tool against the live `data/` or `store/`: use a scratch copy, with `FF_ROOT` under `~/.cache`.
- Three levels. Small models do the issues, in swarms. A mid-size pickup agent reads their reports and diffs against the brief and the principles and sorts each issue: good, another small-model turn (it writes the corrected brief), or blocked. The main session writes the briefs, merges what is good, and takes what is blocked to Miguel.
- Before a brief is posted, the main session runs its verify command on main and checks every fact it names (a name exists, a file is where it says). A wrong brief costs a whole turn.
- At most two small-model turns on an issue; then it is blocked.
- The main session reviews every diff against the principles before merging; the pickup's verdict is advice.
- Merge under the run lock: `flock ~/.local/state/lfg/run.lock git merge --ff-only <branch>`.
- A live run may be triggered at any time to unblock a measurement (`systemctl --user start lfg.service`); no need to wait for a timer.

## Checks

```
tools/gate --changed     # per commit: ruff, frontiers, mypy and the suites of the changed modules (full when it cannot map)
tools/gate --full        # before a merge: ruff, frontiers, mypy and every suite
```

Run the gate bare: it takes the shared lock and the memory cap itself, and prints the flock wait, the run time and the peak memory. Any other heavy job goes through `tools/locked-run CMD`, at most two at once. The gate's only tests of `core/` are those in `src/run.py` (the log, the account, the board's shape): check a change there with `mypy --strict core` and `tools/replay.py` too, and compare the board before and after.

Run Python with `PYTHONPATH=src ~/.local/bin/uv run --frozen python <file> --selftest`.
