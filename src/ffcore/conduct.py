"""What the owner did about the moves the board advised (ingest): advice_of reads the advised moves out of the records the
board kept, conduct_of joins them to what was observed. A fact, no estimate, no decision reads it.
Named rules, each tested:
  advised_bid_needs_net: a bid or raise is advised only when its row states a bid and a net above 0 (net_advised, the
    predicate the capture reads); a bid at or below the bid already held is no move; the kind is raise when a bid is held,
    else bid; the window ends at the close of the listing.
  advised_sell_is_the_sell_verdict: a sale is advised by a dec_offer row whose verdict is sell, at its offer, its net the
    season Delta; its window ends at the first lock strictly after the cut plus a minute (season_facts.lock_after); none
    when no lock follows.
  one_move_per_cut_kind_player_window: advice is keyed (cut, kind, player, window_end); rows alike in the key keep the highest
    advised amount (then the highest held bid, then net), so the result is the same in any order of the rows. A move
    (kind, player, window_end) advised at several cuts has first_cut and n_cuts on every row.
  closed_window_only: a move is joined only once its window is closed and observed: a bid or raise when the listing has an
    AuctionResult of the league's own listing (as auction_looks has), a sale when the feed was seen WINDOW_SECONDS past
    the end of its late window (LATE_DAYS after the lock); any other writes nothing, and a key already held (known)
    writes nothing, so a row's content never depends on when it is written.
  bid_is_seen_in_the_window: a bid or raise is placed when a BidChange of the listing (auction_facts.listing_key) observed
    after the cut and not after the close states a bid, for a raise one above the held bid; at is the first stamp so
    seen, lo the later of the cut and the last look before it, amount the last bid seen (latest stamp, then the highest);
    a bid withdrawn later is still placed.
  win_is_accepted: a listing whose result is a win by me is accepted at its close for the price paid when no bid was held or
    the price is above the held bid; a raise won at the held price is no conduct: it falls to placed or none.
  sale_is_inside_the_window: a sale of mine of the player whose minute stamp is after the cut's and not after the lock's
    (a sale at the lock minute counts, as rules.in_force) is accepted (the earliest, at its minute, for its price); a
    sale in the following LATE_DAYS is late; any other is not this advice's.
  none_is_covered_where_looked: placed, accepted and late are covered; a none is covered when the listing was last seen within
    WINDOW_SECONDS of its close, a sale's none always (the feed was read past the late window); seen_until is the last
    look not after the close, a sale's the end of the late window plus the feed wait.
Contract: conduct_of(advice, observed, known) gives one Conduct per advised move whose window is closed and not in known, at most
one outcome each, the same in any order of the advice and of every observation, and none for a move already written."""
from __future__ import annotations

import datetime as dt
import sys
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import NamedTuple

from ffcore import auction_facts as af
from ffcore import current, state
from ffcore import records as rec
from ffcore.auction_facts import WINDOW_SECONDS, AuctionResult, BidChange, listing_key
from ffcore.ledger import League
from ffcore.parse import snapshot_stamp, stamp
from ffcore.season_facts import lock_after, utc_stamp

__all__ = ["ACCEPTED", "BID", "FOLDS", "LATE", "LATE_DAYS", "NONE", "PLACED", "RAISE", "SELL", "Advice", "Observed", "Sale", "advice_of", "conduct_of", "key", "net_advised",
           "observed"]

BID, RAISE, SELL = "bid", "raise", "sell"
NONE, PLACED, ACCEPTED, LATE = "none", "placed", "accepted", "late"
MINUTE = dt.timedelta(minutes=1)
FEED_WAIT = dt.timedelta(seconds=WINDOW_SECONDS)
LATE_DAYS = 3
Key = tuple[str, str, str, str]


class Advice(NamedTuple):
    """One advised move at a cut: its kind, the player, the amount advised, my bid held at the cut (a raise), the points the board gave it (`net`), the stamp its
    window ends and the first cut and the number of cuts it was advised at."""
    cut: str
    kind: str
    player: str
    advised: float
    held: float | None
    net: float | None
    window_end: str
    first_cut: str
    n_cuts: int


class Sale(NamedTuple):
    """A sale of mine: the player, when (with its offset) and the price."""
    player: str
    at: dt.datetime
    amount: float


class Observed(NamedTuple):
    """What was observed by the run's moment: my bid changes, the ascending stamps each listing (auction_facts.listing_key) was looked at, the results of the
    auctions, my sales and the stamp of the newest feed row seen."""
    changes: Sequence[BidChange]
    looks: Mapping[tuple[str, str | None], tuple[str, ...]]
    results: Sequence[AuctionResult]
    sales: Sequence[Sale]
    feed: str


def key(x: Advice | rec.Conduct) -> Key:
    """The identity of a move at a cut: (cut, kind, player, window_end)."""
    return x.cut, x.kind, x.player, x.window_end


def net_advised(o: rec.DecOpportunity) -> float:
    """The funded net of the bid the row advises: its net when it states a bid and a net, else 0."""
    return o.net if o.bid is not None and o.net is not None else 0.0


def _rank(a: Advice) -> tuple[float, float, float]:
    return a.advised, a.held or 0.0, a.net or 0.0


def _one_per_key(advice: Iterable[Advice]) -> list[Advice]:
    found: dict[Key, Advice] = {}
    for a in advice:
        if key(a) not in found or _rank(a) > _rank(found[key(a)]):
            found[key(a)] = a
    return [found[k] for k in sorted(found)]


def advice_of(opportunities: Iterable[rec.DecOpportunity], offers: Iterable[rec.DecOffer], locks: Sequence[dt.datetime]) -> list[Advice]:
    """The moves the rows advise (rules advised_bid_needs_net to one_move_per_cut_kind_player_window), ascending by key."""
    found = []
    for o in opportunities:
        end = utc_stamp(o.close_at)
        if end is not None and o.bid is not None and net_advised(o) > 0 and (o.placed is None or o.bid > o.placed):
            found.append(Advice(o.cut, BID if o.placed is None else RAISE, o.player, o.bid, o.placed, o.net, end, o.cut, 1))
    for f in offers:
        at = snapshot_stamp(f.cut)
        lock = None if at is None else lock_after(at + MINUTE, locks)
        if f.verdict == SELL and lock is not None:
            found.append(Advice(f.cut, SELL, f.player, f.offer, None, f.delta_season, stamp(lock), f.cut, 1))
    kept = _one_per_key(found)
    cuts: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    for a in kept:
        cuts[(a.kind, a.player, a.window_end)].append(a.cut)
    return [a._replace(first_cut=min(cuts[(a.kind, a.player, a.window_end)]), n_cuts=len(cuts[(a.kind, a.player, a.window_end)])) for a in kept]


def _row(a: Advice, outcome: str, lo: str | None, at: str | None, amount: float | None, seen_until: str | None, covered: bool) -> rec.Conduct:
    return rec.Conduct(a.cut, a.kind, a.player, a.advised, a.held, a.net, a.window_end, a.first_cut, a.n_cuts, outcome, lo, at, amount, seen_until, covered)


def _near(seen: str | None, end: str) -> bool:
    last, close = snapshot_stamp(seen or ""), snapshot_stamp(end)
    return last is not None and close is not None and (close - last).total_seconds() <= WINDOW_SECONDS


def _listing(a: Advice, seen: Observed) -> rec.Conduct | None:
    result = max((r for r in seen.results if r.seller == af.LEAGUE_SELLER and listing_key(r.player, r.close) == (a.player, a.window_end)),
                 key=lambda r: (r.by_me is True, r.won or 0.0), default=None)
    if result is None:
        return None
    looks = [x for x in seen.looks.get((a.player, a.window_end), ()) if x <= a.window_end]
    seen_until = looks[-1] if looks else None
    if result.by_me is True and (a.held is None or (result.won or 0.0) > a.held):
        return _row(a, ACCEPTED, None, result.closed, result.won, seen_until, True)
    bids = [c for c in seen.changes if c.player == a.player and utc_stamp(c.close) == a.window_end and a.cut < c.observed_at <= a.window_end
            and c.now is not None and (a.held is None or c.now > a.held)]
    if bids:
        first = min(c.observed_at for c in bids)
        newest = max(bids, key=lambda c: (c.observed_at, c.now or 0.0))
        return _row(a, PLACED, max([a.cut, *(x for x in looks if x < first)]), first, newest.now, seen_until, True)
    return _row(a, NONE, None, None, None, seen_until, _near(seen_until, a.window_end))


def _sale(a: Advice, seen: Observed) -> rec.Conduct | None:
    lock = snapshot_stamp(a.window_end)
    if lock is None:
        return None
    last = lock + dt.timedelta(days=LATE_DAYS)
    done = stamp(last + FEED_WAIT)
    feed = snapshot_stamp(seen.feed)
    if feed is None or feed < last + FEED_WAIT:
        return None
    mine = sorted((s for s in seen.sales if s.player == a.player), key=lambda s: (s.at, s.amount))
    for outcome, first, final in ((ACCEPTED, a.cut, a.window_end), (LATE, a.window_end, stamp(last))):
        made = next((s for s in mine if first < stamp(s.at) <= final), None)
        if made is not None:
            return _row(a, outcome, None, stamp(made.at), made.amount, done, True)
    return _row(a, NONE, None, None, None, done, True)


def observed(world: state.World, identity: current.Identity, league: League, sales: Sequence[Sale]) -> Observed:
    """The Observed of the world: its bid changes, the stamps each league listing was looked at, the auction results, `sales` and the feed's newest stamp."""
    looks: dict[tuple[str, str | None], list[str]] = defaultdict(list)
    for row in state.fact(world, af.LOOKS):
        if row.player_id in identity.app:
            looks[listing_key(identity.app[row.player_id], row.expires_at)].append(row.observed_at)
    return Observed(af.bid_changes(world, identity), {k: tuple(sorted(set(v))) for k, v in looks.items()}, af.auction_results(world, identity, league), sales,
                    state.fact(world, af.FEED_SEEN).at)


FOLDS = (af.MARKET_ENDS, af.BUYS, af.FEED_SEEN, af.USER_IDS, af.BID_CHANGES, af.LOOKS)


def conduct_of(advice: Iterable[Advice], seen: Observed, known: Collection[Key]) -> list[rec.Conduct]:
    """The Conduct of each move of advice whose window is closed and whose key is not in known (rules closed_window_only to
    none_is_covered_where_looked), ascending by key."""
    out = []
    for a in _one_per_key(advice):
        if key(a) in known:
            continue
        got = _sale(a, seen) if a.kind == SELL else _listing(a, seen)
        if got is not None:
            out.append(got)
    return sorted(out, key=key)


def _selftest() -> None:
    import random

    close = "2026-12-01T2024Z"
    raw = "2026-12-01T21:24:00+01:00"
    lock = dt.datetime(2026, 12, 4, 17, 0, tzinfo=dt.timezone.utc)
    cut = "2026-12-01T1000Z"

    def opp(c: str, player: str, bid: float | None, net: float | None, placed: float | None = None, at: str | None = "2026-12-01T20:24Z") -> rec.DecOpportunity:
        return rec.DecOpportunity(c, player, "MED", "market", 1.0, at, 16, None, 1.0, None, None, None, bid, 0.5, placed, net)

    def offer(c: str, player: str, amount: float, verdict: str | None) -> rec.DecOffer:
        return rec.DecOffer(c, player, "o1", "2026-12-01T09:00:00Z", amount, 1.0, None, None, 5, None, -2.0, True, "", "", None, verdict)

    def result(player: str, by_me: bool | None, won: float | None, seller: str = af.LEAGUE_SELLER) -> AuctionResult:
        return AuctionResult(player, raw, close, 1.0, seller, won, by_me, 1.0)

    def change(player: str, at: str, now: float | None, bid_id: str = "b1") -> BidChange:
        return BidChange(bid_id, player, raw, at, None, now)

    def sale(player: str, day: int, hh: int, mm: int, amount: float) -> Sale:
        return Sale(player, dt.datetime(2026, 12, day, hh, mm, 30, tzinfo=dt.timezone.utc), amount)

    def seen(**kw: object) -> Observed:
        base: dict[str, object] = {"changes": [], "looks": {}, "results": [], "sales": [], "feed": "2026-12-09T0000Z"}
        return Observed(**(base | kw))  # type: ignore[arg-type]

    rows = [opp(cut, "a", 5.0, 1.0), opp(cut, "b", 5.0, 1.0, placed=4.0), opp(cut, "c", 5.0, 0.0), opp(cut, "d", 5.0, None), opp(cut, "e", 5.0, 1.0, placed=5.0),
            opp(cut, "f", None, 1.0), opp(cut, "g", 5.0, 1.0, at=None), opp(cut, "a", 6.0, 2.0), opp("2026-12-01T1100Z", "a", 6.0, 2.0)]
    offers = [offer(cut, "s", 9.0, "sell"), offer(cut, "t", 9.0, "hold"), offer(cut, "u", 9.0, None), offer(cut, "v", 9.0, "sell")]
    locks = [dt.datetime(2026, 12, 1, 9, 0, tzinfo=dt.timezone.utc), lock]
    got = advice_of(rows, offers, locks)
    assert [(a.cut[-5:], a.player, a.kind, a.advised, a.held, a.net, a.window_end, a.first_cut[-5:], a.n_cuts) for a in got] == [
        ("1000Z", "a", BID, 6.0, None, 2.0, close, "1000Z", 2), ("1000Z", "b", RAISE, 5.0, 4.0, 1.0, close, "1000Z", 1),
        ("1000Z", "s", SELL, 9.0, None, -2.0, "2026-12-04T1700Z", "1000Z", 1), ("1000Z", "v", SELL, 9.0, None, -2.0, "2026-12-04T1700Z", "1000Z", 1),
        ("1100Z", "a", BID, 6.0, None, 2.0, close, "1000Z", 2)], \
        "only a stated bid with a net above 0, a raise above the held bid and a sell verdict are advice; one per cut, kind, player and window; the move's cuts counted"
    for _ in range(20):
        assert advice_of(random.sample(rows, len(rows)), random.sample(offers, len(offers)), locks) == got, "advice is the same in any order of the rows"
    assert advice_of([], [offer(cut, "s", 9.0, "sell")], [locks[0]]) == [], "a sell with no lock after the cut is no advice"

    moves = advice_of([opp(cut, p, 5.0, 1.0) for p in "wxyz"] + [opp(cut, p, 5.0, 1.0, placed=4.0) for p in ("r", "q", "h", "m")] + [opp(cut, "pend", 5.0, 1.0)],
                      [offer(cut, p, 9.0, "sell") for p in ("s", "t", "early", "edge", "lateone", "nosale", "toolate", "after")], locks)
    world = seen(
        results=[result("w", True, 5.0), result("x", False, 6.0), result("y", None, None), result("z", False, 3.0), result("r", False, 3.0), result("q", False, 3.0),
                 result("h", True, 4.0), result("m", True, 4.5)],
        changes=[change("x", "2026-12-01T1100Z", 4.5, "b2"), change("x", "2026-12-01T1500Z", 5.5, "b2"), change("y", "2026-12-01T0900Z", 5.0, "b3"),
                 change("r", "2026-12-01T1100Z", 4.0, "b4"), change("q", "2026-12-01T1100Z", 4.5, "b5"), change("x", "2026-12-02T0000Z", 9.0, "b2")],
        looks={("x", close): ("2026-12-01T0900Z", "2026-12-01T1030Z", "2026-12-01T1200Z"), ("y", close): ("2026-12-01T2019Z",), ("z", close): ("2026-12-01T1200Z",)},
        sales=[sale("s", 2, 12, 30, 8.0), sale("s", 2, 11, 30, 9.5), sale("t", 2, 12, 30, 8.0), Sale("t", dt.datetime(2026, 12, 4, 17, 1, tzinfo=dt.timezone.utc), 7.0),
               Sale("early", dt.datetime(2026, 12, 1, 10, 0, 30, tzinfo=dt.timezone.utc), 8.0), Sale("edge", dt.datetime(2026, 12, 4, 17, 0, 30, tzinfo=dt.timezone.utc), 6.0),
               sale("lateone", 5, 12, 0, 4.0), sale("toolate", 9, 12, 0, 3.0), Sale("after", dt.datetime(2026, 12, 4, 17, 1, tzinfo=dt.timezone.utc), 2.0)])
    out = conduct_of(moves, world, set())
    by = {(c.player): c for c in out}
    assert "pend" not in by, "a listing with no result is pending: nothing is written"
    assert (by["w"].outcome, by["w"].amount, by["w"].at, by["w"].covered, by["w"].lo) == (ACCEPTED, 5.0, close, True, None), "a win is accepted at its close for its price"
    assert (by["x"].outcome, by["x"].lo, by["x"].at, by["x"].amount, by["x"].seen_until) == (PLACED, "2026-12-01T1030Z", "2026-12-01T1100Z", 5.5, "2026-12-01T1200Z"), \
        "placed: first seen, bounded below by the look before it, the last amount in the window, looks to the close"
    assert by["y"].outcome == NONE and by["y"].covered and by["y"].seen_until == "2026-12-01T2019Z", "a bid seen before the cut is not after it; a listing last seen at the close covers a none"
    assert (by["z"].outcome, by["z"].covered) == (NONE, False), "a none far from the last sight of the listing is unobserved"
    assert by["r"].outcome == NONE and by["q"].outcome == PLACED and by["q"].amount == 4.5, "a raise needs a bid above the one held"
    assert by["h"].outcome == NONE and by["m"].outcome == ACCEPTED and by["m"].amount == 4.5, "a raise won at the held price is not accepted; above it is"
    assert conduct_of(moves, world._replace(results=[result("w", True, 5.0, "marketPlayerTeam")]), set()) == [c for c in conduct_of(moves, world._replace(results=[]), set())], \
        "a manager's listing is no league result"
    assert (by["s"].outcome, by["s"].at, by["s"].amount) == (ACCEPTED, "2026-12-02T1130Z", 9.5), "the earliest sale inside the window"
    assert by["t"].outcome == ACCEPTED and by["t"].amount == 8.0, "a sale inside is accepted though another follows"
    assert by["early"].outcome == NONE, "a sale in the cut's minute is not the advice's"
    assert (by["edge"].outcome, by["edge"].amount) == (ACCEPTED, 6.0), "a sale at the lock minute counts, as rules.in_force"
    assert (by["after"].outcome, by["after"].at) == (LATE, "2026-12-04T1701Z"), "a sale the minute after the lock is late"
    assert by["lateone"].outcome == LATE and by["toolate"].outcome == NONE and by["nosale"].outcome == NONE, "late stops LATE_DAYS after the lock"
    assert by["s"].seen_until == by["nosale"].seen_until == "2026-12-07T1710Z", "a sale's seen_until does not depend on the feed's newest stamp"
    assert conduct_of(moves, world._replace(feed="2026-12-09T1500Z"), set()) == out, "a row's content is the same however late it is written"
    assert [c for c in conduct_of(moves, world._replace(feed="2026-12-07T1700Z"), set()) if c.kind == SELL] == [], "a sale is pending until the feed is seen past the late window"
    assert len({key(c) for c in out}) == len(out), "one outcome per advised move"
    for _ in range(20):
        mixed = Observed(random.sample(list(world.changes), len(world.changes)), dict(random.sample(list(world.looks.items()), len(world.looks))),
                         random.sample(list(world.results), len(world.results)), random.sample(list(world.sales), len(world.sales)), world.feed)
        assert conduct_of(random.sample(moves, len(moves)), mixed, set()) == out, "the join is the same in any order of the advice and the observations"
    keys = {key(c) for c in out}
    assert conduct_of(moves, world, keys) == [], "a move already written is not written again"
    assert conduct_of(moves, world, {next(iter(keys))}) == [c for c in out if key(c) != next(iter(keys))]
    twice = conduct_of([*moves, next(m for m in moves if m.player == "w")._replace(kind=RAISE, held=1.0)], world, set())
    assert len(twice) == len(out) + 1, "kind is part of the key"
    for c in out:
        assert rec.decode("conduct", 1, rec.encode(c).encode()) == c, "a Conduct round-trips"
    assert conduct_of([], world, set()) == []
    print("conduct.py selftest OK (%d moves)" % len(out))


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
