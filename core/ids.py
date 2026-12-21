"""Link the app's players to futbolfantasy's by name: exact on the accent-free lowercase full name, else the one ff name whose words contain, or are contained in, the app's."""
import unicodedata

def norm(s):
    return unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower().replace("-", " ").strip()

def link(app_names, ff):
    """{app name: ff_id} for the app names that find one ff player; ff is {ff_id: [names]} (several spellings each)."""
    exact = {}
    for k, names in ff.items():
        for n in names:
            exact.setdefault(norm(n), set()).add(k)
    out = {}
    for a in set(app_names):
        w = set(norm(a).split())
        hit = exact.get(norm(a)) or {k for n, ks in exact.items() if len(w & set(n.split())) >= min(2, len(w)) and (w <= set(n.split()) or set(n.split()) <= w) for k in ks}
        if len(hit) == 1:
            out[a] = next(iter(hit))
    return out


def crosswalk(rows):
    """{app player_id: ff_id} from the registry rows (ff_id, name, club, ff_slug, app_id)."""
    return {r[4]: r[0] for r in rows if r[4]}
