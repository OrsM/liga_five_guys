"""The game's rules: positions, the formations the app allows, and what a
line-up role is worth in minutes. No data, no model: everything else may
import this. PRIORS: the sd of offer.exists is binomial, sqrt(p(1-p)/716) from 669 of 716 offers listed at a close; the sd, n_min and
max_age_days of every other entry are placeholders until their writers exist; offer.exists's n_min is health.OFFER_MIN_N and its max_age_days 7 (its row is rewritten every run, a dead writer falls back to the prior in a week)."""
from __future__ import annotations

import math
import random
from collections.abc import Iterable, Mapping, Sequence
from typing import NamedTuple

__all__ = ["XI_SIZE", "DEBT_SHARE", "SALE_ESTIMATE", "SALE_SD", "OFFER_EXISTS", "RELIABILITY", "EXISTS", "MODES", "SOURCES", "Measurement", "Name", "OFF_SE", "PRIORS", "Prior", "STATES", "blended", "evidence", "priors", "shrunk", "state_of", "weight", "bid_limit", "bid_margin", "cash_at_lock", "SQUAD_MAX", "Squad", "POSITIONS", "slot", "position", "FREE_FORMATIONS", "SHAPES", "MATCH_LEN", "BLOCK_GAP", "main_block", "block_is_clear"]

POSITIONS = ("POR", "DEF", "MED", "DEL")

Squad = dict[str, str]     # player: position

_SLOT = {
    "portero": "POR",
    "defensa": "DEF",
    "mediocampista": "MED",
    "centrocampista": "MED",
    "delantero": "DEL",
}

FREE_FORMATIONS = [(5, 4, 1), (5, 3, 2), (4, 5, 1), (4, 4, 2), (4, 3, 3),
                   (3, 5, 2), (3, 4, 3)]

# Each formation as the players it fields by position.
SHAPES = [dict(zip(POSITIONS, (1, d, m, f))) for d, m, f in FREE_FORMATIONS]


def slot(raw: str | None) -> str:
    """A position as the game writes it (portero, Centrocampista, MED...)
    as one of POSITIONS, or "" if it is none of them."""
    t = (raw or "").strip()
    return t if t in POSITIONS else _SLOT.get(t.lower(), "")


def position(raw: str | None) -> str:
    """slot(raw), or MED when there is none: where a player of unknown
    position is counted."""
    return slot(raw) or "MED"

MATCH_LEN = 90.0
XI_SIZE = 11  # players a side fields

DEBT_SHARE = 0.2  # bids may take you this share of your squad's value into debt (cash at the lock must be 0 or more)


def bid_limit(cash: float, team_value: float, debt: float = DEBT_SHARE) -> float:
    """What bids can total: your cash and the debt the game allows (debt, a share of your team's value)."""
    return cash + debt * team_value


SALE_ESTIMATE = 0.997  # what a player with no standing offer is expected to sell at, over his value (the nightly offers' mean)
SALE_SD = 0.057        # the spread of those offers over value
OFFER_EXISTS = 0.93    # the chance a player listed when a close comes has an offer on it (669 of 716 listed at a cut had one on the next, 0.93, 95% 0.91 to 0.95; graded by grading.offer_grade)
RELIABILITY = 1.0      # the chance a covering move the advice relies on happens, given an offer exists for it: multiplies every cover's existence (recourse.recourse); 1.0 assumes the sale is made


Name = tuple[str, str]
EXISTS: Name = ("offer", "exists")

MODES = ("streaming", "blessed")
SOURCES = ("store", "world")
STATES = ("fitted", "shadow", "prior-absent", "prior-thin", "prior-stale", "prior-off")
OFF_SE = 2.0


class Measurement(NamedTuple):
    """What grading measured of one name (a Name is (component, term); OFF_SE the standard deviations of the gap between a usable measurement and its prior, sqrt(se^2 + prior sd^2), it may sit at before state_of calls the prior off): the estimate, its standard error (0 or more), the evidence behind it (None: not
    stated) and its age in days at the cut."""
    value: float
    se: float
    n: int | None
    age_days: float


class Prior(NamedTuple):
    """The estimate a name has before, or instead of, a measurement, and the rule for when a measurement overrides it.
    value: the default, inside [lo, hi]. sd: how far the prior may be off (0 to inf). n_min: the evidence below which a
    measurement is ignored. max_age_days: the age beyond which a measurement is ignored. rev: the one version of a
    measurement that counts. live: False reads the prior and only reports the measurement. writer: the one stage or World fold
    that measures it. source: "store" when the measurement is a params row of an earlier run (read by ffcore.fitted), "world" when
    it is a function of the facts at the cut (never in a params row). mode: "streaming" reads the measurements of runs before the cut, so the value is a function of
    (store, cut) and a replay at a pinned cut reproduces it; "blessed" reads the prior always, changed only by editing
    it in a commit, the measurements being audit only (never live)."""
    value: float
    sd: float
    lo: float
    hi: float
    n_min: int
    max_age_days: float
    rev: int
    live: bool
    writer: str
    mode: str = "streaming"
    source: str = "store"


def priors(entries: Iterable[tuple[Name, Prior]]) -> dict[Name, Prior]:
    """The entries as a registry; ValueError for a name twice, a name with no writer, a Prior whose value is outside
    [lo, hi], whose sd is negative or NaN, whose n_min or max_age_days is negative, whose mode is not in MODES, or a
    blessed Prior that is live."""
    out: dict[Name, Prior] = {}
    for name, p in entries:
        if name in out:
            raise ValueError("%s.%s has more than one writer: %r and %r" % (*name, out[name].writer, p.writer))
        if not p.writer:
            raise ValueError("%s.%s has no writer" % name)
        if not p.lo <= p.value <= p.hi:
            raise ValueError("%s.%s: value %r outside [%r, %r]" % (*name, p.value, p.lo, p.hi))
        if not p.sd >= 0 or p.n_min < 0 or not p.max_age_days >= 0:
            raise ValueError("%s.%s: sd, n_min and max_age_days must be 0 or more" % name)
        if p.source not in SOURCES:
            raise ValueError("%s.%s: source %r" % (*name, p.source))
        if p.mode not in MODES or (p.mode == "blessed" and p.live):
            raise ValueError("%s.%s: mode %r live %r" % (*name, p.mode, p.live))
        out[name] = p
    return out


def evidence(prior: Prior, m: Measurement | None) -> str:
    """Whether a measurement counts: "absent" (none), "thin" (n below n_min, or not stated), "stale" (older than
    max_age_days) or "usable"."""
    if m is None:
        return "absent"
    if (m.n or 0) < prior.n_min:
        return "thin"
    return "stale" if m.age_days > prior.max_age_days else "usable"


def weight(prior: Prior, m: Measurement | None) -> float:
    """The share of the way from the prior to the measurement, in [0, 1]: 0 unless the measurement is usable, else
    sd^2 / (sd^2 + se^2) (1 when sd is infinite or se is 0 with sd above 0, 0 when sd is 0). Non-decreasing as se falls."""
    if m is None or evidence(prior, m) != "usable" or prior.sd == 0:
        return 0.0
    if math.isinf(prior.sd) or m.se == 0:
        return 1.0
    return prior.sd ** 2 / (prior.sd ** 2 + m.se ** 2)


def blended(prior: Prior, m: Measurement | None) -> float:
    """What the name would read if the measurement overrode the prior (live or not): the prior itself, exactly, at weight
    0; else the prior moved by weight toward the measurement, clipped to [lo, hi]. Between prior and measurement."""
    w = weight(prior, m)
    if w == 0 or m is None:
        return prior.value
    return min(prior.hi, max(prior.lo, m.value if w == 1 else prior.value + w * (m.value - prior.value)))


def shrunk(prior: Prior, m: Measurement | None) -> float:
    """The value a name reads: blended when the prior is live and streaming, else the prior exactly."""
    return blended(prior, m) if prior.live and prior.mode == "streaming" else prior.value


def state_of(prior: Prior, m: Measurement | None) -> str:
    """One of STATES: prior-absent, prior-thin or prior-stale by evidence; for a usable measurement fitted when it is
    read (live and streaming), else prior-off when its gap from the prior exceeds OFF_SE times sqrt(se^2 + the prior's sd^2) (a prior that may be
    off by sd is not off by that much), else shadow."""
    got = evidence(prior, m)
    if got != "usable" or m is None:
        return "prior-" + got
    if prior.live and prior.mode == "streaming":
        return "fitted"
    return "prior-off" if abs(m.value - prior.value) > OFF_SE * math.hypot(m.se, prior.sd) else "shadow"


PRIORS: Mapping[Name, Prior] = priors([
    (("offer", "exists"), Prior(OFFER_EXISTS, math.sqrt(OFFER_EXISTS * (1 - OFFER_EXISTS) / 716), 0.0, 0.98, 30, 7.0, 1, False, "grading.offer_grade")),
    (("sale", "estimate"), Prior(SALE_ESTIMATE, 0.01, 0.5, 1.5, 30, 14.0, 1, False, "current.offer_ratios", "streaming", "world")),
    (("sale", "sd"), Prior(SALE_SD, 0.01, 0.0, 1.0, 30, 14.0, 1, False, "current.offer_ratios", "streaming", "world")),
    (("recourse", "reliability"), Prior(RELIABILITY, 0.05, 0.0, 1.0, 10, 120.0, 1, False, "conduct.reliability"))])


def bid_margin(cash: float, raised: float, team_value: float, sold_worth: float, bid: float, pending: float = 0.0,
               debt: float = DEBT_SHARE) -> float:
    """What is left of the bid limit once sales raise cash by raised and take sold_worth off the team's value, and the
    bid and the bids already placed (pending) are counted: 0 or more, the app takes the bid."""
    return bid_limit(cash + raised, team_value - sold_worth, debt) - pending - bid


def cash_at_lock(cash: float, raised: float, bid: float, later: float, inflow: float = 0.0) -> float:
    """Cash at the lock after tonight's sales (raised), the bid won (bid), the sales made by then (later) and the bonuses
    credited by then (inflow, 0 when none): 0 or more. Nondecreasing in raised, later and inflow."""
    return cash + raised - bid + later + inflow


def in_force(locks: dict[int, str], jornada: int, due: str | None) -> bool:
    """Whether a move made at due counts for a jornada: your eleven is frozen at its lock, so only a move made by
    then does (the game's clock, YYYY-MM-DDTHH:MMZ). locks: each jornada still to lock, its lock. A jornada before
    the first of them has locked already: nothing counts. One after the last has no lock known: every move counts,
    and with no lock known at all, so does every move. A move with no time known counts wherever a lock is ahead."""
    if not locks:
        return True
    if jornada < min(locks):
        return False
    return jornada not in locks or due is None or due <= locks[jornada]


BLOCK_GAP = 4.0      # days: kickoffs this close or closer to the next one are one block of a jornada; bracketed (2, 6) by the data (#157)


def _clusters(times: Sequence[float]) -> list[tuple[int, float, float]]:
    ts = sorted(times)
    out: list[tuple[int, float, float]] = []
    start = 0
    for i in range(1, len(ts) + 1):
        if i == len(ts) or ts[i] - ts[i - 1] > BLOCK_GAP:
            out.append((i - start, ts[start], ts[i - 1]))
            start = i
    return out


def main_block(times: Sequence[float]) -> tuple[float, float] | None:
    """The (first, last) kickoff, in julian days, of a jornada's main block: its largest cluster of kickoffs whose consecutive gaps
    are at most BLOCK_GAP days, the earliest cluster on a tie; None with no kickoff. A moved match (advanced or postponed, further
    than BLOCK_GAP from the block) is outside it and sets neither the first nor the last; with every gap within BLOCK_GAP the block
    is (min, max). Depends only on the set of times, and translating them translates the block."""
    best = max(_clusters(times), key=lambda c: (c[0], -c[1]), default=None)
    return None if best is None else (best[1], best[2])


def block_is_clear(times: Sequence[float]) -> bool:
    """Whether main_block is not a close call: the largest cluster has at least twice the kickoffs of the next (always so with
    fewer than two clusters), so the rule's choice is not a coin flip."""
    sizes = sorted((c[0] for c in _clusters(times)), reverse=True)
    return len(sizes) < 2 or sizes[0] >= 2 * sizes[1]


# Players a squad may hold, its bids in counted: the app refuses a bid past
# it ("Bid or offer for more players is not allowed", 23 and a bid, 2026-10-30).
SQUAD_MAX = 24


def _selftest_block() -> None:
    rng = random.Random(157)
    assert main_block([]) is None and main_block([5.5]) == (5.5, 5.5)
    for _ in range(300):
        n = rng.randint(2, 10)
        block = [rng.uniform(0, BLOCK_GAP - 0.5) for _ in range(n)]                    # a span under BLOCK_GAP: one cluster whatever the gaps
        lo, hi = min(block), max(block)
        before = [lo - BLOCK_GAP - 0.5 - 8 * k - rng.uniform(0, 1) for k in range(rng.randint(0, 3))]     # singletons, each far from all others
        after = [hi + BLOCK_GAP + 0.5 + 8 * k + rng.uniform(0, 1) for k in range(rng.randint(0, 3))]
        cluster = [after[-1] + BLOCK_GAP + 1 + rng.uniform(0, 1) * k for k in range(rng.randint(0, n - 1))] if after else []    # fewer than the block
        far = before + after + cluster
        assert main_block(far + block) == (lo, hi), "kickoffs far from the block, one or several, neither set nor move it"
        assert main_block(rng.sample(far + block, len(far + block))) == (lo, hi), "the order of the kickoffs does not matter"
        shift = rng.uniform(-30, 30)
        moved = main_block([t + shift for t in far + block])
        assert moved is not None and abs(moved[0] - (lo + shift)) < 1e-9 and abs(moved[1] - (hi + shift)) < 1e-9, "translation"
        assert main_block(block) == (lo, hi), "with no moved match the block is (min, max), the first and last kickoff"
        rest = sorted(block)[1:]
        if len(rest) >= 2:
            there = main_block(rest + far)
            assert there is not None and there[0] > lo and there == (rest[0], rest[-1]), "the block's first kickoff gone: the next one is first"
            gone = main_block(rest + far + [max(far + block) + BLOCK_GAP + 1 + rng.uniform(0, 30)])
            assert gone == there, "the same kickoff postponed far away"
    assert main_block([0.0, 1.0, 20.0, 21.0, 22.0]) == (20.0, 22.0), "the larger cluster wins even when it is later"
    assert main_block([0.0, 1.0, 20.0, 21.0]) == (0.0, 1.0) and main_block([20.0, 21.0, 0.0, 1.0]) == (0.0, 1.0), "a tie takes the earlier"
    assert block_is_clear([]) and block_is_clear([0.0, 1.0]) and block_is_clear([0.0, 1.0, 20.0]) and block_is_clear([0.0, 20.0, 21.0, 22.0, 40.0])
    assert not block_is_clear([0.0, 1.0, 20.0, 21.0, 22.0]) and not block_is_clear([0.0, 20.0]), "under twice the next cluster: not clear"
    for _ in range(50):
        sized = [rng.randint(1, 8) for _ in range(rng.randint(1, 4))]
        spread = [40.0 * k + i * 0.5 for k, n in enumerate(sized) for i in range(n)]
        top = sorted(sized, reverse=True)
        assert block_is_clear(spread) == (len(top) < 2 or top[0] >= 2 * top[1]) and block_is_clear(spread) == block_is_clear(spread[::-1])
    assert main_block([0.0, BLOCK_GAP, 2 * BLOCK_GAP]) == (0.0, 2 * BLOCK_GAP), "a gap of BLOCK_GAP stays in the block"


def _selftest_priors() -> None:
    rng = random.Random(11)

    def prior(**kw: object) -> Prior:
        base = dict(value=rng.uniform(0.2, 0.8), sd=rng.uniform(0.001, 0.2), lo=-1.0, hi=2.0, n_min=rng.randint(0, 40),
                    max_age_days=rng.uniform(1, 90), rev=1, live=True, writer="w")
        return Prior(**(base | kw))  # type: ignore[arg-type]

    def usable(p: Prior, **kw: object) -> Measurement:
        base = dict(value=rng.uniform(-0.5, 1.5), se=rng.uniform(0.001, 0.3), n=p.n_min + rng.randint(0, 500), age_days=rng.uniform(0, p.max_age_days))
        return Measurement(**(base | kw))  # type: ignore[arg-type]

    for _ in range(300):
        p = prior()
        m = usable(p)
        assert evidence(p, m) == "usable" and state_of(p, m) == "fitted"
        thin = [m._replace(n=p.n_min - 1), m._replace(n=None)] if p.n_min else []
        for off in (None, *thin, m._replace(age_days=p.max_age_days + 0.5)):
            assert shrunk(p, off) == p.value and weight(p, off) == 0.0 and blended(p, off) == p.value, "absent, thin or stale reads the prior exactly"
        assert shrunk(p._replace(live=False), m) == p.value and blended(p._replace(live=False), m) == blended(p, m), "shadow reads the prior, and knows the would-be value"
        assert state_of(p._replace(live=False), m) in ("shadow", "prior-off")
        assert shrunk(p._replace(live=False, mode="blessed"), m) == p.value and shrunk(p._replace(sd=0.0), m) == p.value, "blessed, or no belief in a measurement: the prior"
        got = shrunk(p._replace(lo=-9.0, hi=9.0), m)
        assert min(p.value, m.value) - 1e-12 <= got <= max(p.value, m.value) + 1e-12, "between the prior and the measurement"
        assert 0.4 <= shrunk(p._replace(lo=0.4, hi=0.6, value=0.5), m) <= 0.6, "inside its bounds"
        wide = p._replace(lo=-9.0, hi=9.0)
        assert shrunk(wide._replace(sd=math.inf), m) == m.value and abs(shrunk(wide, m._replace(se=0.0)) - m.value) < 1e-12
        ses = sorted(rng.uniform(0.0005, 0.5) for _ in range(6))
        steps = [abs(shrunk(wide, m._replace(se=se)) - p.value) for se in ses]
        assert all(a >= b - 1e-12 for a, b in zip(steps, steps[1:])), "the pull toward the measurement grows as se falls"
        ns = [weight(wide, m._replace(se=0.5 / math.sqrt(n), n=n)) for n in range(max(p.n_min, 1), max(p.n_min, 1) + 40, 7)]
        assert ns == sorted(ns), "and as n rises, se being 0.5 / sqrt(n)"
        far = m._replace(value=p.value + 1.5 * OFF_SE * math.hypot(m.se, p.sd) * (1 if m.value > p.value else -1))
        near = m._replace(value=p.value + 0.5 * OFF_SE * math.hypot(m.se, p.sd) * (1 if m.value > p.value else -1))
        assert state_of(p._replace(live=False), near) == "shadow", "a gap within the prior's own sd and the measurement's se is not off"
        assert state_of(p._replace(live=False), far) == "prior-off" and state_of(p, far) == "fitted"
        assert state_of(p, None) == "prior-absent" and state_of(p, m._replace(age_days=p.max_age_days + 1)) == "prior-stale"
        if p.n_min:
            assert state_of(p, m._replace(n=p.n_min - 1)) == "prior-thin"

    sure = Prior(0.93, 0.02, 0.0, 1.0, 30, 60.0, 1, False, "w")
    assert state_of(sure, Measurement(0.91, 0.01, 100, 1.0)) == "shadow", "0.93 against 0.91 (se 0.01) with a prior sd of 0.02 is not off"
    assert state_of(sure, Measurement(0.80, 0.01, 100, 1.0)) == "prior-off" and state_of(sure._replace(sd=0.0), Measurement(0.91, 0.01, 100, 1.0)) == "prior-off"

    def refused(*entries: tuple[Name, Prior]) -> bool:
        try:
            priors(entries)
        except ValueError:
            return True
        return False
    ok = prior()
    assert priors([(("a", "x"), ok), (("a", "y"), ok)]) == {("a", "x"): ok, ("a", "y"): ok}
    assert refused((("a", "x"), ok), (("a", "x"), ok._replace(writer="other"))), "a second writer for a name raises"
    assert refused((("a", "x"), ok._replace(writer=""))) and refused((("a", "x"), ok._replace(value=5.0))) and refused((("a", "x"), ok._replace(sd=-1.0)))
    assert refused((("a", "x"), ok._replace(mode="live"))) and refused((("a", "x"), ok._replace(mode="blessed", live=True))), "a blessed Prior is never live"
    assert not refused((("a", "x"), ok._replace(mode="blessed", live=False))) and refused((("a", "x"), ok._replace(source="disk")))
    assert {n: p.source for n, p in PRIORS.items() if p.source == "world"} == {("sale", "estimate"): "world", ("sale", "sd"): "world"}
    assert PRIORS[("offer", "exists")].value == OFFER_EXISTS and PRIORS[("sale", "estimate")].value == SALE_ESTIMATE
    assert PRIORS[("sale", "sd")].value == SALE_SD and PRIORS[("recourse", "reliability")].value == RELIABILITY
    assert all(not p.live and p.writer and p.mode == "streaming" for p in PRIORS.values()), "no name is live: the old constants still decide"
    held = PRIORS[EXISTS]
    assert held.hi == 0.98 and held.value <= held.hi, "an offer is never certain: one night of lfg-list failing is not impossible"
    assert held.n_min == 30 and 0 < held.max_age_days <= 7, "a row rewritten every run: a dead writer falls back to the prior within a week"
    assert evidence(held, Measurement(0.97, 0.01, held.n_min, held.max_age_days + 0.01)) == "stale" and evidence(held, Measurement(0.97, 0.01, held.n_min, 1.0)) == "usable"
    for _ in range(300):
        seen = Measurement(rng.uniform(-0.5, 1.5), rng.uniform(0.0005, 0.05), held.n_min + rng.randint(0, 500), rng.uniform(0, held.max_age_days))
        for read in (blended(held, seen), shrunk(held._replace(live=True), seen), blended(held._replace(live=True), seen._replace(value=1.0)), shrunk(held._replace(live=True), seen._replace(se=0.0, value=1.0))):
            assert read <= held.hi, "no measurement, however high, reads above the Prior's hi"
        got = shrunk(held._replace(live=True), seen)
        cap = min(seen.value, held.hi)
        assert min(held.value, cap) - 1e-12 <= got <= max(held.value, cap) + 1e-12, "between the prior and the measurement, held to hi"


def _selftest() -> None:
    for cash in (-30e6, 0.0, 12e6):      # bids reach past your cash by the debt share of the team, never less, and grow with it
        assert bid_limit(cash, 0.0) == cash and bid_limit(cash, 100e6) == cash + DEBT_SHARE * 100e6
        assert bid_limit(cash, 50e6) < bid_limit(cash, 60e6) and bid_limit(cash, 50e6, 0.0) == cash
    locks = {3: "2026-11-06T20:00Z", 4: "2026-11-13T20:00Z"}
    assert [in_force(locks, j, "2026-11-06T21:24Z") for j in (2, 3, 4, 5)] == [False, False, True, True], \
        "a buy closing after tonight's lock: not for the locked jornada, for the next; a locked one before it never"
    assert [in_force(locks, j, "2026-11-06T20:00Z") for j in (3, 4)] == [True, True], "due at the lock still counts"
    assert in_force(locks, 3, None) and in_force({}, 3, "2026-11-06T21:24Z"), "no time or no lock known: counts"
    assert slot("Centrocampista") == slot("mediocampista") == slot("MED") == "MED"
    assert slot(None) == slot("") == slot("utillero") == "", "unknown is empty, never guessed"
    assert POSITIONS == ("POR", "DEF", "MED", "DEL")
    assert all(1 + d + m + f == 11 for d, m, f in FREE_FORMATIONS)
    assert bid_margin(-50e6, 100e6, 400e6, 100e6, 150e6) == bid_limit(50e6, 300e6) - 150e6 and bid_margin(0.0, 0.0, 0.0, 0.0, 5.0) == -5.0
    assert bid_margin(10e6, 0.0, 100e6, 0.0, 5e6, pending=3e6) == 10e6 + DEBT_SHARE * 100e6 - 8e6, "pending bids count against the limit"
    assert cash_at_lock(-5.0, 20.0, 12.0, 0.0) == 3.0 and cash_at_lock(-5.0, 20.0, 12.0, 4.0) == 7.0
    assert cash_at_lock(-5.0, 20.0, 12.0, 4.0, 6.0) == 13.0 and cash_at_lock(-5.0, 20.0, 12.0, 4.0, 0.0) == cash_at_lock(-5.0, 20.0, 12.0, 4.0)
    _selftest_block()
    _selftest_priors()
    print("ffcore.rules self-test OK")


if __name__ == "__main__":
    _selftest()
