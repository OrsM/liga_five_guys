"""Link the app's players to futbolfantasy's by name: exact on the accent-free lowercase full name, else the one ff name whose words contain, or are contained in, the app's."""
from typing import Any
import unicodedata

def norm(s: str) -> str:
    return unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower().replace("-", " ").strip()

def _same(x: str, y: str) -> bool:
    """Two name words are the same word, or one is a nickname prefix of the other (javi, javier)."""
    return x == y or (min(len(x), len(y)) >= 4 and (x.startswith(y) or y.startswith(x)))

def link(app_names: list[str], ff: dict[str, list[str]]) -> dict[str, str]:
    """{app name: ff_id} for the app names that find one ff player; ff is {ff_id: [names]} (several spellings each). A name finds the player whose spelling it equals, else the one whose words
    each match a word of its own (or its words each a word of his), so a short or a longer form of a name still finds him."""
    spelled: dict[str, set[str]] = {}
    for k, names in ff.items():
        for n in names:
            spelled.setdefault(norm(n), set()).add(k)
    out = {}
    for a in set(app_names):
        w = norm(a).split()
        hit = spelled.get(norm(a)) or {k for n, ks in spelled.items() for v in [n.split()] if all(any(_same(x, y) for y in v) for x in w) or all(any(_same(x, y) for y in w) for x in v) for k in ks}
        if len(hit) == 1:
            out[a] = next(iter(hit))
    return out

def by_value(d: dict[str, Any]) -> dict[str, str]:
    """{app player_id: ff_id}: an app id is the futbolfantasy player whose market value it equalled on the most distinct days, when that player is the one best match both ways and neither has a tie."""
    ff: dict[tuple[str, float], set[str]] = {}
    for t, k, v in zip(d["market"]["observed_at"], d["market"]["ff_id"], d["market"]["value"]):
        if v > 0:
            ff.setdefault((t[:10], v), set()).add(k)
    seen: set[tuple[str, str, float]] = set()
    count: dict[tuple[str, str], int] = {}
    for name in ("api_players_all", "api_teams", "api_market"):
        for t, a, v in zip(d[name]["observed_at"], d[name]["player_id"], d[name]["market_value"]):
            if v > 0 and (t[:10], a, v) not in seen:
                seen.add((t[:10], a, v))
                for k in ff.get((t[:10], v), ()):
                    count[(a, k)] = count.get((a, k), 0) + 1
    best: dict[str, list[tuple[int, str]]] = {}
    rev: dict[str, list[tuple[int, str]]] = {}
    for (a, k), c in count.items():
        best.setdefault(a, []).append((c, k))
        rev.setdefault(k, []).append((c, a))
    def clear(rows: list[tuple[int, str]]) -> str | None:
        rows = sorted(rows, reverse=True)
        return rows[0][1] if len(rows) == 1 or rows[0][0] > rows[1][0] else None
    return {a: k for a, rows in best.items() for k in [clear(rows)] if k and clear(rev[k]) == a}

def registry(d: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    """({app player_id: ff_id}, {ff_id: team-page slug}) from the log alone. App ids link by market value (`by_value`); one that has no value match yet links by name within his club, the club being
    the futbolfantasy club most of his app team's value-linked players have. Team-page slugs link by name within the club (`link` over that club's players)."""
    club = dict(zip(d["market"]["ff_id"], d["market"]["club"]))
    spellings: dict[str, dict[str, set[str]]] = {}
    for ks, ns in ((d["points"]["ff_id"], d["points"]["player_name_full"]), (d["market"]["ff_id"], d["market"]["name"])):
        for k, n in zip(ks, ns):
            spellings.setdefault(club.get(k, ""), {}).setdefault(k, set()).add(n)
    by_app = by_value(d)
    team = dict(zip(d["api_players_all"]["player_id"], d["api_players_all"]["team_id"]))
    votes: dict[str, dict[str, int]] = {}
    for a, k in by_app.items():
        votes.setdefault(team.get(a, ""), {}).setdefault(club.get(k, ""), 0)
        votes[team.get(a, "")][club.get(k, "")] += 1
    names: dict[str, str] = {}
    for t in ("api_teams", "api_market"):
        names |= dict(zip(d[t]["player_id"], d[t]["player_name_full"]))
    for a, n in names.items():
        if a not in by_app:
            c = max(votes[team[a]], key=lambda c: votes[team[a]][c]) if team.get(a) in votes else None
            got = link([n], {k: list(v) for c2, g in spellings.items() if c in (None, c2) for k, v in g.items()})
            if n in got:
                by_app[a] = got[n]
    slug: dict[str, str] = {}
    people = {(t, s): n for t, s, n in zip(d["team"]["team_slug"], d["team"]["player_slug"], d["team"]["player_name"])}
    rows: dict[str, int] = {}
    for s in d["team"]["player_slug"]:
        rows[s] = rows.get(s, 0) + 1
    for c, ff in spellings.items():
        mine = {s: n for (t, s), n in people.items() if t == c}
        got = link(list(mine.values()), {k: list(v) for k, v in ff.items()})
        for s in sorted(mine, key=lambda s: rows[s]):
            if mine[s] in got:
                slug[got[mine[s]]] = s
    return by_app, slug
