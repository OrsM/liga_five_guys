"""What it takes to win an auction, learned from every closed listing of a free player: what the others paid over the lowest bid the game takes, mostly 0, for nobody. The bids the page shows on him, how
his value has been moving and how dear he is say how likely another buys him; each player on sale is judged by the listings most like him in that."""
from collections.abc import Callable
from typing import Any
import numpy as np
from . import data, forecast, ids, state

class Auctions:
    """Every look at a free player on sale, and what was bought; `known` tells what they said by a minute."""
    def __init__(self, d: data.Log, apps: data.Axis) -> None:
        x, buys = state.free(d), d["api_activity"].take(np.flatnonzero(d["api_activity"]["kind"] == "buy"))
        self.reads, self.seen, self.player = np.array([data.minute(t) for t in data.fetches(d, "api_activity")]), d.minutes[x.held["observed_at"]], apps.of(x, "player_id")
        ends, at = np.unique(x.held["expires_at"], return_inverse=True)
        self.end, self.bids, self.own, self.least = np.array([data.minute(t) for t in x.of["expires_at"][ends]])[at], x["bids"] - (x["bid_money"] > 0), x["bid_money"], np.minimum(*(x[c] for c in state.LEAST))
        self.listing, moment = np.unique(x.held["market_id"], return_inverse=True)[1], np.array([data.minute(t) for t in buys["at"]])
        pairs, self.sale = np.unique(np.column_stack([self.player, self.end]), axis=0, return_inverse=True)
        found = (apps.of(buys, "player_id") == pairs[:, :1]) & (moment - pairs[:, 1:] >= -10) & (moment - pairs[:, 1:] <= 60)
        self.paid, self.told = (np.where(found.any(1), x[found.argmax(1)], none) for x, none in ((buys["amount"], 0.0), (d.minutes[buys.held["observed_at"]], np.inf)))

    def known(self, now: float) -> tuple[Any, Any, Any, Any]:
        """Every listing of a free player: his place among the app players, the minute the sale ends, the bids of others last shown and, when it was over before the activity was last read, the price another paid over the lowest bid,
        0 if none did, else nan. A player we won with no other bid shown is one nobody else bought."""
        of, until = self.listing[:np.searchsorted(self.seen, now, "right")], self.reads[self.reads <= now][-1]
        last = ids.latest(of, np.arange(len(of)), int(of.max()) + 1)
        last = np.sort(last[last >= 0])
        paid, end = np.where(self.told[self.sale[last]] <= now, self.paid[self.sale[last]], 0.0), self.end[last]
        over = np.where((paid == self.own[last]) & (self.bids[last] <= 0), 0.0, paid / self.least[last])
        return self.player[last], end, self.bids[last], np.where(end < until, over, np.nan)

def rivals(listings: tuple[Any, Any, Any, Any], prices: forecast.Prices, now: float, apps: data.Axis) -> Callable[[str, str], tuple[Any, Any]]:
    """(player_id, moment) -> what others would pay for him then: the prices over the lowest bid of the closed `listings` (`Auctions.known`), each with its weight. One line through the bids shown, his value and how it moved that day (today for one to come)
    says how likely each listing was to be bought by another; the weight falls with how far that was from his, by a normal kernel as wide as Scott's rule says; all weigh the same when his is not known."""
    today, logs, moves = prices.at(now)
    def traits(player: Any, end: Any, shown: Any) -> Any:
        """What moves the value, the log value and the bids shown of each player on the day of his sale, nan when not known."""
        day = end // data.DAY
        t = np.minimum(np.searchsorted(prices.days, day), today)
        said = np.where((t == today)[:, None], np.column_stack([moves[player, :4], logs[player]]), np.column_stack([prices.moves[t, player, :4], prices.logs[t, player]]))
        return np.column_stack([said, shown]) + np.where((t == today) | (prices.days[t] == day), 0.0, np.nan)[:, None]
    player, end, shown, over = listings
    X, still, last = traits(player, end, shown), np.isnan(over), np.zeros(len(apps))
    last[player[still]] = shown[still]
    ok = np.isfinite(X).all(1) & ~still
    X, over = X[ok], over[ok]
    line = np.linalg.lstsq(X, over > 0, rcond=None)[0]
    likely, size = X @ line, (X @ line).std() * len(X) ** -0.2 + 1e-9
    def of(p: str, moment: str) -> tuple[Any, Any]:
        i = apps.names.index(p)
        x = traits(np.array([i]), np.array([data.minute(moment)]), last[[i]])[0]
        far = ((likely - x @ line) / size) ** 2 / 2 if np.isfinite(x).all() else np.zeros(len(X))
        w = np.exp(far.min() - far)
        return over, w / w.sum()
    return of

def chance(r: tuple[Any, Any], bid: float) -> float:
    """The chance that `bid` over the lowest wins, as others would pay no more."""
    return float(r[1][r[0] <= bid].sum())

def best_bid(r: tuple[Any, Any], gain: Callable[[Any], Any]) -> Any:
    """The bid over the lowest that maximises win chance times `gain(bids over the lowest)`, for each row of it; a candidate whose gain is never positive gets the lowest bid that wins as often as not."""
    order = np.argsort(r[0])
    bids, wins = np.unique(np.maximum(1.0, r[0])), np.append(0.0, np.cumsum(r[1][order]))
    wins, worth = wins[np.searchsorted(r[0][order], bids, "right")], gain(bids)
    best = np.argmax(np.round(wins * worth, 6), 1)
    return bids[np.where(worth[np.arange(len(best)), best] > 0, best, np.argmax(wins >= 0.5))]
