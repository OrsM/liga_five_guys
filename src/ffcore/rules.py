"""The game's rules: positions, the formations the app allows, and what a
line-up role is worth in minutes. No data, no model: everything else may
import this."""
from __future__ import annotations

import random
from collections.abc import Sequence

__all__ = ["XI_SIZE", "DEBT_SHARE", "SALE_ESTIMATE", "SALE_SD", "OFFER_EXISTS", "RELIABILITY", "bid_limit", "bid_margin", "cash_at_lock", "SQUAD_MAX", "Squad", "POSITIONS", "slot", "position", "FREE_FORMATIONS", "SHAPES", "MATCH_LEN", "BLOCK_GAP", "main_block", "block_is_clear"]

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
OFFER_EXISTS = 0.93    # the chance a player listed when a close comes has an offer on it (grading.offer_existence: 669 of 716, 0.93, 95% 0.91 to 0.95)
RELIABILITY = 1.0      # the chance a covering move the advice relies on happens, given an offer exists for it: multiplies every cover's existence (approach.recourse); 1.0 assumes the sale is made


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
    print("ffcore.rules self-test OK")


if __name__ == "__main__":
    _selftest()
