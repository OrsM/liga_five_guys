"""What the owner did about the moves the board advised (ingest): advice_of reads the advised moves out of the records the
board kept, conduct_of joins them to what was observed. A fact, no estimate, no decision reads it.
Named rules, each tested:
  advised_bid_needs_net: a bid or raise is advised only when its row states a bid and a net above 0 (net_advised, the
    predicate the capture reads); a bid below or at the bid already held is no move; the kind is raise when a bid is held,
    else bid; the window ends at the close of the listing.
  advised_sell_is_the_sell_verdict: a sale is advised by a dec_offer row whose verdict is sell, at its offer; its window ends
    at the first lock a minute or more after the cut; none when no lock follows.
  one_move_per_cut_player_window: advice is keyed (cut, player, window_end); rows alike in the key keep the highest advised
    amount, so the result is the same in any order of the rows.
  closed_window_only: a move is joined only once its window is closed and observed: a bid or raise when the listing has an
    AuctionResult, a sale when the feed was seen WINDOW_SECONDS past the lock; any other writes nothing, and a key already
    held (known) writes nothing.
  bid_is_seen_after_the_cut: a bid or raise is placed when a BidChange of the listing (player and close) observed after the
    cut states a bid, for a raise one above the bid held; at is the first stamp so seen, amount the last bid seen (latest
    stamp, then the highest).
  win_is_accepted: a listing whose result is a win by me is accepted at its close for the price paid, a bid placed or not.
  sale_is_inside_the_window: a sale of mine of the player a minute or more after the cut and not after the lock is accepted
    (the earliest, at its minute, for its price); a sale after the lock is another decision.
  none_is_covered_where_looked: placed and accepted are covered; a none is covered when the listing was last seen within
    WINDOW_SECONDS of the close, a sale's none when the feed was seen past the lock.
Contract: conduct_of(advice, observed, known) gives one Conduct per advised move whose window is closed and not in known, at most
one outcome each, the same in any order of the advice and of every observation, and none for a move already written."""
from __future__ import annotations

import datetime as dt
import sys
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import NamedTuple

from ffcore import records as rec
from ffcore import auction_facts as af
from ffcore import current, state
from ffcore.auction_facts import WINDOW_SECONDS, AuctionResult, BidChange
from ffcore.ledger import League
from ffcore.parse import snapshot_stamp, stamp
from ffcore.season_facts import utc_stamp

__all__ = ["ACCEPTED", "BID", "FOLDS", "NONE", "PLACED", "RAISE", "SELL", "Advice", "Observed", "Sale", "advice_of", "conduct_of", "net_advised", "observed"]

BID, RAISE, SELL = "bid", "raise", "sell"
NONE, PLACED, ACCEPTED = "none", "placed", "accepted"
MINUTE = dt.timedelta(minutes=1)
FEED_WAIT = dt.timedelta(seconds=WINDOW_SECONDS)


class Advice(NamedTuple):
    """One advised move: its kind, the cut it was advised at, the player, the amount advised, my bid held at the cut (a raise) and the stamp its window ends."""
    cut: str
    kind: str
    player: str
    advised: float
    held: float | None
    window_end: str


class Sale(NamedTuple):
    """A sale of mine: the player, when (with its offset) and the price."""
    player: str
    at: dt.datetime
    amount: float


class Observed(NamedTuple):
    """What was observed by the run's moment: my bid changes, the stamp each listing (player, close stamp) was last seen at, the results of the auctions, my
    sales and the stamp of the newest feed row seen."""
    changes: Sequence[BidChange]
    last_seen: Mapping[tuple[str, str], str]
    results: Sequence[AuctionResult]
    sales: Sequence[Sale]
    feed: str


def net_advised(o: rec.DecOpportunity) -> float:
    """The funded net of the bid the row advises: its net when it states a bid and a net, else 0."""
    return o.net if o.bid is not None and o.net is not None else 0.0


def _end_of(close_at: str | None) -> str | None:
    return utc_stamp(close_at)


def _first_lock(at: dt.datetime, locks: Iterable[dt.datetime]) -> dt.datetime | None:
    return min((x for x in locks if x >= at), default=None)


def _one_per_key(advice: Iterable[Advice]) -> list[Advice]:
    found: dict[tuple[str, str, str], Advice] = {}
    for a in advice:
        key = (a.cut, a.player, a.window_end)
        if key not in found or _rank(a) > _rank(found[key]):
            found[key] = a
    return [found[k] for k in sorted(found)]


def _rank(a: Advice) -> tuple[float, float, str]:
    return a.advised, a.held or 0.0, a.kind


def advice_of(opportunities: Iterable[rec.DecOpportunity], offers: Iterable[rec.DecOffer], locks: Sequence[dt.datetime]) -> list[Advice]:
    """The moves the rows advise (rules advised_bid_needs_net to one_move_per_cut_player_window), ascending by cut, player and window."""
    found = []
    for o in opportunities:
        end = _end_of(o.close_at)
        if end is not None and o.bid is not None and net_advised(o) > 0 and (o.placed is None or o.bid > o.placed):
            found.append(Advice(o.cut, BID if o.placed is None else RAISE, o.player, o.bid, o.placed, end))
    for f in offers:
        at = snapshot_stamp(f.cut)
        lock = None if at is None else _first_lock(at + MINUTE, locks)
        if f.verdict == SELL and lock is not None:
            found.append(Advice(f.cut, SELL, f.player, f.offer, None, stamp(lock)))
    return _one_per_key(found)


def _listing(a: Advice, seen: Observed) -> rec.Conduct | None:
    result = max((r for r in seen.results if (r.player, r.closed) == (a.player, a.window_end)),
                 key=lambda r: (r.by_me is True, r.won or 0.0), default=None)
    if result is None:
        return None
    seen_until = seen.last_seen.get((a.player, a.window_end))
    if result.by_me is True:
        return rec.Conduct(a.cut, a.kind, a.player, a.advised, a.held, a.window_end, ACCEPTED, result.closed, result.won, seen_until, True)
    bids = [c for c in seen.changes if c.player == a.player and _end_of(c.close) == a.window_end and c.observed_at > a.cut
            and c.now is not None and (a.held is None or c.now > a.held)]
    if bids:
        newest = max(bids, key=lambda c: (c.observed_at, c.now or 0.0))
        return rec.Conduct(a.cut, a.kind, a.player, a.advised, a.held, a.window_end, PLACED, min(c.observed_at for c in bids), newest.now, seen_until, True)
    return rec.Conduct(a.cut, a.kind, a.player, a.advised, a.held, a.window_end, NONE, None, None, seen_until, _near(seen_until, a.window_end))


def _near(seen: str | None, end: str) -> bool:
    last, close = snapshot_stamp(seen or ""), snapshot_stamp(end)
    return last is not None and close is not None and (close - last).total_seconds() <= WINDOW_SECONDS


def observed(world: state.World, identity: current.Identity, league: League, sales: Sequence[Sale]) -> Observed:
    """The Observed of the world: its bid changes, the stamp each listing was last seen at (af.End.observed_at, keyed by player and utc close), the auction
    results, `sales` and the feed's newest stamp."""
    last = {(identity.app[e.player_id], utc_stamp(e.at) or ""): e.observed_at for e in state.fact(world, af.MARKET_ENDS).values() if e.player_id in identity.app}
    return Observed(af.bid_changes(world, identity), last, af.auction_results(world, identity, league), sales, state.fact(world, af.FEED_SEEN).at)


FOLDS = (af.MARKET_ENDS, af.BUYS, af.FEED_SEEN, af.USER_IDS, af.BID_CHANGES)


def _sale(a: Advice, seen: Observed) -> rec.Conduct | None:
    lock, at = snapshot_stamp(a.window_end), snapshot_stamp(a.cut)
    feed = snapshot_stamp(seen.feed)
    if lock is None or at is None or feed is None or feed < lock + FEED_WAIT:
        return None
    made = min((s for s in seen.sales if s.player == a.player and at + MINUTE <= s.at <= lock), key=lambda s: (s.at, s.amount), default=None)
    if made is None:
        return rec.Conduct(a.cut, a.kind, a.player, a.advised, None, a.window_end, NONE, None, None, seen.feed, True)
    return rec.Conduct(a.cut, a.kind, a.player, a.advised, None, a.window_end, ACCEPTED, stamp(made.at), made.amount, seen.feed, True)


def conduct_of(advice: Iterable[Advice], seen: Observed, known: Collection[tuple[str, str, str]]) -> list[rec.Conduct]:
    """The Conduct of each move of advice whose window is closed and whose (cut, player, window_end) is not in known (rules
    closed_window_only to none_is_covered_where_looked), ascending by that key."""
    out = []
    for a in _one_per_key(advice):
        if (a.cut, a.player, a.window_end) in known:
            continue
        got = _sale(a, seen) if a.kind == SELL else _listing(a, seen)
        if got is not None:
            out.append(got)
    return sorted(out, key=lambda c: (c.cut, c.player, c.window_end))


def _selftest() -> None:
    import random

    close = "2026-12-01T2024Z"
    raw = "2026-12-01T21:24:00+01:00"
    lock = dt.datetime(2026, 12, 4, 17, 0, tzinfo=dt.timezone.utc)

    def opp(cut: str, player: str, bid: float | None, net: float | None, placed: float | None = None, at: str | None = "2026-12-01T20:24Z") -> rec.DecOpportunity:
        return rec.DecOpportunity(cut, player, "MED", "market", 1.0, at, 16, None, 1.0, None, None, None, bid, 0.5, placed, net)

    def offer(cut: str, player: str, amount: float, verdict: str | None) -> rec.DecOffer:
        return rec.DecOffer(cut, player, "o1", "2026-12-01T09:00:00Z", amount, 1.0, None, None, 5, None, None, True, "", "", None, verdict)

    def result(player: str, by_me: bool | None, won: float | None, at: str = close) -> AuctionResult:
        return AuctionResult(player, raw, at, 1.0, "marketPlayerLeague", won, by_me, 1.0)

    def change(player: str, at: str, now: float | None, bid_id: str = "b1") -> BidChange:
        return BidChange(bid_id, player, raw, at, None, now)

    def sale(player: str, hh: int, amount: float) -> Sale:
        return Sale(player, dt.datetime(2026, 12, 2, hh, 30, tzinfo=dt.timezone.utc), amount)

    def seen(**kw: object) -> Observed:
        base: dict[str, object] = {"changes": [], "last_seen": {}, "results": [], "sales": [], "feed": "2026-12-05T0000Z"}
        return Observed(**(base | kw))  # type: ignore[arg-type]

    cut = "2026-12-01T1000Z"
    rows = [opp(cut, "a", 5.0, 1.0), opp(cut, "b", 5.0, 1.0, placed=4.0), opp(cut, "c", 5.0, 0.0), opp(cut, "d", 5.0, None), opp(cut, "e", 5.0, 1.0, placed=5.0),
            opp(cut, "f", None, 1.0), opp(cut, "g", 5.0, 1.0, at=None), opp(cut, "a", 6.0, 1.0)]
    offers = [offer(cut, "s", 9.0, "sell"), offer(cut, "t", 9.0, "hold"), offer(cut, "u", 9.0, None), offer(cut, "v", 9.0, "sell")]
    locks = [dt.datetime(2026, 12, 1, 9, 0, tzinfo=dt.timezone.utc), lock]
    got = advice_of(rows, offers, locks)
    assert [(a.player, a.kind, a.advised, a.held, a.window_end) for a in got] == [
        ("a", BID, 6.0, None, close), ("b", RAISE, 5.0, 4.0, close), ("s", SELL, 9.0, None, "2026-12-04T1700Z"), ("v", SELL, 9.0, None, "2026-12-04T1700Z")], \
        "only a stated bid with a net above 0, a raise above the held bid and a sell verdict are advice; one per cut, player and window, the highest amount"
    for _ in range(20):
        shuffled = random.sample(rows, len(rows))
        assert advice_of(shuffled, random.sample(offers, len(offers)), locks) == got, "advice is the same in any order of the rows"
    assert advice_of([], [offer(cut, "s", 9.0, "sell")], [locks[0]]) == [], "a sell with no lock after the cut is no advice"

    moves = advice_of([opp(cut, p, 5.0, 1.0) for p in "wxyz"] + [opp(cut, "r", 5.0, 1.0, placed=4.0), opp(cut, "q", 5.0, 1.0, placed=4.0), opp(cut, "pend", 5.0, 1.0)],
                      [offer(cut, "s", 9.0, "sell"), offer(cut, "t", 9.0, "sell"), offer(cut, "late", 9.0, "sell")], locks)
    world = seen(
        results=[result("w", True, 5.0), result("x", False, 6.0), result("y", None, None), result("z", False, 3.0), result("r", False, 3.0), result("q", False, 3.0)],
        changes=[change("x", "2026-12-01T1100Z", 4.5, "b2"), change("x", "2026-12-01T1500Z", 5.5, "b2"), change("y", "2026-12-01T0900Z", 5.0, "b3"),
                 change("r", "2026-12-01T1100Z", 4.0, "b4"), change("q", "2026-12-01T1100Z", 4.5, "b5")],
        last_seen={("y", close): "2026-12-01T2019Z", ("z", close): "2026-12-01T1200Z"},
        sales=[sale("s", 12, 8.0), sale("s", 11, 9.5), sale("t", 12, 8.0)] + [Sale("t", dt.datetime(2026, 12, 4, 17, 1, tzinfo=dt.timezone.utc), 8.0),
                                                                         Sale("late", dt.datetime(2026, 12, 1, 10, 0, 30, tzinfo=dt.timezone.utc), 8.0)])
    out = conduct_of(moves, world, set())
    by = {c.player: c for c in out}
    assert "pend" not in by, "a listing with no result is pending: nothing is written"
    assert (by["w"].outcome, by["w"].amount, by["w"].at, by["w"].covered) == (ACCEPTED, 5.0, close, True), "a win is accepted at its close for its price"
    assert (by["x"].outcome, by["x"].at, by["x"].amount) == (PLACED, "2026-12-01T1100Z", 5.5), "placed: first seen, last amount"
    assert (by["y"].outcome, by["y"].covered, by["y"].seen_until) == (NONE, True, "2026-12-01T2019Z"), "a bid seen before the cut is not after it; a listing last seen at the close covers a none"
    assert (by["z"].outcome, by["z"].covered, by["z"].seen_until) == (NONE, False, "2026-12-01T1200Z"), "a none far from the last sight of the listing is unobserved"
    assert by["r"].outcome == NONE and by["q"].outcome == PLACED and by["q"].amount == 4.5, "a raise needs a bid above the one held"
    assert (by["s"].outcome, by["s"].at, by["s"].amount) == (ACCEPTED, "2026-12-02T1130Z", 9.5), "the earliest sale inside the window"
    assert by["t"].outcome == ACCEPTED and by["t"].amount == 8.0
    assert "late" not in {c.player for c in out if c.kind == SELL and c.outcome == ACCEPTED} and by["late"].outcome == NONE, "a sale before the cut's next minute is not the advice's"
    assert conduct_of(moves, world._replace(feed="2026-12-04T1700Z"), set()) == [c for c in out if c.kind != SELL], "a sale is pending until the feed is seen past the lock"
    assert len({(c.cut, c.player, c.window_end) for c in out}) == len(out), "one outcome per advised move"
    for _ in range(20):
        mixed = Observed(random.sample(list(world.changes), len(world.changes)), dict(random.sample(list(world.last_seen.items()), len(world.last_seen))),
                         random.sample(list(world.results), len(world.results)), random.sample(list(world.sales), len(world.sales)), world.feed)
        assert conduct_of(random.sample(moves, len(moves)), mixed, set()) == out, "the join is the same in any order of the advice and the observations"
    keys = {(c.cut, c.player, c.window_end) for c in out}
    assert conduct_of(moves, world, keys) == [], "a move already written is not written again"
    assert conduct_of(moves, world, {next(iter(keys))}) == [c for c in out if (c.cut, c.player, c.window_end) != next(iter(keys))]
    for c in out:
        assert rec.decode("conduct", 1, rec.encode(c).encode()) == c, "a Conduct round-trips"
    assert conduct_of([], world, set()) == []
    print("conduct.py selftest OK (%d moves)" % len(out))


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
