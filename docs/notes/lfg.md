# liga_five_guys: everything we know, once (2026-11-06)

Merged on 2026-11-06 from `simplify.md`, `model.md`, `plan.md`, `gain.md`, `plan-datasette.md`, `next-steps.md` and the working
agreements in memory. Each section says where it came from `[source]`. Nothing is deleted yet: the last section lists
what this draft leaves out and why. Review it; what you cut here is cut for good once the old files go.

**The aim:** maximise expected points (decided 2026-11-22; not the chance of finishing first). The tool is a decision aid: it ranks moves, builds a plan, and a phone page
shows it. You act on the account; the tool never does.

---

## 1. The rules the plan lives under [model]

- Points go to the owner only if **cash ≥ 0 at the lock** and with a **full legal eleven** (one of `rules.SHAPES`: one
  keeper, 3–5 defenders, 3–5 midfielders, 1–3 forwards). Fewer than 11 players, or a shape that is not legal, scores
  nothing for that jornada: there is no partial eleven (`eleven.legal`, `eleven.points` is `None` then).
- **Everything freezes at the start of the jornada's main block: the first kickoff of its largest cluster of kickoffs with
  consecutive gaps of at most `rules.BLOCK_GAP` (4) days, ties to the earliest cluster (`rules.main_block`), the same moment for
  every player** (`season_facts.jornada_calendar`'s `lock`, the one owner; its `end` is the block's last kickoff). A moved match
  (advanced or postponed, further than that from the block) sets neither lock nor end: j6 had Celta-Real Sociedad advanced to 09-03
  and Levante-Athletic postponed to 10-21; the app locked at the block's start 09-15 (the eleven then scored the 55 paid, at
  the 09-03 kickoff 43), and in j1 the four postponed matches moved nobody's `team_points` either (08-25..28, 09-03..04, 10-20..23), but j1 is not derivable from the rule: it has blind results, so no end and no known kickoffs, `counts` counts every one of its matches, and its points are unverified. The rule reproduces the lock of the other 11
  observed jornadas (all kickoffs within 4 days); BLOCK_GAP is bracketed by the data (gaps 2.0 d at most inside a block, 6.0 d at least
  to a moved match), a match moved 3 to 5 days is untested (#157). A match that counts as played after the jornada's `end` (`season_facts.counts`, the one definition, read once per game by `season_facts.games`) counts for no one: it is no fixture of the jornada in the forecast (no expected points, no `later` in the credit), does not keep the jornada open (`Calendar.state`, `next`, `jornadas.rounds_at`'s rem and behind), and its points and squad are not in `counted` / `player_jornadas` (`Season.scored`: j6's postponed 10-21 match, 117 points of 32 players, paid nothing). `scored`, `season_record` and the rates still read what the player did there (`scored` is what a player did, `counted` what was paid; grading and the credit read `counted`, the forecast's rates `scored`). `counts` is coupled to the block: a changed `rules.BLOCK_GAP`, or a jornada whose block is unclear (`unclear_blocks`: the tie goes to the earliest cluster), changes which matches count. That a postponed match pays nothing rests on one observation (j6: the eleven at the block start summed 62, Ryan's 7 points among them, the credit paid was 55). A match advanced before the block and already played when the jornada locks is no fixture of the forecast, so its points are known, not forecast: `season_facts.known_points` gives them (jornadas that lock after the cut, clubs that have played) and `decision.cells_at` is the one reader that puts them beside the forecast's cells, so every valuation, lineup advice and sale reads them as the jornada's points (j6 at the lock: Celta's three of the eleven, 22 points, were valued 0 and the best eleven benched them, 33 against the 55 fielded; grading's calibration reads the forecast's cells alone). Two blemishes: the points of a match are fetched some hours after its result (about 11), so until then a played match's players count as known 0 (the same 0 as before this rule, no worse); and a points row of None reads 0. One ASSUMPTION, unmeasured for bought players: the jornada pays the eleven fielded at the lock including the points a player scored before he was bought; j6 shows it only for players already owned. A transfer between the match and the cut is read through the player's current club. A move counts for the jornadas that lock after it is made
  (`rules.in_force`); a player who joins after the lock cannot play that jornada, one sold after it still scores it. Cash
  must be >= 0 at each lock, counting the moves made by it; if not, the whole jornada scores 0. **The cash deadline and the late
  flag use the earliest known kickoff of the jornada (`Calendar.deadline`), not the block's start: the loss is asymmetric (a whole
  jornada voided if the app locks earlier than the block rule says), so the deadline is the earlier moment, conservative when the block
  rule is right and protective when the first kickoff is the lock.** They differ only for a jornada with a match moved before its
  block (today j23, 12-02 18:00Z against 2027-02-07). A jornada whose clusters of kickoffs are near-equal (the largest under twice the
  next, `rules.block_is_clear`) is a guess and is told by the health stage. A jornada with a blind result has no lock, deadline or end.
- The objective is expected points (not the chance of finishing first). Placed bids can be raised, lowered or withdrawn.
- A bid may total cash plus `DEBT_SHARE` (20%) of team value (`rules.bid_limit`): a second check, on a value that
  moves daily. Bids are checked against it when placed.
- The squad holds `SQUAD_MAX` = 24, **bids counted** (the app refuses more).
- The game offers only for **listed** players, one offer at each daily close; a game offer expires at the next close; a rival's direct offer lasts 48 h, and every pending offer counts
  (`decision_facts` takes the highest).
  Unlisted players have no sale until listed (list before the last close before the lock, or there is none).
- A buy whose auction closes after the jornada's earliest known kickoff plays none of that jornada (`late_arrivals`, from `Calendar.deadline`).
- **The app does NOT auto-substitute.** The points paid for a jornada are exactly the realised points of the eleven fielded at the lock: a starter who plays 0 minutes is not replaced by a bench player, even a legal same-position one (measured on j2-j13: 12 of 12 jornadas pay the starters only, diff 0; 4 informative cases: j2, j5, j11, j12). The bench earns nothing after the lock; its only value is as a choice at the lock. So a bench depth term in V is not warranted (injury flags known at the lock are already in the cells; rotation cannot be known), and the hindsight best eleven of realised scores overstates the value of depth.
- Clauses are paid at once; no protection after a transfer; one shield a matchday. Clause buys of rivals' players are
  not used and not priced for now. Not modelled: rivals taking your players (exposure), `buyout_until`; the shield flag
  (`playerTeam.isShielded`) is dropped by the parser and was never true in 302 sampled rows.

**Clocks.** Price changes once a day at the first morning snapshot (verified on 20,498 of 20,498 player-days).
Offers are created at the daily close, 22:24 CET; auctions close 22:24:00. Forecast, fieldable and points change per
jornada; the **lock** is the checkpoint.

**Moves and when they take effect** (verified in the data):

| Move | Window ends | Effect |
|---|---|---|
| bid | the auction closes | won: cash leaves and the player joins within one snapshot of the close |
| sale to an offer | the offer expires (the next close) | pays at once |
| list | now | the first offer comes at the next close |
| field | the lock | at the lock |

Not established: whether the game ever buys an unlisted player itself, a bid's tie-breaks, whether a line-up edit
after the lock is possible. Each jornada pays 100,000 x the team's points about 04:40 Madrid after its last match (section 3b);
the further +100k or +200k credits on most days are a daily bonus claimed by hand in the app, not a model input.

## 2. What the machine models, and the measured facts [model, plan-datasette]

**State, derived and never stored twice:** the squad (owner = me), cash (the ledger's fold), the eleven (the best legal
eleven of the fieldable squad), a manager's standing (points of his squad). "Now" is an argument (the cut), a
backtest is the same expression at an earlier t, "what if I had moved otherwise" is a different input, not a changed
world (after SICP). [simplify]

**Offers (my listed players, 25 Aug – 5 Nov):**
- Every listing leads to an offer, one at each close while listed. (A first reading, "49% of nights", counted 3,425
  empty polls; retracted.)
- offer / value: mean 0.997, sd 0.057 (0.87–1.12), noise around 1.0, not player-specific.
- Next night's best offer against this night's: +0.006 of value, sd 0.073: waiting for a better offer is worth nothing
  on average; its risk is the amount, not whether one comes.

**Price rule** (34k player-days): a smoothed trend of the last three updates (weights .4/.4/.2), not the last one.
Ownership, recent points and value level add nothing. MAE h=1 0.73 → 0.58. [plan-datasette 5.6]

**Forecast:** each player's cell per jornada (`pts` if he plays, chance `p`) and his season; beats a plain average
(error 2.78 vs 3.05, r 0.58 vs 0.50). `SHRINK_K` 4 → 8 (better in 4 of 4 jornadas; p_win moves with the plan
unchanged). Availability constants: nothing to gain (tenth of a percent). The Python tier is not where the time is: do
not port it to SQL for speed.

**Rivals:** they buy what the model likes (117 purchases, forecast at the 0.80 percentile) but do not outscore their
static squads (−3.6 a jornada): no drift to fit; competition for targets is already in the bid-premium rule.
Difference between you and a rival is calibrated (z sd 0.94); single totals are over-dispersed (a jornada moves every
squad together). `p_win` itself is not validated (one season, one outcome). [plan-datasette 5.7, 6.1]

**Evidence limits:** the evidence is the outcomes (player points in a jornada: ~4,655 next-jornada outcomes over 7
jornadas, +~700 a week), not the number of snapshots replayed. A 0.01 rmse difference is not resolvable (paired 95%
interval about ±0.18 in squared error). Only the flagged-player gain is established (+0.289, n=601). Every claim is
made with a paired interval or not made. [plan-datasette 5.1a]

## 3. Architecture: five layers, one sweep [simplify]

Each layer reads the facts and earlier layers' exports only, and is judged by its own test and measure.

| # | Layer | Contract | Measure |
|---|---|---|---|
| 1 | Ingest | observations: every `src_*` row typed and read once; the facts of a cut (squads, cash, ledger, listings, offers, auction outcomes, prices, calendar) | parser health |
| 2 | Forecast | `forecast_facts.cell(player, jornada, pts, p)` and the price fold, from the facts at a cut | RMSE and r, next jornada and five ahead |
| 3 | Decision | the opportunities, the sales and the funding of a buy at a cut; the win chance is the fixed table `ffcore/auction_table.py` | checks: cash >= 0 at the lock, squad <= cap, legal eleven |
| 4 | Board | `decisions.json` (the phone's JSON) | correctness only |
| 5 | Grading | replays the same sweep at past cuts | its own |

**The sweep.** `loader.load` reads storage once (observations, identity, league, knobs, earlier opportunity records)
into a `Loaded`. `state.world_at` (or `state.sweep` over many cuts) folds the observations as of a cut into a `World`: each fact group registers its own fold
(`state.register`) in its module, and a fact is a selector over the World. `decision.decisions(loaded, cuts)` (also
`replay`, `decision_at`) decides at each cut; a live run is one cut. Where the facts live, one module per group:
`current`, `season_facts`, `ledger`, `auction_facts` (ingest), `price_fold`, `forecast_facts` (forecast),
`decision_facts`, `decision`, `auction` (decision), `board`, `grading`/`salegrade`/`pricegrade`. Replay cuts are the app's snapshot
stamps (`loader.replay_cuts(obs, since)`). The sweep is the one place a derived fact is computed: no SQL view
computes one, and a fact is never stored twice.

**Fitted reads over many cuts (#152 U10b).** `loader.fitted_at(cut)` is what each store name reads at one cut; `loader.fitted_over(cuts)` is the same for every cut with the store walked once (`store.runs()` once, each run in the union of the windows decoded once) and equals `fitted_at` cut by cut (a run at or after a cut never influences it; a cut that is no stamp reads the priors). Nothing reads it yet: the many-cut grade will (U10c). 92 daily cuts on a live-size store: see the commit for the timings against the per-cut loop.

**Row order is not an input (#99 phase 2), and the newest snapshot (phase 3).** The rows of a table are a set. `observations.of` is the one constructor of an `Observations` and puts every table in one order whatever order the rows were stored, parsed or given in: `rows_of` is sorted by `order_of(table)`, the key `(observed_at, the table's unique columns)`, and rows of one key (none in a read: `keeper` keeps, of the rows of one key and stamp, the least) by their whole row, a None before any number (`ob.whole`). Folds (`state.sweep`, the price fold's sums, the ledger, identity's first and newest rows) read `rows_of` in that order, so their floats and lists are a function of the set of rows. `observations.as_of(obs, table, cut)` is the one definition of each source's newest snapshot of a snapshot table at or before a cut (`ValueError` for a keyed table); `advance` is the same rule row by row (the form the sweep's `latest_<table>` folds take), `until` and `count_until` the rows at or before a cut. **`as_of` and `newest_rows` promise no order**, not of the sources and not of the rows of a snapshot, and nothing reads one: a rule that keeps the first row of a key or breaks a tie reads `state.latest`, which is in `order_of` order (`current.py`: the first in key order wins a tie, the selectors keep that order), and `identity.unmatched` orders its own. `loader.folded`, `identity` and `state.latest` read snapshots through them and nothing else. The test is `ob.reordered` (the rows of each stamp of every table in another order, fed to the folds without `of`: every `current` selector and `state.latest` give the same rows in the same order) and `ob.of` of shuffled rows (the same Observations; the whole replay's decisions are the same, `tools/golden.py --selftest`, `order_is_not_an_input`). The phase moved last digits once (#99): the old order was the page's, so the price fold's sums, the trend, `seen.cash`, `seen.facts` and the lists that follow them changed in their last digits and in their order, at no decision.

**No SQL (#80, step 6):** the raw observations are the parse cache (`data/tidy/parsed.jsonl`, `snapindex.json`, read by
`ffcore/parsed.py`) and the records (`runs`, `run_measures`, `params`, `measure_log`, `grade_cell`, `auction_calibration`,
`auction_brier`, `dec_opportunity`, `price_grade`) are the record store (`store/`, `ffcore/store.py`). `tools/peek.py` looks at a store. Nothing in the code opens a database: the old `data/lfg.db` is an archive.

**Rules.** A layer reads ingest's facts, the cut and earlier layers' exports; never a later layer, never a raw table.
A test seeds its module's inputs as rows (no Python mirror of a table). A change is judged by its layer's measure; old
output is a score to beat, not to reproduce. `tools/frontiers.py` (run by `tools/gate`) checks the import graph:
a module may not import a later layer (rules, ingest, forecast, decision, board, grading, run: every module of src/ is assigned; a new one must be added to OWNS); `python tools/frontiers.py --table` prints the layers. `ffcore/source_health.py` (ingest) holds the source-health facts, `health.py` (grading) tells them.

**The auction table.** The win chance of a bid at ratio b over the ask is W(b | x) = (1 - q) + q F(b), a fixed `Model` in
`ffcore/auction_table.py`: q is the chance some rival bids, by (rival bid visible at the look, momentum class, ask band) with
fallbacks to fewer parts when a cell holds under `auction.DEMAND_MIN` listings; F is the distribution of the top rival bid over the
ask given one bids, by momentum class (pooled below `pricing.AUCTION_MIN`). Momentum is the player's value at the look over his value
`price_fold.MOMENTUM_DAYS` earlier, less 1 (`price_fold.price_change_at`), cut at 0, 4 and 8% (class `auction.RISER` is 8% and over).
The fit (`auction.fit`) is a maximum-likelihood EM on the closed listings, each weighted exp(-age / 40 days): a rival win at R is q f(R),
unsold 1 - q, our win at b is (1 - q) + q F(b) (q F(b) with a rival seen), so our wins are left-censored and never counted as won above
b. Why: 59 risers in 100 days were stated .63 and realised .21 at the ask by the cell table (#49); the cells could not carry them,
so momentum is a covariate of q and F. No correction on our own bids: conditioning on what rivals also see is the whole correction;
the `ours` scope of the calibration is the monitor. The table is regenerated only by `tools/auction_table.py`, and the goldens are blessed
in the same commit (it is an input of every golden decision). `grading.py decided` prices every bid the decision places on a riser as well
as the funded holds, so a change of the curve can be graded.

**Checks.** `tools/gate --changed [BASE]` per commit (ruff, frontiers, mypy and the suites that import a changed module; full when it
cannot map) and `tools/gate --full` before a merge (ruff, frontiers, mypy and one suite per module with a top-level `_selftest`
under `src` and `tools`, in one 4-wide pool; the count is whatever it prints); run it bare, it takes the lock and the memory cap and prints the flock wait,
the run time and the peak memory. `tools/golden.py` (`--selftest` on the fixture cuts, `--live check` on the 5 live cuts of a parse
cache; neither is in the gate; a change to a golden file is `golden.py bless`, with the reason in the commit);
`tools/lfg-rules` (the sale-rule table over every cut, on a scratch copy of the parse cache, about 3 min);
`tools/lfg-dry-run --compare <LFG_NOW>...` (this tree against a cached baseline of main on each pinned cut: field diff of
`decisions.json` and both board times, about 25 s for two cuts). The board must not get slower: it took 10.1 s before the one valuation (V per
jornada) and about 10.6 s after it, on a busier box, which was accepted; a slowdown past that is a regression to profile before
commit. Time one run per cut and repeat only if the difference is above 0.3 s; the lock wait is reported apart from the run, a slow run
behind another job is not a slow change. Every other heavy job goes through `tools/locked-run CMD` (the lock and a memory-capped
systemd scope, `LFG_CAP` to change the 1500M default), at most two at once. The git tag `oracle-sql` is the last SQL-view implementation,
kept as the historic proof; it is not run any more.

**The dictionary:** each concept has one home; a concept with two homes, a layer reaching past the one below, or a
concept held as mutable state is a fault. Layers: facts -> forecast -> decision -> board/grading. The parse cache
rebuilt from `data/raw`, the record store beside `data/`; `tools/peek.py` looks things up. Money is whole euros as INTEGER. Pages stay one renderer
(`Fantasy.jsx`).

## 3b. The bonus credit (#139, #140, 2026-11-22)

After each jornada the game pays every manager `inflow.BONUS_PER_POINT` (100,000) times the points of his eleven's jornada score, at
04:40 Madrid on the morning after the last kickoff of the jornada's main block (`Calendar.end`, section 1; a moved match does not count):
the code's calendar fits 12 of the 12 jornadas that have an `end` (the last match overall fits 11 of them: j6 was paid before its postponed
match); j1, with four blind results (no kickoff ever seen), has no `end`, and would fit only counting those four at the first look (13 of 13 by hand,
11 of 13 by the last match), and it is part of cash once credited. `inflow.Inflow` is the
credit due after the cut and by the next lock: its expected (points so far from the standings' `fixture_points` plus the forecast of the
fielded eleven's players whose club kicks off after the cut), its low case (10th percentile; spread `JORNADA_SD` = 12 points over a whole
jornada, scaled by the square root of the eleven's share still to play) and `inflow.risk_of`. `Club.inflow` enters `rules.cash_at_lock` through `Club.lock_cash(raised, bid, later, credit)`, the one spelling of cash at the lock (approach, board and grading call it, none re-sums; 'if won' and 'if lost' are the same call with and without the bid, a need is `-lock_cash(...)`):
a plan is feasible when cash at the lock is 0 or more at the EXPECTED credit; the board flags the risk (`risk` on `base` and the `do`
lines: low_inflow, p_short, shortfall_if_low, below_points) and says it in the `why`.

### The cash cover under a lock (#146, #139, #151, #152)

With cash below 0 and a lock ahead the first `do` line is the `cover`: the recommended of the OPTIONS `approach.secure` finds on the cheapest
plan `approach.plan`. An option sells `now` at standing offers, waits for the offers of others and, for cash still below 0 after the last
close, closes the gap with the RECOURSE chosen after seeing that close's offers. One objective: J = points lost less `Option.gain`, the points
the prices fetched are worth over the players' expected offers (kappa x (price - `hurdle.draw` of his worth), kappa = `hurdle.in_points` per
euro at the rate, summed over the players sold). Cash above the deficit is not wealth: a sale turns an asset into cash, so only the excess of the
price over the expected offer counts (a sale at the expected offer gains 0, an overshoot of an indivisible fallback gains nothing, waiting for
a better offer gains exactly its expected excess, a falling price costs). Rate 0 is the points-only objective.

The offers are ONE model (`offers.OfferModel`, built by `offers.from_world` or `offers.from_ratios`, `offers.prior_model()` before any offer is seen; its selectors `price`, `prices`, `percentile`, `top`, `tail`, `draw`, `existence_of`; no alias of it lives in worth.py; the board and the shadow read it through `offers.py`'s selectors and name no constant: `rules.OFFER_EXISTS`, `Club.drift`, the ratios seen): a listed player has an offer at a close with probability
OFFER_EXISTS (0.93; 669 of 716 squad players listed at a cut had one on the next, 95% 0.91 to 0.95; the 0.90 of the
first look was players listed only after the close). `grading.offer_grade` grades the model against the realised offers (`grading.py offers`, measure_log `offer_grade`, one health line): each night is predicted by the model read at the cut before it, existence with its Wilson se and the variance of misses over nights, the PIT coverage of the offer over value at .10 .25 .50 .75 .90, the hits of an offer at the take ratio and the waiting reserve ratios; log only. The existence, clustered-miss and night alarms of its health line read the TRAILING window (`grading.OFFER_WINDOW_DAYS` = `hurdle.POOL_DAYS` = 28 Madrid days ending with the newest night; measure_log keys `@window`: the existence keys, `nights`, `nights_missed`, `nights_missed_expected`, `dispersion` and `max_misses`, the most misses of one night), so a regime that was fixed reads ok once the window has passed it; the coverage and hits alarms still read the whole history (windowing them is open on #152); the `@all|before|since` spans and the whole-history keys stay as evidence. A night of the window with more than two misses (`OFFER_CLUSTER`, 3) is `off: night with N misses`: the existence Prior is clamped at `hi` 0.98 (`rules.PRIORS`, never read above it however high the measurement), because lfg-list failing for one night once lapsed 13 of 13 listings at once (4 Oct). Its ratio over his value is an iid draw of the nightly offers seen (lag-1 correlation -0.013,
- **Measured rows (#152 U10a; `ffcore/fitted.py`, ingest).** A name of `rules.PRIORS` with source `store` is measured by one procedure: `fitted.rate_of(trials, cut, window_days)` over `Trial(known_at, hit)` gives the observed rate (not the Wilson centre: the Prior shrinks), its Wilson se (`fitted.wilson`, above 0 at 0 and at n of n) and n, counting only trials known at the cut and whose Madrid day is among the `window_days` days ending with the cut's day (None when none); `fitted.measured_row(run, name, value, se, n)` is the one constructor of the params row (kind `measured`, rev the Prior's, so `fitted_before` reads what was written; it refuses a value, se or n the reader would ignore, and a name that is no store name). `tools/hygiene.py` counts a name as written when `measured_row` is called with it (a literal pair or a `rules` constant) and refuses a hand-built `Param(..., "measured", ...)` of a PRIORS name outside fitted.py. offer.exists reads `max_age_days` 7 (its row is rewritten every run; a writer that dies leaves the prior within a week, the window itself being 28 days). The writer in the grade stage is #152 U10c.
n = 677 pairs, ratios by position 0.993 to 1.013: no term), the normal of SALE_ESTIMATE and SALE_SD when none were seen, and his value drifts
by the price fold's forecast (`Club.drift`, from `decision.exit_of`, the one reader of the forecast; it tracks the realised change of the squad's
values with correlation 0.7 and the same mean). The offers on a cut are constant through the day and differ on every next one (568 of 568
player-days). `worth.waiting_values` is the one stopping rule (existence, a cost per night, payoffs that may change per close), also behind
`worth.offer_reserve_ratio` and `waiting_reserve` for ordinary sales (existence 1 there, see #152). Its `hold` is what NOT selling is worth: no
offer, an offer declined and a lapsed listing all give it; in `Closer.money` it is the unsold payoff (the player kept, not in the recourse's pool, no
asset debit), so the last close takes an offer iff selling at it beats keeping him (not "any offer"), an offer never hurts (net is nonincreasing in
existence and in drift) and existence 0 is the no-sale branch. At existence 1 the result is the pre-#152 one exactly when keeping him is worth no more than selling at the lowest offer of the last close; otherwise the last close now declines the worst offers. `Closer.fill` (`approach.recourse` with keep = COVERS = 6) lists the best recourse sets and keeps the shortest prefix that leaves at most UNCOVERED chance of none being available (the rest is the lapse's when the sets are exhausted).

The recourse is ONE procedure, `recourse.recourse` (over the search `cover` / `covers(..., keep)`; #165 S1): the best set of the squad (not already sold or waited for) raising
the lack at the offers drawn at the last close, by points less the gain of its members, a set none of whose members is superfluous (selling for the
money alone is the sale rule's, `worth.rent`). `Closer.fill` evaluates it at the expected offers over which players have one (the best COVERS = 6
sets, `first_available` inclusion-exclusion, the existence times `reliability`), `grading.follow` at the offers drawn and `approach.plan` with no close left through the same `recourse` with every sale made (#152 follow-up); an outcome no set closes
loses the first jornada (`Side.lapse`: cash below 0 at its lock). The claim of the Closer is graded against its own simulation: `grading.cover_calibration`
(`tools/lfg-rules calibration`) follows the recommended option over 200 iid draws of the model at every past cut with cash < 0 (23 cuts: claimed net
439.7 against 440.7 simulated, 22 of 23 within 0.55 points, 2026-11-19 off by 1.2: one close, a 7% tail at 31.9 points).
The sets of players are searched best-first by the least points any cover with them can lose (A*, a heuristic bound that ignores that a waiter may
not be sold: no split of up to four players beats it by a quarter point on random towns), at most EVALUATIONS options judged.
Each option states what to take now, the reserve for each offer still to come, the expected points lost and cash at the lock, the worst case with its
chance and the fallback. Every sells row has one `reserves` (until each close left, then the lock): the cover's for the players it sells, else
`worth.waiting_reserve`; with cash below 0 an `action` (accept, wait, fallback, keep).

The grade of the advice is `grading.cover_replay` (`tools/lfg-rules cover [rate [graded rate]]`): at each past daily cut with cash below 0 the option
and the plan taking its offers now are followed (`follow`, `follow_plan`) over the offers drawn at the closes after it, net = points lost less gain at
the graded rate. A waiter stays in the squad: each slot is the realised offer on the next day's cut, no offer when that cut speaks for him and shows
none, and otherwise (sold in the actual history, or no cut kept: `Closing.seen`) an iid draw of the model, seeded by (label, cut, player, close) and the
same for every policy, counted apart (`Realised.filled`). With cash 0 or more the cover lines are absent.

Grade of 2026-11-26 (23 cuts with cash < 0, mean of 8 labels of the drawn slots; net graded at 0.045 per M per jornada; `cover_grades` averages the 8 LABELS itself): the money cover 500.6 points,
113.4M left, net 432.1; the cover of rate 0 (the cover before #151) 496.6 points, 88.7M, net 456.2; the plan taking its offers now 618.6 points (the first jornada lost where cash stays below 0), 92.9M,
net 588.1, cash held 21 of 23 against 23 of 23 for both covers. Without 2026-10-03 (one 82M sale or none: bimodal, sd 15 in the option's own
simulation, one branch realised) 379.4 against 394.7 and 526.7. On the 8 cuts no slot of which is drawn: net 164.4, 172.7 and 237.4. The money cover
waits for better offers only where waiting is worth its risk (at 2026-11-25T2045Z, Laporte the only cover of 31M, a 7% chance of no offer at the last
close costs more than the 0.5M of waiting gains: it says accept tonight, as the rate-0 cover does).

### The cover and its roles (#170)

A `Cover` (`approach.Cover`) says what the owner does with each player of the squad to cover cash at the lock; each player has exactly ONE `Role`
(`Cover.role_of`):

- NOW: sold at his standing offer today (`Cover.now`).
- WAIT: sold at the first close whose offer reaches his `Reserve` (`Cover.waiting`); the Reserve is finite at some close.
- PROTECT: never sold by the cover and not in the emergency pool; his Reserve is infinite at every close (`Cover.protected`, the Reserves in `guarded`).
- POOL: every other player; the emergency recourse may sell him after the last close, in the order of `Cover.emergency`.

Contract: now, waiting and protected are pairwise disjoint, and the emergency order is drawn from the pool (`Cover.pool`). `Cover.sold` is now plus
waiting (who the cover sells), `Cover.pool(squad)` the players with no other role, `Cover.reserve_of(k)` the one Reserve of a waiting or protected player.
Protect is not the sale rule's reserve (`worth.waiting_reserve`, one ordinary sale's price to wait for): it is a verdict of this search that no offer is
worth taking.

A protected player is no income and no sale for the others: while another waiter's Reserve is computed (`Closer.money(now, wait, protected)`), the
protected players are not in the expected inflow, stay in the eleven and out of the recourse pool. The protected set is the stable one: P is stable when
the players whose Reserves, computed with P protected, are infinite at every close are exactly P. Every stable set lies inside those infinite with nobody
protected; `Closer.outcome` tries their subsets by size, keeps the stable ones and takes the least net (the first of equals). With none infinite nobody is
protected and the numbers are the unprotected ones; with no stable set there is no Option. Protecting is not always cheaper than leaving the player in the
pool: the net of the stable set is what is compared, not a monotone pool.

Who produces it: `Closer.outcome` builds the Cover from the reserves `Closer.money` found, and `Option` stores it; `Cover.of` is the one place waiting is told
from protected (a reserve infinite at every close is protected). `approach.plan` returns a `Draft` (a candidate sale set: feasible, sells, raised, cost, short), read only by `approach.secure`, which is the one producer of a `Plan`.
A `Plan` has no sales of its own: `Plan.cover` is the recommended option's Cover, or with no option judged `Plan.plain`, the Draft read as a cover (the players
with a standing offer sold now, the others owed at any offer: Reserve 0 at every close). `Plan.sold` is always `cover.sold`. Readers (board, grading, shadow) read a
`Plan` through `Plan.best(club)`, `cover`, `now`, `sold`, `waiting_players` and `secured(club)`, and never re-derive roles; none reads a Draft.

## 4. The board: cash, offers, funding a buy (2026-11-08)

The long-horizon planner, the season simulation (`sim.py`, p_win, standings), the plan board and the line-up reminder
were removed on 2026-11-08 (tag `pre-chop-2026-11-08` has them). What is left is what a decision needs:

- **`board.py`** (stage `board`): `decisions.json` from the league at t: `cash`, `can_bid` (cash plus 20% of team
  value, less pending bids: `rules.bid_limit`), `lock_at`, the squad with its best eleven for the next jornada (`board.best_without`:
  the squad less the plan's sales and the rule's sells, reached by swaps from the app's eleven; the `lineup` advice is those
  swaps, never naming a sold player, and `lineup.stale` says the app's eleven is not that best), `buys[].why_not_placed` (an advised buy that is not placed says why, one of `bid_limit` / `slots` / `cash` / `win_chance` / `person`, the first that holds in that order, from `board.why_not_placed` over `Room`: bid over `can_bid`; no squad place left (`decision.funds_of`); cash below 0 at the cut or the shadow's `cash_binding` (the cover owns the money); chance under `hurdle.WIN_FLOOR`; else nothing binds and it is for the person; None for a bid placed; read by no decision), `do`
  (one `list` line for your players not yet on the market, which `act.py` does from the phone), `sells` (each standing
  offer on your players, judged by `worth.rent` at LAMBDA: `verdict` sell (the offer reaches the sale reserve, `hurdle.reserve` of
  the player's `hurdle.Stake`: W + rise x value (no band: K = 1 on both sides, #155 and #52 found no source or outcome for the old 0.85), his yield, the points the sale loses plus LAMBDA x n x his
  expected price change over his Exit's horizon (the price forecast's furthest row, capped at +-3%), per million of the offer
  per jornada, being under LAMBDA; and for a sale that loses no points at least the proceeds of his Exit stopped at the
  closes left (`worth.stopped`: what waiting for the best offer is worth); a sale that loses points also needs a use for the
  cash, a buy it funds tonight or the lock cover), wait (a sell whose offer is under 1.0 of value and the 0.5 percentile
  and funds nothing tonight: waiting is free), hold, or needs_replacement; **`verdict` is null for a player in the eleven of the decision** (`board.the_eleven`: the app's lineup when legal, else the best eleven; the one place that says who is in it), with `your_call` true and `call` its words, the numbers the rule used and no advice (points the sale loses over the season, the money and offer over value, what it earns at the rate (`rent`), the price fall the rule expects of him over `HOLD_NIGHTS` in % and euros (`hurdle.expected_fall`), the rule's break-even offer (`reserve`) and whether the offer is above or below it): the owner's rule, #69 (his own eleven sales beat the rule in the graded replay, so the board gives the numbers, not TAKE/HOLD; `needs_replacement` stays, it is a fact). `settle` never gives such a row a verdict, not even a sale in the cover's `now`: a sale the cash cover needs is a cost, named in the cover line (`needed`, `set_points_lost`, `why`), not advice. Bench rows are unchanged; `points_lost`, `rent` (the points the money
  earns at LAMBDA over n), sells first, then by the points the sale loses per million it raises; each row typed: `delta`
  (`points` over the season, `window` over lock, next4 and season, `gap` the jornadas left without a legal eleven; all
  null when the squad after the sale has no legal eleven), `feasible`, `why_infeasible` (`"no_eleven"`), `facts` (a list of
  `[label, value, kind]`, the page reads fields never prose), and `replacement` for a sale that leaves no eleven: the best
  pair (sell him, buy a player of the market) by `Approach.net`, funded by `approach.replacement`, or null with
  `replacement_why_not` (`no_cash`, `no_candidate`); a sale's Delta is 0 or less), and
  `buys`, `plans` and `rejected` (#154; `decision.prospects` gives the players on the market who add points to your best eleven).
  One valuation: a buy's net is `Approach.net`, computed once with its funding, in the objective the cover uses (points lost less kappa x
  (price fetched - expected offer) for every sale, less kappa x (bid - `hurdle.draw` of his worth) for the buy; kappa = `hurdle.in_points`
  per euro at LAMBDA = `hurdle.lam`, stated as `lambda`; `approach.Money`). A lost bid is never costed under the cover's own plan
  (`base` is `plan_cost`: the secured option's net). `approach.bidding` tries the bids of the auction curve (chance of WIN_FLOOR or
  more) and the bid is the greatest net; `walk_away` is the price at which the net is 0, never a prefilter. **The amount of a rung is cleared of the round numbers
  (2026-11-27, measured by ~/.cache/bid-margin/REPORT.md)**: in the one function that turns a rung into an amount (`approach.advised_offer`, for the hold route
  `hurdle.best_on_grid`), amount = `hurdle.cleared(asking x ratio)` = the least m x g + 11 EUR at or above it, g = 10^(k-2), k = floor(log10 of the amount) (g is
  0.1 to 1% of it; the +11 and the grid are the only constants and nothing is fitted). Evidence: of 170 rival-won results in the league's history, 29 (17%)
  are 0 to 10 EUR above a multiple of g (residues 0 x8, 1 x10, 2 x2, 3 x3, 5 x3, 7 x2, 10 x1; uniform expectation 0.14), in both halves of the season (15/96, 14/74); a bid at or
  just under a round amount loses to the pile just above it, and +1 EUR is not enough (3 of the 5 recoverable losses need more). Replay on our 95 settled bids (first price, so
  exact): 5 of the 41 losses are won (all lost by 0.02 to 0.4%; players 3738, 13888, 9531, 17275, 14210), the wins cost +0.146% on average (max 0.48%), about 0.03
  points on a 25M player against about 30 points a win; the rule is chosen in-sample among 12 variants, the cluster is the independent evidence. Stated form: the report's
  ceil(amount / g) x g + 11 would add a whole grid step to an amount between a round number and 11 EUR over it; the least m x g + 11 at or above the amount flips the same 5 losses,
  costs less (0.165% against 0.171% over all bids), and is idempotent (an amount already cleared is left alone). Not applied under 10^4 EUR (no player). Rules of the amount:
  never under the rung's own amount, nondecreasing in it, at most one grid step over it. **The amount is what is priced**: the win chance (`hurdle.at_amount`, the curve interpolated at
  amount / asking) and the funded net of a rung are read at the amount advised, so `Offer.win` is the chance of `Offer.amount` (not below the rung's on a curve that never falls) and
  the ladder's rungs (WIN_FLOOR, STEP, the walk-away's interpolation over the offers' own amounts), the win curve and the objective are unchanged. Limits: over the bid limit (`Approach.short`,
  the euros over it) the amount is clamped to the limit in whole euros, never under the rung's own amount; if that is not funded either (the cash at the lock, the squad cap) the rung's own amount
  is bid; a bid whose net is above 0 is never over the walk-away. The hold route's `hurdle.bid` reads the same: each rung at its cleared amount, never over the cap. A bid placed is judged at the
  amount placed (`stand`, `board.stance_of`: the chance read there) and never lowered while its net is above 0; one under its cleared amount (just under a round number) with a net above 0 is raised to `hurdle.cleared(placed)` (at most 1% dearer), when that is within the walk-away and the bid limit and lock cash its Approach has left (`margin`, `lock_margin`), else held. **Raises are cash-checked on both paths** (2026-11-27 fix: the raise to the best bid was not; the 1952Z board advised +2.14M of raises against a 0.43M lock cash): `stand(found, here, placed, spent)` lets a raise add at most `room(here)` = min(`lock_margin`, `margin`) less the extra spend of the raises advised before it (`Spend`: total, and the least room of the raised bids, so the total stays within every raised bid's room, in any order; `board.placed_stances` threads it over the placed bids in the ORDER OF THE JOINT CHAIN, marginal net best first, so a bid of a lower net never takes the room of a higher; lines are still emitted in board order). A best bid over that is cut back to the dearest rung of its Bidding that fits and nets as the raise needs (its funded net already computed, no new valuation; monotone in the room), else held; `Stand.cut` is the dearer bid refused and `stance_why` says it ("does not cover it: raise it only to X" / "Keep it"). The line's `advised` is then the amount the move leaves (the clamp, or the placed bid when held), so alerts/targets/`dec_opportunity` (via `with_plans`) never show an unaffordable bid; the shadow's ladders and the plans read the Bidding, not the stance, and are unchanged. With no funded `here` the room is the target rung's own funding less its extra over the placed amount. Not joint, as elsewhere: the room of each bid is its own funding's (sales after the result included), the cumulative rule only keeps the raises within it. Two rungs that clear to the same amount make one offer (offers strictly increase in amount). Bid-level scale invariance is not asserted (the rung chosen may change with size, the +11 is fixed); `cleared` is, up to a grid step and the clearance. Profile (board seconds, main vs tree): 15.2 vs 13.2 at 2026-11-27T1952Z, 14.3 vs 14.2 at 2026-11-24T0900Z (no slowdown; no backtest was re-run, the amounts feed no model). Principled alternative, parked: put the pile into the win curve (a step at round numbers) instead of clearing the amount. Readers: the board's `amount`/`advised`/`walk_away`, the alerts
  and `targets` (`board.alerts_of`), `dec_opportunity` bid and win, `grading.decided_day` (the advised bids replayed are the cleared ones, at the chance of the amount), the shadow's rungs
  (`shadow.buy_rungs` reads each Offer's amount, win and Approach, so its need and walk-away are of the cleared amounts) and the website (the amount only) all read `Offer`, none a ratio.
  **Falsifier**: over the next 30 or more settled bids, losses by 0.5% or less of our bid should fall from 7.4% of bids (7 of 95) to 2% or less; if 5% or more remain the rounding theory is
  dead and the rounding is dropped (`hurdle.cleared` becomes the identity, one line); also the share of rival-won prices within 10 EUR above a grid number stays at 15% or more (17% now).
  This is the amount only; the larger lever measured with it (the placed bid sat below the advised one in 15 of 19 since 11-08: advised would have won 18 of 19) is placement, not this. Every listing on sale with a
  gain is a funded plan (`plans`: net above `FUNDED_FLOOR`, ranked by net, one `line` each: bid and chance, who is sold tonight / if won / if
  lost, net, net if won and if lost, cash at the lock, worst case, who it displaces, `advised`) or is in `rejected` with its `reason`
  (`no_curve`, `no_win_chance`, `unfundable`, `net_not_positive`, `not_evaluated`, `covered`, `cash_set`) and net.  **Nets are joint (`board.joint_chain`, #joint step 1: display and advice only; `shadow` unchanged).** A set of buys is worth less than the sum of its
  nets (2026-11-27T0901Z: eight lines that all displace the same player, stated nets 65.1, joint 40.6, exact optimum 35.4). `valuation.expected_gain(Q, k, {chosen: w})`
  is the points k adds over his window to the squad plus the chosen buys, averaged over which are won (each independently at the chance of its bid):
  the sum over subsets W of the chosen of p(W) x `Buyer(Q + W).gain(k)`, no second valuation. The eleven's value is monotone and submodular
  (measured: 0 violations in 3000 exhaustive checks and 781 random leagues), so the gain only falls as buys are held and the greedy chain is nearly exact (14 of 15 cuts equal
  to the exact optimum). A buy's net given the held ones is its net less win x (gain alone - expected gain), taken at every bid of its ladder
  (`approach.given`; the bid, walk-away and `stand` then read the shifted nets unchanged). The chain is one greedy loop over the bids placed AND the funded
  candidates, one at a time by greatest marginal net, each judged given only the better ones already chosen (so of two placed bids covering one place the worse is
  judged given the better, and `stand` withdraws only it; a placed bid is always in the chain, a funded candidate only while its marginal is above
  `FUNDED_FLOOR`); each chosen is held at the chance of its bid (a placed bid's chance at its amount, 1 when none is known; a hold, which is sold again, and a placed
  bid whose marginal net is not above 0, which `stand` withdraws, are not held). `net` is the marginal one and `net_alone` the net funded alone,
  on every line, plan and rejected row; the marginals telescope to the set's net, in any order, and none exceeds the net alone. A candidate whose marginal is not above the floor is
  `rejected` as `covered` (it takes a place another buy already takes; `covered_by` and the words name the buy that takes most of its gain). Bounded: at most `JOINT_MAX` = 7 held buys are conditioned on (the likeliest; the rest are
  ignored, which only overstates a gain), so at most 2^7 squads per candidate, each squad and gain remembered over the chain; a candidate beyond the best
  EVALUATED_BUYS has no Bidding and is not chained. Targets, `gain`, `replaces`, `per_million` and the shadow's ladders stay the independent (alone) facts. One place makes the chain
  (`buy_lines`), so `grading.decided_day` reads the same. `gain_with_better` (all-won chain, a fact) is kept. Cash is joint only through the cash audit (below): each plan is funded alone against the full cash.
  **Cash audit (`cashaudit.cash_audit`, `cashaudit.audit_cash` (decision layer, #165 S1: moved from board; the cover is `recourse.recourse`), 2026-11-28).** Measured on 36 cuts: the real cover found a legal sale set in every all-won state (0 of 36 infeasible), but the joint expected cover cost in points exceeded the sum of the plans' alone costs by median 4.2, mean 7.7, max 23.1 (2026-11-27T1952Z: 7 bids 106.7M on 18.6M cash, excess 20.5, 15.8 of it from the four new advised bids: Terrats is funded from cash Vicente will take). After the chain, the bids placed and the best advised ones (at most `JOINT_MAX` = 7 in all, the chain's one cap; a bid beyond it is audited when a drop promotes it, and the audit repeats until it drops none) are audited at every lock ahead for the bids that close before it (each distinct set once, one whose cash at the lock with all won is below 0): C(won) = `approach.cover_cost` of the club that has won them (`approach.won_club`: cash less the bids, squad plus them, worth 1 so never sold; the points `approach.recourse` loses selling from the whole squad at its prices with every sale made, what `plan` does with no buy; never `secure`; the points of the voided jornada, `Side.lapse`, only when no sale covers it, proven), memoised, the search taking at most `AUDIT_STEPS` = 2000 steps beyond its first (greedy) cover (`covers(budget=)`, so a budget never prices a cover that exists as a lapse: deep deficits made the exact search take 40 s a state in the cases fixture); the order-free J*(S) = sum of the nets bought alone - [E L - L(none) - sum w_i (L({i}) - L(none))] with L(won) = C(won) less the points the won set adds (`valuation.expected_gain`, the keys in order), so no term is the chain's marginal (stale once a bid is dropped); E exact over the sets won (`valuation.won_sets`, the one expectation over won sets, also `expected_gain`'s). The keep-set of the advised bids (placed ones always kept) of the greatest J* is kept (exact enumeration, at most 2^7 sets, each club priced once); the others are `rejected` as `cash_set` (not `cash`, which is `why_not_placed`'s) and their `why` gives J* with and without and the bids they compete with (those that already need sales). Deterministic: at most 2^JOINT_MAX covers of at most AUDIT_STEPS steps each, no wall clock. One valuation (nets and costs are the approach functions; LAMBDA, shadow untouched); no fitted parameter. A set whose all-won cash at the lock is 0 or more is left byte for byte. Still not joint: the bid limit, slots, the sales and inflow of a later lock.
  TODO (2026-11-27, step 2): `shadow` still prices every buy alone (claims `place:`), so the advice shown here and `shadow.solve` can disagree until `buy_rungs` and `search` score by the marginal (design: ~/.cache/joint-design/FORMULATION.md section 1). There is no margin left (K deleted): a plan is advised (in `buys`, with the bids placed) when its net is above the floor. A placed bid is
  judged by the same net (`approach.stand`: withdraw when no bid tried nets above 0, lower or raise to the bid of the greatest net when its own
  net is not above 0, raise when a dearer bid nets more, else hold); `hurdle.stand` is gone. One bid per row: `prospects` carries none (only `held`,
  the amount a funded hold's cash is set aside for, whose `hurdle.cap` is the hold route's); `board.with_plans` gives every row the bid and chance of its
  funded plan (or the advised bid of the line of a bid placed), and the alerts, the targets, the `dec_opportunity` record and the hold replay
  (`grading.decided_day`, through `board.buy_lines` at the cash it is given) read that, never a price rule of their own. A sale after the result is priced
  as the cover's recourse prices it (`approach.prices`: the expected offer at the value of the last close, `Club.drift`), so its credit is kappa x
  (that price less the expected offer), no longer 0 (the premium of waiting for a better offer than the expected one is not credited: it needs the
  stopping rule over the payoffs of the plan, a follow-up); The hold replay (`lfg-rules decided`) therefore grades only the bids the board would place (funded net above the floor, at most EVALUATED_BUYS looked at): at the cut-over 131 bids became 21 (all risers), so reports before and after are not comparable, and `dec_opportunity` bid/win are the funded plan's from that run on (earlier records are the old hurdle bid). `replacement` nets are against the same `cost0` as a buy's and clamp the lost branch likewise;
  The stored `dec_opportunity` `bid` is the hurdle bid before 2026-11-26T1133Z and the funded plan's bid from then (rows carry no marker and are never rewritten): a reader of stored bids must respect that boundary.
  the first evaluated buys carry `funding` from `approach.approach`:
  the sales tonight, the margin under the bid limit, the sales if won, the cash if lost, the points the sales cost, the net gain). `finish` and `band` are
  placeholders the page still reads.
- **Shadow price of cash at the lock (#156, shadow mode: reported, acted on by nothing).** `shadow.py` is the one place cash at the lock is priced.
  Every move that touches it is a `shadow.Move`: its net (points against the plan with no buy: a bid's funded net, `Approach.net`; or the points a
  sale of one squad player costs, or a keep of one the cover sells saves, plus the money value of his price over his expected offer) and its need
  (euros of lock cash: a bid at its win chance x its amount, the cash after the plan if won and if lost weighted by the chance, less what the base
  plan leaves; negative when its sales raise more than it costs). The base plan is the cover (`board.base_doc`'s) or the approach with no buy; its
  cash at the lock is the capacity. Rungs of one bid ladder are alternatives, moves that claim the same player (a sale, a base seller kept, the
  place of the eleven a buy takes) do not combine, the squad places are a hard limit inside every search. `shadow.solve` returns s: 0 when the best
  set with cash free fits, else the slope between the two sets (best at one s) that straddle the capacity (Lagrangian cutting plane), i.e. the
  density of the break move, with the bracket (s, the least dense move funded above it), the break, the exact funded set within the capacity (branch
  and bound), and `to_zero`, the cash that would stop it mattering. s is in points per M of lock cash once (compare `per_jornada` = s / n with
  LAMBDA); `walk_away_at_s` charges each bid s per M of its need (`approach.zero_price` over the shifted nets). `decisions.json` carries it as
  `shadow` (`s`, `per_jornada`, `bracket`, `capacity`, `used`, `to_zero`, `break`, `funded`, `candidates` with `reason` None or `cash_binding` /
  `displaced` / the board's own, `sales`, `line`); no other key reads it (a change of `shadow` moves no bid, ranking, walk-away or advice, and s = 0 is
  exactly the board without it). Moves are additive; the points of two buys of one place are not summed because they claim it. Not yet in: a
  second price for the squad places, rival-side cash, the replacement pairs, the bid limit (`rules.bid_margin`) as a joint constraint (it holds
  per plan).
  **Per-lock prices and the squad place (#156 U4, shadow only).** `shadow` also carries `prices`, a block read by nothing: the same moves priced as a program with one
  cash constraint per deadline the cut can tell apart (`board.shadow_base`: the cash audit's locks, `board.locks_reached` by the closes of the ladders that have a bid; the
  cash at every one is the base plan's one lock cash, the credits all land by the first) and the squad places. A bid is charged its need at every lock strictly after its close
  (`shadow.per_lock`, the rule of `board.cash_loss_rows`, tested against it: cumulative, the money stays spent; no close is by the first lock); **a bid closing exactly at a lock's
  stamp, or after the last lock the cut knows, is charged at no lock reached** (inherited from the cash audit and `locks_reached`); a sale or keep is charged at every lock.
  Locks whose use of cash is the same for every move are ONE constraint (`shadow.twin_locks`) and are priced once: the lists have one entry per constraint and `locks` lists the
  stamps of each (`[["2026-12-11T20:00Z"]]` for a single lock), so a duplicated lock gives the single lock's price in every reading. Per constraint: `capacity`, `used` (by the funded
  moves), `to_zero` (M), `per_million` the price in points per M in each reading (`none` and `lambda` 0: `net` already values money at LAMBDA; `break` the multiplier the cutting
  plane lands on, the next lock's lowest; `midpoint` the middle of the dual-optimal `face`; `ipdiff_chord` the exact optimum's AVERAGE rise per euro over the whole shortfall, a
  chord, not a marginal price), `per_jornada` the break per M and jornada, `place` the points a squad place is worth in each reading, `funded` the keys of that program's funded set
  and `exact`; `prices` is None with no lock or no base plan and `{"failed": class}` when the call raised (traceback on the log: a price never gates the board).
  `solve` is the same cutting plane (`shadow.dual`) read at one lock, so there is one solver. Its keys against the solver it replaced (differential on 12000 random instances with
  exact searches: none differs, `s` bit for bit): `lean` and `rich` are now the cutting plane's own sets that are best at `s`, the latest of each side, not the pair the old
  bisection ended on, so on degenerate instances full of ties (whole nets and needs; 12000 tried) the break differs in 72, the bracket's high end in 19 and the funded set in 3
  (the same total, a different tied set); with a node-capped search (`exact` False) the two explore differently and differ more. On the four pinned cuts nothing differs.
  Cost: `price` is exact in Fractions and shares `PRICE_WORK` search steps between its searches (past them it is not `exact`): 0.05 s a board on the pinned cuts, under 1 s on a
  synthetic board of 20 listings and 4 locks. Not in: the yield bound, the cash-loss cross-check, any reader.
- **Title odds (#164, 2026-12-06; `odds.py`, grading layer).** The chance each coach finishes the league first, from the board's own forecast: V is
  `eleven.build`/`eleven.total` over `decision.cells_at`, squads are `current.owners`, the calendar `season_facts.jornada_calendar`, known points
  `api_standings` (`current.standings`); no second copy of any. `title_odds(inputs, seed, draws)` is pure: every round still to play (a jornada not done)
  each coach scores the eleven of his squad plus noise (player variance kappa x (a e + b e^2), a share rho common to a club in a round, a persistent
  draw per player of relative sd tau, a league-wide round shock nu, a lineup effect per coach, with chance p0 a round ahead is lost to cash below 0 at the
  lock), a round under way is frozen (the eleven built at its lock, only the e still to play, from the board's lock cells), squads ahead drift at each
  coach's own gain rate (g x min(lag, 6)). All noise parameters are fitted at every cut from the `grade_cell` forecasts against what players and coaches
  scored (`odds.fit`); the judgments no store data measures (noise scale 0.75, drift cap 6, shrinkages) are named constants in the module docstring with
  the odds analysis (~/.cache/odds/report.md) as source. Deterministic for a seed (chunks of 5000 draws, `SeedSequence([seed, chunk])`; the same seed at
  every cut so successive cuts share random numbers), the same for any order of coaches. The stage `odds` (after `grade`, after the report: its failure gates
  nothing) adds one `title_odds` row per coach per new cut (cut, points, win chance and its MC se, expected final and sd, the gap quantiles against the
  strongest rival, the pairwise "ahead after the check jornada" calls, `settle` the stamp those calls are judged at) and the fitted noise as `params`
  (component `odds`), and writes `reports/odds.json` (a sibling of decisions.json, whose bytes it does not touch): per coach the odds, expected final,
  gap, MC error, the backtest line (pairwise Brier 0.071 against 0.136 for points so far over 7 overlapping cuts, thin) and the last 60 cuts of every
  coach's odds, one cut per 6 hours, for the sparkline. The health stage prints `title odds: ...`: the newest cut (STALE past 24 h), and the Brier of the
  logged pairwise calls against the points the standings gave at their settle stamps with the points-so-far call and a coin beside it, "too few jornadas
  yet" under 3 settled jornadas. Numbers only; no advice reads it. Reproduces the analysis on the 2026-12-06T0904Z cut (200k draws: Burton 89.7, Miguel
  8.1, Laporta 2.0, Suso 0.13); the stage's 20,000 draws give a win-chance standard error of 0.2 points.
  The same draws price a point and a unit of variance (#166 S0, log-only: nothing in decision reads it): per coach the lead G = his final less the best
  rival's, `lambda_win` = f(0) (title chance per final point) and `theta` = -f'(0) / (2 f(0)) (points of mean per unit of variance of the lead; positive
  behind, nil at parity, negative ahead), by a Gaussian kernel of bandwidth sd(G) n^(-1/7) with their Monte Carlo standard errors (`odds.price_of`);
  logged as `params` rows of component `odds`, kind `measured`, terms `lambda_win:<coach>`, `theta:<coach>` (+ `_se`, `lead_mean`, `lead_sd`, `bandwidth`),
  not in `odds.json`. The lead is against the best rival draw by draw (not the `Gap`'s best rival by expected final); read `theta_se` beside `theta`
  (a lead with ~30-100 draws near 0 has a huge one). Independent check: noise of sd sx added at fixed mean raises the title chance by lambda x theta x sx^2. The finite difference of the title chance under points +-x (common random numbers) is its test.
  Fixed constants of `odds.py`, each a judgment of the odds analysis (~/.cache/odds/report.md, sections 3 and 5) chosen from its backtest and none tuned
  since: `NOISE_SCALE` 0.75 (multiplier of every sd), `DRIFT_CAP` 6 and `DRIFT_LAG_MAX` 6 (the longest lag measured), `DRIFT_SHRINK` 0.5 (a coach's gain
  rate halfway to the league's), `EFF_PSEUDO_DF` 8 (the lineup sd's weight on the pool), `LAPSE_SMOOTH` (0.5, 50) (the lapse rate's prior), `KAPPA_CAP`
  1.5, `E_FLOOR` 0.2 and `E_CORE` 1.5 (the e above which a player counts in a variance and in a residual), `MIN_CELLS` 4, `MIN_JORNADAS` 4 (graded
  jornadas the fit needs), `CHECK_AHEAD` 4 (jornadas past the last lock at which the pairwise calls settle; the grade horizon). `BACKTEST` is the report's
  pairwise Brier shown beside the odds (7 overlapping cuts of one league path: thin, shown as such). The frozen round's share is the e still to play now
  (`decision.cells_at` at the cut: a locked jornada has no known points, they are in team_points) over the e the lock cells gave it (known points of a
  match advanced before the lock included): on 2026-12-06T0904Z the shares are Burton .549, Miguel .729, Laporta .487, Suso .456, Magic .676, the
  report's remaining over total e of jornada 15 to the digit.
  Named rules of `odds.py`, each tested there: `odds_are_a_distribution` (win chances sum to 1, each with its standard error);
  `odds_ignore_the_order_given` (coaches and players taken in name order: another order gives the same TitleOdds); `odds_are_the_seeds` (chunks of
  `CHUNK` draws from `SeedSequence([seed, chunk])`); `more_points_never_lower_the_odds` (common random numbers); `no_noise_is_the_leader` (no noise and
  no lapse: the greatest expected final wins, a tie shared; expected final = points + the sum of V); `frozen_round_counts_what_is_left` (the lock
  eleven's e still to play plus its share of the lineup effect; no drift, no lapse; a frozen round with nothing left to play adds no variance: the round
  shock moves only a player with e above 0); `drift_and_lapse_are_per_round_ahead`; `gap_is_against_the_strongest_rival`;
  `ahead_is_pairwise_at_the_check`; `cells_are_as_the_board_read_them` (the graded forecast of a lock plus the points known then);
  `fit_recovers_what_made_the_league`; `fit_needs_jornadas` (under `MIN_JORNADAS` graded jornadas no odds); `one_record_per_coach`;
  `a_cut_is_made_once` (a cut with rows is not made again; the logged rows are read once a stage; `reports/odds.json` is a function of the rows and is
  renamed into place); `history_is_one_cut_a_slot`; `health_scores_the_logged_calls` (Brier equal-weighted by check jornada and told by lag, with the
  points-so-far call at the same cut and a coin beside it; a call settles a minute before the lock of the jornada after its check jornada, so one on the
  last jornada, or whose next lock is unknown, is never scored; "too few jornadas yet" under `MIN_SCORED`; STALE past `STALE_HOURS`);
  Cash (#164 U1, 2026-12-17): a coach's money is worth the board's own rate. His expected final is known points + per round ahead (V + drift + R x cash
  / 1e6), R the points a million is worth a round (`hurdle.lam`, 0.026 in run 717) read from the `params` row (component `hurdle`, term `lambda`) of the
  run, else of the newest published run that has one, else 0 (no cash counted, said in `odds.json`); never recomputed here, no constant; the cash is
  `ledger.cash` (mine the app's `team_money`, a rival's the ledger flow plus the untracked gap: bonuses untracked, so an estimate). A debt is linear
  (points owed at the rate, not the lapse `p0`, which stays the fitted base rate). A round already locked for a coach earns him nothing, and the pairwise
  "ahead at the check" calls take only the rounds up to the check. Summed over the rounds ahead it is the board's kappa x cash (`hurdle.in_points`), so
  selling a player at his points-worth and holding the cash leaves the final unchanged and a sale at price p moves it by kappa (p - W), not by the player's
  whole season. The yield is a holding value, outside the lapse: a lost round (`p0`) or a coach with no legal eleven loses the play and the drift but
  never the money or the debt, so mean final = points + sum of (V + drift) + R x cash exactly. The rate is recorded with the cut (`params` row
  `odds`/`rate`) and a replay reads that row, else the board's lambda of the run, else of the newest run at or before the cut, never the newest overall.
  Drift is gross (the gain of V from upgrades, paid for with money), so cash and drift overlap partly: U2 measures how much. The odds before U1 counted no cash (a coach 80M in debt kept his whole squad, a sale lost the player and ignored the money); stored cuts
  keep their old values, no rewrite. `odds.json` gains `cash_counted` (the rule, `rate`, per coach `cash` and `points`; a cut re-written keeps the block the file holds for it, null only for a cut made before U1) and `history_model` (the stored history and the backtest line describe the older model, which counted no cash);
  `TitleOddsRow` is unchanged. Bids are not counted (the drift already credits upgrades and rivals' pending bids are not observed: #164 U3 if ever).
  Named rules: `cash_is_worth_the_rate`, `fair_sale_is_neutral`, `a_sale_moves_by_the_money_gap`, `a_locked_round_earns_nothing`,
  `the_check_takes_the_yield_to_the_check`, `rate_0_or_no_cash_is_today's` (bit-identical), `odds_rise_with_cash`, `rate_is_the_boards` (a replay reads the rate of its time), `cash_is_held_not_lapsed`,
  `read_counts_the_ledgers_cash_at_the_boards_rate`, `cash_is_the_ledgers`.
  `the_stage_is_after_the_report` (run.py selftest) and the health stage's own line is guarded (`health.odds_line`: a failure there prints
  `title odds: unavailable (<error class>)` and stops nothing).
- **Conduct (#165 S0; `ffcore/conduct.py`, ingest).** One `conduct` row per move the board advised at a cut (a bid or raise: `dec_opportunity` with a bid and a net above 0; a sale: `dec_offer` with verdict sell), joined to what the owner did: outcome none, placed (a bid seen in the window, possibly withdrawn since), accepted (a listing won above the held bid, or the player sold by the lock) or late (a sale within `LATE_DAYS` after the lock), with the stamps and amount seen, `lo` the lower bound of a placed bid's time, `net` the board's points for the move and `first_cut` / `n_cuts` (a move advised at several cuts counts once: rows with cut == first_cut, or weight 1 / n_cuts). The grade stage writes a row once its window is closed and observed (`grading.record_conduct`; a failure there is printed and measured as `conduct_failed`, nothing else is gated). `covered` says whether a none means not done: own bids are seen only at looks, so a bid placed and lost between the last look and the close is not observable, while a won bid and a sale always are. A fact only: no decision reads it.
- **offer.exists writer (#152 U10c).** The grade stage writes one `params` row a run for `offer.exists` (`grading.record_offer_exists`: `fitted.rate_of` over `grading.offer_trials`, one `Trial(until, offered)` per player-night of the nights the grade already computed, cut = the newest night's `until`, window `OFFER_WINDOW_DAYS`, then `fitted.measured_row`); its n is `listed@window` and its value `offered@window / listed@window` of `offer_grade`; no row when no player-night counts. It uses nothing known after its cut and is guarded (`recorded("offer_exists")`: a failure is measured as `offer_exists_failed` and gates neither the grade nor the board; a failing grade leaves the row). `OfferNight.until` is the stamp of the next daily cut. The grade now reads the model of each night as the decision did, `grading.read_model` over `loader.fitted_over(days)` (no more refusal of a measured store); while `PRIORS[EXISTS].live` is False every read is the prior 0.93, so measure_log values and decisions are those of before the writer, and the row is shadow evidence (`fitted:` shows `prior-off` or `shadow`). `grading.wilson` is gone: `fitted.wilson`.
- **Lock check (#165 U8; `ffcore/lockcheck.py`, ingest).** One `lock_check` row per jornada, written by the grade stage (`grading.record_lock_checks`; a failure is measured as `lock_check_failed`) once the lock after its own (the chronological next) has passed, so its points are known; a jornada is written once (known by jornada), and one whose lock was read before the first standings observation is never due. `cash` is mine a minute before the app's lock by the ledger fold; `eleven` and `worth` the app's fielded eleven and the points it scored in the jornada (`Season.scored`, the advanced matches included: the jornada pays the eleven fielded at the lock, j6 55 = 22 advanced + 33, and the team's points at the lock's own read do not include them); `points` the team's known points at the next lock less those at its own (`lockcheck.points_between`, also `odds.jornada_points`); `voided` = 0 points though the eleven's worth is above 0. A standings row older than `STALE_HOURS` (24: the gaps between standings snapshots are 0.7 h at the median and 11.75 h at most since October; only 24.2 h and a 58 h outage exceed it) gives no cash and no points: no row, retried next run. A void with cash 0 or more is not explained by the cash rule and the health line `lock_check:` counts it apart. Records version 1. Rollback: code without the kind reads a run directory that holds `lock_check.jsonl` as before (a reader opens only the files of the kinds it knows, by the run's `counts`), so the kind is merely invisible to it. A fact only: no decision reads it.

- **Cash loss (#156 U5; `ffcore/records.py` `CashLossRow`, `board.cash_loss_records`).** Kind `cash_loss`, file `cash_loss.jsonl`, records version 2: `cut, lock, cash, at, slope, p_short, base_cash, base_at, base_slope`, one row a lock the bids tell apart (`board.locks_reached`: the deadlines up to the first at or after the last close of a bid held, the first one at least; a later deadline reads the same bids and cash and would repeat the row), `lock` stamped as `cut` is. Written by the board at publish as a shadow (`board.shadows_of`), from the club the board's own cover leaves (`approach.Plan.after`, the one selector `shadow.base_of` and `board.base_doc` also read: the cover's sales made, the option's cash at the lock with the credit counted once), the bids `held_of` the document's buys gives (the bids placed and the advised ones, at most TOP_BUYS, each at the amount it is held at with the chance of that amount; `cash_audit` weighs only the first JOINT_MAX of those ranked) and the rate the board was made with. The cash is the one lock cash of that club for every lock: the credits of the inputs all land by the first deadline (`decision.credits_of`), so no lock holds a different credit. `cash` is the cash planned for the lock before the bids, `at` the points expected lost there (`cashloss.cash_loss`: the cover cost of the club that has won the bids, the sales that fund them included; measured on the club the cover leaves, so it excludes the cover's own cost `found.cost`), `slope` the points the next euro saves (a central difference over 1M of `at`, so it is 0 on every plateau of the cover and positive only across one of its steps: mostly 0), `p_short` the chance the bids won leave the lock below 0. A bid counts for the locks it closes strictly before (no close: all). `base_cash`, `base_at` and `base_slope` (#176, version 2) are the same three selectors of the club BEFORE the cover (`made.club`, the base `approach.Plan.after` starts from, read at its own `lock_cash()`; equal to the row's own when no plan covers): the cover's own cost and the slope of the short cash, which the rows of the club after the cover cannot show because that club is not short; `shadowgrade` reads `base_slope` for the cross-check of the break price (short cuts with no funded buy and a slope above 0: price per euro within a factor of 2 of the slope) and for the expected-cash-loss part of its safety rule. The grade stage re-decides nothing for it. Rollback: code without the kind reads a run directory that holds `cash_loss.jsonl` as before (the kind is merely invisible to it); a version 1 row reads with the base fields equal to the row's own, and code that knows only version 1 refuses a version 2 file, so to roll back past #176 delete the `cash_loss.jsonl` of the runs written since (the kind is a log, nothing reads it for a decision). Only `peek.py` and cross-run reads of the `cash_loss` kind fail on old code for a v2 file; every other kind and the v1 rows keep reading. Log-only: no decision reads it, a failure of its rows, or a malformed row, is counted as `shadow_failed` and never gates the board, `decisions.json` is the same bytes. The health line `cash_loss: N rows, S locks with p_short > 0.05, worst loss X points (lock), W before the cover` reads this run's rows (W the worst `base_at`).
- **Availability grade (#167 S0; `availgrade.py`, grading).** The health stage prints `availability: ...`: the Brier of the production chance of appearing (`grade_cell.plays` of the cells at their own lock, the model's chance of playing a minute before it; for a Late player it is the unzeroed p, not the p that counts for an owner, #169). `grade_cell` rows written before #169 carry the zeroed p for Late players (no version bump), so availability windows spanning the change mix the two meanings, and a revert restores the old one against `season_facts.appearances`, for all players' cells and for those in contention (p >= `CONTENTION`, 0.05; the all-cells figure is flattered by the many p near 0), each over the season and the last 3 jornadas, with the base rate and the constant forecast of it (b(1-b)) beside, the calibration by p in bins (p = 0 apart), and the cells left unscored (no p, or jornada not done); "too few jornadas yet" under `MIN_JORNADAS`. No decision reads it; the lines are guarded (`health.availability_lines`: a failure prints `availability: unavailable (<error class>)` and stops nothing). Two more lines follow it (#167 U0, U4): `availability strata` (the cells at their lock split flagged / unflagged, each with n, Brier, its Murphy decomposition into reliability, resolution and uncertainty, and the cells of p = 0 and of p in 0.6-0.8 with the share that appeared; and every cell by ahead 0..4) and `availability calibration` (shadow, `availcal.py`: Platt `sigma(a logit p + b)` and isotonic recalibrations of p, each fitted leave-one-jornada-out on the cells of p in (0, 1), p = 0 and 1 untouched; the Brier each would recover over the cells at their lock and over p in 0.6-0.8, the mean squared error of e against the points moved in proportion (e' = e p'/p), and Platt's recovery by ahead). Nothing reads them. Tested: a perfect forecast scores 0, the constant base-rate forecast b(1-b), Brier is order-free, the bins partition the scored cells, unscored cells are counted and never graded, and every appeared (player, jornada) with a cell is scored appeared.
- **`eleven.py`** (pure, no database): the eleven is fixed, never searched by formation. `points(squad, pos, value)` is V,
  the points of the best legal eleven of one jornada (the best shape's top players of each position summed), `None` when
  no legal eleven exists (fewer than 11 players or no shape fits; that depends on the positions alone, never on value).
  `best_eleven` builds who plays (`build`) and settles it (`settle`: a bench player who improves it swaps in, until none
  does); `swap` is the label "does this player improve my eleven, for whom, by how much". `best_total` is the brute-force
  oracle over every eleven, used by the selftests only. Nothing else values a squad: the old `remove`, `remove_all`,
  `removal_cost` and `worth.lost_points` are gone.
- **`valuation.py`** (decision layer): the one valuation of a move (`docs/notes/one-valuation-of-a-move.md`). A `Move` is the
  players sold and bought, each side with the game-clock moment it is made; `squad_at(squad, move, jornada, locks)` is the
  squad that plays a jornada (each side only if `rules.in_force` counts its moment); `Value` is V summed over a `Window`
  with `gap` the jornadas that have no legal eleven (they score 0); `Delta` is the Value after the move less the Value
  without it (`value_of`, `delta`). A `Window` is the jornadas a move counts for, from `rules.in_force`; its readers
  `lock`, `next4` (`NEXT_JORNADAS` = 4) and `season` are prefixes of that one window, and the decision value is the
  season. `read` gives a `Reading` (`points`, `window` over `READERS`, `gap`) and is the one reading of a sale;
  `Buyer.gain` the gain of buying one player over one squad. V is taken per jornada (the eleven is re-picked at each
  lock), not once for the summed forecast. Checked against brute force.
- **Holds (#145)**: a listing that rises is bought to hold. `decision.exit_of` is the one reader of the price forecast: the sale side reads the rows
  up to the next lock (`Inputs.nights`), the rise held within +-`TREND_CAP` (a rise only: a player with an expected fall is read by `hurdle.foreseen`, below); the hold reads the row at `HOLD_NIGHTS` (14, the fit is calibrated
  there: fitted against realised rise over the 58-day panel agree up to a rise of 0.5, `HOLD_BOUND`) and credits `HOLD_EDGE` (0.5: a conservative choice, the replay at half the
  appreciation stays positive; at 0.75 and 1.0 the decided replay earns more) of it, and for a player worth more than `HOLD_VALUE` (30M) `HOLD_ABOVE_FACTOR` (0.5) of that credit (a factor, no longer zero: out of sample the realised/fitted 14-night rise above 30M is 0.88 pooled, 90% CI 0.71-1.05, 116 episodes, 72 players, passes the level test and fails only halves stability, 0.66 then 1.04; 0.5 is below both halves and the CI's lower bound; falsifier: the `health:` price gate line (`pricegrade.gate_line`; the thresholds are `pricegrade.GATE_FLOOR`, `GATE_HALVES` and `GATE_MIN_N`, applied only to the `episodes` cell of the rise above `HOLD_VALUE` at `HOLD_NIGHTS`: one pair per player per 14 nights, fitted 10% or more, its own n and halves; the all-pairs `price_grade` table is information, its pairs overlap) after jornadas 14-16: drop the factor to 0 if the lower bound of the interval is at most the floor, raise it if both halves are within the band, else leave it; a fall has no lever and no rule; informational, no decision reads it; the credit steps 1 -> 0.5 across 30M by design and never rises with value): `Exit.hold`, `hurdle.held_rise`. The price after the hold is
  `hurdle.held(exit)` = `draw(value)` x (1 + hold), and the buy's Stake is `hurdle.hold_stake` (cap = max(W, held): the capital is free, k = 0) only when the hold is funded: `decision.held_bids` gives the cash at the lock (`rules.cash_at_lock` after the bids placed and
  the expected credit) and the free squad slots (`SQUAD_MAX`, bids pending counted) to the holds, best expected profit first; any other buy keeps
  k = n (cap W: the points alone). `prospects` carries `profit` (`hurdle.profit`: the points of the proceeds over the bid and over his own points; money x n x
  LAMBDA) and orders by gain plus profit; the board adds it to the buy's gain in `approach(..., extra=)`, so the funding (bid margin, lock cash, the slot,
  the sales) is `approach`'s as for every buy. A bid placed keeps its hold only while cash at the lock stays 0 or more (else k = n and the board lowers or withdraws it). A held riser is sold by the same Exit (#149): `worth.sale_reserve`, the reserve `worth.rent` takes, reads a sale that loses no points through
  `hurdle.holding(exit)` (HOLD_NIGHTS nights, the hold as the rise, so the later price is `hurdle.held`), stopped at the closes left by the one stopping rule
  (`worth.waiting_values`): he is not sold under what holding him is expected to fetch, where it was the capped sale rise (+3%), which turned the hold into a
  flip. **Falls are charged (hold redesign, step 1)**: `hurdle.held_rise` is signed: a rise is credited as above, a fall is the fit itself (unclamped, any value; pooled over value bands the fall bucket fits -13% against a realised -12.5%, but in a band the realised share can be far lower: `ratio_at` gives 0.60 of the fit at 14 nights for a 48.5M player on 2026-12-16), `Exit.hold` < 0 (a player with no fold row within `HOLD_NIGHTS` has none; the sale's rise stays within +-`TREND_CAP`, and `holding`, `prospects` hold only on `hold > 0`). A buy for points has the Stake of `hurdle.falling(exit)`, whose drift is that fall times the value; `hurdle.falls(stake)` = min(0, drift) is the one charge, read by `board.resale_of` = `draw(value)` + falls, the resale `Money` pays the funded net against (buys and replacements), so a faller's net, bid and walk-away drop by kappa x fall and nothing else moves (no new parameter; lambda reads points only). `hurdle.cap` is read only by the hold route (drift 0 there) and is unchanged. **One price change for held players**: `hurdle.expected_fall` (the fit over `HOLD_NIGHTS`, the one definition; the credited fall, #163, stays a shadow and moving to it is one edit there) is read by the buy's charge (`falling`) and, through `hurdle.foreseen`, by every sale of the player: `stake`'s drift (the sale reserve of a sale that loses points), `later`, `drift` (the cover plan's `Club.drift`) and the waiting reserves (`hurdle.waited`: the draw drifted over the nights waited, the draw itself with no close left). A player with no expected fall is read by the capped sale rise as before, byte for byte. Grade: `tools/lfg-rules holds` (the rules' grid) and
  `tools/lfg-rules decided` (the decision's own bids at the real winning prices, cash 30M at each cut): rows `momentum` (the grid's exit: sold when the 3-day change is 0
  or less) and `rule` (sold by `worth.sale_reserve` against one of the night's offers, mean of `RULE_DRAWS` seeds, `se` its standard error), for the decision's bids and
  for the grid's headline buys (`hl`).
- **`approach.approach(club, player, bid, win, rounds)`**: how to get a buy: the sales tonight on the standing offers (they raise
  cash and the debt limit, `rules.bid_margin`), the sales after the auction by the lock (`rules.cash_at_lock`; the price of a
  player with no offer is `SALE_ESTIMATE` x his value, and the lock margin is also shown with those sales `SALE_SD` lower),
  the offers to hold, the cash left if the bid is lost, and the net gain: the win-weighted points the buy adds less the points
  the sales cost (`Approach.gain`, `cost_won`, `cost_lost`, `net`, all V differences from `eleven.points`). `Rounds` holds
  the forecast cells, `now` (the jornadas a sale made now counts for) and `arrives` (those the won buy counts for; `before`
  is the difference): a sale tonight is gone from the squad in every jornada of `now`, so a sale before the lock that is
  covered only after it costs the jornada between. `recourse.Side` is only a memo of V per jornada over subsets of one
  squad (a set of players is a bitmask); a set that leaves no legal eleven costs `None`, and `approach` skips it. No cap on
  the sales; squad max counts pending bids; a legal eleven always remains; checked against brute force on small leagues.
  `approach.replacement(club, sold, player, bid, win, rounds)` is the pair that sells a player whose sale leaves no eleven
  and buys one: a jornada with no legal eleven scores nothing and the cost counts it (`Side.forgone`).
- **`decision.inputs_at`**: the league at a cut as the typed `Inputs` and the cells; `cells_of`, `lock_times`, `window_of`
  (the Window of a buy at its close), `window_value` and `prospects`
  (each market player by `valuation.Buyer`); `decision_at`, `replay` and `decisions` run it at one cut or over many. Nothing else of the old decision survives.
- **Taps:** only `list` is done from the phone (`act.py`; an already-listed player, error 030.01.52, counts as listed).
- **Listing is automatic:** `lfg-list` (timer: every 5 min and 22:19 Madrid) runs `act.py ensure`, which lists every squad player without a listing (read from the app's `teams` and `market`; one POST `market/sell` each, at max(value, the app's now)) and logs to `~/.local/state/lfg/list.log` only when it listed or refused something; the board's `list` line then appears only when that has failed.
- **Advice after a bid is placed, the `do` items and the capture (#163, 2026-12-05).** Placing a bid is no evidence about the listing: `stance_of` no longer replaces `advised`/`advised_win` by the cut-back move when the room shared by the raises of the other bids (`approach.Spend`) does not carry the full raise (that made the advised chance of placed bids fall by more than 0.10 on 6 of 13 listings against 0 of 15 unplaced, e.g. a 98% raise that became "Keep it"); the clamp lives in `to`/`cut`/`to_win`. `why_not_placed = cash` reads the line's funded plan (`approach.funded_room` below 0: the cash at the lock, which sales before it make), not the cash at the cut. `board.bid_items` lists in `do` one "bid X by T" or "raise to X by T" for each open listing nothing binds (X the line's `amount` or `to`; the sender's `bidlimit.bid_limit` never allows more than it). `dec_opportunity` v2 records `net` (the funded net of the advised bid); `grading.capture_of` = sum of the net won over the net advised, closed listings, last cut before the close; the grade stage measures it over the last 14 days and `health` prints it.
- **Bid raiser (DRY RUN ONLY, default off, cannot send):** `act.py raise [--dry]` (wrapper `tools/lfg-raise`; unit and timer files
  `tools/systemd/lfg-raise.*`, written but NOT installed or enabled) weighs each board buy line with `move == "raise"` and writes what
  raising the owner's placed bid to the board's `to` would do, as a `place_dry` record (cut, at, evening, pass 1|2, player, market id,
  amount placed, `to`, target, delta, would-raise, skip reason) appended to `~/.local/state/lfg/place_dry.jsonl` (run-record line format,
  versioned reader, kind in `ffcore.records.KINDS`). It implements no rule: `to`, `amount`, `walk_away` and `funding.lock_margin` are the
  board's; its own checks, in order: kill switch file `NO_RAISE`; `RAISE_MODE` file off (default, also when missing or garbled) | dry | live
  (live is REFUSED; the one write path of a bid is `bidcall.send_raise`, imported by no entry point, which a future dashboard tap would call with a call it builds; `act.py` holds no app that changes a bid: `raise_run` reads the market through a `Reader` and hands `raise_bids` the list);
  Madrid clock in [22:00, 22:22:30); a board over 20 min old, or whose `market_at` is before the latest look (newest raw snapshot), is STALE and marks each row `stale` with `age_min`; a board over 20 min old is refused by `bid_limit` (skip "the board is over 20 min old"), as a tap would be; the
  market read now (a GET, as `ensure_listed` does; the login is made only in dry mode): a bid of yours on him, not closing within 90 s,
  holding exactly the board's `amount` (else "owner changed it"); one entry per (market item, evening, pass) in `raise.dry.done.jsonl`
  so a repeat writes nothing, at most 2 raises of an auction per evening; the decision is `bidlimit.bid_limit` (pure, the one definition of what may be sent, also asked by `send_raise`), joined on the app's ids of the line's `act` block (`board.bid_act`: playerMaster id, market id, bid id; the line's `key` is the board's own id and is never matched against the app's): target = floor(min(`to`, walk-away, placed + the
  cash room)), above the placed bid only (never lowers, withdraws or opens a bid), the room being `approach.Spend.left(approach.funded_room(funding))`, cumulative over the
  lines in board-net order (the least `lock_margin` or `margin` so far, seeded with `can_bid`), a raise the room does not allow in full is cut back to it; a number that is nan or infinite refuses. `send_raise` takes its cash room from the raises the app already holds on the board's other lines (`bidlimit.spent_by`), so taps in any order share one cash at the lock. A refusal carries no amount: `place_dry` v3 adds `would_have`, what `bid_limit` gives on the same board as if it were fresh (stale-board rows keep their amounts there; v1 and v2 files read, and an older file is rewritten whole in v3 at the next append).
  **The experiment:** `RAISE_MODE=dry` for 10 evenings; compare each night's would-raise `to` with the amount the owner finally placed
  (flips: placed lost and `to` was above the rival's price; waste: placed won and `to` above it: pure extra spend). Not yet approved by
  the owner, all three needed before anything goes live: one supervised capture of the app's own bid call, a dashboard tap by the owner that calls `send_raise` (nothing the assistant runs sends a bid), and switching the mode file to live (first capped). Design: `~/.cache/place-design/DESIGN.md`.
- **`dec_offer`** (the record of each standing offer at a run's cut, version 3): `delta_next4`, `delta_season` (the
  sale's Delta, 0 for a bench player, null when no eleven remains), `fields` (the squad after the sale fields a legal eleven),
  `gap`, and from 2026-11-27 `verdict` (the sells row's word after `board.settle`: sell, wait, hold or needs_replacement) and
  `reserve` (the least offer the sale rule takes); version 1 rows (`lost4`, `lost_season`) and version 2 rows (no verdict) are
  read as v3 through `records` with those fields None. Grading leaves out, by
  `grading.sound_offers`, the rows without `fields` from `grading.FABRICATED_FROM` (2026-11-20T19:40Z, when a squad of 11
  with no bench was given the whole eleven as every player's loss) until the first row that has `fields`; the store is
  not edited, and `health` prints the number excluded.
- **The stated sell verdicts are graded each run** (#69 E; `grading.record_sales` -> `board_scores`, rows of `sale_score` with group
  `board`). Every stored row that states a verdict (sell, wait, hold; none for needs_replacement or an eleven player's "your call") is
  an offer judged before the sale: it is graded as the sale it would have been (the player, the minute after the cut, the offer; the same
  `course` and `salegrade.grade` at `RATE` as a real sale: eleven cover less points sold if he was in the eleven, plus `RATE` x (offer less
  his value at the horizon's end)), at the lock, next4 and season horizons. The unit is one decision per player, lock window and verdict
  (`grading.decisions`: the earliest offer, since the same offer is restated at every cut of the window and one player's rows are not
  independent sales). Cases (`salegrade.verdict_scores`): `take` (sell), `wait`, `hold`: the Score of the net of selling at those offers (take
  should be above 0, hold at or below) and `<case>.win`, the wins Score (net above 0): `total_net` is the number of wins, `per_million` the
  share, interval of the count (divide by n). **TAKE precision** = `take.win` share; **HOLD miss** = `hold.win` share. Intervals are the
  scorer's own (leave-one-out range, bootstrap 95%). `health` prints the summary each run (`health.verdicts`) and puts words in the trouble
  text only for a verdict worse than a coin with at least `VERDICT_MIN_N` (20) sales: TAKE precision interval below 50% or HOLD miss
  interval above it; the notice has no figures, so it does not change run to run. Rows recorded before the verdict was stored (all of them
  until 2026-11-27) are not graded; the reserve is recorded for a later calibration. First reading, by replaying today's rule over the
  older rows (a one-off, not kept): 4 take (precision 50%, 0..100%), 20 hold (miss 35%, 15..55%), net at hold offers -43 (-77..-15).
- **Not true any more:** the horizon of 8 jornadas (`board.AHEAD`, `worth.PER_MILLION_AHEAD`), the sale note strings
  (`offer_note`), the `INF` cost, `eleven.remove*`, `worth.lost_points`, the recommender, `plan_rows`, `worth_on`, the ledger and sale due times, `sim_*` and
  `decision_*` tables, the hold, the line-up reminder (`remind.py`, `lock_due`, `lineup_alert`); since 2026-11-22 (one
  exchange rate, `hurdle.py`): `rules.BID_TARGET` and `auction.bid_for` (the 0.90-chance bid), `worth.points_per_million`,
  the r06 rules, `bench_option`, `STOPGAP_RATE`, `r_estimate`, `best_yield`, `grading.buys_at`, `market.py` (PAR, kappa,
  the graded replacement level), `tools/market-grade` and the `market` key of decisions.json.

Sections 5, 7 and 8 describe the planner removed on 2026-11-08; they are kept as the record of why it was built.

## 5. The reasoning behind the plan [plan, gain]

Kept because it explains why the code is shaped this way; the code that implemented it was deleted.

- A player is worth what he adds to the eleven: F(S+p) − F(S), value over replacement, with values interacting (a
  second keeper adds almost nothing, a keeper to a squad without one a whole slot). So moves are valued as a set
  against the slots, never one at a time and summed.
- **Money has a price:** maximise F(S) + V(cash left) subject to cash ≥ 0 at the lock. With the budget priced by λ
  (the shadow price, points per million), a buy is worth it if its points over replacement beat λ × cost; a sale if the
  points lost are under λ × what it raises. λ moves daily: high in debt, low with cash and nothing worth buying.
  Earlier stand-ins for λ (`MONEY_RATE`, the 70% bar, `cheapest_cover`) were deleted. What stays a judgement is V, the
  value of money at the horizon's end.
- **A bid is a lottery:** worth = P(b) × (value over replacement − λ × b); the best bid is below what he is worth by
  an amount the odds set (shading). Several bids are a portfolio: the budget must hold on every outcome.
- **Chance of first:** maximising it is a variance sweep (Hunter, Vielma & Zaman); tried and removed 2026-10-31
  (κ = 0 alone scored best).
- **Nights before the lock** are planned by re-solving at every run (rolling horizon), not by one program over scenarios;
  revisit only if the backtest shows money left on the table between runs.
- **Closed-form gain:** a move's gain has mean Σa and variance `(1+share²)Σv + share²Σa²`; the chance is the normal's.
  Standings use the same normal. Checked against 3000 simulated seasons: same verdict on 140 moves; p_win within 0.007.
  Both share the assumptions (independent players, one persistent error each), so neither fixes p_win's overconfidence.
- **Tried and not taken:** a buy funded by several sales costed one by one (476 vs 560: the sum flatters); consolidating
  the bench into a star wins no points on these forecasts; a phantom for every manager (rivals cannot all win the same
  bids); the exact integer program (deleted); porting the forecast to SQL for speed.

## 6. Open model questions (from the stress test) [model]

1. A sale to an offer cannot follow the auctions the same night. A funding sale is on tonight's standing offer (known
   amount, but a player gone for nobody if the bid is lost) or on the next close's offer (certain to come, amount ≈
   value, sd 0.057, so the lock's cash check rests on that ratio). `approach.prices` takes the standing offer, else `SALE_ESTIMATE` of his worth.
   Open: price the lock's risk from the offer ratio's spread, as a constraint, not a second objective.
2. Unlisted players have no sale until listed.

## 7. The list: what to do, in order [next-steps]

Rule for each: the page decides nothing; any new number is a column from Decision.

**Now: what wins the league**
1. The plan block as one compact table (one row per move: action and price, points, "plan without it" column with red
   blocker, bid chips, facts behind a tap; head as one dense line). Points only: chance of first
   per move was considered and dropped 2026-11-06 (too complex, forecasts too noisy). Check with `shot`.
2. ~~Confirm sheet (U9)~~ done 2026-11-06: the confirm says points and cash after, from the board's numbers.

**Then: make the plan more right**
4. ~~Offer-lapse risk (6.1)~~ decided 2026-11-06: accepted, no haircut (a 5.7% wobble on one small sale is below forecast noise). Revisit only if a lock actually fails on it.
5. ~~Search caps~~ measured 2026-11-06 with `_selftest_search(n=1000, seed=7, strict=False)` (3 min): the plan misses the best mix in 1.6% of random leagues, by 1.1 points on average (max 3.0). Left as they are. Board price view dropped 2026-11-06: it would lengthen a page already too long, and its numbers are on the plan rows.
6. Relist against wait; unlisted players' proceeds in the plan.

**Then: know whether it worked**
7. Lost bids told (U7), the cash path against the debt limit (U8), rivals ranked by chance above you (U10), one ping
   with the next deadline (U11), board age against the close (U12), history of bids won/lost (U13).

**Housekeeping, when idle**
8. Recommender cut-offs from data; pin legacy forecast moments; sibling worktrees (`act`, `squad-cap`, `fast-plan`,
   `fast-int`, `move-cost` dirty; `position-baseline` has two parked October commits); stale agent patches in
   `~/.local/share/lfg-stale-patches/`; `late_arrivals` redundancy; grade-stage speed (~250 s).

**Done:** per-row `detail`; offer expiry; the plan in order with `cash_then` and due; blockers; deadline strip; one
`show` formatter; the eleven as a pitch; one `Move` component; the plan on the first phone screen;
the `READ` list so the live plan sees locks, closes and offers.

**Yours, not engineering:** account actions (bids, accepting offers, listing players: the game only offers for listed
players). Market closes daily 22:24 CET.

## 8. The 2026-11-01 "bugs found" list, checked against the code (2026-11-06)

- **Fixed 2026-11-06:** `lfg-watch` took `rerun.json` and `hold.json` with `cat && rm`, so a tap between the two was lost;
  it now `mv`s first (accept was already atomic).
- **Gone from the code, so dropped:** `lineup_alert` vs `field_basis` (`field_basis` no longer exists); money over
  `hmax` vs `MONEY_H` (`MONEY_H` no longer exists; the money replay was deleted); `p_now` behind a jornada (no longer
  in `src`); the backtest never offering listed players (`acquire` is gone with the money replay); `board_json` joining
  a buy's asking and win by name (rows now carry `key`).
- **Fixed earlier, per the notes:** a second league overwriting the first; ruff never run; the backtest's forecast
  differing from the board's; `replay_forecast` keyed by variant not code.

## 9. Working agreements [memory]

- Test and commit as we go; push after a green commit; deploy only through `./deploy.sh` on its own.
- Diagnose the structural problem first (root causes); once a plan is approved, carry it through.
- No duplication: extend the production piece and audit diffs for second copies; one formatter (`show`); no ad-hoc
  scripts with their own matching.
- Design the math before code: state the formulation and agree it before coding or testing.
- Profile before commit: time the board/backtest; slowdowns are regressions.
- Decide on what you optimise: one place, one objective; others only read it.
- Old code is not the spec: design from needs; old numbers are a score to beat.
- The ceiling measure is a smoke test, not a gate: gate planner changes on tests and invariants.
- Untested changes do not go live; the backtest is a noisy smoke test.
- Look for established solutions first (prior art) for common problems.
- Clean up scratch copies (store copies, patches) once used; never leave them in `data/`.
- Property tests; flag duplication preemptively.
- Do not touch the account (bids, accepting offers) without your explicit go. Live runs may be triggered freely.

**Processes (2026-11-28).** Nothing runs unattended, and no record or key is written, without a consumer, a cost and a review date;
`tools/hygiene.py` (a gate suite) fails when a unit file in `tools/systemd` has no row here, when a review date below has passed, when a
record kind or a `decisions.json` key has no reader in `src`/`tools` and no dated entry in its `EXEMPT`, or when that entry is due.
The health stage names any stage above 1.5x the median of its previous 14 runs and 2 s (`health.slow_stages`), except `grade`, which is bimodal by
design (about 4 s when the grades stand, 2 min or more when the code changed them) and never judged, and `parse`, whose floor is 8 s (new snapshots make it jump 1.4 s to 3-7 s).

| process | purpose | consumer | cost | review | sunset rule |
|---|---|---|---|---|---|
| `lfg-run` | the sweep: every stage of `run.py`, report committed (lfg.service, installed outside the repo); `run.py` publishes the run's status (`runstatus.py`: trigger, started, finished, outcome, commit, stages) as `run.json` beside the report for every run, whoever triggered it (#173) | the report page, the phone ping | one run: about 3 min (grade 4 s cached, 2 min not), one run directory of the store | 2027-02-01 | none: the product |
| `lfg-watch` | runs the sweep when the report button leaves `rerun.json`, and sets its trigger (`LFG_TRIGGER=button`); when `lfg-run` exits non-zero it publishes the failed-before-first-stage record (`runstatus.py abandoned`: the same record, no stages) unless the published record is that run's own or another run's live one; a run whose own record says done but whose wrapper then fails (commit or push) shows done | the owner, via the report page | a poll each minute, nothing when idle | 2027-02-01 | none |
| `lfg-accept` | does the lines accepted on the report page (timer: every 5 s) | the owner (`accept.json` beside the report) | a read of one file each tick; an account action only on a press | 2027-02-01 | none |
| `lfg-list` | lists every squad player without a listing (timer: every 5 min and 22:19 Madrid) | the owner (the market listings, `list.log`) | one GET a pass, one POST a listing; `list.log` grows only when it lists | 2027-02-01 | none |
| `lfg-look` | stores a look at the open auctions at 22:04, 22:14 and 22:19 Madrid (`lfg-run` with `LFG_LOOK=1`) | the board (`market_at`), grading of the auctions | three raw snapshots a night | 2027-02-01 | none |
| `lfg-raise` | EXPERIMENT, DRY RUN ONLY since 2026-11-28: weighs raising the owner's placed bids to the board's `to` (22:06 and 22:20:30; unit not enabled) | the owner, reading `place_dry.jsonl` against the amounts he placed | two market GETs a night, a few `place_dry` rows | 2026-12-29 | about 10 evenings of would-raise against the owner's placed amounts; then either wire a tap to `send_raise` and go live with the owner's explicit go, or remove `act.py raise`, `tools/lfg-raise` and its units |

---

## 10. What this draft leaves out, and why (your call on each)

| From | Left out | Reason |
|---|---|---|
| `simplify.md` | the 140-line "frontiers crossed" list, grouped by file:line | a snapshot of 2026-11-04 ("the state before that slice"); `tools/frontiers.py` prints the live list |
| `simplify.md` | the 19-row "one home" concept table and "plan by layer" | mostly done (rows 1, 3–8 closed 2026-11-04); the principle is kept in §3 |
| `simplify.md` | the forecast attribute table and its measured SQL-vs-Python comparison | implementation detail; lives in `schema.sql` |
| `simplify.md` | "Dead or idle (cleared)" | history of deletions |
| `simplify.md` | the module exports table | regenerated by `tools/frontiers.py --table` |
| `plan.md` | the October design, the 2026-10-28 prototype result, the order list with old backtest numbers | superseded; the reasoning is kept in §5 |
| `gain.md` | the golden-board effects of the SQL port | history; the formula and its check are in §5 |
| `plan-datasette.md` | all phase/slice step logs (S0–S6, 2.x, 5.x, 6.x), timings, golden board counts | done and in git history; findings that still matter are in §2 |
| `plan-datasette.md` | "Later" list: decision journal, never-recommend list, weekly league recap, rival bid prediction | ideas, not agreed work; add to §7 if you want any |
| `plan-datasette.md` | 5.4 champion/challenger, 5.2 phantom coach details | unbuilt / parked (memory has the phantom note) |
| `archive/simplify-log.md` | everything | already an archive |
| memory | kids' games, bandkit, RetroArch, Luanti | unrelated to this project |

**Decision (mine, reverse any):** every row of this table is cut. The six old docs are deleted once you have read
this one; they stay in git history. The "Later" ideas are not in the list because nobody agreed to them.
