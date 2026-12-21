"""What an auction really costs: the price that cleared each closed listing of a free player, over its asking price, learned from every buy the activity feed shows within seconds of a
listing's end. `premiums` is the sample, one per closed auction; `win_chance(premium, bid_over_ask)` is the share of those a bid that high would have won (a bid at or above the clearing price wins)."""
from collections.abc import Callable
from typing import Any
import datetime as dt
import numpy as np

def _t(s: str) -> float:
    return dt.datetime.fromisoformat(s).timestamp()

def premiums(market: dict[str, Any], activity: dict[str, Any], latest: int = 60) -> Any:
    """Clearing price / asking price of the `latest` closed free-player listings that had a buy at their end, from the market and activity tables: competition for free players drifts, and the latest
    auctions predicted the next best out of sample."""
    buys: dict[str, list[tuple[float, float]]] = {}
    for k, p, at, a in zip(activity["kind"], activity["player_id"], activity["at"], activity["amount"]):
        if k == "buy":
            buys.setdefault(p, []).append((_t(at), float(a)))
    seen = {}
    for m, p, s, ask, end in zip(market["market_id"], market["player_id"], market["seller"], market["sale_price"], market["expires_at"]):
        if s == "marketPlayerLeague" and ask > 0:
            seen[m] = (p, ask, _t(end))
    hits = [(ask, [a for t, a in buys.get(p, []) if -600 <= t - end <= 3600]) for p, ask, end in seen.values()]
    return np.array([h[0] / ask for ask, h in hits if h])[-latest:]

def win_chance(premium: Any, over: float) -> float:
    return float((premium <= over).mean()) if len(premium) else 1.0

def best_bid(premium: Any, gain: Callable[[float], float]) -> tuple[float, float]:
    """(bid over asking, its win chance) that maximises win chance times `gain(bid over asking)`, over the premiums seen; a candidate whose gain is never positive gets the median."""
    grid = np.unique(np.quantile(premium, np.linspace(0.05, 0.95, 19))) if len(premium) else np.array([1.0])
    worth = [win_chance(premium, q) * gain(q) for q in grid]
    q = float(grid[int(np.argmax(worth))]) if max(worth) > 0 else float(np.median(premium)) if len(premium) else 1.0
    return q, win_chance(premium, q)
