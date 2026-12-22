"""Link the app's players to futbolfantasy's by name: exact on the accent-free lowercase full name, else the one ff name whose words contain, or are contained in, the app's."""
from bisect import bisect_left
from collections import Counter
from typing import Any
import unicodedata
from . import data

def norm(s: str) -> str:
    return unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower().replace("-", " ").strip()

def _same(x: str, y: str) -> bool:
    """Two name words are the same word, or one is a nickname prefix of the other (javi, javier)."""
    return x == y or (min(len(x), len(y)) >= 4 and (x.startswith(y) or y.startswith(x)))

def link(app_names: list[str], ff: dict[str, list[str]]) -> dict[str, str]:
    """{app name: ff_id} for the app names that find one ff player; ff is {ff_id: [names]} (several spellings each). A name finds the player whose spelling it equals, else the one whose words
    each match a word of its own (or its words each a word of his), so a short or a longer form of a name still finds him."""
    spelled = {(k, norm(n)) for k, names in ff.items() for n in names}
    hits = {a: {k for k, n in spelled if n == norm(a)} or {k for k, n in spelled for v in [n.split()] if all(any(_same(x, y) for y in v) for x in w) or all(any(_same(x, y) for y in w) for x in v)}
            for a in set(app_names) for w in [norm(a).split()]}
    return {a: k for a, ks in hits.items() if len(ks) == 1 for k in ks}

def by_value(d: dict[str, Any]) -> dict[str, str]:
    """{app player_id: ff_id}: an app id is the futbolfantasy player whose market value it equalled on the most distinct days, when that player is the one best match both ways and neither has a tie."""
    def shown(t: str, key: str, value: str) -> set[tuple[str, str, float]]:
        x, seen = d[t], data.fetches(d, t)
        return {(s[:10], k, v) for a, b, k, v in zip(x["observed_at"], x["until"], x[key], x[value].tolist()) if v > 0 for s in seen[bisect_left(seen, a):bisect_left(seen, b)]}
    ff: dict[tuple[str, float], set[str]] = {}
    for day, k, v in shown("market", "ff_id", "value"):
        ff.setdefault((day, v), set()).add(k)
    app = set().union(*(shown(t, "player_id", "market_value") for t in ("api_players_all", "api_teams", "api_market")))
    count = Counter((a, k) for day, a, v in app for k in ff.get((day, v), ()))
    rows: dict[tuple[int, str], list[int]] = {}
    for pair, c in count.most_common():
        for side in enumerate(pair):
            rows.setdefault(side, []).append(c)
    return {a: k for (a, k), c in count.items() if all(x[0] == c and x[1:2] != [c] for x in (rows[0, a], rows[1, k]))}

def registry(d: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    """({app player_id: ff_id}, {ff_id: team-page slug}) from the log alone. App ids link by market value (`by_value`); one that has no value match yet links by name within his club, the club being
    the futbolfantasy club most of his app team's value-linked players have. Team-page slugs link by name within the club (`link` over that club's players)."""
    club = dict(zip(d["market"]["ff_id"], d["market"]["club"]))
    spellings: dict[str, dict[str, set[str]]] = {}
    for k, n in {*zip(d["points"]["ff_id"], d["points"]["player_name_full"]), *zip(d["market"]["ff_id"], d["market"]["name"])}:
        spellings.setdefault(club.get(k, ""), {}).setdefault(k, set()).add(n)
    by_app = by_value(d)
    team = dict(zip(d["api_players_all"]["player_id"], d["api_players_all"]["team_id"]))
    votes: dict[str, Counter[str]] = {}
    for a, k in by_app.items():
        votes.setdefault(team.get(a, ""), Counter())[club.get(k, "")] += 1
    for a, n in {a: n for t in ("api_teams", "api_market") for a, n in zip(d[t]["player_id"], d[t]["player_name_full"]) if a not in by_app}.items():
        c = max(votes[team[a]], key=lambda c: votes[team[a]][c]) if team.get(a) in votes else None
        by_app |= {a: k for k in link([n], {k: list(v) for c2, g in spellings.items() if c in (None, c2) for k, v in g.items()}).values()}
    slug: dict[str, str] = {}
    people = {(t, s): n for t, s, n in zip(d["team"]["team_slug"], d["team"]["player_slug"], d["team"]["player_name"])}
    rows = Counter(d["team"]["player_slug"])
    for c, ff in spellings.items():
        mine = {s: n for (t, s), n in people.items() if t == c}
        got = link(list(mine.values()), {k: list(v) for k, v in ff.items()})
        slug |= {got[mine[s]]: s for s in sorted(mine, key=lambda s: rows[s]) if mine[s] in got}
    return by_app, slug
