"""Parser self-report: a source whose newest snapshot is late or thin is
told to you, with the last good one to start from: once, again only when
the trouble changes, forgotten when it is gone. parser_health over snapshots_of
decides; main is the run's health stage.

Named rules, each tested:
  usual_needs_five: a source is judged only with at least 5 snapshots among the 20 before its newest.
  stale_before_thin: stale when its newest is later than max(6 h, 3 usual gaps), else thin when under half the usual
    rows, else ok.
  last_good_is_newest_usual: last_good is the newest snapshot (of all, up to the cut) of at least half the usual
    rows.
  rounded_half_up: usual_rows, hours_since and usual_gap_h are rounded to a tenth, a tie away from zero (as SQLite).
  drift_is_the_latest_calibration: the drifting bins told are those of the newest calibration, this run's when it
    scored the auctions, else the latest published run's that has any.

  slow_is_above_the_usual: a stage is told when its seconds this run are above COST_FACTOR times the median of its seconds in the
    last COST_RUNS runs and above its floor (COST_FLOORS, else COST_FLOOR_S); grade is never judged; silent for a stage with fewer than COST_RUNS earlier runs.
  price_gate_is_told_from_the_latest_cells: the price gate line (informational, never a notice) is that of the newest run that has
    price_grade cells, this run's when it graded the prices, and names the signs whose call moved since the run before it.
  sale_gate_is_the_latest_sale_score: the bench sales told are Miguel's n at the season horizon of the newest sale_score,
    this run's when it graded the sales, else the latest published run's that has any; told from SALE_GATE_N on.
  fitted_line_is_read_at_the_cut: the `fitted:` line tells each store name of rules.PRIORS as loader.fitted_at(cut) reads it (state, value, n, age); standing, never a notice.

    python src/health.py text    # what to tell you, empty if every source is fine (reads the parse cache)
"""
from __future__ import annotations

import math
import statistics
import sys
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, NamedTuple, cast

from ffcore import identity, loader, parsed, rules, season_facts, state, store
from ffcore import observations as ob
from ffcore.clock import cut
from ffcore.identity import Unmatched
import pricegrade
import swapgrade
import salegrade
from ffcore.fitted import Read
from ffcore.records import AuctionCalibration, CashLossRow, LockCheck, MeasureLog, PriceGrade, RunMeasure, SaleScore
from ffcore.source_health import HEALTH_SOURCES, Health, Snapshot, parser_health, snapshots_of, tenth
from ffcore.rules import Name
from ffcore.store import RunRecords
from publish import notify

__all__ = ["drifting", "main", "price_gate", "said", "sale_gate_line", "sale_scores", "slow_stages", "text", "trouble", "verdicts"]

SENT = Path.home() / ".local/state/lfg/health.sent"
UNMATCHED_FROM = 5e6
SALE_GATE_N = 40
PRICE_GATE_RUNS = 30
VERDICT_HORIZON = "season"
VERDICT_COINFLIP = 0.5
VERDICT_MIN_N = SALE_GATE_N // 2
COST_RUNS = 14
COST_FACTOR = 1.5
COST_FLOOR_S = 2.0
COST_FLOORS = {"parse": 20.0}  # new snapshots make parse jump from 1.4 s to 3-7 s, and rebuilding the typed cache adds 8-12 s: only more than that is drift
COST_SKIP = ("grade",)  # bimodal by design: about 4 s when the grades stand, 2 min or more when the code changed them


def health_line(h: Health) -> str:
    what = ("no snapshot for %.0fh (one every %.0fh)" % (h.hours_since, h.usual_gap_h) if h.status == "stale"
            else "%d rows against the usual %.0f" % (h.rows, h.usual_rows))
    return "%s: %s; last good snapshot %s (data/raw/dt=%s.tar.xz)" % (h.src, what, h.last_good, h.last_good)


def unmatched_line(u: Unmatched) -> str:
    return "unmatched: %s (%s, %.1fM) has no %s" % (u.name, u.club, u.value / 1e6, "app id" if u.no_app else "probable-XI slug")


def trouble(health: Iterable[Health], unmatched: Iterable[Unmatched]) -> list[str]:
    """One line a source that is not ok, then one a player worth UNMATCHED_FROM or more, dearest first, that the app
    or the line-ups do not reach."""
    return [health_line(h) for h in sorted(health, key=lambda h: h.src) if h.status != "ok"] + [
        unmatched_line(u) for u in sorted(unmatched, key=lambda u: -u.value) if u.value >= UNMATCHED_FROM]


def drifting(pending: Iterable[AuctionCalibration] = ()) -> list[AuctionCalibration]:
    """The bins of the newest calibration that drift (rule drift_is_the_latest_calibration; pending is this run's), the
    furthest stated from observed first, then by scope and bin."""
    held = list(pending)
    if not held:
        newest = max((c.run_id for c in store.records("auction_calibration")), default=None)
        held = list(store.records("auction_calibration", newest)) if newest is not None else []
    return sorted((c for c in held if c.drift == 1), key=lambda c: (-abs(c.stated - c.observed), c.scope, c.bin))


def sale_scores(pending: Iterable[SaleScore] = ()) -> list[SaleScore]:
    """The sale_score rows of the newest run that has any (rule sale_gate_is_the_latest_sale_score; pending is this run's)."""
    held = list(pending)
    for run in reversed(store.runs()):
        if held:
            break
        held = list(store.records("sale_score", run.run_id))
    return held


def price_gate(pending: Iterable[PriceGrade] = ()) -> str:
    """The price gate line (pricegrade.gate_line) of the price_grade cells of the newest run that has any (rule
    price_gate_is_told_from_the_latest_cells; pending is this run's), with the cells of the run before it to say what moved. Reads only
    the last PRICE_GATE_RUNS published runs."""
    latest = store.latest_run()
    kept: dict[int, list[PriceGrade]] = {}
    for row in store.records("price_grade", since=(latest.run_id if latest else 0) - PRICE_GATE_RUNS):
        kept.setdefault(row.run_id, []).append(row)
    runs = ([held] if (held := list(pending)) else []) + [kept[r] for r in sorted(kept, reverse=True)]
    return pricegrade.gate_line(*(runs + [[], []])[:2])


def swap_values(pending: Iterable[MeasureLog] = ()) -> dict[str, float]:
    """The swap_grade values of this run's measure_log rows when it graded the swaps, else the newest logged of each (grading.latest_values)."""
    from grading import latest_values
    return {r.key: r.value for r in pending if r.measure == swapgrade.MEASURE} or latest_values(swapgrade.MEASURE)


OFFER_Z = 3.0
OFFER_MIN_N = rules.PRIORS[rules.EXISTS].n_min


def offer_values(pending: Iterable[MeasureLog] = ()) -> dict[str, float]:
    """The offer_grade values of this run's measure_log rows when it graded the offers, else the newest logged of each (grading.latest_values)."""
    from grading import OFFER_MEASURE, latest_values
    return {r.key: r.value for r in pending if r.measure == OFFER_MEASURE} or latest_values(OFFER_MEASURE)


def offer_line(values: Mapping[str, float]) -> str:
    """The standing line of the offer model against the market (grading.offer_grade): `offer_grade: ` the nights and player-nights, the existence rate of the newest regime that
    has OFFER_MIN_N player-nights (since lfg-list listed by itself, else all) with its standard error against the model's, the share of realised offers under the model's quantiles,
    the chance of an offer at the take ratio predicted and realised, the miss variance ratio (1 = independent; informative: the nights with 3 or more misses against those independence expects),
    then the trailing window (grading.OFFER_WINDOW_DAYS, the alarms' only reading of nights: a regime fixed a window ago reads ok) and `ok` or `off: ` the families whose evidence is beyond OFFER_Z with at least OFFER_MIN_N (the n_min of the existence Prior) to say it: existence of the window only when it is BELOW the model's (an
    overconfident model; above it the line adds `conservative: existence r vs p`, a note), coverage, hits (either sign), clustered misses when the window's variance ratio of the nights' misses is above 1 by
    OFFER_Z of its sd sqrt(2 / nights) (the usual overdispersion test, normal approximation: coarse for rare misses), and `night with N misses` when any night of the window had OFFER_CLUSTER or more (N the most). No decision reads it."""
    from grading import OFFER_CLUSTER, OFFER_WINDOW_DAYS
    if not values.get("listed@all"):
        return "offer_grade: no offer graded yet"
    span = "since" if values.get("listed@since", 0.0) >= OFFER_MIN_N else "all"
    pits = [k for k in values if k.startswith("pit@")]
    hits = [k for k in values if k.startswith("hit_z@")]
    expected = values["nights_missed_expected"]
    nights = values.get("nights@window", 0.0)
    worst = int(values.get("max_misses@window", 0.0))
    off = [name for name, bad in (
        ("existence", values.get("listed@window", 0.0) >= OFFER_MIN_N and values["z@window"] < -OFFER_Z),
        ("coverage", values["pit_n"] >= OFFER_MIN_N and any(abs(values["pit_z@" + k.split("@")[1]]) > OFFER_Z for k in pits)),
        ("hits", any(values["hit_n@" + k.split("@")[1]] >= OFFER_MIN_N and abs(values[k]) > OFFER_Z for k in hits)),
        ("clustered misses", values.get("listed@window", 0.0) >= OFFER_MIN_N and nights > 0 and values["dispersion@window"] > 1 + OFFER_Z * math.sqrt(2 / nights)),
        ("night with %d misses" % worst, values.get("listed@window", 0.0) >= OFFER_MIN_N and worst >= OFFER_CLUSTER)) if bad]
    kind = "conservative: existence %.3f vs %.3f" % (values["rate@%s" % span], values["predicted@%s" % span]) if values["listed@%s" % span] >= OFFER_MIN_N and values["z@%s" % span] > OFFER_Z else ""
    trailing = "trailing %d days: %d nights, %d player-nights, existence %.3f, miss variance ratio %.1f, worst night %d misses" % (
        OFFER_WINDOW_DAYS, nights, values.get("listed@window", 0.0), values.get("rate@window", math.nan), values.get("dispersion@window", math.nan), worst)
    return "offer_grade: %d nights, %d player-nights; existence (%s) %.3f (se %.3f) against the model's %.3f; share of offers under the model's quantiles %s; offer at the take ratio predicted %.3f realised %.3f; miss variance ratio %.1f, %d nights with 3 or more misses (%.1f expected); %s; %s" % (
        values["nights"], values["listed@all"], span, values["rate@%s" % span], values["se@%s" % span], values["predicted@%s" % span],
        "/".join("%.2f" % values[k] for k in sorted(pits)) if pits else "-", values.get("hit_predicted@take", math.nan), values.get("hit_realised@take", math.nan),
        values["dispersion"], values["nights_missed"], expected, trailing, "; ".join(x for x in ("off: " + ", ".join(off) if off else "ok", kind) if x))


def capture_line(measures: Iterable[RunMeasure]) -> str:
    """The standing line of how much of what the board advised on closed listings was won (grading.Capture, as the grade stage measured it:
    the net of the listings won over the net advised, `capture_read`)."""
    from grading import capture_read
    c = capture_read(measures)
    return "no capture measured this run (no closed listing was advised with a net recorded, or the grade stage did not run)" if c.ratio is None else "capture %.0f%% (net won %.1f of %.1f advised, %d closed listings)" % (
        100 * c.ratio, c.won, c.advised, c.listings)


def shadow_line(measures: Iterable[RunMeasure]) -> str:
    """The standing line of the board's shadows (board.publish): how many raised this run (`shadow_failed` of the board stage, the log names each and
    no rows were recorded for it), or that none did; nothing here gates a decision."""
    failed = sum(m.value for m in measures if (m.stage, m.measure) == ("board", "shadow_failed"))
    return "board shadows: %d raised this run, no rows recorded for them (the log names them)" % failed if failed else "board shadows: none raised this run"


def sale_gate_line(scores: Iterable[SaleScore]) -> str | None:
    """The line that the sell-rule gate is due when Miguel's bench sales at the season horizon number SALE_GATE_N or more, else None."""
    n = max((s.n for s in scores if (s.group, s.case, s.horizon) == ("miguel", "bench", "season")), default=0)
    if n < SALE_GATE_N:
        return None
    return ("sell-rule gate: Miguel has %d bench sales (gate re-test due at %d): run tools/lfg-rules and read the PAIRED block"
            % (n, SALE_GATE_N))


class Verdicts(NamedTuple):
    """The summary line of the stated sell verdicts (figures) and the words of what fails (no figures: the notice must not change run to run)."""
    line: str
    failing: tuple[str, ...]


def verdicts(scores: Iterable[SaleScore]) -> Verdicts | None:
    """The summary of the board's stated sell verdicts at VERDICT_HORIZON (group board, as grading.board_scores records them): TAKE precision
    and HOLD miss with n and the bootstrap 95% interval of each share, and the net points per take; None when the scores hold no board sale.
    failing names a verdict worse than a coin only when it has VERDICT_MIN_N sales or more: "TAKE precision below a coin" (its interval lies below
    VERDICT_COINFLIP) or "HOLD miss above a coin" (its interval lies above it)."""
    by = {s.case: s for s in scores if s.group == "board" and s.horizon == VERDICT_HORIZON}
    take, hold = by.get("take" + salegrade.WIN), by.get("hold" + salegrade.WIN)
    if take is None or hold is None or not (take.n or hold.n):
        return None

    def share(x: SaleScore) -> str:
        return "no sale" if not x.n else "%.0f%% (%.0f..%.0f%%) of %d" % (
            100 * x.per_million, 100 * x.bootstrap_lo / x.n, 100 * x.bootstrap_hi / x.n, x.n)
    mean = by["take"].total_net / take.n if take.n else 0.0
    failing = (["TAKE precision below a coin"] if take.n >= VERDICT_MIN_N and take.bootstrap_hi / take.n < VERDICT_COINFLIP else []) + (
        ["HOLD miss above a coin"] if hold.n >= VERDICT_MIN_N and hold.bootstrap_lo / hold.n > VERDICT_COINFLIP else [])
    return Verdicts("sell verdicts (%s): TAKE precision %s, net %+.1f per take; HOLD miss %s" % (VERDICT_HORIZON, share(take), mean, share(hold)),
                    tuple(failing))


def slow_stages(now: Iterable[RunMeasure], before: Iterable[RunMeasure]) -> list[str]:
    """The stages (by name) whose seconds in now are above their floor and above COST_FACTOR times the median of their seconds in
    before (rule slow_is_above_the_usual; before is the rows of the COST_RUNS runs before, see usual_measures)."""
    usual: dict[str, list[float]] = {}
    for m in before:
        if m.measure == "seconds":
            usual.setdefault(m.stage, []).append(m.value)
    return sorted(m.stage for m in now if m.measure == "seconds" and m.stage not in COST_SKIP and m.value > COST_FLOORS.get(m.stage, COST_FLOOR_S) and len(usual.get(m.stage, ())) >= COST_RUNS
                  and m.value > COST_FACTOR * statistics.median(usual[m.stage]))


def usual_measures(run: int) -> list[RunMeasure]:
    """The run_measures of the COST_RUNS runs before run (those that exist in the store)."""
    return [m for m in store.records("run_measures", since=run - COST_RUNS) if m.run_id < run]


def text(health: Iterable[Health], unmatched: Iterable[Unmatched], drift: Iterable[AuctionCalibration],
         sales: Iterable[SaleScore] = (), slow: Iterable[str] = (), unclear: Iterable[int] = ()) -> str:
    """trouble of health and unmatched, one line the drifting bins, one line sale_gate_line of sales and the words of the stated verdicts
    when they are failing (verdicts), one line the slow stages (no figure, so it is the same until the set changes), one line the jornadas whose lock is a guess (unclear,
    season_facts.unclear_blocks); empty if all is well."""
    lines = trouble(health, unmatched)
    held = list(sales)
    gate = sale_gate_line(held)
    if gate:
        lines.append(gate)
    stated = verdicts(held)
    if stated and stated.failing:
        lines.append("sell verdicts failing: " + "; ".join(stated.failing))
    slower = list(slow)
    if slower:
        lines.append("stages slower than their usual: " + ", ".join(slower))
    guessed = list(unclear)
    if guessed:
        lines.append("lock is a guess for jornada %s: its kickoffs split into near-equal clusters (the freeze takes the earlier; cash is due at the earliest kickoff)"
                     % ", ".join(str(j) for j in guessed))
    bins = list(drift)
    if bins:
        worst = bins[0]
        scopes = ", ".join(sorted({c.scope for c in bins}))
        lines.append("auction forecast drifting in %d bins (%s); worst %s, chance %s: stated %.2f, observed %.2f over %d"
                     % (len(bins), scopes, worst.scope, worst.bin, worst.stated, worst.observed, worst.n))
    return ("parser trouble:\n" + "\n".join(lines)) if lines else ""


def said(records: RunRecords | None = None, obs: ob.Observations | None = None) -> str:
    """text of the parse cache as of t (obs: as parsed.read gives it; read here when None): the status of the sources, the
    players the app or the line-ups do not reach, and the drifting bins (those of records when it is this run's)."""
    if obs is None:
        obs = parsed.read(parsed.paths_in(), sorted({*identity.NEEDS, *HEALTH_SOURCES, "matches"}))
    at = cut()
    people = identity.crosswalk(obs, at)
    return text(parser_health(snapshots_of(obs, at), at), identity.unmatched(people, obs, at),
                drifting(records.rows("auction_calibration") if records is not None else ()),
                sale_scores(records.rows("sale_score") if records is not None else ()),
                slow_stages(records.rows("run_measures"), usual_measures(records.run)) if records is not None else (),
                season_facts.unclear_blocks(state.world_at(obs, at)))


def offers_excluded(records: RunRecords | None = None) -> int:
    """The number of dec_offer rows (the store's and this run's) grading leaves out as made up (grading.sound_offers)."""
    from grading import sound_offers
    return sound_offers([*store.records("dec_offer"), *(records.rows("dec_offer") if records is not None else ())])[1]


def odds_line(records: RunRecords | None, obs: ob.Observations | None) -> str:
    """The standing line of the title odds (odds.health), or `title odds: unavailable (<error class>)` when it cannot be made: the odds are read by no
    decision and a failure computing their line stops no other health line and no notice."""
    try:
        import odds
        return odds.health(records, obs)
    except Exception as e:
        return "title odds: unavailable (%s)" % type(e).__name__


def fitted_line(reads: Mapping[Name, Read]) -> str:
    """The standing line `fitted: ` then, for each name of reads in name order, `component.term state value (n, age in days)` with the
    value the name reads and `-` for an n or an age that is not measured; the names are those of loader.fitted_at(cut). No decision reads it."""
    def one(name: Name, r: Read) -> str:
        return "%s.%s %s %.4g (n %s, age %s)" % (*name, r.state, r.value, "-" if r.n is None else r.n, "-" if r.age is None else "%.1fd" % r.age)
    return "fitted: " + "; ".join(one(n, reads[n]) for n in sorted(reads))


def lock_check_line(rows: Iterable[LockCheck]) -> str:
    """The standing line of what the locks found (lockcheck, one row a jornada): `lock_check: N locks, V voided, tightest cash X M (jornada j)`, then how many voided
    jornadas had cash of 0 or more (a cash fold or a lock that does not explain them). No decision reads it."""
    each = list({r.jornada: r for r in rows}.values())
    if not each:
        return "lock_check: no lock checked yet"
    tight = min(each, key=lambda r: r.cash)
    unexplained = sum(1 for r in each if r.voided and r.cash >= 0)
    return "lock_check: %d locks, %d voided, tightest cash %+.1fM (jornada %d)%s" % (
        len(each), sum(r.voided for r in each), tight.cash / 1e6, tight.jornada, ", %d voided with cash >= 0" % unexplained if unexplained else "")


SHORT_SHARE = 0.05


def cash_loss_line(rows: Iterable[CashLossRow]) -> str:
    """The standing line of the cash a run's cut expects at its locks (cash_loss, one row a lock): `cash_loss: N rows, S locks with p_short > 0.05, worst loss
    X points (lock), W before the cover`, W the worst loss of the club before the cover (`base_at`); the line with no rows says so. No decision reads it."""
    each = list(rows)
    if not each:
        return "cash_loss: no rows this run"
    worst = max(each, key=lambda r: r.at)
    return "cash_loss: %d rows, %d locks with p_short > %.2f, worst loss %.2f points (%s), %.2f before the cover" % (
        len(each), sum(r.p_short > SHORT_SHARE for r in each), SHORT_SHARE, worst.at, worst.lock, max(r.base_at for r in each))


def guarded(label: str, make: Callable[[], str]) -> str:
    """make(), or `<label>: unavailable (<error class>)` when it raises."""
    try:
        return make()
    except Exception as e:
        return "%s: unavailable (%s)" % (label, type(e).__name__)


def availability_lines(records: RunRecords | None, obs: ob.Observations | None) -> tuple[str, ...]:
    """The standing lines of the availability belief, its cells read once (availgrade.graded): the grade, its strata and the calibration shadow, each
    guarded apart (`<label>: unavailable (<error class>)`); the one line `availability: unavailable (<error class>)` when the cells cannot be read. No
    decision reads them and a failure computing one stops no other health line and no notice."""
    try:
        import availcal
        import availgrade
        got = availgrade.graded(records, obs)
    except Exception as e:
        return ("availability: unavailable (%s)" % type(e).__name__,)
    return (guarded("availability", lambda: availgrade.standing_line(got)), guarded("availability strata", lambda: availgrade.strata_line(got)),
            guarded("availability calibration", lambda: availcal.line(got.every.scored)))


def main(records: RunRecords | None = None, sent: Path = SENT, obs: ob.Observations | None = None) -> dict[str, int]:
    """The health stage: tell said(records, obs) if it is new (sent holds what was told last), forget it when there is
    nothing to say."""
    told = said(records, obs)
    excluded = offers_excluded(records)
    stated = verdicts(sale_scores(records.rows("sale_score") if records is not None else ()))
    print("health: %s" % (stated.line if stated else "no sell verdict has been graded yet"))
    print("health: %s" % price_gate(records.rows("price_grade") if records is not None else ()))
    swaps = swap_values(records.rows("measure_log") if records is not None else ())
    print("health: %s" % swapgrade.held_line(swaps))
    print("health: %s" % swapgrade.gate_line(swaps))
    print("health: %s" % capture_line(records.rows("run_measures") if records is not None else ()))
    print("health: %s" % shadow_line(records.rows("run_measures") if records is not None else ()))
    print("health: %d dec_offer rows excluded from grading as made up (grading.FABRICATED_FROM)" % excluded)
    if not told:
        sent.unlink(missing_ok=True)
    elif not sent.is_file() or sent.read_text(encoding="utf-8") != told:
        if notify(told):
            sent.parent.mkdir(parents=True, exist_ok=True)
            sent.write_text(told, encoding="utf-8")
    print("health: %s" % odds_line(records, obs))
    print("health: %s" % guarded("fitted", lambda: fitted_line(loader.fitted_at(cut()))))
    print("health: %s" % guarded("lock_check", lambda: lock_check_line([*store.records("lock_check"), *(records.rows("lock_check") if records is not None else ())])))
    print("health: %s" % guarded("cash_loss", lambda: cash_loss_line(records.rows("cash_loss") if records is not None else ())))
    print("health: %s" % guarded("offer_grade", lambda: offer_line(offer_values(records.rows("measure_log") if records is not None else ()))))
    for said_line in availability_lines(records, obs):
        print("health: %s" % said_line)
    return {"trouble": int(bool(told)), "offers_excluded": excluded}


def _selftest_offer_line() -> None:
    """The offer line is one line that says ok for a model that predicts the market and names the family that is off for one that does not, whatever the nights, and says
    nothing is off with too few player-nights to say it."""
    import random
    from datetime import date, timedelta

    import grading
    import offers
    rng = random.Random(2)
    model = offers.OfferModel(tuple(sorted(rng.gauss(0.998, 0.058) for _ in range(100))), 0.9)

    def graded(nights: int, players: int, shift: float = 0.0, exists: float = 0.9, lapse: float = 0.0, believed: float = 0.9) -> dict[str, float]:
        lapsed = [rng.random() < lapse for _ in range(nights)]
        return grading.offer_grade([grading.OfferNight("2026-12-%02dT2045Z" % (i % 28 + 1), offers.with_exists(model, believed), tuple(
            None if lapsed[i] or rng.random() >= exists else rng.choice(model.ratios) + shift for _ in range(players)), "2026-12-%02dT2045Z" % (i % 28 + 2)) for i in range(nights)])
    assert offer_line({}) == "offer_grade: no offer graded yet"
    good = offer_line(graded(60, 10, exists=1.0, believed=0.99))
    assert "\n" not in good and good.startswith("offer_grade: 60 nights, 600 player-nights; existence (since)") and good.endswith("ok"), good
    for kwargs, family in (({"shift": 0.058}, "coverage"), ({"shift": -0.1}, "hits"), ({"shift": 0.1}, "hits"), ({"exists": 0.6}, "existence"), ({"exists": 1.0, "lapse": 0.03, "believed": 0.97}, "clustered misses")):
        flagged = offer_line(graded(600, 12, **kwargs))
        assert "off: " in flagged and family in flagged.split("off: ")[1], (kwargs, flagged)
    kind = offer_line(graded(120, 10, exists=0.99))
    assert "off: existence" not in kind and "existence," not in kind.split("off: ")[-1].split(";")[0] and "; conservative: existence 0.98" in kind and "conservative" not in good, "an existence above the model's is a note, not an alarm"
    end = date(2026, 12, 18)
    recent = [end - timedelta(days=i) for i in range(grading.OFFER_WINDOW_DAYS)]
    old = [end - timedelta(days=grading.OFFER_WINDOW_DAYS + 1 + i) for i in range(60)]
    trusting = offers.with_exists(model, 0.99)

    def line_of(*parts: list[grading.OfferNight]) -> str:
        return offer_line(grading.offer_grade([n for part in parts for n in part]))
    bad_old = grading.counted_nights(rng, offers.with_exists(model, 0.81), old, [3 + i % 4 if i % 2 else 0 for i in range(60)])
    assert "clustered misses" in line_of(bad_old) and "night with" in line_of(bad_old), "the old regime alone is alarming"
    steady = grading.counted_nights(rng, trusting, recent, [0] * len(recent))
    lapsed = grading.counted_nights(rng, trusting, old, [2] * len(old))
    assert "existence" in line_of(lapsed).split("off: ")[-1], "an old regime whose existence is below the model's alarms on its own"
    after = line_of(lapsed, steady).split("trailing")[-1]
    assert "existence" not in after.split("off: ")[-1] and "night with" not in after and "clustered" not in after, "and the window reads it as ok once it has passed"
    green = line_of(bad_old, steady)
    assert "off: " not in green and "28 days" in green, ("a bad old regime followed by the window of clean nights reads ok", green)
    for misses, alarmed in ((0, False), (1, False), (2, False), (3, True), (6, True)):
        said = line_of(steady[:-1], grading.counted_nights(rng, trusting, recent[-1:], [misses]), bad_old)
        assert ("night with %d misses" % misses in said.split("; ")[-1]) == alarmed and ("night with" in said) == alarmed, (misses, said)
    assert "night with 3 misses" in line_of(grading.counted_nights(rng, trusting, recent[:1], [3]) + steady[1:]) and "night with 3 misses" not in line_of(bad_old, steady), "the worst night in the window is named, an older one is not"
    assert offer_line(graded(5, 5, shift=0.3, exists=1.0)).endswith("ok") and offer_line(graded(2, 5, shift=0.1, exists=0.2)).endswith("ok"), "with fewer than OFFER_MIN_N player-nights nothing is off"
    assert offer_values([MeasureLog("t", "c", "other", "listed@all", 5.0), MeasureLog("t", "c", "offer_grade", "listed@all", 7.0)]) == {"listed@all": 7.0}, "this run's offer_grade rows alone"


def _selftest() -> None:
    import os
    import tempfile
    from datetime import datetime, timedelta, timezone

    from ffcore.records import Run

    now = datetime(2026, 10, 15, 12, tzinfo=timezone.utc)

    def stamp(ago_h: float) -> str:
        return (now - timedelta(hours=ago_h)).strftime("%Y-%m-%dT%H%MZ")

    def feed(src: str, last: float, n: int, usual: int = 10, gap: float = 2.0, count: int = 21) -> list[Snapshot]:
        return [Snapshot(src, stamp(last + gap * i), n if i == 0 else usual) for i in range(count)]

    def unmatched(name: str, value: float, no_app: bool = True) -> Unmatched:
        return Unmatched("id", name, "x", value, no_app, not no_app)

    def checked(lock: str, j: int, cash: float, voided: bool = False) -> LockCheck:
        return LockCheck(lock, j, cash, 11, 40.0, 0.0 if voided else 41.0, voided)
    _selftest_offer_line()
    assert lock_check_line([]) == "lock_check: no lock checked yet"
    line = lock_check_line([checked("a", 3, 3e6), checked("b", 4, -1.5e6, True), checked("b2", 4, -1.5e6, True), checked("c", 5, 2e6, True)])
    assert line.startswith("lock_check: 3 locks, 2 voided, tightest cash -1.5M (jornada 4)") and "1 voided with cash >= 0" in line, "one row a jornada, the tightest cash, the unexplained void"
    assert "voided with" not in lock_check_line([checked("a", 3, 3e6), checked("b", 4, -1e6, True)]), "a void with cash below 0 is explained"
    assert cash_loss_line([]) == "cash_loss: no rows this run"
    short = cash_loss_line([CashLossRow("c", "a", 2e6, 0.0, 0.0, 0.0, 2e6, 0.0, 0.0), CashLossRow("c", "b", -1e6, 1.5, 1e-7, 0.4, -9e6, 4.0, 1e-7), CashLossRow("c", "d", 0.0, 0.5, 0.0, 0.05, 0.0, 0.5, 0.0)])
    assert short.startswith("cash_loss: 3 rows, 1 locks with p_short > 0.05, worst loss 1.50 points (b)"), "the locks over the share, the worst loss (0.05 is not over)"
    other = cash_loss_line([CashLossRow("c", "a", 0.0, 9.0, 0.0, 0.0, 0.0, 1.0, 0.0), CashLossRow("c", "b", 0.0, 1.0, 0.0, 0.0, 0.0, 6.0, 0.0)])
    assert "worst loss 9.00 points (a), 6.00 before the cover" in other, "the worst loss before the cover is over the rows, not the row worst after it"
    assert short.endswith(", 4.00 before the cover"), "the worst loss of the club before the cover, over the rows"
    assert guarded("cash_loss", lambda: cash_loss_line(cast(Any, [None]))) == "cash_loss: unavailable (AttributeError)", "a failure is a line"
    assert text((), (), ()) == "", "nothing fetched yet: nothing to say"
    assert text((), (), (), unclear=[]) == "" and "jornada 23, 31" in text((), (), (), unclear=[23, 31]), \
        "a jornada whose lock is a guess is named"
    def secs(run: int, **stages: float) -> list[RunMeasure]:
        return [RunMeasure(run, st, "seconds", v) for st, v in stages.items()] + [RunMeasure(run, st, "rows", 1e9) for st in stages]

    flat = [m for i in range(COST_RUNS) for m in secs(i, board=10.0 + i % 3, grade=1.0, parse=4.0)]
    assert slow_stages(secs(99, board=10.0, grade=1.0, parse=4.0), flat) == [], "flat: silent"
    assert slow_stages(secs(99, board=21.0, grade=1.0, parse=4.0), flat) == ["board"], "a stage that doubles is named"
    assert slow_stages(secs(99, board=10.0, grade=1.0, parse=5.9), flat) == [], "under COST_FACTOR times its median: silent"
    assert slow_stages(secs(99, board=10.0, grade=1.9, parse=4.0), flat) == [], "a stage under COST_FLOOR_S is ignored however slow"
    assert slow_stages(secs(99, board=30.0, parse=9.0, new=50.0), flat[:-3 * (COST_RUNS - 2) + 3]) == [], "fewer than COST_RUNS runs: silent"
    assert slow_stages(secs(99, new=50.0), flat) == [], "a stage never seen before: silent"
    real = [m for i in range(COST_RUNS) for m in secs(i, board=7.0 + i % 3 * 0.5, grade=(4.0, 120.0)[i % 2], parse=(1.4, 1.4, 4.2, 1.5, 3.1, 1.3, 7.0)[i % 7])]
    assert slow_stages(secs(99, board=7.5, grade=4.0, parse=7.0), real) == [], "spiky parse and bimodal grade: silent"
    assert slow_stages(secs(99, board=7.5, grade=360.0, parse=COST_FLOORS["parse"] - 0.1), real) == [], "grade is never judged, parse under its floor"
    assert slow_stages(secs(99, board=15.0, grade=360.0, parse=COST_FLOORS["parse"] + 1.0), real) == ["board", "parse"], "board doubling and parse past its floor"
    assert text((), (), (), (), ["board"]) == "parser trouble:\nstages slower than their usual: board" and text((), (), (), (), []) == "", "told in words, no figure"

    snaps = (feed("market", 1, 5) + feed("lineups", 1, 3) + feed("api_standings", 30, 10)
             + feed("api_teams", 8, 10, gap=4.0) + feed("api_leagues", 1, 10, count=6)
             + feed("api_market", 1, 2) + feed("api_offers", 1, 10, count=5))
    got = {h.src: h for h in parser_health(snaps, stamp(0))}
    assert "api_offers" not in got and "api_leagues" in got, "usual_needs_five: 4 snapshots before the newest is too few"
    assert {s: h.status for s, h in got.items()} == {
        "market": "ok", "lineups": "thin", "api_standings": "stale", "api_teams": "ok", "api_leagues": "ok",
        "api_market": "thin"}, "stale_before_thin"
    assert got["lineups"].last_good == stamp(3), "last_good_is_newest_usual"
    tie = [Snapshot("x", stamp(1), 12)] + [Snapshot("x", stamp(3 + 2 * i), n) for i, n in enumerate([12] * 6 + [13, 13])]
    assert tenth(12.35) == 12.3 and parser_health(tie, stamp(0))[0].usual_rows == 12.3, "rounded_half_up"
    out = text(got.values(), (), ())
    assert out.startswith("parser trouble:") and "lineups: 3 rows against the usual 10" in out \
        and "api_standings: no snapshot for 30h" in out and "\nmarket:" not in out and "api_teams" not in out, out
    out = text((), [unmatched("Star Man", 6e6), unmatched("Cheap Man", 1e6), unmatched("Slugless", 7e6, False)], ())
    assert out.splitlines()[1:] == ["unmatched: Slugless (x, 7.0M) has no probable-XI slug",
                                    "unmatched: Star Man (x, 6.0M) has no app id"], \
        "a player of UNMATCHED_FROM or more the app or the line-ups do not reach is told, the dearest first; a cheap one is not"

    with tempfile.TemporaryDirectory() as tmp:
        kept = os.environ.get("FF_ROOT")
        os.environ["FF_ROOT"] = str(Path(tmp) / "data")
        try:
            store.publish(Run(1, "t", "a", "service", "c", "f", 1, 1.0), auction_calibration=[
                AuctionCalibration(1, "rookies", "high", 52, 0.93, 0.77, 1), AuctionCalibration(1, "veterans", "mid", 42, 0.97, 0.85, 1),
                AuctionCalibration(1, "keepers", "low", 30, 0.50, 0.49, 0)])
            out = text((), (), drifting())
            drifting_lines = [line for line in out.splitlines() if "drifting" in line]
            assert len(drifting_lines) == 1, out
            assert "rookies" in drifting_lines[0] and "veterans" in drifting_lines[0] and "0.93" in drifting_lines[0] and "0.77" in drifting_lines[0], out
            assert "keepers" not in out, out
            store.publish(Run(2, "t", "a", "service", "c", "f", 1, 1.0), auction_calibration=[AuctionCalibration(2, "keepers", "low", 30, 0.5, 0.2, 1)])
            assert [c.scope for c in drifting()] == ["keepers"], "drift_is_the_latest_calibration: the newest run that scored"
            this = RunRecords(3, "c")
            assert [c.scope for c in drifting(this.rows("auction_calibration"))] == ["keepers"], "a run that scored nothing leaves the latest published one"
            this.add("auction_calibration", [{"scope": "rookies", "bin": "high", "n": 9, "stated": 0.9, "observed": 0.1, "drift": 1}])
            assert [c.run_id for c in drifting(this.rows("auction_calibration"))] == [3], "this run's calibration, once it scored, replaces them"
            assert "rookies" in text((), (), drifting(this.rows("auction_calibration")))
            this = RunRecords(4, "c")

            def bench(n: int, run: int = 4) -> list[SaleScore]:
                return [SaleScore(run, g, c, h, n if (g, c) == ("miguel", "bench") else 99, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
                        for g in ("miguel", "rivals") for c in ("all", "bench") for h in ("lock", "season")]

            assert sale_scores(this.rows("sale_score")) == [] and "sell-rule" not in text((), (), (), sale_scores()), "no sale_score yet: no line"
            assert text((), (), (), bench(SALE_GATE_N - 1)) == "", "below SALE_GATE_N: nothing to say"
            out = text((), (), (), bench(SALE_GATE_N))
            assert out.count("sell-rule gate: Miguel has 40 bench sales") == 1 and "tools/lfg-rules" in out, out
            assert "has 41 bench" in text((), (), (), bench(SALE_GATE_N + 1)), "every run after the first"
            store.publish(Run(4, "t", "a", "service", "c", "f", 1, 1.0), sale_score=bench(SALE_GATE_N))
            store.publish(Run(5, "t", "a", "service", "c", "f", 1, 1.0), auction_calibration=[AuctionCalibration(5, "keepers", "low", 30, 0.5, 0.2, 1)])
            assert "has 40 bench" in text((), (), (), sale_scores()), "the latest run that has sale_score: told from the store"
            assert "has 41 bench" in text((), (), (), sale_scores(bench(41, 6))), "this run's sale_score replaces it"
            assert text((), (), drifting(), bench(SALE_GATE_N)).count("\n") == 2, "the gate is one line beside the others"

            def cells(run: int, lo: float, sign: str = "rise") -> list[PriceGrade]:
                return [PriceGrade(run, pricegrade.GATE_BAND, sign, pricegrade.GATE_H, pricegrade.GATE_BASIS, 80, 30, 0.8, lo, 1.0, 1.0, 1.0)]
            assert "no episodes yet" in price_gate(), "no price_grade yet: a line saying so, no notice"
            store.publish(Run(6, "t", "a", "service", "c", "f", 1, 1.0), price_grade=cells(6, 0.9))
            store.publish(Run(7, "t", "a", "service", "c", "f", 1, 1.0), price_grade=cells(7, 0.9))
            store.publish(Run(8, "t", "a", "service", "c", "f", 1, 1.0), sale_score=bench(1, 8))
            assert "raise" in price_gate() and "MOVED" not in price_gate(), "the newest run that has cells; the same call as the run before: not moved"
            assert "MOVED: rise was raise" in price_gate(cells(9, 0.1)) and "drop" in price_gate(cells(9, 0.1)), "this run's cells replace them and name what moved"
            assert "price" not in text((), (), drifting(), bench(SALE_GATE_N)), "the price gate is not a notice"
            store.publish(Run(7 + PRICE_GATE_RUNS, "t", "a", "service", "c", "f", 1, 1.0), sale_score=bench(1, 7 + PRICE_GATE_RUNS))
            assert "raise" in price_gate(), "a run PRICE_GATE_RUNS before the latest is still read"
            store.publish(Run(8 + PRICE_GATE_RUNS, "t", "a", "service", "c", "f", 1, 1.0), sale_score=bench(1, 8 + PRICE_GATE_RUNS))
            assert "no episodes yet" in price_gate(), "older runs are not read"

            def stated(take: tuple[int, int, int, int], hold: tuple[int, int, int, int]) -> list[SaleScore]:
                rows = []
                for case, (n, wins, lo, hi) in (("take", take), ("hold", hold)):
                    rows += [SaleScore(4, "board", case, "season", n, 2.0 * n, 0.0, 0.0, 0.0, 0.0, 0.0),
                             SaleScore(4, "board", case + salegrade.WIN, "season", n, float(wins), wins / n if n else 0.0, 0.0, 0.0, float(lo), float(hi)),
                             SaleScore(4, "board", case + salegrade.WIN, "lock", n, 0.0, 0.0, 0.0, 0.0, 0.0, float(n))]
                return rows
            big, small = VERDICT_MIN_N * 2, VERDICT_MIN_N - 1
            none, sound = (0, 0, 0, 0), (big, big // 2, big // 2 - 2, big // 2 + 2)
            assert verdicts([]) is None and verdicts(bench(SALE_GATE_N)) is None and verdicts(stated(none, none)) is None, "no board sale: no line"
            worse_take, worse_hold = (big, 1, 0, big // 4), (big, big - 1, 3 * big // 4, big)
            for take, hold, words in ((sound, sound, ()), (worse_take, sound, ("TAKE",)), (sound, worse_hold, ("HOLD",)), (worse_take, worse_hold, ("TAKE", "HOLD")),
                                      ((small, 0, 0, 1), (small, small, small - 1, small), ()), (sound, none, ()), (none, worse_hold, ("HOLD",))):
                summary = verdicts(stated(take, hold))
                assert summary is not None and "season" in summary.line, "the figures are in the line"
                assert [w.split()[0] for w in summary.failing] == list(words), (take, hold, summary.failing)
                told = text((), (), (), stated(take, hold))
                assert (told == "") == (not words) and all(w in told for w in summary.failing), "a failing verdict is told, in words"
                assert not any(c.isdigit() for c in told), "the notice carries no figure, so it is the same until a verdict changes"
            assert text((), (), (), stated(worse_take, sound)) == text((), (), (), stated(((big + 6), 2, 0, big // 5), (small, 3, 1, 5))), "different figures, same words, same notice"
            swap = [MeasureLog("t", "c", swapgrade.MEASURE, "eleven.n", 5.0), MeasureLog("t", "c", "other", "eleven.n", 9.0)]
            assert swap_values() == {}, "no swap graded yet: no values"
            assert swap_values(swap) == {"eleven.n": 5.0}, "this run's swap_grade values, no other measure"
            logged = RunRecords(100, "c")
            logged.add("measure_log", [MeasureLog("t", "c", swapgrade.MEASURE, "eleven.n", 3.0)._asdict(), MeasureLog("u", "c", swapgrade.MEASURE, "eleven.n", 4.0)._asdict()])
            store.publish(Run(100, "t", "a", "service", "c", "f", 1, 1.0), measure_log=logged.rows("measure_log"))
            assert swap_values() == {"eleven.n": 4.0}, "a run that graded none: the newest logged value of each key"
            assert swap_values(swap) == {"eleven.n": 5.0}, "this run's values replace the logged ones"
        finally:
            if kept is None:
                os.environ.pop("FF_ROOT")
            else:
                os.environ["FF_ROOT"] = kept
    from grading import Capture, capture_measures
    measured = [RunMeasure(1, "grade", k, float(v)) for k, v in capture_measures(Capture(4, 10.0, 4.0)).items()] + [RunMeasure(1, "board", "capture_won", 99.0)]
    assert "capture 40%" in capture_line(measured) and "4 closed" in capture_line(measured), "the capture is told from the grade stage's measures only"
    assert "no capture measured" in capture_line([]), "with none measured it says so"
    assert "none raised" in shadow_line([]) and "none raised" in shadow_line([RunMeasure(1, "board", "shadow_failed", 0.0), RunMeasure(1, "grade", "shadow_failed", 3.0)]), \
        "no board shadow failed: it says so, whatever another stage measures"
    assert shadow_line([RunMeasure(1, "board", "shadow_failed", 2.0)]).startswith("board shadows: 2 raised"), "a failed shadow is on the health lines"
    import contextlib
    import io
    from unittest import mock

    import availgrade
    import odds

    def raising(records: RunRecords | None = None, obs: ob.Observations | None = None) -> str:
        raise KeyError("the odds could not be read")
    with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"FF_ROOT": str(Path(tmp) / "data")}), \
            mock.patch.object(sys.modules[__name__], "said", lambda records=None, obs=None: "told once"), mock.patch.object(odds, "health", raising), mock.patch.object(availgrade, "graded", raising), \
            mock.patch.object(sys.modules[__name__], "notify", lambda text: True):
        sent_file = Path(tmp) / "sent"
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            result = main(None, sent_file)
        assert result == {"trouble": 1, "offers_excluded": 0} and sent_file.read_text(encoding="utf-8") == "told once", \
            "an odds line that raises changes neither what the health stage returns nor the notice it sent"
        assert "health: title odds: unavailable (KeyError)" in printed.getvalue() and "dec_offer rows excluded" in printed.getvalue(), "the other lines are there, the odds line says why it is not"
        assert "health: availability: unavailable (KeyError)" in printed.getvalue(), "an availability line that raises says why and stops no other line, nor the notice"
    import availcal
    empty = availgrade.Graded(availgrade.Cells((), 0), availgrade.Cells((), 0))
    with mock.patch.object(availgrade, "graded", lambda records, obs: empty), mock.patch.object(availcal, "line", raising):
        lines = availability_lines(None, None)
    assert len(lines) == 3 and lines[0].startswith("availability: no cell graded") and lines[2] == "availability calibration: unavailable (KeyError)", \
        "a failing calibration shadow does not remove the standing line"
    import random

    from ffcore.fitted import fitted_before
    rng = random.Random(5)
    quiet = fitted_before([], [], "2026-12-06T0904Z")
    line = fitted_line(quiet)
    assert line.startswith("fitted: ") and "\n" not in line and all("%s.%s" % n in line for n in rules.PRIORS if rules.PRIORS[n].source == "store"), "one line with every store name"
    assert all("%s.%s prior-absent" % n in line for n in quiet) and line.count("(n -, age -)") == len(quiet), "no evidence: every name says so, with no n or age"
    for _ in range(30):
        pick = rng.choice(sorted(quiet))
        n, age = rng.randint(0, 999), rng.uniform(0, 99)
        reread = quiet[pick]._replace(state=rng.choice(rules.STATES), value=rng.random(), n=n, age=age)
        told_as = fitted_line({**quiet, pick: reread})
        assert "%s.%s %s %.4g (n %d, age %.1fd)" % (*pick, reread.state, reread.value, n, age) in told_as, "state, value, n and age of a name are told"
        assert told_as == fitted_line(dict(reversed(list({**quiet, pick: reread}.items())))), "told in name order, whatever the order of reads"
    assert fitted_line({}) == "fitted: ", "no names, no entries"
    with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"FF_ROOT": str(Path(tmp) / "data")}), mock.patch.object(sys.modules[__name__], "said", lambda records=None, obs=None: ""), \
            mock.patch.object(loader, "fitted_at", raising):
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            main(None, Path(tmp) / "sent")
        assert "health: fitted: unavailable (KeyError)" in printed.getvalue() and "dec_offer rows excluded" in printed.getvalue(), "a fitted line that raises says why and stops no other line"
    with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"FF_ROOT": str(Path(tmp) / "data")}), mock.patch.object(sys.modules[__name__], "said", lambda records=None, obs=None: ""):
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            main(None, Path(tmp) / "sent")
        assert "health: fitted: " in printed.getvalue() and "unavailable" not in printed.getvalue().split("health: fitted: ")[1].split("\n")[0], "the stage prints the line"
    class Failing(RunRecords):
        def rows(self, kind: str) -> list[Any]:
            if kind == "cash_loss":
                raise KeyError(kind)
            return super().rows(kind)
    with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"FF_ROOT": str(Path(tmp) / "data")}), mock.patch.object(sys.modules[__name__], "said", lambda records=None, obs=None: ""):
        mine = RunRecords(3, "x")
        mine.add("cash_loss", [CashLossRow("c", "a", 1e6, 2.0, 0.0, 0.9, -1e6, 3.0, 0.0)])
        for given, wanted in ((mine, "health: cash_loss: 1 rows, 1 locks with p_short > 0.05, worst loss 2.00 points (a)"), (Failing(3, "x"), "health: cash_loss: unavailable (KeyError)")):
            printed = io.StringIO()
            with contextlib.redirect_stdout(printed):
                main(given, Path(tmp) / "sent")
            assert wanted in printed.getvalue() and "dec_offer rows excluded" in printed.getvalue(), "the stage prints the cash_loss line of the run's rows; one that fails says why and stops no other line"
    print("health self-test OK")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
        raise SystemExit(0)
    told = said() if sys.argv[1:] == ["text"] else ""
    sys.stdout.write(told + "\n" if told else "")
