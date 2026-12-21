"""Each player's points in each of the rounds to come, forecast directly: one ridge regression over every round ahead at once, from generic summaries of every series we hold on him (points and
games totals, the team pages' start chance, status and role: latest, his own average, the last few rounds) and the fixture of the round forecast (home or away, both clubs' strength). Rounds are the
last snapshot of each round, so every target is exactly one round's points. Nothing here knows about the account."""
from typing import Any
import datetime as dt
import numpy as np

H, BACK, RIDGE, FLOOR = 6, 3, 3.0, 0.1
POSITIONS = ("POR", "DEF", "MED", "DEL")

def rounds(points: dict[str, Any], calendar: dict[str, Any]) -> list[tuple[Any, str, dict[str, tuple[float, float]]]]:
    """[(round, stamp, {ff_id: (points, games)})]: for each finished jornada (every match has a score), the first points snapshot taken after it and every earlier jornada finished (a postponed match merges the rounds it delays)."""
    done: dict[Any, str] = {}
    seen: dict[Any, dict[str, bool]] = {}
    for t, j, m, sc in sorted(zip(calendar["observed_at"], calendar["jornada"], calendar["match_id"], calendar["score"])):
        seen.setdefault(j, {})[m] = sc != ""
        if all(seen[j].values()) and len(seen[j]) >= 10:
            done.setdefault(j, t)
    m = points["season"] == max(points["season"])
    by: dict[str, dict[str, tuple[float, float]]] = {}
    for t, k, p, g in zip(points["observed_at"][m], points["ff_id"][m], np.nan_to_num(points["points"][m]).tolist(), np.nan_to_num(points["games"][m]).tolist()):
        by.setdefault(t, {})[k] = (p, g)
    out: list[tuple[Any, str, dict[str, tuple[float, float]]]] = []
    c = ""
    for j, d in sorted(done.items()):
        c = max(c, d)
        t = min((t for t in by if t >= c), default=None)
        if t and out and t == out[-1][1]:
            out.pop()
        if t:
            out.append((j, t, by[t]))
    return out

def team_series(team: dict[str, Any], stamps: list[str]) -> list[dict[str, Any]]:
    """[{player_slug: [start chance, status ok, starter]}] one per stamp: the team page's latest row of each player at that stamp."""
    order = np.argsort(team["observed_at"], kind="stable")
    cols = np.column_stack([np.nan_to_num(team["start_pct"], nan=50.0) / 100, team["status"] == "ok", team["role"] == "starter"]).astype(float)
    out, cur, i = [], {}, 0
    for t in stamps:
        while i < len(order) and team["observed_at"][order[i]] <= t:
            cur[team["player_slug"][order[i]]] = cols[order[i]]
            i += 1
        out.append(dict(cur))
    return out

def fixtures(calendar: dict[str, Any]) -> dict[tuple[Any, str], tuple[str, float]]:
    """{(jornada, club): (opponent, 1 at home or 0 away)} from the latest calendar."""
    m = calendar["observed_at"] == max(calendar["observed_at"])
    rows = list(zip(calendar["jornada"][m], calendar["home"][m], calendar["away"][m]))
    return {(j, h): (a, 1.0) for j, h, a in rows} | {(j, a): (h, 0.0) for j, h, a in rows}

def clubs(market: dict[str, Any], stamps: list[str]) -> list[tuple[dict[str, str], dict[str, float]]]:
    """[({ff_id: club}, {club: strength})] one per stamp, from the last market snapshot by then: strength is the log of the club's total market value, less the mean club's."""
    out = []
    for t in stamps:
        m = market["observed_at"] == max(market["observed_at"][market["observed_at"] <= t], default=min(market["observed_at"]))
        names, j = np.unique(market["club"][m], return_inverse=True)
        total = np.log(np.bincount(j, np.nan_to_num(market["value"][m])) + 1)
        out.append((dict(zip(market["ff_id"][m], market["club"][m])), dict(zip(names, total - total.mean()))))
    return out

def news_stamps(h: list[Any], calendar: dict[str, Any], now: str) -> list[str]:
    """One stamp per round of `h`: as long after the round's end as `now` is after the last one's, but before the first score of the next round. A past round is then learned from with news as
    fresh as today's, and never with news of the matches it forecasts."""
    form = "%Y-%m-%dT%H%MZ"
    scored = calendar["score"] != ""
    played = sorted(zip(calendar["observed_at"][scored], calendar["jornada"][scored]), reverse=True)
    first = {j: (dt.datetime.strptime(t, form) - dt.timedelta(minutes=1)).strftime(form) for t, j in played}
    lag = dt.datetime.strptime(now, form) - dt.datetime.strptime(h[-1][1], form)
    return [max(t, min((dt.datetime.strptime(t, form) + lag).strftime(form), first.get(j + 1, now))) for j, t, _ in h[:-1]] + [max(now, h[-1][1])]

def fit(X: Any, y: Any) -> Any:
    return np.linalg.solve(X.T @ X + RIDGE * np.eye(X.shape[1]), X.T @ y)

def learn(X: Any, y: Any, g: Any) -> tuple[Any, Any, Any, Any]:
    """(mean weights, error-size weights, calibration, (out-of-sample error, its size) of each row) for any quantity: a ridge for the target `y` from features `X`, a second for the size of its errors, and a third that regresses the
    outcome on the first two as they predict out of sample (each group `g` of rows, say one round, left out of its own fit). Applying the calibration shrinks the forecasts that have not earned
    their size, so a plan that picks the most extreme forecasts is not picking the most flattered ones."""
    X, y, g = np.array(X, float), np.array(y, float), np.array(g)
    w = fit(X, y)
    v = fit(X, np.abs(y - X @ w) * np.sqrt(np.pi / 2))
    A, B = X.T @ X, X.T @ y
    out = np.zeros(len(y))
    for u in np.unique(g):
        m = g == u
        out[m] = X[m] @ np.linalg.solve(A - X[m].T @ X[m] + RIDGE * np.eye(X.shape[1]), B - X[m].T @ y[m])
    Z = np.column_stack([out, X @ v, np.ones(len(y))])
    c = np.linalg.solve(Z.T @ Z + 1e-6 * np.eye(3), Z.T @ y)
    return w, v, c, (y - Z @ c, np.maximum(X @ v, FLOOR))

def predict(x: Any, w: Any, v: Any, c: Any) -> tuple[Any, Any]:
    """(calibrated mean, error size) of a feature row or rows."""
    m, s = x @ w, x @ v
    return np.column_stack([m, s, np.ones(len(np.atleast_1d(m)))]) @ c if np.ndim(m) else np.array([m, s, 1.0]) @ c, np.maximum(s, FLOOR)

def expected(d: dict[str, Any], pos: dict[str, str], slug: dict[str, str], horizon: int = H) -> tuple[dict[str, Any], dict[str, Any]]:
    """({ff_id: expected points in each of the next `horizon` rounds}, {ff_id: the typical error of their sum}), each round on its own fixture, one further off than `H` otherwise as `H` is: one fit for the mean over every (round, rounds ahead) pair of the log `d` and a second
    on the size of that fit's errors. A player misjudged in one round tends to be misjudged in the next, so the error of the sum takes the covariance the out-of-sample errors of one forecast show."""
    h = rounds(d["points"], d["calendario"])
    last, ends, news = len(h) - 1, [t for _, t, _ in h], news_stamps(h, d["calendario"], max(d["team"]["observed_at"]))
    S, N, C, fixture = team_series(d["team"], ends), team_series(d["team"], news), clubs(d["market"], news), fixtures(d["calendario"])
    def features(k: str, i: int) -> tuple[list[Any], float]:
        """(what is known of player k at round i, his start chance)"""
        R, _, now = h[i]
        p, g = now[k]
        pp, gp = h[i - BACK][2].get(k, (0.0, 0.0))
        s = slug.get(k)
        a = np.array([x[s] for x in S[:i] + [N[i]] if s in x] or np.full((1, 3), 0.5))
        return [p / max(R, 1), g / max(R, 1), (p - pp) / BACK, (g - gp) / BACK, p / max(g, 1) * (g > 0), *a[-1], *a.mean(0), *a[-BACK:].mean(0), *[pos.get(k) == q for q in POSITIONS], 1.0], a[-1][0]
    def ahead(f: tuple[list[Any], float], k: str, i: int, r: int) -> list[Any]:
        """`features` f of player k at round i, with the fixture of r rounds later scaled by his start chance."""
        (x, start), club, power = f, C[i][0].get(k, ""), C[i][1]
        rival, home = fixture.get((h[i][0] + r, club), ("", 0.5))
        return [*x, min(r, H), start * home, start * power.get(club, 0.0), start * power.get(rival, 0.0)]
    X, y, g, who = [], [], [], []
    for i in range(BACK, last):
        f = {k: features(k, i) for k in h[i][2] if pos.get(k)}
        for r in range(1, min(H, last - i) + 1):
            was, then = h[i + r - 1], h[i + r]
            if then[0] - was[0] == 1:
                ks = [k for k in f if k in was[2] and k in then[2]]
                X += [ahead(f[k], k, i, int(then[0] - h[i][0])) for k in ks]
                y += [then[2][k][0] - was[2][k][0] for k in ks]
                g += [i + r] * len(ks)
                who += ["%s %d" % (k, i) for k in ks]
    w, v, c, sizes = learn(X, y, g)
    one = np.unique(who, return_inverse=True)[1]
    (own, both), (own_s, both_s) = [(float(z @ z), float((np.bincount(one, z) ** 2).sum())) for z in sizes]
    each, kept = own / own_s, max(0.0, (both - own) / max(both_s - own_s, FLOOR))
    out, sd = {}, {}
    for k in [k for k in h[last][2] if pos.get(k)]:
        f1 = features(k, last)
        m, s = predict(np.array([ahead(f1, k, last, r) for r in range(1, horizon + 1)], float), w, v, c)
        out[k], sd[k] = np.maximum(0.0, m), float(max(each - kept, 0.0) * (s @ s) + kept * s.sum() ** 2) ** 0.5
    return out, sd

def values(prices: dict[str, Any], days: int, lags: tuple[int, ...] = (1, 3, 7)) -> tuple[dict[str, float], dict[str, float], dict[str, float]]:
    """({app player_id: expected market value `days` days after the last snapshot}, {app player_id: value now}, {app player_id: typical relative error of the first}): one ridge on each player's own recent log changes, fitted on every
    earlier day that has `days` days after it."""
    day = sorted({t[:10] for t in prices["observed_at"]})
    di, ids = {x: i for i, x in enumerate(day)}, sorted(set(prices["player_id"]))
    pi = {k: i for i, k in enumerate(ids)}
    L = np.full((len(day), len(ids)), np.nan)
    for t, k, v in zip(prices["observed_at"], prices["player_id"], prices["market_value"]):
        L[di[t[:10]], pi[k]] = np.log(v)
    def feats(t: int) -> Any:
        return np.column_stack([L[t] - L[t - g] for g in lags] + [L[t] - np.nansum(L[:t + 1], 0) / np.maximum(np.isfinite(L[:t + 1]).sum(0), 1), np.ones(len(ids))])
    X = np.vstack([feats(t) for t in range(max(lags), len(day) - days)])
    y = np.concatenate([L[t + days] - L[t] for t in range(max(lags), len(day) - days)])
    g = np.repeat(np.arange(max(lags), len(day) - days), len(ids))
    ok = np.isfinite(X).all(1) & np.isfinite(y)
    w, v, c, _ = learn(X[ok], y[ok], g[ok])
    now, f = L[-1], np.nan_to_num(feats(len(day) - 1))
    live = {k: j for k, j in pi.items() if np.isfinite(now[j])}
    return {k: float(np.exp(now[j] + predict(f[j], w, v, c)[0])) for k, j in live.items()}, {k: float(np.exp(now[j])) for k, j in live.items()}, {k: max(float(f[j] @ v), 0.0) for k, j in live.items()}
