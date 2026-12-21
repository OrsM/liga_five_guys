"""What an auction really costs: the price that cleared each closed listing of a free player, over its asking price, learned from every buy the activity feed shows within seconds of a
listing's end. `premiums` is the sample, one (log asking price, clearing over asking) per closed auction; `recent(sample)` keeps the latest ones, which beat the auctions closest in price at predicting the next; `win_chance(premium, bid_over_ask)` is the share of those a bid that high would have won (a bid at or above the clearing price wins)."""
from collections.abc import Callable
from typing import Any
import datetime as dt
import numpy as np

def _t(s: str) -> float:
    return dt.datetime.fromisoformat(s).timestamp()

def premiums(market: dict[str, Any], activity: dict[str, Any], seller: str = "marketPlayerLeague") -> Any:
    """Clearing price / asking price of every closed free-player listing that has a buy at its end, from the market and activity tables (column dicts)."""
    buys: dict[str, list[tuple[float, float]]] = {}
    for k, p, at, a in zip(activity["kind"], activity["player_id"], activity["at"], activity["amount"]):
        if k == "buy":
            buys.setdefault(p, []).append((_t(at), float(a)))
    seen = {}
    for m, p, s, ask, end in zip(market["market_id"], market["player_id"], market["seller"], market["sale_price"], market["expires_at"]):
        if s == seller and ask > 0:
            seen[m] = (p, ask, _t(end))
    out = []
    for p, ask, end in seen.values():
        hit = [a for t, a in buys.get(p, []) if -600 <= t - end <= 3600]
        if hit:
            out.append((np.log(ask), hit[0] / ask))
    return np.array(out).reshape(-1, 2)

def recent(sample: Any, k: int = 60) -> Any:
    """The clearing-over-asking premiums of the last `k` closed auctions: competition for free players drifts, and the latest ones predicted the next best out of sample."""
    return sample[-k:, 1]

def win_chance(premium: Any, over: float) -> float:
    return float((premium <= over).mean()) if len(premium) else 1.0

def best_bid(premium: Any, gain: Callable[[float], float]) -> tuple[float, float]:
    """(bid over asking, its win chance) that maximises win chance times `gain(bid over asking)`, over the premiums seen; a candidate whose gain is never positive gets the median."""
    grid = np.unique(np.quantile(premium, np.linspace(0.05, 0.95, 19))) if len(premium) else np.array([1.0])
    worth = [win_chance(premium, q) * gain(q) for q in grid]
    j = int(np.argmax(worth))
    return (float(grid[j]), win_chance(premium, grid[j])) if worth[j] > 0 else (float(np.median(premium)) if len(premium) else 1.0, 0.0)
