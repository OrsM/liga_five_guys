"""What it takes to win an auction, learned from every listing of a free player that has closed: the price paid over the asking price, 0 when nobody bought him, which is most of them. Both follow how his
market value has been moving and how dear he is, so each player on sale is judged by the listings most like him."""
from collections.abc import Callable
from typing import Any
import datetime as dt
import numpy as np

Rivals = tuple[Any, Any]

def closed(market: dict[str, Any], activity: dict[str, Any], now: str) -> list[tuple[str, str, float]]:
    """[(player_id, end, price paid over the asking price, 0 if nobody bought him)], one per listing of a free player closed by the stamp `now`, when the activity was last read."""
    time, buys = dt.datetime.fromisoformat, dict[str, list[tuple[Any, float]]]()
    for k, p, at, a in zip(activity["kind"], activity["player_id"], activity["at"], activity["amount"]):
        if k == "buy":
            buys.setdefault(p, []).append((time(at), float(a)))
    seen = {m: (p, end, ask) for m, p, s, ask, end in zip(market["market_id"], market["player_id"], market["seller"], market["sale_price"], market["expires_at"]) if s == "marketPlayerLeague" and ask > 0}
    soon, late, until = dt.timedelta(minutes=-10), dt.timedelta(hours=1), dt.datetime.strptime(now + "+0000", "%Y-%m-%dT%H%MZ%z")
    return [(p, end, next((a / ask for t, a in buys.get(p, []) if soon <= t - time(end) <= late), 0.0)) for p, end, ask in seen.values() if time(end) < until]

def rivals(listings: list[tuple[str, str, float]], trend: Callable[[str, str], Any]) -> Callable[[str, str], Rivals]:
    """(player_id, day) -> what others would pay for him then: the prices over asking of the `closed` listings, each with its weight, which falls with how far its `trend` (a player's row of value features
    on a day, None when not known) was from his, by a normal kernel as wide as Scott's rule says; all weigh the same when his is not known."""
    known = [(x, over) for p, end, over in listings for x in [trend(p, end[:10])] if x is not None]
    X, over = np.array([x for x, _ in known]), np.array([o for _, o in known])
    size = X.std(0) * len(X) ** (-1 / (X.shape[1] + 4)) + 1e-9
    def of(p: str, day: str) -> Rivals:
        x = trend(p, day)
        far = ((X - x) ** 2 / size ** 2).sum(1) / 2 if x is not None else np.zeros(len(X))
        w = np.exp(far.min() - far)
        return over, w / w.sum()
    return of

def win_chance(r: Rivals, over: float) -> float:
    """The chance that a bid of `over` times the asking price wins: others would pay no more."""
    return float(r[1][r[0] <= over].sum())

def best_bid(r: Rivals, gain: Callable[[float], float]) -> tuple[float, float]:
    """(bid over asking, its win chance) that maximises win chance times `gain(bid over asking)`; a candidate whose gain is never positive gets the lowest bid that wins as often as not."""
    bids = [(q, win_chance(r, q)) for q in np.unique(np.maximum(1.0, r[0])).tolist()]
    best = max(bids, key=lambda b: b[1] * gain(b[0]))
    return best if gain(best[0]) > 0 else next(b for b in bids if b[1] >= 0.5)
