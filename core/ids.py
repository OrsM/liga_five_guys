"""Link the app's players to futbolfantasy's by name: exact on the accent-free lowercase full name, else the one ff name whose words contain, or are contained in, the app's."""
import unicodedata

def norm(s):
    return unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower().replace("-", " ").strip()

def _same(x, y):
    """Two name words are the same word, or one is a nickname prefix of the other (javi, javier)."""
    return x == y or (min(len(x), len(y)) >= 4 and (x.startswith(y) or y.startswith(x)))

def link(app_names, ff):
    """{app name: ff_id} for the app names that find one ff player; ff is {ff_id: [names]} (several spellings each). A name finds the player whose spelling it equals, else the one whose words
    each match a word of its own (or its words each a word of his), so a short or a longer form of a name still finds him."""
    spelled = {}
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

def registry(d):
    """({app player_id: ff_id}, {ff_id: team-page slug}) from the log alone, by name: each source's players are linked to futbolfantasy's points table (ff_id) with `link`."""
    ff = {}
    for ks, ns in ((d["points"]["ff_id"], d["points"]["player_name_full"]), (d["market"]["ff_id"], d["market"]["name"])):
        for k, n in zip(ks, ns):
            ff.setdefault(k, set()).add(n)
    ff = {k: list(v) for k, v in ff.items()}
    app = {}
    for t in ("api_teams", "api_market"):
        app |= dict(zip(d[t]["player_id"], d[t]["player_name_full"]))
    by_app = link(list(app.values()), ff)
    slugs = dict(zip(d["team"]["player_slug"], d["team"]["player_name"]))
    by_slug = link(list(slugs.values()), ff)
    return {a: by_app[n] for a, n in app.items() if n in by_app}, {by_slug[n]: s for s, n in slugs.items() if n in by_slug}
