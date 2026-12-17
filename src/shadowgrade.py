"""The benchmark replay of the price readings of cash at the lock (#156 U6, grading; on demand, `python src/grading.py shadow` on a scratch copy under
tools/locked-run: it reads the parse cache and the store, writes nothing, is no run stage, and nothing in decision reads it).

What is replayed. The board of each daily replay cut since SINCE (grading.daily_cuts over loader.replay_cuts), run as a live run runs it (board.board_of, the rate of its
cut), gives the shadow's per-lock prices in every reading (shadow.READINGS: `none` and `lambda` charge no cash, `break` the multiplier the cutting plane lands on,
`midpoint` the middle of the dual-optimal face, `ipdiff` the optimum's chord over the shortfall), the moves each reading would charge and the cash-loss measure at the cut.
The readings are the arms; `lambda` is today's board and the reference of every paired difference. The funded set is the program's, the same in every arm (shadow
property: a price changes no funded set), so what an arm would change is a READER's decision: a bid or move whose net, charged `price x need` at every lock after its
close (shadow.per_lock: the one cumulative rule), changes sign. Nothing here reads a price for a decision.

Groups of cuts: `short` (the club's cash is below 0: the plan is a cover), `binding` (cash 0 or more and the next lock's break price above 0) and `control` (the next lock
does not bind: every reading must charge exactly what no price does; a control cut where one does not is counted as a violation, not hidden). The unit of evidence is
the LOCK (the cuts of one lock repeat one decision): every interval is a percentile interval of CONFIDENCE over DRAWS resamples of locks with replacement, and a figure
that has one value per cut is first averaged within its lock. The decision of a lock is its latest cut that shows a listing.

By construction a price only lowers what a decision takes (a dropped move needs cash, an added one raises it), so the cash part of the safety rule holds for every priced
arm and is checked, not assumed; the yield bound is the part that can drop an arm.

Realised read (grading's own readers, never a second pricing or matching). A bid's edge is the points the player scored less those of the player he replaces over the
SPAN done jornadas from his first; whether the bid wins is grading.bid_wins against the real winning price of that auction (grading.settled_look); a listing no look
settles, or whose jornadas are not done, has no realised read and its lock leaves the realised comparison. A move of an arm against `lambda` is `dropped` (the net
was above 0 and is not) or `added`; a dropped bid that would have won forgoes its edge, an added one that would have won gains it.

DECISION RULE, fixed before the first run (2026-12-17) and applied by `choose` to the priced arms break, midpoint and ipdiff:
  1. Safety. An arm is dropped when, against `lambda`, it would leave cash lower at any real lock (the win-weighted lock cash its added moves take, less its dropped
     moves', above 0 at some lock; a lock whose real cash it would take below 0 is a lost jornada, named) or raise the expected cash loss (the first-order change, the
     cash-loss slope of the decision's cut times that cash, summed over the decisions). It is also dropped when its price exceeds the yield bound (YIELD less the cut's LAMBDA, points per M and
     jornada) on more than ABOVE_SHARE of the binding cuts; the `short` cuts are not counted, because there the price is the cover's marginal sale density (the cash-loss
     measure), not a yield.
  2. Realised. Among the survivors take the arm of the greatest mean realised paired difference against `lambda` (over the locks that have it). The arms whose difference
     from that arm has a CONFIDENCE interval that includes 0 are tied with it; if it stands alone, it is the pick.
  3. Churn. Among the tied arms take the one of the least mean day-to-day change of the next lock's price (the median of |change| over the larger price, over adjacent cuts
     of one lock, per lock) if its interval of difference from each of the others excludes 0; else
  4. Stop. Report the tied arms with the decisions each would move: the choice is Miguel's, and no reader is built. A single survivor is the pick; with none there is
     no arm and no reader. Whatever the pick, whether it beats `lambda` is its own interval: when that includes 0 nothing is proven, and the report says so.

Named rules, each tested:
  control_equals_no_price: a cut whose next lock does not bind charges no bid and moves no decision in any arm.
  baselines_charge_nothing: `none` and `lambda` move no decision.
  a_move_is_a_sign_change: a dropped move has net above 0 and net at the arm's price not; an added one the reverse; scaling every euro and point leaves the moves as they are.
  bootstrap_is_over_locks: repeating every cut of every lock any number of times leaves the figures and their intervals as they were; two locks never give an interval
    narrower than their own two values.
  choose_follows_the_stated_order: an arm that fails safety is never picked; a clear realised winner is picked; with every interval including 0 the calmer arm is picked
    when separated, else the tied arms are reported with no pick; the pick does not depend on the order of the arms.
  decisions_are_the_latest_cut_of_a_lock: a listing seen at several cuts of a lock counts once, at the last."""
from __future__ import annotations

import contextlib
import datetime as dt
import math
import random
import resource
import statistics
import sys
import time
from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from typing import Any, NamedTuple

import board
import decision
import grading
import hurdle
import shadow
from ffcore import loader, state, store
from ffcore import records as rec
from ffcore.clock import MADRID
from ffcore.parse import snapshot_stamp
from ffcore.rules import EXISTS

__all__ = ["ARMS", "PRICED", "GROUPS", "Constraint", "Bid", "Day", "Interval", "Standing", "Verdict", "day_of", "group_of", "net_at", "flips", "bootstrap", "choose", "replay", "report"]

SINCE = "2026-08-25"
ARMS = shadow.READINGS
BASELINE = "lambda"
PRICED = ("break", "midpoint", "ipdiff")
GROUPS = ("short", "binding", "control")
YIELD = 0.06
ABOVE_SHARE = 0.10
CONFIDENCE = 0.90
DRAWS = 2000
SEED = 156
SPAN = 4
DECILES = 10
EPS = 1e-9
AGREE = 2.0
PER_M = shadow.PER_M


class Constraint(NamedTuple):
    """One cash constraint of a cut's per-lock program (locks that hold the same bids are one): the `stamp` of its first lock, the `price` of each arm (points per M), the
    `face` the break price spans over the dual-optimal set (high None when unbounded), and the `capacity`, `used` and `to_zero` in M."""
    stamp: str
    price: Mapping[str, float]
    face: tuple[float, float | None]
    capacity: float
    used: float
    to_zero: float


class Bid(NamedTuple):
    """A move of a cut the shadow looked at: a listing's shown rung or a sale or keep. `net` points, `need` M of lock cash, the `close` stamp of a buy's auction (None for a
    sale or keep: charged at every lock), what a buy `amount`s, its `asking` price, the jornada it plays from and the player it replaces (None for a sale or keep)."""
    key: str
    kind: str
    net: float
    need: float
    funded: bool
    close: str | None
    amount: float | None
    asking: float | None
    from_j: int | None
    replaces: str | None


class Day(NamedTuple):
    """What a replay cut gives: its `cut`, the next `lock` (stamp), the club's `cash`, `n` jornadas the money is read over, LAMBDA `lam`, the `constraints` of the shadow's
    prices (none when it has no prices), the keys of that program's `funded` set, whether it was `exact`, the `bids` looked at, the cash-loss `slope` at the next lock of the
    club BEFORE the cover (CashLossRow.base_slope, points per euro; None when unavailable), the expected cash loss there `base_at` (points, the same club), the seconds the
    board took and those of the price alone."""
    cut: str
    lock: str
    cash: float
    n: int
    lam: float
    constraints: tuple[Constraint, ...]
    funded: frozenset[str]
    exact: bool
    bids: tuple[Bid, ...]
    slope: float | None
    seconds: float
    price_seconds: float
    base_at: float | None = None


class Interval(NamedTuple):
    """A mean and its percentile interval over locks."""
    mean: float
    low: float
    high: float
    n: int

    def excludes_zero(self) -> bool:
        return self.n > 1 and (self.low > 0.0 or self.high < 0.0)


class Flip(NamedTuple):
    """A decision an arm would change against `lambda`: the `bid` of `day`, `dropped` or `added`."""
    day: Day
    bid: Bid
    kind: str


class Outcome(NamedTuple):
    """What a bid's replay realised: its `edge` in points (None: not known) and whether it `won` (None: no settled auction)."""
    edge: float | None
    won: bool | None


class Effect(NamedTuple):
    """What an arm would change at one lock against `lambda`: `flips` decisions of which `read` have a realised read, whose points forgone or gained sum to `edge`, `spend` the
    euros of win-weighted cash it would add to what is taken at the lock (negative: more cash) and `loss` the first-order expected cash loss it adds (points)."""
    flips: int
    read: int
    edge: float
    spend: float
    loss: float

    @property
    def known(self) -> bool:
        return self.flips == 0 or self.read > 0


class Standing(NamedTuple):
    """What the rule reads of a priced arm: whether it `safe`, the share of binding cuts it prices `above` the yield bound, its realised paired difference `edge` and its
    `churn` by lock."""
    safe: bool
    above: float
    edge: Mapping[str, float]
    churn: Mapping[str, float]


class Verdict(NamedTuple):
    """The rule's answer: the arm picked (None: none), the arms `tied` that no figure separates, the arms `dropped` with why, and `why` in words."""
    pick: str | None
    tied: tuple[str, ...]
    dropped: Mapping[str, str]
    why: str


def lock_stamp(text: str) -> str:
    """A lock as the shadow's prices name it (2026-12-11T20:00Z), from any of the stamps the board and the records write."""
    at = snapshot_stamp(text)
    assert at is not None, text
    return at.strftime("%Y-%m-%dT%H:%MZ")


def constraints_of(prices: Mapping[str, Any] | None) -> tuple[Constraint, ...]:
    """The Constraints of a shadow `prices` document: none when it is absent or failed. The `ipdiff` price is the document's `ipdiff_chord`."""
    if not prices or "failed" in prices:
        return ()
    keys = shadow.READING_KEYS
    return tuple(Constraint(group[0], {arm: prices["per_million"][keys.get(arm, arm)][i] for arm in ARMS}, (prices["face"][i][0], prices["face"][i][1]),
                            prices["capacity"][i], prices["used"][i], prices["to_zero"][i]) for i, group in enumerate(prices["locks"]))


def bids_of(doc: Mapping[str, Any], got: Mapping[str, decision.Prospect]) -> tuple[Bid, ...]:
    """The Bids of a board document: the rows of the shadow's candidates and sales that state a net, a buy with its close and asking price from the document's buys and its
    first jornada and replaced player from the Prospect of `got`."""
    buys = {b["key"]: b for b in doc["buys"]}
    out = []
    for row in [*doc["shadow"]["candidates"], *doc["shadow"]["sales"]]:
        if "net" not in row:
            continue
        buy = row["kind"] == "buy"
        mine = buys.get(row["key"], {}) if buy else {}
        prospect = got.get(row["key"]) if buy else None
        out.append(Bid(row["key"], row["kind"], row["net"], row["need"], bool(row["funded"]), lock_stamp(mine["closes"]) if mine.get("closes") else None,
                       row.get("bid"), mine.get("asking"), None if prospect is None else prospect.from_j, None if prospect is None else prospect.replaces))
    return tuple(out)


def day_of(cut: str, doc: Mapping[str, Any], cash: float, n: int, got: Mapping[str, decision.Prospect], slope: float | None, seconds: float, price_seconds: float, base_at: float | None = None) -> Day | None:
    """The Day of a board document `doc` at `cut` (the club's `cash`, `n` the jornadas its money is read over), None when the cut has no lock ahead."""
    if not doc.get("lock_at"):
        return None
    prices = doc["shadow"].get("prices")
    return Day(cut, lock_stamp(doc["lock_at"]), cash, n, doc["lambda"], constraints_of(prices), frozenset(prices["funded"]) if prices and "failed" not in prices else frozenset(),
               bool(prices["exact"]) if prices and "failed" not in prices else False, bids_of(doc, got), slope, seconds, price_seconds, base_at)


def group_of(day: Day) -> str:
    """`short` when the club's cash is below 0, else `binding` when the next lock's break price is above 0, else `control`."""
    if day.cash < 0.0:
        return "short"
    return "binding" if day.constraints and day.constraints[0].price["break"] > EPS else "control"


def agrees(day: Day, band: float = AGREE) -> bool | None:
    """The cross-check of the break price against the cash-loss slope of the club before the cover, on the cuts it applies to (`short`, no funded buy, a slope above 0): whether
    the price per euro and the slope are within `band` (AGREE, a factor of 2, either way) of each other. Both are per-euro densities of the same cover, but the price is the
    program's dual and one move of the ladder (a sale, a hold) changes the funded set, so the two can legitimately differ by up to one move's worth; a factor is that
    tolerance read on a ratio. None on a cut it does not apply to."""
    if group_of(day) != "short" or not day.constraints or not day.slope or day.slope <= EPS or any(b.kind == "buy" and b.funded for b in day.bids):
        return None
    ratio = day.constraints[0].price["break"] / PER_M / day.slope
    return 1.0 / band <= ratio <= band


def before_cover(rows: Sequence[rec.CashLossRow]) -> tuple[float | None, float | None]:
    """The cash-loss slope and the expected loss of the club before the cover at the cut's next lock (the first row's base_slope and base_at); None, None with no rows."""
    return (rows[0].base_slope, rows[0].base_at) if rows else (None, None)


def informative(days: Sequence[Day], arm: str) -> tuple[int, int]:
    """The decisions `arm` changes at the cuts of `days` (its flips) and, of them, those at a cut whose base slope is above 0: the ones the expected-cash-loss part of
    the safety rule (`safe`) can fail on. With none of the second the rule discriminates nothing."""
    each = [d for d in days for _ in flips(d, arm)]
    return len(each), sum(bool(d.slope and d.slope > EPS) for d in each)


def charged(day: Day, bid: Bid) -> list[bool]:
    """Whether the bid takes the cash of each constraint of the day (shadow.per_lock: a buy from the first lock after its close on, a sale or keep at every lock)."""
    uses = shadow.per_lock(shadow.Base(frozenset(), 0.0, 0, tuple(c.stamp for c in day.constraints)), 1.0, bid.close)
    return [uses[shadow.lock_cash(i)] != 0.0 for i in range(len(day.constraints))]


def net_at(day: Day, arm: str, bid: Bid) -> float:
    """The net of the bid at the arm's prices: its net less each charged constraint's price x its need (shadow.weight at the arm's prices)."""
    return bid.net - sum(c.price[arm] * bid.need for c, taken in zip(day.constraints, charged(day, bid)) if taken)


def flips(day: Day, arm: str) -> list[Flip]:
    """The decisions the arm would change against `lambda` at the day: a bid whose net is above 0 and at the arm's prices is not (dropped), or the reverse (added)."""
    out = []
    for bid in day.bids:
        before, after = net_at(day, BASELINE, bid) > EPS, net_at(day, arm, bid) > EPS
        if before != after:
            out.append(Flip(day, bid, "dropped" if before else "added"))
    return out


def per_jornada(day: Day, arm: str) -> float:
    """The largest price of the arm's constraints in points per M and jornada (0 with no constraint or no jornada)."""
    return max((c.price[arm] for c in day.constraints), default=0.0) / day.n if day.n else 0.0


def above_bound(day: Day, arm: str, yield_: float = YIELD) -> bool:
    """Whether the arm's price exceeds the yield bound, `yield_` (YIELD) less the cut's LAMBDA (a flag, never a clip)."""
    return per_jornada(day, arm) > yield_ - day.lam


def bootstrap(by_lock: Mapping[str, float], draws: int = DRAWS, seed: int = SEED) -> Interval:
    """The mean of a figure with one value per lock and the CONFIDENCE percentile interval of it over `draws` resamples of the locks with replacement (seed `seed`). NaN with
    no lock; the interval of one lock is its value."""
    values = [by_lock[k] for k in sorted(by_lock)]
    if not values:
        return Interval(math.nan, math.nan, math.nan, 0)
    rng = random.Random(seed)
    means = sorted(math.fsum(rng.choices(values, k=len(values))) / len(values) for _ in range(draws))
    cut = (1.0 - CONFIDENCE) / 2.0
    return Interval(math.fsum(values) / len(values), means[int(cut * (draws - 1))], means[int(math.ceil((1.0 - cut) * (draws - 1)))], len(values))


def by_lock_mean(rows: Iterable[tuple[str, float]]) -> dict[str, float]:
    """The mean of each lock's values: a figure of many cuts of one lock is one value of that lock."""
    seen: dict[str, list[float]] = defaultdict(list)
    for lock, value in rows:
        seen[lock].append(value)
    return {lock: math.fsum(v) / len(v) for lock, v in seen.items()}


def difference(a: Mapping[str, float], b: Mapping[str, float]) -> Interval:
    """The interval of a less b over the locks both have (paired by lock)."""
    return bootstrap({k: a[k] - b[k] for k in a.keys() & b.keys()})


def decisions(days: Sequence[Day]) -> list[tuple[Day, Bid]]:
    """The decision of each (lock, listing): the latest cut of the lock that shows it, ascending by lock then key."""
    latest: dict[tuple[str, str], tuple[Day, Bid]] = {}
    for day in sorted(days, key=lambda d: d.cut):
        for bid in day.bids:
            latest[day.lock, bid.key] = (day, bid)
    return [latest[k] for k in sorted(latest)]


def changes(days: Sequence[Day], arm: str) -> list[Flip]:
    """The flips of the arm at every decision of the days (decisions)."""
    seen = {(d.lock, d.cut, b.key) for d, b in decisions(days)}
    return [f for day in days for f in flips(day, arm) if (day.lock, day.cut, f.bid.key) in seen]


def churn_pairs(days: Sequence[Day], arm: str, both: bool = False) -> dict[str, list[float]]:
    """For each lock, the change of the next lock's price of the arm between adjacent cuts of it, |change| over the larger price (pairs with both prices 0 are not changes;
    with `both`, only the pairs priced above 0 on both days, which leaves out a price that switches on or off)."""
    by: dict[str, list[Day]] = defaultdict(list)
    for day in sorted(days, key=lambda d: d.cut):
        if day.constraints:
            by[day.lock].append(day)
    out: dict[str, list[float]] = {}
    for lock, seen in by.items():
        prices = [d.constraints[0].price[arm] for d in seen]
        out[lock] = [abs(b - a) / max(a, b) for a, b in zip(prices, prices[1:]) if (min(a, b) if both else max(a, b)) > EPS]
    return out


def churn_of(days: Sequence[Day], arm: str) -> dict[str, float]:
    """The mean day-to-day change of the arm's next-lock price per lock (locks with no adjacent priced pair have none)."""
    return {lock: math.fsum(v) / len(v) for lock, v in churn_pairs(days, arm).items() if v}


def funded_flips(days: Sequence[Day]) -> tuple[int, int]:
    """The adjacent cuts of one lock whose program's funded sets differ, and the adjacent pairs there are."""
    by: dict[str, list[Day]] = defaultdict(list)
    for day in sorted(days, key=lambda d: d.cut):
        if day.constraints:
            by[day.lock].append(day)
    pairs = [(a.funded, b.funded) for seen in by.values() for a, b in zip(seen, seen[1:])]
    return sum(a != b for a, b in pairs), len(pairs)


def spearman(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """The rank correlation of two series (average ranks for ties); None under 3 pairs or when either has no spread."""
    def ranks(v: Sequence[float]) -> list[float]:
        order = sorted(range(len(v)), key=lambda i: v[i])
        out = [0.0] * len(v)
        i = 0
        while i < len(order):
            j = i
            while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
                j += 1
            for k in range(i, j + 1):
                out[order[k]] = (i + j) / 2.0
            i = j + 1
        return out
    if len(xs) < 3:
        return None
    a, b = ranks(xs), ranks(ys)
    ma, mb = statistics.fmean(a), statistics.fmean(b)
    va, vb = math.fsum((x - ma) ** 2 for x in a), math.fsum((y - mb) ** 2 for y in b)
    return None if va < EPS or vb < EPS else math.fsum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(va * vb)


def deciles(pairs: Sequence[tuple[float, float, float]], parts: int = DECILES) -> list[list[tuple[float, float, float]]]:
    """The (density, net, edge) triples ascending by density in `parts` consecutive groups whose sizes differ by at most 1 (fewer groups when there are fewer triples)."""
    ordered = sorted(pairs)
    size, extra = divmod(len(ordered), parts)
    out, at = [], 0
    for i in range(parts):
        step = size + (i < extra)
        if step:
            out.append(ordered[at:at + step])
        at += step
    return out


def realised_change(got: Outcome | None, sign: float) -> float | None:
    """The realised points a flip of `sign` (+1 added, -1 dropped) gains: 0 when the bid would lose its auction, sign x its edge when it would win, None when the bid is no buy
    or no auction or jornada settles it."""
    if got is None:
        return None
    if got.won is False:
        return 0.0
    return None if got.won is None or got.edge is None else sign * got.edge


def effects(days: Sequence[Day], arm: str, outcomes: Mapping[tuple[str, str], Outcome]) -> dict[str, Effect]:
    """What the arm would change at each lock of `days` against `lambda`, over its decisions. A dropped bid that would win forgoes its edge, an added one gains it; one
    that would lose changes nothing realised; a bid no auction or jornada settles, and a sale or keep, have no realised read and add nothing to `edge`. `spend` is the
    win-weighted lock cash the changed moves take (negative: more cash); `loss` the cash-loss slope of the cut times it (first order)."""
    out: dict[str, Effect] = {lock: Effect(0, 0, 0.0, 0.0, 0.0) for lock in {d.lock for d in days}}
    for flip in changes(days, arm):
        day, bid = flip.day, flip.bid
        sign = 1.0 if flip.kind == "added" else -1.0
        got = realised_change(outcomes.get((day.cut, bid.key)) if bid.kind == "buy" else None, sign)
        e = out[day.lock]
        out[day.lock] = Effect(e.flips + 1, e.read + (got is not None), e.edge + (got or 0.0), e.spend + sign * bid.need * PER_M, e.loss + (day.slope or 0.0) * sign * bid.need * PER_M)
    return out


def safe(by_lock: Mapping[str, Effect], cash: Mapping[str, float] = {}) -> tuple[bool, str]:
    """Whether an arm's effects leave cash at every real lock no lower and the expected cash loss no higher, and why not; `cash` the real cash of the locks that have it
    (a lock whose cash after the extra spend would be below 0 is a lost jornada, named)."""
    lower = sorted(lock for lock, e in by_lock.items() if e.spend > 1.0)
    lost = sorted(lock for lock in lower if lock in cash and cash[lock] >= 0.0 and cash[lock] - by_lock[lock].spend < 0.0)
    loss = math.fsum(e.loss for e in by_lock.values())
    if lost:
        return False, "%d jornadas lost to cash below 0 at the lock" % len(lost)
    if lower:
        return False, "cash lower at %d real locks" % len(lower)
    if loss > EPS:
        return False, "expected cash loss up by %.3f points" % loss
    return True, ""


def choose(arms: Mapping[str, Standing], draws: int = DRAWS) -> Verdict:
    """The decision rule of the module docstring over the priced arms: drop what fails safety or the yield bound, then the best realised paired difference, then the calmest,
    else stop with the tied arms. Does not depend on the order of the arms."""
    names = sorted(arms)
    dropped = {a: "fails safety" if not arms[a].safe else "price above the yield bound on %.0f%% of binding cuts" % (100 * arms[a].above) for a in names if not arms[a].safe or arms[a].above > ABOVE_SHARE}
    alive = [a for a in names if a not in dropped]
    if not alive:
        return Verdict(None, (), dropped, "no priced arm survives the safety and yield-bound filter: no reader")
    if len(alive) == 1:
        return Verdict(alive[0], (alive[0],), dropped, "%s is the only arm that survives the filter" % alive[0])
    best = max(alive, key=lambda a: (bootstrap(arms[a].edge, draws).mean if arms[a].edge else -math.inf, a))

    def beaten(a: str) -> bool:
        gap = difference(arms[best].edge, arms[a].edge)
        return gap.excludes_zero() and gap.mean > 0.0
    tied = sorted({best} | {a for a in alive if not beaten(a)})
    if len(tied) == 1:
        return Verdict(best, (best,), dropped, "%s has the better realised paired difference, its interval from each other survivor excluding 0" % best)
    calm = min(tied, key=lambda a: (bootstrap(arms[a].churn, draws).mean if arms[a].churn else math.inf, a))
    if all(difference(arms[a].churn, arms[calm].churn).excludes_zero() and difference(arms[a].churn, arms[calm].churn).mean > 0.0 for a in tied if a != calm):
        return Verdict(calm, tuple(tied), dropped, "every realised interval includes 0 between %s; %s has the lower price churn, separated" % (", ".join(tied), calm))
    return Verdict(None, tuple(tied), dropped, "neither realised paired difference nor churn separates %s: reported with the decisions each would move, the choice is Miguel's" % ", ".join(tied))


def realised_edge(bid: Bid, scored: dict[str, dict[int, float]], done: Collection[int]) -> float | None:
    """The points the bid's player scored less those of the player he replaces over the SPAN done jornadas from his first (grading.points); None when no such jornada is done,
    or the bid is no buy that replaces a player."""
    if bid.kind != "buy" or bid.from_j is None or bid.replaces is None:
        return None
    span = [j for j in range(bid.from_j, bid.from_j + SPAN) if j in done]
    return grading.points(scored, bid.key, span) - grading.points(scored, bid.replaces, span) if span else None


def settled_win(bid: Bid, looks: grading.Replay[Any]) -> bool | None:
    """Whether the bid's amount beats the real winning price of its auction (grading.bid_wins); None when the auction has no settled look or the bid no amount."""
    if bid.close is None or bid.amount is None:
        return None
    close = dt.datetime.fromisoformat(bid.close)
    final = grading.settled_look(grading.closing_at(looks, bid.key, close))
    if final is None:
        return None
    return grading.bid_wins(bid.amount, grading.Listing(bid.key, close, close.astimezone(MADRID).date(), bid.asking or 0.0, final.won))


def outcomes_of(days: Sequence[Day], scored: dict[str, dict[int, float]], done: Collection[int], looks: grading.Replay[Any]) -> dict[tuple[str, str], Outcome]:
    """The Outcome of every buy of every day, by (cut, key)."""
    return {(d.cut, b.key): Outcome(realised_edge(b, scored, done), settled_win(b, looks)) for d in days for b in d.bids if b.kind == "buy"}


class Skipped(NamedTuple):
    """A cut the replay could not read: its `cut` and the class of the `error` the board raised."""
    cut: str
    error: str


class Result(NamedTuple):
    """Everything a replay measured: the `days`, the cuts it `skipped`, the `outcomes`, the real cash at each lock (`lock_cash`), the `seconds` the
    whole replay took and its peak memory in M."""
    days: tuple[Day, ...]
    skipped: tuple[Skipped, ...]
    outcomes: Mapping[tuple[str, str], Outcome]
    lock_cash: Mapping[str, float]
    seconds: float
    peak_mb: float


def standings(result: Result) -> tuple[dict[str, Standing], dict[str, str], dict[str, dict[str, Effect]]]:
    """The Standing of each priced arm, why each that is unsafe is, and the arms' effects by lock. The realised edge of a lock is the sum of its flips' that have a
    realised read (a lock with flips and no read is left out)."""
    days, binding = result.days, [d for d in result.days if group_of(d) == "binding"]
    out: dict[str, Standing] = {}
    why: dict[str, str] = {}
    fx = {arm: effects(days, arm, result.outcomes) for arm in PRICED}
    for arm in PRICED:
        ok, reason = safe(fx[arm], result.lock_cash)
        why[arm] = reason
        out[arm] = Standing(ok, sum(above_bound(d, arm) for d in binding) / len(binding) if binding else 0.0,
                            {lock: e.edge for lock, e in fx[arm].items() if e.known}, churn_of(days, arm))
    return out, why, fx


@contextlib.contextmanager
def timed(accumulated: list[float]) -> Iterator[None]:
    """Wrap shadow.guarded so the seconds it takes are added to `accumulated` while the block runs."""
    inner = shadow.guarded

    def clock(*args: Any, **kw: Any) -> Any:
        start = time.perf_counter()
        try:
            return inner(*args, **kw)
        finally:
            accumulated.append(time.perf_counter() - start)
    setattr(shadow, "guarded", clock)
    try:
        yield
    finally:
        setattr(shadow, "guarded", inner)


def read_day(loaded: loader.Loaded, world: state.World, history: Sequence[rec.DecOpportunity]) -> Day | Skipped | None:
    """The Day of the world's cut: the board run as the live run runs it (`decision.decision_at`, the rate of the cut, `board.board_of`), with the cash-loss measure of the
    cut. None for a Stale cut or one with no lock ahead; a Skipped when the board raised."""
    decided = decision.decision_at(loaded, world)
    if isinstance(decided, decision.Stale):
        return None
    inp = decided.inputs
    _, cells = decision.cells_of(inp)
    rate = hurdle.lam(history, world.cut, max(cells, default=0))
    spent: list[float] = []
    start = time.perf_counter()
    try:
        got = decision.prospects(inp, rate)
        with timed(spent):
            made = board.board_of(inp, got, [], decided.extras, [], board.offers_at(world, loader.PRIOR_READS[EXISTS].value), rate)
    except Exception as e:
        print("shadowgrade: %s FAILED (%s)" % (world.cut, type(e).__name__), file=sys.stderr, flush=True)
        return Skipped(world.cut, type(e).__name__)
    seconds = time.perf_counter() - start
    try:
        rows = board.cash_loss_records(world.cut, inp, made, got, rate)
        slope, base_at = before_cover(rows)
    except Exception as e:
        print("shadowgrade: %s cash loss unavailable (%s)" % (world.cut, type(e).__name__), file=sys.stderr, flush=True)
        slope = base_at = None
    return day_of(world.cut, made.doc, made.club.cash, len(made.rounds.arrives), {r.player: r for r in got}, slope, seconds, math.fsum(spent), base_at)


def replay(loaded: loader.Loaded, cuts: Sequence[str], since: str = SINCE) -> Result:
    """The benchmark replay: the board at each daily cut from `since` (grading.replayed_days: one streamed sweep, the board run as a live run runs it), joined to what
    was realised (the Season at the run's moment, the settled auctions, the real cash at each lock)."""
    start = time.perf_counter()
    history = loader.daily_opportunities(hurdle.SINCE, max(cuts, default=hurdle.SINCE))
    seen = grading.replayed_days(loaded, cuts, since, lambda world: read_day(loaded, world, history))
    days = tuple(sorted((d for d in seen.days.values() if isinstance(d, Day)), key=lambda d: d.cut))
    skipped = tuple(sorted((d for d in seen.days.values() if isinstance(d, Skipped)), key=lambda x: x.cut))
    now = grading.season(loaded)
    cash = {lock_stamp(r.lock): r.cash for r in store.records("lock_check")}
    return Result(days, skipped, outcomes_of(days, now.scored, now.done, seen), cash, time.perf_counter() - start, resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0)


def pct(x: float | None) -> str:
    return "-" if x is None or math.isnan(x) else "%.0f%%" % (100 * x)


def interval_text(i: Interval, unit: str = "") -> str:
    """An Interval as `mean [low, high] n locks`; `-` when there is no lock."""
    return "-" if i.n == 0 else "%+.3f%s [%+.3f, %+.3f] over %d locks" % (i.mean, unit, i.low, i.high, i.n)


def report(result: Result) -> str:
    """The tables of the replay and the rule's verdict, in plain text: counts, what each arm moves by group, stability, consistency, the realised read by density decile,
    the paired differences against `lambda`, safety, cost, and the verdict with an honest statement of what the locks can prove."""
    days = list(result.days)
    by_group = {g: [d for d in days if group_of(d) == g] for g in GROUPS}
    locks = {g: {d.lock for d in v} for g, v in by_group.items()}
    every = {d.lock for d in days}
    lines = ["shadow price replay: %d cuts from %s over %d locks (%d cuts skipped%s); effective n is the locks" % (
        len(days), SINCE, len(every), len(result.skipped), ": " + ", ".join("%s %s" % (x.cut, x.error) for x in result.skipped[:6]) if result.skipped else "")]
    lines.append("groups (cuts / locks with such a cut): " + "; ".join("%s %d / %d" % (g, len(by_group[g]), len(locks[g])) for g in GROUPS))
    shorts = {d.lock for d in days if d.cash < 0.0}
    lines.append("locks with a cash < 0 cut: %d; cuts with prices %d, exact %d" % (len(shorts), sum(bool(d.constraints) for d in days), sum(d.exact for d in days if d.constraints)))
    lines.append("")
    lines.append("decisions each arm would change against lambda (dropped + added, over cuts; of them funded bids), by group; mean next-lock price per M over the cuts it binds")
    lines.append("%-9s %-24s %-24s %-24s" % ("arm", "short", "binding", "control"))
    for arm in ARMS:
        cells = []
        for g in GROUPS:
            fl = [f for d in by_group[g] for f in flips(d, arm)]
            priced = [d.constraints[0].price[arm] for d in by_group[g] if d.constraints and d.constraints[0].price[arm] > EPS]
            cells.append("%3d (%2d funded) %5.2f/M" % (len(fl), sum(f.bid.funded for f in fl), statistics.fmean(priced) if priced else 0.0))
        lines.append("%-9s %-24s %-24s %-24s" % (arm, *cells))
    control = sum(1 for d in by_group["control"] for arm in PRICED if any(c.price[arm] > EPS for c in d.constraints) or flips(d, arm))
    lines.append("control violations (a control cut where an arm charges a later lock or moves a decision): %d" % control)
    flipped, pairs = funded_flips(days)
    lines.append("")
    lines.append("stability: funded-set flips between adjacent cuts of one lock %d of %d (the same in every arm)" % (flipped, pairs))
    lines.append("%-9s %-14s %-14s %-12s" % ("arm", "median change", "90th pct", "mean by lock"))
    for arm in PRICED:
        steps = sorted(x for v in churn_pairs(days, arm).values() for x in v)
        lines.append("%-9s %-14s %-14s %-12s" % (arm, pct(statistics.median(steps)) if steps else "-", pct(steps[int(0.9 * (len(steps) - 1))]) if steps else "-", interval_text(bootstrap(churn_of(days, arm)))))
    for arm in PRICED:
        steady = sorted(x for v in churn_pairs(days, arm, both=True).values() for x in v)
        lines.append("  %-9s priced on both of two adjacent days: %d pairs, median change %s" % (arm, len(steady), pct(statistics.median(steady)) if steady else "-"))
    lines.append("  cuts with an empty funded set: %d of %d; locks and their cuts: %s" % (
        sum(not d.funded for d in days), len(days), ", ".join("%s %d" % (lock[5:10] + lock[10:13], sum(d.lock == lock for d in days)) for lock in sorted(every))))
    binding = by_group["binding"]
    point = [d for d in binding if d.constraints and d.constraints[0].face[1] is not None and d.constraints[0].face[1] - d.constraints[0].face[0] <= EPS]
    lines.append("binding cuts whose dual face is a point (midpoint = break): %d of %d" % (len(point), len(binding)))
    lines.append("")
    lines.append("consistency: share of binding cuts whose price exceeds the yield bound (%.2f less the cut's LAMBDA per M and jornada), by arm; cash-loss slope against the break price in `short` cuts" % YIELD)
    for arm in PRICED:
        lines.append("  %-9s above the bound on %s of %d binding cuts, %s of %d short cuts" % (
            arm, pct(sum(above_bound(d, arm) for d in binding) / len(binding) if binding else None), len(binding),
            pct(sum(above_bound(d, arm) for d in by_group["short"]) / len(by_group["short"]) if by_group["short"] else None), len(by_group["short"])))
    for y in (YIELD, 0.08, 0.10):
        lines.append("  yield figure %.2f: share of binding cuts above the bound: %s" % (y, ", ".join("%s %s" % (arm, pct(sum(above_bound(d, arm, y) for d in binding) / len(binding) if binding else None)) for arm in PRICED)))
    lines.append("  cash-loss slope of the club before the cover: available on %d of %d cuts, above 0 on %d, above 0 on %d of %d short cuts" % (
        sum(d.slope is not None for d in days), len(days), sum(bool(d.slope and d.slope > EPS) for d in days), sum(bool(d.slope and d.slope > EPS) for d in by_group["short"]), len(by_group["short"])))
    sloped = [d for d in by_group["short"] if d.slope and d.slope > EPS]
    lines.append("  short cuts with a slope above 0: %d; of them with a funded buy %d, with no price %d, with a break price of 0 or less %d" % (
        len(sloped), sum(any(b.kind == "buy" and b.funded for b in d.bids) for d in sloped), sum(not d.constraints for d in sloped),
        sum(bool(d.constraints) and d.constraints[0].price["break"] <= EPS for d in sloped)))
    checked = [(d, agrees(d)) for d in by_group["short"] if agrees(d) is not None]
    ratios = [d.constraints[0].price["break"] / PER_M / (d.slope or math.nan) for d, _ in checked]
    lines.append("  cross-check, short cuts with no funded buy and a slope above 0: %d cuts over %d locks; break price over slope: median %s; within a factor of %.0f: %d (%s)" % (
        len(checked), len({d.lock for d, _ in checked}), "%.2f" % statistics.median(ratios) if ratios else "-", AGREE, sum(bool(a) for _, a in checked),
        pct(sum(bool(a) for _, a in checked) / len(checked) if checked else None)))
    every_ratio = [d.constraints[0].price["break"] / PER_M / (d.slope or math.nan) for d in sloped if d.constraints and d.constraints[0].price["break"] > EPS]
    lines.append("  all short cuts with a slope and a break price above 0, funded buys included (the buy confounds the slope): %d; break price over slope median %s, within a factor of %.0f: %d" % (
        len(every_ratio), "%.2f" % statistics.median(every_ratio) if every_ratio else "-", AGREE, sum(1.0 / AGREE <= r <= AGREE for r in every_ratio)))
    lines.append("  agree share by band: " + ", ".join("factor %.1f %s" % (b, pct(sum(bool(agrees(d, b)) for d, _ in checked) / len(checked) if checked else None)) for b in (1.5, AGREE, 3.0)))
    lines.append("  safety informative (decisions an arm changes / of them at a cut with a base slope above 0): " + ", ".join("%s %d / %d" % ((arm,) + informative(days, arm)) for arm in PRICED))
    lines.append("")
    dec = [(b.net / b.need, b.net, e) for d, b in decisions(days) if b.kind == "buy" and b.need > EPS and b.net > EPS and (e := result.outcomes.get((d.cut, b.key), Outcome(None, None)).edge) is not None]
    lines.append("realised read by stated density (net per M of need, buys with a positive net, latest cut of each lock; edge: points over the replaced player, %d done jornadas from his first)" % SPAN)
    lines.append("%-7s %4s %12s %10s %10s" % ("decile", "n", "density/M", "mean net", "mean edge"))
    for i, part in enumerate(deciles(dec), 1):
        lines.append("%-7d %4d %12.2f %10.2f %10.2f" % (i, len(part), statistics.fmean(x[0] for x in part), statistics.fmean(x[1] for x in part), statistics.fmean(x[2] for x in part)))
    rho = spearman([x[0] for x in dec], [x[2] for x in dec])
    lines.append("rank correlation of density with realised edge: %s over %d buys (cuts of one lock repeat decisions: this is descriptive, not a test)" % ("%+.2f" % rho if rho is not None else "-", len(dec)))
    lines.append("")
    got, why, fx = standings(result)
    lines.append("paired against lambda, over locks (positive: the arm's changes improve realised points); flips = decisions changed at the decision of each lock, read = of them with a realised read (buys that settle)")
    lines.append("%-9s %6s %5s %-44s %-22s %-34s" % ("arm", "flips", "read", "realised points forgone(-)/gained(+)", "safety", "yield bound"))
    for arm in PRICED:
        lines.append("%-9s %6d %5d %-44s %-22s %-34s" % (arm, sum(e.flips for e in fx[arm].values()), sum(e.read for e in fx[arm].values()), interval_text(bootstrap(got[arm].edge)),
                                                    "safe" if got[arm].safe else why[arm], "above on %s of binding cuts" % pct(got[arm].above)))
    for i, a in enumerate(PRICED):
        for b in PRICED[i + 1:]:
            lines.append("  %s less %s: realised %s; churn %s" % (a, b, interval_text(difference(got[a].edge, got[b].edge)), interval_text(difference(got[a].churn, got[b].churn))))
    said = choose(got)
    lines.append("")
    lines.append("cost: board %.1f s a cut (median), the readings' price %.2f s; replay %.0f s, peak %.0f MB" % (
        statistics.median([d.seconds for d in days]) if days else math.nan, statistics.median([d.price_seconds for d in days]) if days else math.nan, result.seconds, result.peak_mb))
    lines.append("verdict: %s" % said.why)
    if said.pick is not None:
        won = bootstrap(got[said.pick].edge)
        lines.append("picked %s: against lambda its realised paired difference is %s%s" % (
            said.pick, interval_text(won), "; the interval includes 0, so nothing is proven" if not won.excludes_zero() else ""))
    for arm, reason in said.dropped.items():
        lines.append("dropped %s: %s" % (arm, reason))
    n_known = len({k for a in PRICED for k in got[a].edge})
    lines.append("what %d locks can prove: intervals are over locks (%d locks have a realised read for the arms' flips), not cuts; consecutive cuts of one lock repeat one decision; sales and keeps have no realised read" % (len(every), n_known))
    return "\n".join(lines)


def _synthetic(rng: random.Random, locks: int, binding: bool) -> tuple[dict[str, Any], dict[str, decision.Prospect]]:
    """A board document of random moves priced by shadow.prices_doc: `locks` deadlines, a base with the cash that makes the program bind or leaves it slack."""
    stamps = tuple("2026-12-%02dT10:00Z" % (10 + 3 * i) for i in range(locks))
    base = shadow.Base(frozenset(), rng.uniform(0.3, 2.5) * 1e6 if binding else 1e9, 5, stamps)
    closes = [None, "2026-12-09T08:00Z", "2026-12-09T08:00Z", "2026-12-11T08:00Z"]
    groups, rows, buys = [], [], []
    for g in range(rng.randint(3, 7)):
        close, need, net = rng.choice(closes), rng.uniform(0.5, 5.0) * 1e6, rng.uniform(0.5, 12.0)
        groups.append([shadow.Move("k%d" % g, "buy", "g%d" % g, net, shadow.Vector({shadow.CASH: need, shadow.SLOTS: 1.0, **shadow.per_lock(base, need, close)}), frozenset(), 1e6 * (g + 1))])
        buys.append({"key": "k%d" % g, "closes": close, "asking": 1e6})
    doc = shadow.prices_doc(groups, base, 20)
    assert doc is not None
    for alone in groups:
        m = alone[0]
        rows.append({"key": m.key, "kind": "buy", "net": m.net, "need": m.need / 1e6, "funded": m.key in doc["funded"], "bid": m.amount, "rungs": 1})
    return {"lock_at": stamps[0], "lambda": 0.045, "buys": buys, "shadow": {"candidates": rows, "sales": [], "prices": doc}}, {}


def _day(cut: str, lock: str, prices: Sequence[float], bids: Sequence[Bid] = (), cash: float = 5e6, slope: float | None = None, funded: Iterable[str] = ()) -> Day:
    """A Day of one constraint per price, every arm priced as the price (none and lambda 0), for the tests of the measures."""
    cons = tuple(Constraint("2026-12-%02dT10:00Z" % (10 + 3 * i), {"none": 0.0, "lambda": 0.0, "break": p, "midpoint": p, "ipdiff": p}, (p, p), 1.0, 1.0, 0.0) for i, p in enumerate(prices))
    return Day(cut, lock, cash, 20, 0.045, cons, frozenset(funded), True, tuple(bids), slope, 1.0, 0.1)


def _bid(key: str = "a", net: float = 3.0, need: float = 2.0, kind: str = "buy", close: str | None = "2026-12-09T08:00Z", funded: bool = True) -> Bid:
    return Bid(key, kind, net, need, funded, close, abs(need) * 1e6, 1e6, 10, "z")


def _selftest_control() -> None:
    rng = random.Random(156)
    seen = {"control": 0, "binding": 0, "moved": 0}
    for case in range(120):
        doc, got = _synthetic(rng, rng.randint(1, 3), binding=bool(case % 2))
        day = day_of("2026-12-0%dT1000Z" % (case % 9 + 1), doc, 3e6, 20, got, None, 1.0, 0.1)
        assert day is not None
        g = group_of(day)
        seen[g] += 1
        for arm in ("none", BASELINE):
            assert flips(day, arm) == [], "baselines_charge_nothing"
            assert all(net_at(day, arm, b) == b.net for b in day.bids)
        if g == "control":
            assert all(all(c.price[arm] == 0.0 for c in day.constraints[:1]) for arm in ("none", BASELINE, "break")), "control_equals_no_price: the next lock's break price is 0"
            assert all(net_at(day, "break", b) == b.net or day.constraints[0].price["break"] == 0.0 for b in day.bids)
            if all(c.price[arm] == 0.0 for c in day.constraints for arm in ARMS):
                for arm in ARMS:
                    assert flips(day, arm) == [] and all(net_at(day, arm, b) == b.net for b in day.bids), "control_equals_no_price: every reading charges what no price does"
        for arm in PRICED:
            for f in flips(day, arm):
                seen["moved"] += 1
                assert (f.bid.net > EPS) != (net_at(day, arm, f.bid) > EPS), "a_move_is_a_sign_change"
                assert (f.kind == "dropped") == (f.bid.net > EPS)
            scaled = day._replace(bids=tuple(b._replace(net=b.net * 3.0, need=b.need * 5.0) for b in day.bids),
                                  constraints=tuple(c._replace(price={a: p * 3.0 / 5.0 for a, p in c.price.items()}) for c in day.constraints))
            assert [(f.bid.key, f.kind) for f in flips(scaled, arm)] == [(f.bid.key, f.kind) for f in flips(day, arm)], "scaling every euro and point leaves the moves"
    assert seen["control"] >= 20 and seen["binding"] >= 20 and seen["moved"] >= 5, seen
    assert group_of(_day("c", "l", [1.0], cash=-1e6)) == "short" and group_of(_day("c", "l", [0.0, 2.0])) == "control" and group_of(_day("c", "l", [])) == "control"
    keep = _bid("s", 4.0, 3.0, "keep", None)
    assert [f.kind for f in flips(_day("c", "l", [2.0], [keep]), "break")] == ["dropped"], "a keep that needs cash is dropped when cash is dear"
    gain = _bid("g", -1.0, -3.0, "sale", None)
    assert [f.kind for f in flips(_day("c", "l", [2.0], [gain]), "break")] == ["added"], "a sale that raises cash is added when cash is dear"
    late = _bid("b", 3.0, 2.0, "buy", "2026-12-12T08:00Z")
    assert charged(_day("c", "l", [1.0, 1.0], [late]), late) == [False, True], "a bid closing between two locks is charged to the later one"


def _selftest_bootstrap() -> None:
    values = {"a": 0.0, "b": 10.0}
    once = bootstrap(values)
    assert once.low == 0.0 and once.high == 10.0 and once.mean == 5.0 and once.n == 2, "bootstrap_is_over_locks: two locks give an interval as wide as their own values"
    rng = random.Random(7)
    for _ in range(20):
        rows = [("L%d" % rng.randint(0, 5), rng.uniform(-3, 3)) for _ in range(rng.randint(6, 30))]
        k = rng.randint(2, 9)
        one, many = bootstrap(by_lock_mean(rows)), bootstrap(by_lock_mean(rows * k))
        assert one.n == many.n and all(abs(x - y) < 1e-9 for x, y in zip(one, many)), "bootstrap_is_over_locks: repeating every cut leaves the figure and its interval"
    narrow = bootstrap({"L%d" % i: float(i % 2) * 10 for i in range(40)})
    assert narrow.high - narrow.low < once.high - once.low and narrow.low <= narrow.mean <= narrow.high, "more locks, a narrower interval"
    assert bootstrap({"a": 2.0}) == Interval(2.0, 2.0, 2.0, 1) and bootstrap({}).n == 0 and math.isnan(bootstrap({}).mean)
    assert not Interval(1.0, -1.0, 3.0, 5).excludes_zero() and Interval(1.0, 0.5, 3.0, 5).excludes_zero() and not Interval(1.0, 1.0, 1.0, 1).excludes_zero(), "one lock proves nothing"
    d1 = _day("2026-12-01T1000Z", "L1", [1.0], [_bid("a")])
    d2 = d1._replace(cut="2026-12-02T1000Z", bids=(_bid("a", 5.0), _bid("b")))
    d3 = d1._replace(cut="2026-12-03T1000Z", lock="L2")
    got = decisions([d2, d3, d1])
    assert [(d.lock, d.cut, b.key, b.net) for d, b in got] == [("L1", "2026-12-02T1000Z", "a", 5.0), ("L1", "2026-12-02T1000Z", "b", 3.0), ("L2", "2026-12-03T1000Z", "a", 3.0)], \
        "decisions_are_the_latest_cut_of_a_lock"


def _selftest_measures() -> None:
    days = [_day("2026-12-0%dT1000Z" % i, "L1", [p]) for i, p in enumerate([1.0, 2.0, 2.0, 0.0, 0.0], 1)] + [_day("2026-12-0%dT1000Z" % i, "L2", [3.0]) for i in (6, 7)]
    assert churn_pairs(days, "break") == {"L1": [0.5, 0.0, 1.0], "L2": [0.0]}, "the change is between adjacent cuts of one lock, over the larger price, and never across locks"
    assert churn_of(days, "break") == {"L1": 0.5, "L2": 0.0} and churn_of(days, "none") == {}
    assert churn_pairs(days, "break", both=True) == {"L1": [0.5, 0.0], "L2": [0.0]}, "a price that switches on or off is not a change of a price"
    shuffled = list(reversed(days))
    assert churn_pairs(shuffled, "break") == churn_pairs(days, "break"), "in whatever order the cuts are given"
    sets = [_day("2026-12-0%dT1000Z" % i, "L1", [1.0], funded=f) for i, f in enumerate(["a", "a", "b", "b"], 1)]
    assert funded_flips(sets) == (1, 3)
    assert spearman([1, 2, 3, 4], [10, 20, 30, 40]) == 1.0 and spearman([1, 2, 3, 4], [4, 3, 2, 1]) == -1.0 and spearman([1, 1, 1], [1, 2, 3]) is None and spearman([1, 2], [1, 2]) is None
    rng = random.Random(3)
    for n in (0, 1, 7, 10, 23, 57):
        triples = [(rng.random(), rng.random(), rng.random()) for _ in range(n)]
        parts = deciles(triples)
        assert sorted(x for g in parts for x in g) == sorted(triples) and len(parts) == min(n, DECILES), "deciles partition the buys"
        assert not parts or max(map(len, parts)) - min(map(len, parts)) <= 1
        assert all(max(a) <= min(b) for a, b in zip(parts, parts[1:])), "ascending by density"
    hot = _day("c", "L1", [1.0], cash=1e6)
    assert above_bound(hot._replace(n=20), "break") == (0.05 > 0.06 - 0.045) and not above_bound(hot._replace(n=20), "none") and not above_bound(_day("c", "L", []), "break")
    assert not above_bound(hot._replace(n=1000), "break") and above_bound(hot._replace(n=1), "break"), "a flag at the bound, never a clip"


def _selftest_effects() -> None:
    keep = _bid("k", 4.0, 3.0, "keep", None)
    buy = _bid("b", 3.0, 2.0)
    added = _bid("g", -1.0, -3.0, "sale", None)
    day = _day("2026-12-05T1000Z", "L1", [2.0], [buy, keep, added], slope=1e-9)
    fx = effects([day], "break", {(day.cut, "b"): Outcome(7.0, True)})["L1"]
    assert (fx.flips, fx.read, fx.edge) == (3, 1, -7.0), "a flipped sale or keep has no realised read: only the buy counts"
    assert abs(fx.spend - (-2e6 - 3e6 - 3e6)) < 1.0 and abs(fx.loss - 1e-9 * fx.spend) < 1e-12, "the cash the changed moves take: a dropped buy and keep take less, an added sale raises cash"
    only = _day("2026-12-05T1000Z", "L1", [2.0], [buy], slope=1e-9)
    for won, edge, expect, read in ((True, 7.0, -7.0, 1), (False, 7.0, 0.0, 1), (True, -2.0, 2.0, 1), (None, 7.0, 0.0, 0), (True, None, 0.0, 0)):
        got = effects([only], "break", {(only.cut, "b"): Outcome(edge, won)})["L1"]
        assert (got.edge, got.read, got.flips) == (expect, read, 1) and got.known == bool(read), "a dropped bid that would win forgoes its edge, one that would lose forgoes nothing, an unsettled one is unread"
    add = _day("2026-12-05T1000Z", "L1", [2.0], [_bid("c", -1.0, -2.0)], slope=1e-9)
    assert effects([add], "break", {(add.cut, "c"): Outcome(4.0, True)})["L1"].edge == 4.0, "an added bid that would win gains its edge"
    assert not effects([only], "break", {})["L1"].known and effects([only], "none", {})["L1"].known, "a buy with no outcome has no realised read; nothing changed is known"
    for arm in ("none", BASELINE):
        assert all(e.flips == 0 and e.spend == 0.0 for e in effects([day], arm, {}).values()), "baselines_charge_nothing"
    rng = random.Random(8)
    for _ in range(100):
        doc, prospects = _synthetic(rng, rng.randint(1, 3), binding=True)
        made = day_of("2026-12-01T1000Z", doc, 3e6, 20, prospects, 1e-9, 1.0, 0.1)
        assert made is not None
        for arm in PRICED:
            spent = effects([made], arm, {})[made.lock]
            assert spent.spend <= 1e-6 and spent.loss <= 1e-12, "a price never makes a decision take more cash: a dropped move needs cash, an added one raises it"
    assert safe({"L1": Effect(1, 0, 0.0, 5e6, 0.0)}) == (False, "cash lower at 1 real locks") and "lost" in safe({"L1": Effect(1, 0, 0.0, 5e6, 0.0)}, {"L1": 1e6})[1]
    assert safe({"L1": Effect(1, 0, 0.0, 5e6, 0.0)}, {"L1": 9e6})[1] == "cash lower at 1 real locks", "spending that stays within the real cash is still lower cash"
    assert safe({"L1": Effect(1, 0, 0.0, -5e6, 0.0)}) == (True, "") and safe({"L1": Effect(1, 0, 0.0, -5e6, 0.002)})[0] is False and safe({})[0], "an expected loss that rises fails"


def _selftest_crosscheck() -> None:
    kept = _bid("k", 2.0, 2.0, "sale", None, funded=False)
    even = 3.0 / PER_M

    def short(slope: float | None, bids: Sequence[Bid] = (kept,), cash: float = -4e6) -> Day:
        return _day("2026-12-05T1000Z", "L1", [3.0], bids, cash=cash, slope=slope)
    for factor, want in ((1.0, True), (1.0 / 1.9, True), (1.9, True), (2.1, False), (1.0 / 2.1, False)):
        assert agrees(short(even * factor)) is want, "a slope within AGREE of the break price per euro, either way, agrees; beyond it does not"
    assert agrees(short(0.0)) is None and agrees(short(None)) is None, "no slope above 0: not on the cross-check"
    assert agrees(short(even, cash=4e6)) is None, "a cut whose cash is not short is not on the cross-check"
    assert agrees(short(even, bids=(kept, _bid("b")))) is None and agrees(short(even, bids=(kept, _bid("b", funded=False)))) is True, "a funded buy takes the cut out of the no-buy cases; an unfunded one does not"
    assert agrees(short(even * 2.5), 3.0) is True and agrees(short(even * 1.6), 1.5) is False, "the band is a parameter"
    rng = random.Random(9)
    for _ in range(50):
        slope = rng.uniform(1e-8, 1e-5)
        assert not (agrees(short(slope)) and agrees(short(slope * AGREE * AGREE * 1.01))), "slopes further apart than the band both agree with one price: impossible"
    row = rec.CashLossRow("c", "l", 1e6, 0.5, 0.0, 0.1, -2e6, 3.0, 4e-7)
    assert before_cover([row, row._replace(base_slope=9.0)]) == (4e-7, 3.0) and before_cover([]) == (None, None), "the club before the cover, at the first lock"
    flip = _day("2026-12-05T1000Z", "L1", [2.0], [_bid("b", 3.0, 2.0)], slope=1e-6)
    assert informative([flip], "break") == (1, 1) and informative([flip._replace(slope=0.0)], "break") == (1, 0) and informative([flip], BASELINE) == (0, 0), \
        "a decision an arm changes at a cut with a zero slope is one the loss rule cannot fail on; a baseline changes none"
    assert safe({"L1": Effect(1, 0, 0.0, 2e6, 3e-6 * 2.0)})[0] is False and safe({"L1": Effect(1, 0, 0.0, -2e6, 0.0)}) == (True, ""), "more spend at a positive slope leaves more loss than the base's"


def _stand(safe_: bool = True, above: float = 0.0, edge: Mapping[str, float] | None = None, churn: Mapping[str, float] | None = None) -> Standing:
    return Standing(safe_, above, edge or {}, churn or {})


def _selftest_choose() -> None:
    locks = ["L%d" % i for i in range(12)]
    rng = random.Random(11)
    noise = {k: rng.uniform(-1.0, 1.0) for k in locks}
    high = {k: 5.0 + noise[k] * 0.1 for k in locks}
    low = {k: 0.0 + noise[k] * 0.1 for k in locks}
    calm, wild = {k: 0.1 for k in locks}, {k: 0.5 + noise[k] * 0.01 for k in locks}
    flat = {k: noise[k] for k in locks}
    other = {k: noise[k] + (0.05 if i % 2 else -0.05) for i, k in enumerate(locks)}
    got = choose({"break": _stand(edge=high), "midpoint": _stand(edge=low), "ipdiff": _stand(edge=low)})
    assert got.pick == "break" and got.tied == ("break",), "choose_follows_the_stated_order: a clear realised winner"
    got = choose({"break": _stand(safe_=False, edge=high), "midpoint": _stand(edge=low), "ipdiff": _stand(edge=low, above=0.5)})
    assert got.pick == "midpoint" and set(got.dropped) == {"break", "ipdiff"} and got.tied == ("midpoint",), "an arm that fails safety or the yield bound is never picked"
    assert choose({"break": _stand(safe_=False), "midpoint": _stand(above=0.2), "ipdiff": _stand(safe_=False)}).pick is None, "no survivor, no pick"
    got = choose({"break": _stand(edge=flat, churn=wild), "midpoint": _stand(edge=other, churn=calm), "ipdiff": _stand(safe_=False)})
    assert got.pick == "midpoint" and set(got.tied) == {"break", "midpoint"}, "every realised interval includes 0: the calmer arm"
    got = choose({"break": _stand(edge=flat, churn=calm), "midpoint": _stand(edge=other, churn=calm)})
    assert got.pick is None and got.tied == ("break", "midpoint") and "Miguel" in got.why, "churn tied too: stop and report both"
    arms = {"break": _stand(edge=flat, churn=wild), "midpoint": _stand(edge=other, churn=calm), "ipdiff": _stand(edge=high, safe_=False)}
    forward = choose(arms)
    for _ in range(5):
        keys = list(arms)
        rng.shuffle(keys)
        assert choose({k: arms[k] for k in keys}) == forward, "the pick does not depend on the order of the arms"
    solo = choose({"break": _stand(), "midpoint": _stand(safe_=False), "ipdiff": _stand(above=0.5)})
    assert solo.pick == "break" and solo.tied == ("break",)
    for _ in range(40):
        pool = {a: _stand(rng.random() < 0.7, rng.choice([0.0, 0.05, 0.3]), {k: rng.uniform(-1, 1) for k in locks}, {k: rng.uniform(0, 1) for k in locks}) for a in PRICED}
        v = choose(pool)
        assert v.pick is None or (pool[v.pick].safe and pool[v.pick].above <= ABOVE_SHARE and v.pick in v.tied), "a dropped arm is never picked"
        assert set(v.dropped) == {a for a, s in pool.items() if not s.safe or s.above > ABOVE_SHARE}


def _selftest_outcomes() -> None:
    scored = {"a": {3: 5.0, 4: 2.0, 9: 99.0}, "z": {3: 1.0, 4: 1.0}}
    bid = _bid("a")._replace(from_j=3)
    assert realised_edge(bid, scored, {3, 4}) == 5.0 + 2.0 - 2.0 and realised_edge(bid, scored, {3}) == 4.0, "points over the done jornadas of the span, less the replaced player's"
    assert realised_edge(bid, scored, {1, 2}) is None and realised_edge(bid._replace(replaces=None), scored, {3}) is None and realised_edge(_bid(kind="keep"), scored, {3}) is None
    assert realised_edge(bid, scored, {3, 4, 9}) == realised_edge(bid, scored, {3, 4}), "only SPAN jornadas from his first count"
    far: grading.Replay[Any] = grading.Replay({}, {})
    assert settled_win(bid, far) is None and settled_win(bid._replace(close=None), far) is None


def _selftest_report() -> None:
    rng = random.Random(5)
    days = []
    for i in range(30):
        doc, got = _synthetic(rng, rng.randint(1, 2), binding=i % 3 != 0)
        doc["lock_at"] = "2026-12-%02dT10:00Z" % (10 + i // 6)
        days.append(day_of("2026-12-%02dT1000Z" % (1 + i), doc, 3e6 if i % 5 else -2e6, 20, got, 0.001, 1.0 + i, 0.05))
    live = tuple(d for d in days if d is not None)
    result = Result(live, (Skipped("c", "KeyError"),), {}, {}, 12.0, 300.0)
    text = report(result)
    for want in ("shadow price replay: 30 cuts", "cross-check", "safety informative", "control violations", "stability", "consistency", "realised read", "paired against lambda", "cost:", "verdict:", "what 5 locks can prove"):
        assert want in text, want
    assert "short" in text and "binding" in text and "control" in text and "peak 300 MB" in text
    assert report(result._replace(days=())).count("verdict:") == 1, "an empty replay reports and says no arm survives"


def _selftest() -> None:
    _selftest_control()
    _selftest_bootstrap()
    _selftest_measures()
    _selftest_effects()
    _selftest_crosscheck()
    _selftest_choose()
    _selftest_outcomes()
    _selftest_report()
    print("shadowgrade selftest OK")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
        raise SystemExit(0)
    print("shadowgrade.py --selftest; the replay runs as python src/grading.py shadow")
    raise SystemExit(2)
