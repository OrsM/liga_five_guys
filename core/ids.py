"""Link the app's players to futbolfantasy's: by the market value both show, else by name: exact on the accent-free lowercase full name, else the one ff name whose words contain, or are contained in, the app's."""
from collections import Counter
from collections.abc import Callable
from typing import Any
import unicodedata
import numpy as np
from . import data, forecast

def norm(s: str) -> str:
    return unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower().replace("-", " ").strip()

def _same(x: str, y: str) -> bool:
    """Two name words are the same word, or one is a nickname prefix of the other (javi, javier)."""
    return x == y or (min(len(x), len(y)) >= 4 and (x.startswith(y) or y.startswith(x)))

def alike(names: list[str], spellings: list[str]) -> list[list[tuple[int, bool]]]:
    """For each name, (place, whether it is equal) of the `spellings` it may stand for: equal, or the words of one each match a word of the other, so a short or a longer form of a name is still found."""
    V, holding, starts = [norm(x).split() for x in spellings], dict[str, set[int]](), dict[str, set[str]]()
    for s, y in ((s, y) for s, v in enumerate(V) for y in v):
        holding.setdefault(y, set()).add(s)
        starts.setdefault(y[:4], set()).add(y)
    out = []
    for w in (norm(x).split() for x in names):
        near = [{y for y in starts.get(x[:4], ()) if _same(x, y)} for x in w]
        found = [set[int]().union(*(holding[y] for y in ys)) for ys in near]
        out.append([(s, V[s] == w) for s in sorted(set[int]().union(*found)) if all(s in f for f in found) or set(V[s]) <= set[str]().union(*near)])
    return out

def latest(places: Any, values: Any, size: int, none: Any = -1) -> Any:
    """What the last of the rows of each place says, `none` when it has no row."""
    out = np.full(size, none, int if isinstance(none, int) else object)
    out[places] = values
    return out

def registry(s: forecast.Season) -> Callable[[float], tuple[Any, Any]]:
    """The links as known at a minute: (the man each app player is, the team-page slug each man has), as places, -1 for none. An app player is the man who showed the same market value on most
    of the days when nobody else had it; one that has no value match yet links by name within his club, the club being the futbolfantasy club most of his app team's value-linked players have.
    Team-page slugs link by name within the club."""
    d, men, apps = s.log, s.men, s.apps
    market, points, team, prices = (d[t] for t in ("market", "points", "team", "api_players_all"))
    called = {(k, n): when for when, k, n in sorted((r for x, c in ((points, "player_name_full"), (market, "name")) for r in zip(x.held["observed_at"].tolist(), men.of(x, "ff_id").tolist(), x.held[c].tolist())), reverse=True)}
    named = sorted({n for x, c in ((d["api_teams"], "player_name_full"), (d["api_market"], "player_name_full"), (team, "player_name")) for n in x.held[c].tolist()})
    spelled = [(k, d.minutes[when]) for (k, _), when in called.items()]
    hits = dict(zip(named, ([(*spelled[i], equal) for i, equal in found] for found in alike(men.words[named].tolist(), [men.words[n] for _, n in called]))))
    _, first, person = np.unique(team.held["team_slug"].astype(int) * len(men.words) + team.held["player_slug"], return_index=True, return_inverse=True)
    slug_of, days = s.slugs.of(team, "player_slug"), np.unique(s.prices.seen // data.DAY)
    def same(now: float) -> tuple[Any, Any]:
        """(the app players whose value nobody else had, the pairs, a number each, of such a player and the one man who showed the same)."""
        (v, a), (u, k) = ((v[n == 1], i[n == 1]) for x in (s.prices.at(now)[:-1, 0], s.market.at(now)[:-1, 0]) for v, i, n in [np.unique(np.nan_to_num(x), return_index=True, return_counts=True)])
        _, i, j = np.intersect1d(v, u, True, True)
        return a, a[i] * len(men) + k[j]
    met = [same((day + 1) * data.DAY - 1) for day in days]
    def known(now: float) -> tuple[Any, Any]:
        alone, pairs = (np.concatenate(x) for x in zip(*met[:np.searchsorted(days, now // data.DAY)], same(now)))
        pairs, count = np.unique(pairs, return_counts=True)
        a, k = np.divmod(pairs, len(men))
        often = 2 * count > np.bincount(alone, minlength=len(apps))[a]
        by = latest(a[often], k[often], len(apps))
        m, p, t, ours, sold = (slice(int(np.searchsorted(d.minutes[x.held["observed_at"]], now, "right"))) for x in (market, prices, team, d["api_teams"], d["api_market"]))
        club = latest(men.of(market, "ff_id")[m], market.held["club"][m], len(men), 0).tolist()
        def one(name: int, within: int | None) -> int:
            """The one man of a club that a name stands for, -1 if none or several do."""
            ks = [(k, equal) for k, since, equal in hits[name] if since <= now and within in (None, club[k])]
            best = {k for k, equal in ks if equal} or {k for k, _ in ks}
            return best.pop() if len(best) == 1 else -1
        side, name, a = latest(apps.of(prices, "player_id")[p], prices.held["team_id"][p], len(apps)), np.full(len(apps), -1), np.flatnonzero(by >= 0)
        votes = Counter(zip(side[a].tolist(), (club[i] for i in by[a].tolist())))
        for x, seen in ((d["api_teams"], ours), (d["api_market"], sold)):
            name[apps.of(x, "player_id")[seen]] = x.held["player_name_full"][seen]
        for i in np.flatnonzero((name >= 0) & (by < 0)).tolist():
            by[i] = one(int(name[i]), max((c for t, c in votes if t == side[i]), key=lambda c: votes[side[i], c], default=None))
        slug, rows, last = np.full(len(men), -1), np.bincount(slug_of[t], minlength=len(s.slugs)), latest(person[t], np.arange(t.stop), len(first))
        last = last[last >= 0]
        for i in last[np.lexsort((first[person[last]], rows[slug_of[last]]))].tolist():
            if (it := one(int(team.held["player_name"][i]), int(team.held["team_slug"][i]))) >= 0:
                slug[it] = slug_of[i]
        return by, slug
    return known
