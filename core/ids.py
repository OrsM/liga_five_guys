"""Link the app's players to futbolfantasy's by name: exact on the accent-free lowercase full name, else the one ff name whose words contain, or are contained in, the app's."""
from collections import Counter
from collections.abc import Callable
from typing import Any
import unicodedata
import numpy as np
from . import data

def norm(s: str) -> str:
    return unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower().replace("-", " ").strip()

def _same(x: str, y: str) -> bool:
    """Two name words are the same word, or one is a nickname prefix of the other (javi, javier)."""
    return x == y or (min(len(x), len(y)) >= 4 and (x.startswith(y) or y.startswith(x)))

def alike(names: list[str], spellings: list[str]) -> Any:
    """(name, spelling, whether they are equal), as places in the lists, for the spellings a name may stand for: equal, or the words of one each match a word of the other, so a short or a longer form of a name is still found."""
    W, V = ([norm(x).split() for x in xs] for xs in (names, spellings))
    often = Counter(start for ws in (*W, *V) for start in {x[:4] for x in ws})
    rare, sharing = dict[str, set[int]](), dict[str, set[int]]()
    for s, v in enumerate(V):
        for start in {y[:4] for y in v}:
            sharing.setdefault(start, set()).add(s)
        rare.setdefault(min((y[:4] for y in v), key=lambda x: often[x], default=""), set()).add(s)
    def within(w: list[str], v: list[str]) -> bool:
        return all(any(_same(x, y) for y in v) for x in w)
    return np.array([(n, s, w == V[s]) for n, w in enumerate(W) if w for s in sharing.get(min((x[:4] for x in w), key=lambda x: often[x]), set()).union(*(rare.get(x[:4], ()) for x in w)) if within(w, V[s]) or within(V[s], w)], int).reshape(-1, 3)

def single(asks: Any, equal: Any, men: Any) -> dict[int, int]:
    """{ask: the one man it stands for}, in order, of candidate rows (the ask, whether the names are equal, the man): those of equal name when there is any; an ask with several men or none is left out."""
    best, rows = dict[int, set[int]](), sorted(set(zip(asks.tolist(), equal.tolist(), men.tolist())), reverse=True)
    exact = {a for a, same, _ in rows if same}
    for a, same, k in rows:
        if same or a not in exact:
            best.setdefault(a, set()).add(k)
    return {a: min(ks) for a, ks in sorted(best.items()) if len(ks) == 1}

def shown(d: data.Log, t: str, who: Any, values: Any) -> tuple[Any, ...]:
    """(day, man, value, stamp) of every day on which table t showed the man `who` of a row with its value, and the first stamp of that day that did."""
    seen = np.array([d.stamps.index(s) for s in data.fetches(d, t)])
    days, first, of = np.unique(d.minutes[seen] // 1440, return_index=True, return_inverse=True)
    a, b = (np.searchsorted(seen, d[t].held[c]) for c in ("observed_at", "until"))
    size = np.where(values > 0, of[b - 1] - of[a] + 1, 0)
    row = np.repeat(np.arange(len(a)), size)
    day = np.arange(len(row)) - np.repeat(np.cumsum(size) - size - of[a], size)
    return days[day], who[row], values[row], seen[np.maximum(first[day], a[row])]

def meetings(d: data.Log, men: data.Axis, apps: data.Axis) -> tuple[Any, Any]:
    """(stamp, pair) in time order of each time an app player and a futbolfantasy player were shown with the same value on the same day: a pair is the app player's place times the number of `men`, plus the man's."""
    ours = [shown(d, t, apps.of(d[t], "player_id"), d[t]["market_value"]) for t in ("api_players_all", "api_teams", "api_market")]
    def once(day: Any, who: Any, value: Any, when: Any) -> tuple[Any, Any, Any]:
        """(day and value, man, stamp), each once, at its first stamp, in order."""
        key, order = day * 1e10 + value, np.lexsort((when, who, day * 1e10 + value))
        key, who, when = key[order], who[order], when[order]
        new = np.append(True, (key[1:] != key[:-1]) | (who[1:] != who[:-1]))
        return key[new], who[new], when[new]
    (key, a, when), (other, k, then) = once(*(np.concatenate(x) for x in zip(*ours))), once(*shown(d, "market", men.of(d["market"], "ff_id"), d["market"]["value"]))
    lo, hi = np.searchsorted(other, key), np.searchsorted(other, key, "right")
    row, at = np.repeat(np.arange(len(key)), hi - lo), np.arange((hi - lo).sum()) - np.repeat(np.cumsum(hi - lo) - hi, hi - lo)
    met = np.maximum(when[row], then[at])
    order = np.argsort(met, kind="stable")
    return met[order], (a[row] * len(men) + k[at])[order]

def latest(places: Any, values: Any, size: int, none: Any = -1) -> Any:
    """What the last of the rows of each place says, `none` when it has no row."""
    out = np.full(size, none, int if isinstance(none, int) else object)
    out[places] = values
    return out

def registry(d: data.Log, men: data.Axis, apps: data.Axis, slugs: data.Axis) -> Callable[[int], tuple[Any, Any]]:
    """The links as known at a stamp (its place in the log): (the man each app player is, the team-page slug each man has), as places, -1 for none. An app player is the man whose market value his equalled on the most distinct
    days, when each is the other's one best match; one that has no value match yet links by name within his club, the club being the futbolfantasy club most of his app team's value-linked players have.
    Team-page slugs link by name within the club."""
    met, pairs = meetings(d, men, apps)
    market, points, team, prices = (d[t] for t in ("market", "points", "team", "api_players_all"))
    who, called = (np.concatenate([a, b]) for a, b in ((men.of(market, "ff_id"), men.of(points, "ff_id")), (market.held["name"].astype(int), points.held["player_name_full"].astype(int))))
    since = np.concatenate([market.held["observed_at"], points.held["observed_at"]])
    order = np.lexsort((since, called, who))
    order = order[np.append(True, (np.diff(who[order]) != 0) | (np.diff(called[order]) != 0))]
    who, called, since = who[order], called[order], since[order]
    unique, group = np.unique(pairs, return_inverse=True)
    ours, theirs = unique // len(men), unique % len(men)
    names = np.unique(np.concatenate([d[t].held[c].astype(int) for t, c in (("api_teams", "player_name_full"), ("api_market", "player_name_full"), ("team", "player_name"))]))
    called, spelling, equal = alike(men.words[names].tolist(), men.words[called].tolist()).T
    called, since, man = names[called], since[spelling], who[spelling]
    _, first, person = np.unique(team.held["team_slug"].astype(int) * len(men.words) + team.held["player_slug"], return_index=True, return_inverse=True)
    slug_of, of = slugs.of(team, "player_slug"), men.of(market, "ff_id")
    order = np.argsort(called, kind="stable")
    called, since, man, equal = called[order], since[order], man[order], equal[order]
    def stand(names: Any, club: Any, within: Any, c: int) -> dict[int, int]:
        """`single` for each of `names`, among the men seen by c whose `club` is the one it asks for `within` (-1: any)."""
        lo, hi = np.searchsorted(called, names), np.searchsorted(called, names, "right")
        ask = np.repeat(np.arange(len(names)), hi - lo)
        at = np.arange(len(ask)) - np.repeat(np.cumsum(hi - lo) - hi, hi - lo)
        ok = (since[at] <= c) & ((within[ask] == -1) | (club[man[at]] == within[ask]))
        return single(ask[ok], equal[at[ok]], man[at[ok]])
    def known(c: int) -> tuple[Any, Any]:
        def upto(x: data.Table) -> slice:
            return slice(int(np.searchsorted(x.held["observed_at"], c, "right")))
        m, p, t = (upto(x) for x in (market, prices, team))
        club, count = latest(of[m], market.held["club"][m], len(men), 0), np.bincount(group[:np.searchsorted(met, c, "right")], minlength=len(unique))
        best = [count > 0, count > 0]
        for i, side in enumerate((ours, theirs)):
            top = np.zeros(max(len(apps), len(men)), int)
            np.maximum.at(top, side, count)
            best[i] &= count == top[side]
            best[i] &= np.bincount(side[best[i]], minlength=len(top))[side] == 1
        a, k = ours[best[0] & best[1]], theirs[best[0] & best[1]]
        by, side = latest(a, k, len(apps)), latest(apps.of(prices, "player_id")[p], prices.held["team_id"][p], len(apps))
        votes, name = Counter(zip(side[a].tolist(), club[k].tolist())), np.full(len(apps), -1)
        for x in (d["api_teams"], d["api_market"]):
            name[apps.of(x, "player_id")[upto(x)]] = x.held["player_name_full"][upto(x)]
        lone = np.flatnonzero((name >= 0) & (by < 0))
        within = [max((c2 for s, c2 in votes if s == side[i]), key=lambda c2: votes[side[i], c2], default=-1) for i in lone.tolist()]
        for n, it in stand(name[lone], club, np.array(within, int), c).items():
            by[lone[n]] = it
        slug, rows, last = np.full(len(men), -1), np.bincount(slug_of[t], minlength=len(slugs)), latest(person[t], np.arange(t.stop), len(first))
        last = last[last >= 0]
        last = last[np.lexsort((first[person[last]], rows[slug_of[last]]))]
        for n, it in stand(team.held["player_name"][last], club, team.held["team_slug"][last].astype(int), c).items():
            slug[it] = slug_of[last[n]]
        return by, slug
    return known
