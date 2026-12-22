"""What it takes to win an auction, learned from every closed listing of a free player: what the others paid over the lowest bid the game takes, mostly 0, for nobody. The bids the page shows on him, how
his value has been moving and how dear he is say how likely another buys him; each player on sale is judged by the listings most like him in that."""
from collections.abc import Callable
from typing import Any, NamedTuple
import datetime as dt
import numpy as np
from . import data

class Listing(NamedTuple):
    """A free player on sale until `end`: the bids of others shown, and once closed the price another paid over the lowest bid, 0 if none did, None while open."""
    player: str
    end: str
    shown: float
    over: float | None

def closed(market: dict[str, Any], activity: dict[str, Any], now: str) -> list[Listing]:
    """Every listing of a free player, those open at the stamp `now`, when the activity was last read, with the bids last shown and those closed by then with the bids shown as long before their end as
    the last look at the market is before the next one. A player we won with no other bid shown is one nobody else bought."""
    time, looks = dt.datetime.fromisoformat, dict[str, list[dict[str, Any]]]()
    buys = [(p, time(at), float(a)) for k, p, at, a in zip(activity["kind"], activity["player_id"], activity["at"], activity["amount"]) if k == "buy"]
    for r in (dict(zip(market, x)) for x in zip(*market.values())):
        if r["seller"] == "marketPlayerLeague" and r["sale_price"] > 0:
            looks.setdefault(r["market_id"], []).append(r)
    soon, late, until = dt.timedelta(minutes=-10), dt.timedelta(hours=1), dt.datetime.strptime(now + "+0000", "%Y-%m-%dT%H%MZ%z")
    look = max(until, dt.datetime.strptime(max(market["observed_at"]) + "+0000", "%Y-%m-%dT%H%MZ%z"))
    left = min((end - look for h in looks.values() for end in [time(h[-1]["expires_at"])] if end >= until), default=dt.timedelta())
    def listing(h: list[dict[str, Any]]) -> Listing:
        last, end = h[-1], time(h[-1]["expires_at"])
        when = (end - left).astimezone(dt.UTC).strftime("%Y-%m-%dT%H%MZ") if end < until else data.OPEN
        shown, at_last = (float(r["bids"] - (r["bid_money"] > 0)) for r in (([r for r in h if r["observed_at"] <= when] or h[:1])[-1], last))
        paid = next((a for p, t, a in buys if p == last["player_id"] and soon <= t - end <= late), 0.0)
        over = 0.0 if paid == last["bid_money"] and at_last <= 0 else paid / min(last["sale_price"], last["market_value"])
        return Listing(last["player_id"], last["expires_at"], shown, over if end < until else None)
    return [listing(h) for h in looks.values()]

def rivals(listings: list[Listing], trend: Callable[[str, str], Any]) -> Callable[[str, str], tuple[Any, Any]]:
    """(player_id, day) -> what others would pay for him then: the prices over the lowest bid of the `closed` listings, each with its weight. One line through the bids shown and `trend` (a player's row
    of value features on a day, None when not known) says how likely each listing was to be bought by another; the weight falls with how far that was from his, by a normal kernel as wide as Scott's
    rule says; all weigh the same when his is not known."""
    known = [(np.append(x, m.shown), m.over) for m in listings if m.over is not None for x in [trend(m.player, m.end[:10])] if x is not None]
    X, over, shown = np.array([x for x, _ in known]), np.array([o for _, o in known]), {m.player: m.shown for m in listings if m.over is None}
    line = np.linalg.lstsq(X, over > 0, rcond=None)[0]
    likely, size = X @ line, (X @ line).std() * len(X) ** -0.2 + 1e-9
    def of(p: str, day: str) -> tuple[Any, Any]:
        x = trend(p, day)
        far = ((likely - np.append(x, shown.get(p, 0.0)) @ line) / size) ** 2 / 2 if x is not None else np.zeros(len(X))
        w = np.exp(far.min() - far)
        return over, w / w.sum()
    return of

def chance(r: tuple[Any, Any], bid: float) -> float:
    """The chance that `bid` over the lowest wins, as others would pay no more."""
    return float(r[1][r[0] <= bid].sum())

def best_bid(r: tuple[Any, Any], gain: Callable[[float], float]) -> tuple[float, float]:
    """(bid over the lowest, the chance it wins as others would pay no more) that maximises win chance times `gain(bid over the lowest)`; a candidate whose gain is never positive gets the lowest bid that wins as often as not."""
    bids = [(q, chance(r, q)) for q in np.unique(np.maximum(1.0, r[0])).tolist()]
    best = max(bids, key=lambda b: b[1] * gain(b[0]))
    return best if gain(best[0]) > 0 else next(b for b in bids if b[1] >= 0.5)
