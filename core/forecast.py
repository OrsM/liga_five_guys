"""Each player's points in each of the rounds to come, forecast directly: one ridge regression over every round ahead at once, from generic summaries of every series we hold on him (points and
games of this season and the last, the team pages' start chance, status and role: latest, his own average, the last few rounds) and the fixture of the round forecast (home or away, both clubs'
strength). Rounds are the last snapshot of each round, so every target is exactly one round's points. Nothing here knows about the account."""
from collections.abc import Callable
from typing import Any
import datetime as dt
import numpy as np
from . import data

H, BACK, RIDGE, WEEK = 6, 3, 3.0, 7
POSITIONS, STATUS = ("POR", "DEF", "MED", "DEL"), ("ok", "injured", "suspended")
OFF = np.zeros(3 + len(STATUS))

def rounds(d: dict[str, Any]) -> list[tuple[Any, str, dict[str, tuple[float, float]]]]:
    """[(round, stamp, {ff_id: (points, games)})]: for each finished jornada, the first points snapshot after it. A jornada is finished when most of its matches have a score and none without one is
    due within four days: a match moved further away is not waited for, as the app does not (state.lock)."""
    done: dict[Any, str] = {}
    for t in data.fetches(d, "calendario"):
        c, soon = data.at(d, "calendario", t), dt.datetime.strptime(t + "+0000", "%Y-%m-%dT%H%MZ%z") + dt.timedelta(days=4)
        for j in set(c["jornada"]) - done.keys():
            of = c["jornada"] == j
            waits = [k for k, s in zip(c["kickoff"][of], c["score"][of]) if s == ""]
            if 2 * len(waits) < of.sum() and all(k and dt.datetime.fromisoformat(k) > soon for k in waits):
                done[j] = t
    out: list[Any] = []
    for j, end in sorted(done.items()):
        t = min((t for t in data.fetches(d, "points") if t >= end), default="")
        if all(t > x[1] for x in out) and t:
            now = data.at(d, "points", t)
            m = now["season"] == max(d["points"]["season"])
            out.append((j, t, dict(zip(now["ff_id"][m], zip(np.nan_to_num(now["points"][m]).tolist(), np.nan_to_num(now["games"][m]).tolist())))))
    return out

def team_news(d: dict[str, Any], stamps: list[str]) -> list[dict[str, Any]]:
    """[{player_slug: [start chance, 1, starter, each of STATUS]}] one per stamp: the row of each player on a team page at that stamp; one with no start chance is out."""
    return [dict(zip(t["player_slug"], np.column_stack([np.nan_to_num(t["start_pct"]) / 100, np.ones(len(t["role"])), t["role"] == "starter", *(t["status"] == x for x in STATUS)]).astype(float)))
            for t in (data.at(d, "team", when) for when in stamps)]

def fixtures(calendar: dict[str, Any]) -> dict[tuple[Any, str], tuple[str, float, bool]]:
    """{(jornada, club): (opponent, 1 at home or 0 away, still to be played)} of one calendar."""
    rows = list(zip(calendar["jornada"], calendar["home"], calendar["away"], calendar["score"] == ""))
    return {(j, h): (a, 1.0, s) for j, h, a, s in rows} | {(j, a): (h, 0.0, s) for j, h, a, s in rows}

def clubs(d: dict[str, Any], stamps: list[str]) -> list[tuple[dict[str, str], dict[str, float]]]:
    """[({ff_id: club}, {club: strength})] one per stamp, from the last market snapshot by then: strength is the log of the club's total market value, less the mean club's."""
    out = []
    for t in stamps:
        market = data.at(d, "market", max(t, data.fetches(d, "market")[0]))
        names, j = np.unique(market["club"], return_inverse=True)
        total = np.log(np.bincount(j, np.nan_to_num(market["value"])) + 1)
        out.append((dict(zip(market["ff_id"], market["club"])), dict(zip(names, total - total.mean()))))
    return out

def news_stamps(h: list[Any], calendar: dict[str, Any], now: str) -> list[str]:
    """One stamp per round of `h`: as long after the round's end as `now` is after the last one's, but before the first score of the next round. A past round is then learned from with news as
    fresh as today's, and never with news of the matches it forecasts."""
    form = "%Y-%m-%dT%H%MZ"
    played = sorted(((t, j) for t, j, s in zip(calendar["observed_at"], calendar["jornada"], calendar["score"]) if s != ""), reverse=True)
    first = {j: (dt.datetime.strptime(t, form) - dt.timedelta(minutes=1)).strftime(form) for t, j in played}
    lag = dt.datetime.strptime(now, form) - dt.datetime.strptime(h[-1][1], form)
    return [max(t, min((dt.datetime.strptime(t, form) + lag).strftime(form), first.get(j + 1, now))) for j, t, _ in h[:-1]] + [max(now, h[-1][1])]

def learn(X: Any, y: Any, g: Any) -> Any:
    """The weights that predict any quantity `y` from features `X`, the last of which is one: a ridge, scaled and shifted by the line that takes what it predicts out of sample (each group `g` of rows, say
    one round, left out of its own fit) to what came out. That shrinks the forecasts that have not earned their size, so a plan that picks the most extreme is not picking the most flattered."""
    A, B = X.T @ X + RIDGE * np.eye(X.shape[1]), X.T @ y
    out = np.zeros(len(y))
    for m in (g == u for u in np.unique(g)):
        out[m] = X[m] @ np.linalg.solve(A - X[m].T @ X[m], B - X[m].T @ y[m])
    scale, shift = np.polyfit(out, y, 1)
    return scale * np.linalg.solve(A, B) + shift * (np.arange(X.shape[1]) == X.shape[1] - 1)

def expected(d: dict[str, Any], pos: dict[str, str], slug: dict[str, str], horizon: int = H) -> dict[str, Any]:
    """{ff_id: expected points in each of the next `horizon` rounds}, each round on its own fixture (none once it is played), one further off than `H` otherwise as `H` is: one fit over every (round, rounds ahead) pair of
    the log `d`, for the players whose club played that round's match and no other between its two snapshots."""
    h = rounds(d)
    last, ends, news = len(h) - 1, [t for _, t, _ in h], news_stamps(h, d["calendario"], data.fetches(d, "team")[-1])
    p, old = d["points"], d["points"]["season"] < max(d["points"]["season"])
    before = dict(zip(p["ff_id"][old], zip(np.nan_to_num(p["points"][old]).tolist(), np.nan_to_num(p["games"][old]).tolist())))
    S, N, C, fixture = team_news(d, ends), team_news(d, news), clubs(d, news), fixtures(data.at(d, "calendario"))
    def features(k: str, i: int) -> tuple[list[Any], float]:
        """(what is known of player k at round i, his start chance)"""
        R, (p, g) = h[i][0], h[i][2][k]
        pp, gp = h[i - BACK][2].get(k, (0.0, 0.0))
        a = np.array([x.get(slug.get(k, ""), OFF) for x in S[:i] + [N[i]]])
        record = [p / max(R, 1), g / max(R, 1), (p - pp) / BACK, (g - gp) / BACK, p / max(g, 1) * (g > 0), *before.get(k, (0.0, 0.0))]
        return [*record, *a[-1], *a.mean(0), *a[-BACK:].mean(0), *[pos.get(k) == q for q in POSITIONS]], a[-1][0]
    def ahead(f: tuple[list[Any], float], k: str, i: int, r: int) -> list[Any]:
        """`features` f of player k at round i, with the fixture of r rounds later scaled by his start chance."""
        (x, start), club, power = f, C[i][0].get(k, ""), C[i][1]
        rival, home, _ = fixture.get((h[i][0] + r, club), ("", 0.5, True))
        return [*x, min(r, H), start * home, start * power.get(club, 0.0), start * power.get(rival, 0.0), 1.0]
    X, y, g = [], [], []
    scored = {(j, c): t for t, j, a, b, s in sorted(zip(*(d["calendario"][c] for c in ("observed_at", "jornada", "home", "away", "score"))), reverse=True) if s != "" for c in (a, b)}
    for i in range(BACK, last):
        f = {k: features(k, i) for k in h[i][2] if pos.get(k)}
        for r in range(1, min(H, last - i) + 1):
            was, then = h[i + r - 1], h[i + r]
            if then[0] - was[0] == 1:
                played = {c: [j for (j, q), t in scored.items() if q == c and was[1] < t <= then[1]] for c in C[i][1]}
                ks = [k for k in f if k in was[2] and k in then[2] and played.get(C[i][0].get(k, "")) == [then[0]]]
                X += [ahead(f[k], k, i, int(then[0] - h[i][0])) for k in ks]
                y += [then[2][k][0] - was[2][k][0] for k in ks]
                g += [i + r] * len(ks)
    w = learn(np.array(X, float), np.array(y, float), np.array(g))
    return {k: np.maximum(0.0, np.array([ahead(f, k, last, r) for r in range(1, horizon + 1)], float) @ w) * [fixture.get((h[last][0] + r, C[last][0].get(k, "")), ("", 0.5, True))[2] for r in range(1, horizon + 1)]
            for k in h[last][2] if pos.get(k) for f in [features(k, last)]}

def history(d: dict[str, Any], lags: tuple[int, ...] = (1, 3, 7)) -> tuple[dict[str, int], dict[str, int], Any, Any]:
    """(row of each day, column of each app player_id, log market values, each day's features of every player: his recent log changes, his value against his mean so far, and one)."""
    days = {t[:10]: dict(zip(now["player_id"], now["market_value"])) for t in data.fetches(d, "api_players_all") for now in [data.at(d, "api_players_all", t)]}
    di, pi = ({x: i for i, x in enumerate(xs)} for xs in (days, sorted(set().union(*days.values()))))
    L = np.log([[now.get(k, np.nan) for k in pi] for now in days.values()])
    mean = np.nancumsum(L, 0) / np.maximum(np.isfinite(L).cumsum(0), 1)
    return di, pi, L, np.array([np.column_stack([L[t] - (L[t - g] if t >= g else np.nan) for g in lags] + [L[t] - mean[t], np.ones(len(pi))]) for t in range(len(L))])

def values(d: dict[str, Any], days: int) -> tuple[dict[str, float], dict[str, float]]:
    """({app player_id: expected market value `days` days, whole weeks, after the last snapshot}, {app player_id: value now}), week after week: one ridge on every week of the log gives the log change
    over a week and `history`'s features at its end, from those at its start and what is above zero of each, since falls go on where rises flatten."""
    _, pi, L, F = history(d)
    x = np.column_stack([L[-1], np.nan_to_num(F[-1])])
    X, Y = np.concatenate([F, np.maximum(F, 0)], 2)[:-WEEK], np.concatenate([(L[WEEK:] - L[:-WEEK])[..., None], F[WEEK:]], 2)
    ok = np.isfinite(X).all(2) & np.isfinite(Y).all(2)
    w = np.linalg.solve(X[ok].T @ X[ok] + RIDGE * np.eye(X.shape[2]), X[ok].T @ Y[ok])
    for _ in range(days // WEEK):
        x = np.column_stack([x[:, :1], np.zeros_like(x[:, 1:])]) + np.hstack([x[:, 1:], np.maximum(x[:, 1:], 0)]) @ w
    then, now = ({k: float(np.exp(v[j])) for k, j in pi.items() if np.isfinite(L[-1, j])} for v in (x[:, 0], L[-1]))
    return then, now

def trends(d: dict[str, Any]) -> Callable[[str, str], Any]:
    """(app player_id, day) -> `history`'s features of him that day and his log value, None when any is not known; a day after the last is the last."""
    di, pi, L, feats = history(d)
    def trend(k: str, day: str) -> Any:
        t, j = di.get(min(day, max(di))), pi.get(k)
        x = None if t is None or j is None else np.append(feats[t][j], L[t, j])
        return x if x is not None and np.isfinite(x).all() else None
    return trend
