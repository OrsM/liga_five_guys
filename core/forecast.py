"""Each player's points in each of the next H rounds, forecast directly: one ridge regression per horizon, from generic summaries of every series we hold on him (points and games
totals, the team pages' start chance, status and role: latest, his own average, the last few rounds). Rounds are the last snapshot of each round, so every target is exactly one
round's points. Nothing here knows about the account."""
from typing import Any
import numpy as np

H, BACK, RIDGE = 6, 3, 3.0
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

def features(k: str, i: int, h: list[Any], S: list[dict[str, Any]], slug: dict[str, str], pos: dict[str, str]) -> list[Any]:
    R, _, now = h[i]
    p, g = now[k]
    pp, gp = h[i - BACK][2].get(k, (0.0, 0.0))
    s = slug.get(k)
    seen = [S[j][s] for j in range(i + 1) if s in S[j]]
    a = np.array(seen) if seen else np.full((1, 3), 0.5)
    last = a[-BACK:]
    return [p / max(R, 1), g / max(R, 1), (p - pp) / BACK, (g - gp) / BACK, p / max(g, 1) * (g > 0), *a[-1], *a.mean(0), *last.mean(0), *[pos.get(k) == q for q in POSITIONS], 1.0]

def fit(X: Any, y: Any) -> Any:
    return np.linalg.solve(X.T @ X + RIDGE * np.eye(X.shape[1]), X.T @ y)

def learn(X: Any, y: Any, g: Any) -> tuple[Any, Any, Any]:
    """(mean weights, error-size weights, calibration) for any quantity: a ridge for the target `y` from features `X`, a second for the size of its errors, and a third that regresses the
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
    return w, v, np.linalg.solve(Z.T @ Z + 1e-6 * np.eye(3), Z.T @ y)

def predict(x: Any, w: Any, v: Any, c: Any) -> tuple[Any, Any]:
    """(calibrated mean, error size) of a feature row or rows."""
    m, s = x @ w, x @ v
    return np.column_stack([m, s, np.ones(len(np.atleast_1d(m)))]) @ c if np.ndim(m) else np.array([m, s, 1.0]) @ c, s

def expected(points: dict[str, Any], calendar: dict[str, Any], pos: dict[str, str], team: dict[str, Any], slug: dict[str, str], horizon: int = H) -> tuple[dict[str, Any], dict[str, Any]]:
    """({ff_id: expected points in each of the next `horizon` rounds}, {ff_id: the typical error of each}): one fit per round ahead for the mean and a second on the size of that fit's
    errors, from the data up to the last round."""
    h = rounds(points, calendar)
    S = team_series(team, [t for _, t, _ in h])
    last = len(h) - 1
    out = {k: np.zeros(horizon) for k in h[last][2] if pos.get(k)}
    sd = {k: np.zeros(horizon) for k in out}
    for r in range(1, horizon + 1):
        X, y, g = [], [], []
        for i in range(BACK, len(h) - r):
            if h[i + r][0] - h[i + r - 1][0] != 1:
                continue
            now, was, then = h[i][2], h[i + r - 1][2], h[i + r][2]
            for k in now:
                if pos.get(k) and k in then and k in was:
                    X.append(features(k, i, h, S, slug, pos))
                    y.append(then[k][0] - was[k][0])
                    g.append(i)
        w, v, c = learn(X, y, g)
        for k in out:
            m, s = predict(np.array(features(k, last, h, S, slug, pos), float), w, v, c)
            out[k][r - 1] = max(0.0, float(m))
            sd[k][r - 1] = max(0.1, float(s))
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
        return np.column_stack([L[t] - L[t - g] for g in lags] + [L[t] - np.nanmean(L[:t + 1], 0), np.ones(len(ids))])
    X = np.vstack([feats(t) for t in range(max(lags), len(day) - days)])
    y = np.concatenate([L[t + days] - L[t] for t in range(max(lags), len(day) - days)])
    g = np.repeat(np.arange(max(lags), len(day) - days), len(ids))
    ok = np.isfinite(X).all(1) & np.isfinite(y)
    w, v, c = learn(X[ok], y[ok], g[ok])
    now, f = L[-1], np.nan_to_num(feats(len(day) - 1))
    live = {k: j for k, j in pi.items() if np.isfinite(now[j])}
    return {k: float(np.exp(now[j] + predict(f[j], w, v, c)[0])) for k, j in live.items()}, {k: float(np.exp(now[j])) for k, j in live.items()}, {k: max(float(f[j] @ v), 0.0) for k, j in live.items()}
