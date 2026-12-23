"""What it takes to win an auction, learned from every closed listing of a free player: what the others paid over the lowest bid the game takes, mostly 0, for nobody. The bids the page shows on him, how
his value has been moving and how dear he is say how likely another buys him; each player on sale is judged by the listings most like him in that."""
from collections.abc import Callable
from typing import Any, NamedTuple
import numpy as np
from . import data, forecast, state

class Listings(NamedTuple):
    """Free players on sale: the `player` (his place among the app players) and the minute his sale would `end`, the bids of others `shown`, and once closed the price another paid `over` the lowest bid, 0 if none did, nan while open."""
    player: Any
    end: Any
    shown: Any
    over: Any

class Auctions:
    """Every look at a free player on sale, and what was bought; `known` tells what they said by a minute."""
    def __init__(self, d: data.Log, apps: data.Axis) -> None:
        x = state.free(d)
        buys = d["api_activity"].take(np.flatnonzero(d["api_activity"]["kind"] == "buy"))
        self.looks, self.reads, self.seen, self.player = d.minutes[np.unique(d["api_market"].held["observed_at"])], d.minutes[[d.stamps.index(t) for t in data.fetches(d, "api_activity")]], d.minutes[x.held["observed_at"]], apps.of(x, "player_id")
        ends, at = np.unique(x.held["expires_at"], return_inverse=True)
        self.end, self.bids, self.own, self.least = np.array([data.minute(t) for t in x.of["expires_at"][ends]])[at], x["bids"] - (x["bid_money"] > 0), x["bid_money"], np.minimum(*(x[c] for c in state.LEAST))
        _, first, listing = np.unique(x.held["market_id"], return_index=True, return_inverse=True)
        self.listing, moment = np.argsort(np.argsort(first))[listing], np.array([data.minute(t) for t in buys["at"]])
        pairs, self.sale = np.unique(np.column_stack([self.player, self.end]), axis=0, return_inverse=True)
        found = (apps.of(buys, "player_id") == pairs[:, :1]) & (moment - pairs[:, 1:] >= -10) & (moment - pairs[:, 1:] <= 60)
        self.paid = np.where(found.any(1), buys["amount"][found.argmax(1)], 0.0)
        self.told = np.where(found.any(1), d.minutes[buys.held["observed_at"]][found.argmax(1)], np.inf)

    def known(self, now: float) -> Listings:
        """Every listing of a free player, those open when the activity was last read with the bids last shown, and those closed by then with the bids shown as long before their end as the last look at the
        market is before the next one. A player we won with no other bid shown is one nobody else bought."""
        n = int(np.searchsorted(self.seen, now, "right"))
        rows, of, until = np.arange(n), self.listing[:n], self.reads[self.reads <= now][-1]
        first, last = np.zeros(of.max() + 1, int), np.zeros(of.max() + 1, int)
        first[of[::-1]], last[of] = rows[::-1], rows
        end = self.end[last]
        left, early = min(end[end >= until] - max(until, self.looks[self.looks <= now][-1]), default=0.0), first.copy()
        soon = (end[of] >= until) | (self.seen[:n] <= end[of] - left)
        early[of[soon]] = rows[soon]
        paid = np.where(self.told[self.sale[last]] <= now, self.paid[self.sale[last]], 0.0)
        over = np.where((paid == self.own[last]) & (self.bids[last] <= 0), 0.0, paid / self.least[last])
        return Listings(self.player[last], end, self.bids[early], np.where(end < until, over, np.nan))

def rivals(m: Listings, prices: forecast.Prices, now: float, apps: data.Axis) -> Callable[[str, str], tuple[Any, Any]]:
    """(player_id, moment) -> what others would pay for him then: the prices over the lowest bid of the closed listings `m`, each with its weight. One line through the bids shown, his value and how it moved that day (today for one to come)
    says how likely each listing was to be bought by another; the weight falls with how far that was from his, by a normal kernel as wide as Scott's rule says; all weigh the same when his is not known."""
    today, logs, moves = prices.at(now)
    def traits(player: Any, end: Any, shown: Any) -> Any:
        """What moves the value, the log value and the bids shown of each player on the day of his sale, nan when not known."""
        day = end // data.DAY
        t = np.minimum(np.searchsorted(prices.days, day), today)
        said = np.where((t == today)[:, None], np.column_stack([moves[player, :4], logs[player]]), np.column_stack([prices.moves[t, player, :4], prices.logs[t, player]]))
        return np.column_stack([said, shown]) + np.where((t == today) | (prices.days[t] == day), 0.0, np.nan)[:, None]
    X, last = traits(m.player, m.end, m.shown), np.zeros(len(apps))
    ok = np.isfinite(X).all(1) & np.isfinite(m.over)
    X, over = X[ok], m.over[ok]
    last[m.player[np.isnan(m.over)]] = m.shown[np.isnan(m.over)]
    line = np.linalg.lstsq(X, over > 0, rcond=None)[0]
    likely, size = X @ line, (X @ line).std() * len(X) ** -0.2 + 1e-9
    def of(p: str, moment: str) -> tuple[Any, Any]:
        i = apps.place(p)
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
    best = np.argmax(np.round(wins * worth, 9), 1)
    return bids[np.where(worth[np.arange(len(best)), best] > 0, best, np.argmax(wins >= 0.5))]
