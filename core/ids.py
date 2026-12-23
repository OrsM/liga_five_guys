"""Who is who: the app's players and the team pages' linked to futbolfantasy's men, by the market value both show or by name."""
from collections import Counter
from typing import Any
import unicodedata
import numpy as np
from . import data

def norm(s: str) -> str:
    return unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower().replace("-", " ").strip()

def within(x: str, y: str) -> bool:
    """Each word of x is a word of y, or one of the two is a nickname prefix of the other (javi, javier)."""
    return all(any(a == b or min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a)) for b in y.split()) for a in x.split())

def link(name: str, men: dict[int, set[str]]) -> int:
    """The one of `men` ({man: his names, as `norm` writes them}) that `name` stands for, -1 when it is nobody or several: one with a name equal to it, else one with a shorter or a longer form of it."""
    x = norm(name)
    found = {k for k, names in men.items() if x in names} or {k for k, names in men.items() for y in names if within(x, y) or within(y, x)}
    return found.pop() if len(found) == 1 else -1

def latest(places: Any, values: Any, size: int, none: Any = -1) -> Any:
    """What the last of the rows of each place says, `none` when it has no row."""
    out = np.full(size, none, int if isinstance(none, int) else object)
    out[places] = values
    return out

def registry(d: data.Log, men: data.Axis, apps: data.Axis, slugs: data.Axis, prices: data.Panel, values: data.Panel) -> tuple[Any, Any]:
    """(the man each app player is, the team-page slug each man has), as places, -1 for none, from all the log: who a player is does not change, and says nothing of how he will do. An app player is the man who showed the same market value (`prices` the app's, `values` the men's) on most
    of the days when nobody else had it; one without links by name within his club, the club being the futbolfantasy club most of his app team's players so linked have. Team-page slugs link by name within the club."""
    alone, pairs = np.zeros(len(apps), int), Counter[tuple[int, int]]()
    for day in np.unique(prices.seen // data.DAY):
        (v, a), (u, k) = ((v[n == 1], i[n == 1]) for x in (prices, values) for v, i, n in [np.unique(np.nan_to_num(x.at((day + 1) * data.DAY - 1)[:-1, 0]), return_index=True, return_counts=True)])
        _, i, j = np.intersect1d(v, u, True, True)
        alone[a] += 1
        pairs.update(zip(a[i].tolist(), k[j].tolist()))
    by, slug = np.full(len(apps), -1), np.full(len(men), -1)
    for (one, man), n in pairs.items():
        by[one] = man if 2 * n > alone[one] else by[one]
    club, clubs = latest(men.of(d["market"], "ff_id"), d["market"]["club"], len(men), ""), dict[str, dict[int, set[str]]]()
    for man, name in {r for t, c in (("points", "player_name_full"), ("market", "name")) for r in zip(men.of(d[t], "ff_id").tolist(), d[t][c].tolist())}:
        clubs.setdefault(club[man], {}).setdefault(man, set()).add(norm(name))
    team, everyone = latest(apps.of(d["api_players_all"], "player_id"), d["api_players_all"]["team_id"], len(apps), ""), {k: v for men in clubs.values() for k, v in men.items()}
    home = {t: c for (t, c), _ in reversed(Counter((team[a], club[by[a]]) for a in np.flatnonzero(by >= 0)).most_common())}
    for a, name in {a: name for t in ("api_teams", "api_market") for a, name in zip(apps.of(d[t], "player_id").tolist(), d[t]["player_name_full"])}.items():
        by[a] = by[a] if by[a] >= 0 else link(name, clubs.get(home.get(team[a], ""), everyone))
    people = {(c, s): name for c, s, name in zip(d["team"]["team_slug"], slugs.of(d["team"], "player_slug").tolist(), d["team"]["player_name"])}
    rows = Counter(slugs.of(d["team"], "player_slug").tolist())
    for c, s in sorted(people, key=lambda x: rows[x[1]]):
        if (man := link(people[c, s], clubs.get(c, {}))) >= 0:
            slug[man] = s
    return by, slug
