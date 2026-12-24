# liga_five_guys

Advice for a five-manager LaLiga Fantasy league: who to field, who to buy, and who to sell to pay for them. It maximises
expected points. You act on the account; the tool only lists players for sale.
Personal use; don't redistribute the scraped data.

## Where it runs

On the Asus box under systemd, from this working tree. `tools/lfg-run` runs the self-tests (once per code) and the fetch,
then `src/run.py`, then commits and pushes the report. The page is notes.lemonworlds.com/fantasy.

    systemctl --user list-timers | grep lfg     # what runs when
    systemctl --user start lfg.service          # run now
    journalctl --user -u lfg.service -n 50      # what happened
    tail -3 store/runs.jsonl                    # the last runs: trigger, outcome, seconds a stage, peak memory

| unit | what it does |
|---|---|
| `lfg` (10:00, 22:35), `lfg-flip` (21:45) | the whole run |
| `lfg-look` (22:04, 22:14, 22:19) | reads the app again before the auctions close, makes the board anew, and sends a message when it asks for something the board before did not |
| `lfg-act` (when a move is tapped on the page or on a link of the message) | places, changes or withdraws the bid or accepts the offer in the app, if the board still asks for it, answers on the page and has the board made anew (`lfg-look.path`). Nothing else ever does |
| `lfg-list` (every 5 min) | lists every squad player that has no listing |
| `lfg-watch` (at once, and every minute) | runs when the page's Refresh was pressed (`lfg-watch.path`: the app alone first, then the whole run), and once in the 3 hours before the lock |

The app login renews itself twice a day and lasts while it does; when it cannot, the phone says so half a day
before it ends. Then: `PYTHONPATH=src uv run python -m ffcore.auth --login`, and what it prints.

The units are in `tools/systemd` (`systemctl --user link` each, `enable --now` the timers and paths). After a disk loss: clone the repo to the same place,
link `tools/lfg-run` and `lfg-watch` into `~/.local/bin`, log in again, link the units; the first parse takes some minutes, so
run it by hand (`tools/locked-run env PYTHONPATH=src uv run python src/ingest.py parse`). GitHub has everything but `store/runs.jsonl` and the login.
Give a worktree its own `.venv`: `uv run` installs the project it runs in into the venv it uses.

## How it works

    fetch    src/ingest.py     pages -> data/raw/ (append-only archive); sources.py says what, ffcore/ holds the parsers
    parse    src/ingest.py     raw pages -> data/tidy/log.bin, each fact once (ffcore/store.py); a changed parser reads its own pages again
    board    core/             the log -> reports/decisions.json
    publish  src/publish.py    the board -> the page (~/list-data/fantasy), and the message -> the phone

`core/` is the engine, 600 lines at most (with `src/corestage.py`). Each layer can be improved alone:

- `data`: the log as columns; a row is held once with the span its page showed it, so any past moment reads back exactly.
- `ids`: the app's players linked to futbolfantasy's, by market value, then by name within the club.
- `forecast`: every player's points in every round left (one ridge over all rounds ahead: his record, the team news as
  fresh as now, the fixture), and his market value. Nothing in it knows about the account.
- `clearing`: the chance each bid wins and the best bid, from every closed listing, the ones nobody bought included (87%): the
  bids the page shows on the player (just before the close none means a rival buys 3% of the time, one or more 98%), his value
  and its movement. The lowest bid the game takes is the market value when that is under the asking price.
- `decide`, `lineup`: the search over offers to accept and players to bid on. A plan is worth its expected points over every
  way its bids can win or lose: the best eleven's points up to a horizon, plus what the wealth held there still buys. The
  only limits are the game's: 24 players, a legal eleven, debt to 20% of team value repaid before the lock.
- `plan`: the one plan, `make(evening, account)`: the service (`corestage`) asks it of the real account, `tools/replay.py` of played ones. `board`: its shape for the page
  and the message. `do` is the plan: sales, then placed bids to withdraw, then bids by gain, and,
  once no close is left before the lock, the line-up swaps from the eleven set to the best one; a sale marked `pays` clears a
  debt before the lock. `buys` is every player on
  sale and `sells` every offer. A move's `gain` is the plan's worth with it minus without it, the other moves unchanged;
  null means the plan is not allowed that way. For a raise or a withdrawal the other side is the bid left as it stands.
  Players are named as the app shows them.

`src/act.py` lists players for sale; it sends no bid and accepts no offer. Run status is `src/runstatus.py`.

## What reaches the phone

One message (`publish.message`): what is still open before the next deadline, tonight's close or the lock, whichever is first.

- A run in the 3 hours before a deadline always sends one, even "Nothing to do": the 21:45 run before the close, and the
  run `lfg-watch` starts before the lock. No message then means something is broken.
- It has the sales to accept, the bids to place, raise or withdraw, the cash left if every bid wins, and who to field.
  A bid is given to the euro, with its chance at the player's market value (`value`), which 41 of the 62 bids from 1 Nov to
  22 Dec equal to the euro; when that does as well, the message says to bid it.
  A bid already placed is not asked for again unless its chance of winning is below the advised one.
- Any other run is silent, unless no close is left before the lock and the round would score 0.
- If a page of the app could not be read, or the run failed, it says so and gives no advice. It also says when the app login is about to
  end (at any hour, once) and when the reports have not reached GitHub for a day.
- The box cannot say that it is off or without internet: then there is no message.
- "Careful" comes before the advice when a public source was not read, or no longer looks as it has all season (`src/unlike.py`).
- Refresh and a run with `LFG_NO_PUBLISH=1` send nothing; a look (22:04, 22:14, 22:19) only what is new.

## The game's rules, as measured

- **The lock** is the start of the jornada's main block of matches; a match moved more than about 4 days away does not
  move it (17 of 17 jornadas: the app's week changes at that kickoff, and did not on 2 December when two matches of
  jornada 23 were played). Who joins after the lock cannot play that jornada; who is sold after it still scores.
- **A match played ahead of its jornada** pays its points to who fields the player at that jornada's lock, even one bought
  after the match (jornada 6). The points are in the app already and are planned as known. **A match moved after its jornada**
  pays nobody (jornada 6: 55 points before and after it was played).
- **Points are paid only with cash at 0 or more at the lock and a full legal eleven**; otherwise the jornada scores 0.
- **No automatic substitutions** (12 of 12 jornadas): a starter who does not play scores 0.
- **Each jornada pays 100,000 x the team's points**, about 04:40 Madrid after its last match. The other +100k or +200k
  credits are the daily bonus, two of 100,000 each for an advert, claimed by hand; the evening message says how many are left.
- **Auctions close at 22:24**, and the game's offers come then, for listed players only, good until the next close. A
  rival's direct offer lasts 48 h. Offers centre on market value (sd about 6%) and one night's
  says nothing about the next, so waiting for a good one pays.
- **Market values change once a day**, by the first morning snapshot.
- **Bids** may total cash plus 20% of team value. The squad holds 24, bids counted.
- **Clauses** are paid at once with no approval and no protection after a transfer. The tool does not use them.

Measured and left out: the jornada payment (about 0.5% of the points term) and holding out for a better offer (loses points in the season
that ends). Release clauses are never recommended (decided).

## Checking a change

    tools/gate --changed    # per commit: ruff, frontiers, mypy, the self-tests of the changed modules
    tools/gate --full       # before a merge
    tools/locked-run CMD    # any other heavy job, behind the shared lock and memory cap
    PYTHONPATH=src uv run python tools/replay.py data/tidy/log.bin             # every idea of tools/ideas.py: its forecasts against what came, then the season for those not left out
    PYTHONPATH=src uv run python tools/replay.py data/tidy/log.bin end NAME    # one idea, or another checkout, told that the season ends with the last finished jornada

    PYTHONPATH=src uv run python tools/past.py data/tidy/log.bin ARCHIVE OUT SEED   # the whole season 2024-25 as a log for replay.py, played to its last jornada: judge there what trades money for points
    PYTHONPATH=src uv run python tools/replay.py PAST... 105                   # several of those logs taken together, from mid December: what decides

An engine change goes in when it scores more points in the replay than the engine it replaces, on a copy of the log. The
season that ends decides: there the money left over buys nothing, so its points are the whole account.
