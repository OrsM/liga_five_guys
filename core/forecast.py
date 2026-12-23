"""Each player's points in each of the rounds to come, forecast directly: one ridge regression over every round ahead at once, from generic summaries of every series we hold on him (points and games of this season and the last, the team pages' start chance, status and role: latest and his own average, his market value) and the rival's strength in the round forecast.
Rounds are the last snapshot of each round, so every target is exactly one round's points; and each player's market value in the weeks to come. Nothing here knows about the account."""
from typing import Any
import numpy as np
from . import data, ids

H, RIDGE, WEEK, GAP = 6, 3.0, 7, 4 * data.DAY
POSITIONS, STATUS = {"portero": "POR", "defensa": "DEF", "mediocampista": "MED", "delantero": "DEL"}, ("ok", "injured", "suspended")

class Calendar:
    """The matches: jornada, both clubs (places among `clubs`), kickoff (a minute) and score of each row, and what was known of them by a minute."""
    def __init__(self, d: data.Log, clubs: data.Axis) -> None:
        x = d["calendario"]
        self.log, self.round, self.sides = d, x["jornada"].astype(int), [clubs.of(x, c) for c in ("home", "away")]
        self.seen, self.kick, self.open = d.minutes[x.held["observed_at"]], np.array([data.minute(k) for k in x["kickoff"]]), x["score"] == ""
        self.match, self.rounds = np.unique(x.held["match_id"], return_inverse=True)[1], int(max(self.round)) + 1
        self.scored = np.full((self.rounds, len(clubs)), np.inf)
        for side in self.sides:
            np.minimum.at(self.scored, (self.round[~self.open], side[~self.open]), self.seen[~self.open])
        self.done = dict[int, float]()
        for t in data.fetches(d, "calendario"):
            now, m = data.minute(t), self.shown(data.minute(t))
            for j in set(self.round[m].tolist()) - self.done.keys():
                waits = self.kick[m][(self.round[m] == j) & self.open[m]]
                if 2 * len(waits) < (self.round[m] == j).sum() and not (abs(waits - now) <= GAP).any():
                    self.done[j] = now
    def shown(self, now: float) -> Any:
        """The rows of the calendar as it stood."""
        return np.flatnonzero((self.seen <= now) & (np.append(self.log.minutes, np.inf)[self.log["calendario"].held["until"]] > now))
    def blocks(self, now: float) -> dict[int, list[float]]:
        """{jornada: the kickoffs of its main block, in order}, as last announced: its largest run of kickoffs no more than GAP apart. The app locks the jornada at the first; a match moved after the last pays nobody,
        one moved before the first pays who fields its players at the lock."""
        rows = np.flatnonzero((self.seen <= now) & np.isfinite(self.kick))[::-1]
        rows = rows[np.unique(self.match[rows], return_index=True)[1]]
        kicks = {j: np.sort(self.kick[rows][self.round[rows] == j]) for j in set(self.round[rows].tolist())}
        return {j: max(np.split(ks, np.flatnonzero(np.diff(ks) > GAP) + 1), key=len).tolist() for j, ks in kicks.items()}

class Season:
    """What the log says of each man (a player of futbolfantasy: his place among `men`), of each app player (among `apps`) and of the clubs at every moment, as arrays made once; who is who (`by`, the man each app player is, and `slug`, each man's team-page slug) and where he plays (`pos`, "" if not known). Whatever is asked of it `now` (a minute) rests on what was shown by then alone."""
    def __init__(self, d: data.Log) -> None:
        self.log, points, team, market, prices = d, *(d[t] for t in ("points", "team", "market", "api_players_all"))
        self.men, self.apps, self.slugs = data.Axis((market, "ff_id"), (points, "ff_id")), data.Axis(*((d[t], "player_id") for t in ("api_players_all", "api_teams", "api_market"))), data.Axis((team, "player_slug"))
        self.clubs = data.Axis((market, "club"), (d["calendario"], "home"), (d["calendario"], "away"))
        self.calendar, of, won, this = Calendar(d, self.clubs), self.men.of(points, "ff_id"), np.nan_to_num(np.column_stack([points["points"], points["games"]])), points["season"] == max(points["season"])
        self.before, self.points = np.zeros((len(self.men), 2)), data.Panel(d, "points", np.where(this, of, -1), len(self.men), won)
        self.before[of[~this]] = won[~this]
        self.market = data.Panel(d, "market", self.men.of(market, "ff_id"), len(self.men), np.column_stack([np.nan_to_num(market["value"]), self.clubs.of(market, "club")]))
        self.prices = data.Panel(d, "api_players_all", self.apps.of(prices, "player_id"), len(self.apps), prices["market_value"][:, None])
        self.team = data.Panel(d, "team", self.slugs.of(team, "player_slug"), len(self.slugs), np.column_stack([np.nan_to_num(team["start_pct"]) / 100, np.ones(len(team["role"])), team["role"] == "starter", *(team["status"] == x for x in STATUS)]).astype(np.float32))
        self.by, self.slug = ids.registry(d, self.men, self.apps, self.slugs, self.prices, self.market)
        self.pos = ids.latest(self.men.of(market, "ff_id"), np.array([POSITIONS.get(p, "") for p in market["position"]], object), len(self.men), "")
    def rounds(self, now: float) -> list[tuple[int, float]]:
        """[(round, minute)]: for each finished jornada, the first points snapshot after it. A jornada is finished when most of its matches have a score and none without one is
        within GAP: a match moved further away is not waited for, as the app does not, nor one whose score never comes."""
        first = {j: t for j, end in sorted(self.calendar.done.items()) for t in self.points.seen[self.points.seen >= end][:1].tolist() if t <= now}
        return [(j, t) for j, t in first.items() if all(t < later for i, later in first.items() if i > j)]
    def expected(self, now: float, h: list[tuple[int, float]], block: dict[int, list[float]], horizon: int, w: Any = None) -> tuple[Any, Any, Any]:
        """(the men forecast, their expected points in each of the `horizon` rounds after the last of `h`, the finished ones (`rounds`), the weights `w` they rest on), each round on its own fixture (none without one), one further off than `H` otherwise as `H` is. The weights, unless given, are one ridge over every (round, rounds ahead) pair of
        the log, on what was known when the round ended, for the players whose club played that round's match and no other between its two snapshots. `block` is what `Calendar.blocks` says."""
        R, ends, last, cal, nowhere = np.array([j for j, _ in h]), np.array([t for _, t in h]), len(h) - 1, self.calendar, len(self.clubs)
        P, moments = self.points.at(ends)[:, :-1], np.append(ends[:-1], now)
        known, market = np.flatnonzero((self.pos != "") & np.isfinite(P[..., 0]).any(0)), self.market.at(np.maximum(moments, self.market.seen[0]))[:, :-1]
        club, value = np.where(np.isfinite(market[..., 1]), market[..., 1], nowhere).astype(int), np.nan_to_num(market[..., 0])
        total = np.log([np.bincount(c, v, nowhere + 1) + 1 for c, v in zip(club, value)])
        power = np.where(total > 0, total - (total.sum(1) / (total > 0).sum(1))[:, None], 0)
        P, club, news = P[:, known], club[:, known], np.nan_to_num(self.team.at(moments)[:, self.slug[known]])
        x = np.concatenate([np.nan_to_num(P) / R[:, None, None], np.sqrt(value[:, known, None] / 1e6), news, news.cumsum(0) / np.arange(1, last + 2)[:, None, None],
                            np.broadcast_to(np.column_stack([self.before[known], *(self.pos[known] == q for q in POSITIONS.values())]), (last + 1, len(known), 6))], 2, dtype=np.float32)
        rows, size = cal.shown(now), (max(cal.rounds, R[-1] + horizon + 1), nowhere + 1)
        rival, plays, j = np.full(size, nowhere), np.zeros(size, bool), cal.round[rows]
        for us, them in (cal.sides, cal.sides[::-1]):
            rival[j, us[rows]] = them[rows]
            plays[j, us[rows]] = cal.open[rows] & ~(cal.kick[rows] > np.array([block.get(n, [np.inf])[-1] for n in j.tolist()]))
        def ahead(i: Any, k: Any, r: Any) -> Any:
            """What is known of the men k at round i, with the news (his start chance first) once more as it fades with every round, and the strength of the rival r rounds later scaled by the start chance."""
            a = news[i, k]
            return np.concatenate([x[i, k], a / np.minimum(r, H)[:, None], (a[:, 0] * power[i, rival[R[i] + r, club[i, k]]])[:, None], np.ones((len(k), 1))], 1, dtype=np.float32)
        if w is None:
            n, i = np.array([(n, i) for n in range(1, last + 1) if R[n] - R[n - 1] == 1 for i in range(max(0, n - H), n)]).T
            played, listed = (cal.scored > ends[:-1, None, None]) & (cal.scored <= ends[1:, None, None]), np.isfinite(P[..., 0])
            once = np.column_stack([(played.sum(1) == 1) & played[np.arange(last), R[1:]], np.zeros(last, bool)])
            at, k = np.nonzero(listed[i] & listed[n] & listed[n - 1] & np.take_along_axis(once[n - 1], club[i], 1))
            X = ahead(i[at], k, R[n[at]] - R[i[at]])
            w = np.linalg.solve(X.T @ X + RIDGE * np.eye(X.shape[1]), X.T @ (P[n[at], k, 0] - P[n[at] - 1, k, 0]))
        k = np.flatnonzero(np.isfinite(P[last, :, 0]))
        points = ahead(np.full(len(k) * horizon, last), np.repeat(k, horizon), np.tile(np.arange(1, horizon + 1), len(k))) @ w
        return known[k], np.maximum(0.0, points.reshape(len(k), horizon)) * plays[R[last] + 1:R[last] + 1 + horizon, club[last, k]].T, w

class Prices:
    """The log market values `logs` of each day and app player as the day ended, and what moves them: how far they have come in the last day, the last three and the last week, and one, each once more times the log value,
    for a dear player moves otherwise than a cheap one. `sums` are those of the fit over the weeks that end by each day: from what moves a value at the start of the week to the share it changes by and what moves it at the end, each player counting by his value. `grown` are, for the weeks that end by each day, the values of the men the managers held as the week started, then and as it ended (and one, for a log without such a week): how money grows in their hands."""
    def __init__(self, s: Season) -> None:
        self.panel, self.days = s.prices, np.unique(s.prices.seen // data.DAY)
        self.logs = np.log(s.prices.at((self.days + 1) * data.DAY - 1)[:, :-1, 0])
        self.moves = np.array([self.moved(t, x) for t, x in enumerate(self.logs)])
        self.sums = np.cumsum([self.week(t, x, m) for t, (x, m) in enumerate(zip(self.logs, self.moves))], 0)
        held = data.Panel(s.log, "api_teams", s.apps.of(teams := s.log["api_teams"], "player_id"), len(s.apps), np.ones((len(teams["manager"]), 1))).at((self.days + 1) * data.DAY - 1)[:, :-1, 0]
        self.grown = np.cumsum([(1.0, 1.0)] * WEEK + [np.nansum(np.exp([a, b]) * (h + 0 * a + 0 * b), 1) for a, b, h in zip(self.logs, self.logs[WEEK:], held)], 0)
    def moved(self, t: int, x: Any) -> Any:
        """What moves the log values x of day t."""
        m = np.column_stack([*(x - self.logs[t - g] if t >= g else x * np.nan for g in (1, 3, WEEK)), np.ones(len(x))])
        return np.concatenate([m, m * x[:, None]], 1)
    def week(self, t: int, x: Any, m: Any) -> Any:
        """The sums of the week that ends on day t with the log values x, moved by m: of what moves them at its start with that itself, the share they change by and m."""
        rows = np.column_stack([self.moves[t - WEEK], np.expm1(x - self.logs[t - WEEK]), m, np.exp(self.logs[t - WEEK]) / 1e6]) * (1 if t >= WEEK else np.nan)
        rows = rows[np.isfinite(rows).all(1)]
        return (rows[:, :8] * rows[:, -1:]).T @ rows[:, :-1]
    def at(self, now: float) -> tuple[int, Any, Any]:
        """(the place of the day `now`, its log values so far, what moves them)."""
        t, x = int(np.searchsorted(self.days, self.panel.seen[self.panel.seen <= now][-1] // data.DAY)), np.log(self.panel.at(now)[:-1, 0])
        return t, x, self.moved(t, x)
    def values(self, now: float, days: tuple[int, ...]) -> list[Any]:
        """The expected market value of each app player each of `days` days, whole weeks, after `now` (0), week after week. All the values together stay as they are, as the game's do: what one gains others lose."""
        t, logs, x = self.at(now)
        sums, x, path = self.sums[t - 1] + self.week(t, logs, x), np.nan_to_num(x), [np.exp(logs)]
        w = np.linalg.solve(sums[:, :8] + RIDGE * np.eye(8), sums[:, 8:])
        for _ in range(max(days) // WEEK):
            change, x = np.split(x @ w, [1], 1)
            then = path[-1] * (1 + change[:, 0])
            path.append(then * np.nansum(path[-1]) / np.nansum(then))
        return [path[n // WEEK] for n in days]
