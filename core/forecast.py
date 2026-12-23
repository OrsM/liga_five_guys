"""Each player's points in each of the rounds to come, forecast directly: one ridge regression over every round ahead at once, from generic summaries of every series we hold on him (points and games
of this season and the last, the team pages' start chance, status and role: latest, his own average, the last few rounds) and the fixture of the round forecast (home or away, both clubs' strength).
Rounds are the last snapshot of each round, so every target is exactly one round's points; and each player's market value in the weeks to come. Nothing here knows about the account."""
from typing import Any
import numpy as np
from . import data

H, BACK, RIDGE, WEEK, GAP = 6, 3, 3.0, 7, 4 * data.DAY
POSITIONS, STATUS = {"portero": "POR", "defensa": "DEF", "mediocampista": "MED", "delantero": "DEL"}, ("ok", "injured", "suspended")

def learn(X: Any, y: Any, g: Any) -> Any:
    """The weights that predict any quantity `y` from features `X`, the last of which is one: a ridge, scaled and shifted by the line that takes what it predicts out of sample (each group `g` of rows, say
    one round, together in X and left out of its own fit) to what came out. That shrinks the forecasts that have not earned their size, so a plan that picks the most extreme is not picking the most flattered."""
    cuts = np.flatnonzero(np.diff(g)) + 1
    parts = [(x, x.T @ x, x.T @ z) for x, z in zip(np.split(X, cuts), np.split(y, cuts))]
    A, B = sum((a for _, a, _ in parts), RIDGE * np.eye(X.shape[1])), sum((b for _, _, b in parts), np.zeros(X.shape[1]))
    scale, shift = np.polyfit(np.concatenate([x @ np.linalg.solve(A - a, B - b) for x, a, b in parts]), y, 1)
    return scale * np.linalg.solve(A, B) + shift * (np.arange(X.shape[1]) == X.shape[1] - 1)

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
        rows = np.flatnonzero((self.seen <= now) & np.isfinite(self.kick))
        last = np.unique(self.match[rows][::-1], return_index=True)[1]
        rows = rows[::-1][last]
        kicks = {j: np.sort(self.kick[rows][self.round[rows] == j]) for j in set(self.round[rows].tolist())}
        return {j: max(np.split(ks, np.flatnonzero(np.diff(ks) > GAP) + 1), key=len).tolist() for j, ks in kicks.items()}

class Season:
    """What the log says of each man (a player of futbolfantasy: his place among `men`), of each app player (among `apps`) and of the clubs at every moment, as arrays made once. Whatever is asked of it `now` (a minute) rests on what was shown by then alone."""
    def __init__(self, d: data.Log) -> None:
        self.log, points, team, market, prices = d, *(d[t] for t in ("points", "team", "market", "api_players_all"))
        self.men, self.apps, self.slugs = data.Axis((market, "ff_id"), (points, "ff_id")), data.Axis(*((d[t], "player_id") for t in ("api_players_all", "api_teams", "api_market"))), data.Axis((team, "player_slug"))
        self.clubs = data.Axis((market, "club"), (d["calendario"], "home"), (d["calendario"], "away"))
        self.calendar, of, won = Calendar(d, self.clubs), self.men.of(points, "ff_id"), np.nan_to_num(np.column_stack([points["points"], points["games"]]))
        this = points["season"] == max(points["season"])
        self.before = of[~this], won[~this], d.minutes[points.held["observed_at"]][~this]
        self.points = data.Panel(d, "points", np.where(this, of, -1), len(self.men), won)
        self.market = data.Panel(d, "market", self.men.of(market, "ff_id"), len(self.men), np.column_stack([np.nan_to_num(market["value"]), self.clubs.of(market, "club")]))
        self.prices = data.Panel(d, "api_players_all", self.apps.of(prices, "player_id"), len(self.apps), prices["market_value"][:, None])
        self.team = data.Panel(d, "team", self.slugs.of(team, "player_slug"), len(self.slugs), np.column_stack([np.nan_to_num(team["start_pct"]), np.ones(len(team["role"])), team["role"] == "starter", *(team["status"] == x for x in STATUS)]).astype(np.float16))

    def news(self, moments: Any, slug: Any) -> Any:
        """What the team pages said at each of `moments` of the men with the slugs `slug`: start chance, 1, starter, each of STATUS; one with no start chance, or on no page, is out."""
        return np.nan_to_num(self.team.at(moments)[:, slug]).astype(float) / [100, 1, 1, *(1 for _ in STATUS)]

    def rounds(self, now: float) -> list[tuple[int, float]]:
        """[(round, minute)]: for each finished jornada, the first points snapshot after it. A jornada is finished when most of its matches have a score and none without one is
        within GAP: a match moved further away is not waited for, as the app does not, nor one whose score never comes."""
        out = list[tuple[int, float]]()
        for j, end in sorted(self.calendar.done.items(), reverse=True):
            t = next((t for t in self.points.seen.tolist() if t >= end), np.inf)
            if t <= now and all(t < x for _, x in out):
                out.insert(0, (j, t))
        return out

    def news_at(self, h: list[tuple[int, float]], now: float) -> list[float]:
        """A moment for each round of `h`: as long after the round's end as the last team news `now` is after the last one's, but before the first score of the next round. A past round is then learned from with news as
        fresh as today's, and never with news of the matches it forecasts."""
        news, first = self.team.seen[self.team.seen <= now][-1], self.calendar.scored.min(1)
        return [max(t, min(t + news - h[-1][1], first[j + 1] - 1 if j + 1 < len(first) and first[j + 1] <= now else news)) for j, t in h[:-1]] + [max(news, h[-1][1])]

    def expected(self, now: float, block: dict[int, list[float]], pos: Any, slug: Any, horizon: int) -> tuple[Any, Any]:
        """(the men forecast, their expected points in each of the `horizon` rounds after the last finished one), each round on its own fixture (none without one), one further off than `H` otherwise as `H` is: one fit over every (round, rounds ahead) pair of
        the log, for the players whose club played that round's match and no other between its two snapshots. `block` is what `Calendar.blocks` says, `pos` each man's position, "" if not known, and `slug` his team-page slug."""
        h = self.rounds(now)
        last, R, ends, news = len(h) - 1, np.array([j for j, _ in h]), np.array([t for _, t in h]), np.array(self.news_at(h, now))
        P, S, N = self.points.at(ends)[:, :-1], self.news(ends, slug), self.news(news, slug)
        market, cal = self.market.at(np.maximum(news, self.market.seen[0]))[:, :-1], self.calendar
        nowhere, shown = len(self.clubs), np.isfinite(market[..., 0])
        value, club = np.nan_to_num(market[..., 0]), np.where(shown, np.nan_to_num(market[..., 1]), nowhere).astype(int)
        power = np.zeros((last + 1, nowhere + 1))
        for i in range(last + 1):
            has, total = np.bincount(club[i][shown[i]], minlength=nowhere + 1) > 0, np.log(np.bincount(club[i], value[i], nowhere + 1) + 1)
            power[i, has] = total[has] - total[has].mean()
        size, m = (max(cal.rounds, R[-1] + horizon + 1), nowhere + 1), cal.shown(now)
        rival, home, plays = np.full(size, nowhere), np.full(size, 0.5), np.zeros(size, bool)
        to_come = cal.open[m] & (np.isnan(cal.kick[m]) | (cal.kick[m] <= np.array([block.get(j, [np.nan])[-1] for j in cal.round[m].tolist()])))
        for (us, them), at_home in ((cal.sides, 1.0), (cal.sides[::-1], 0.0)):
            rival[cal.round[m], us[m]], home[cal.round[m], us[m]], plays[cal.round[m], us[m]] = them[m], at_home, to_come
        before, (who, was, when) = np.zeros((len(self.men), 2)), self.before
        before[who[when <= now]] = was[when <= now]
        place, known, score = np.column_stack([pos == q for q in POSITIONS.values()]).astype(float), pos != "", np.where(cal.scored <= now, cal.scored, np.inf)
        there, rows = np.isfinite(P[..., 0]), np.arange(BACK, last + 1)
        (p, g), (was_p, was_g), one = np.moveaxis(np.nan_to_num(P[rows]), 2, 0), np.moveaxis(np.nan_to_num(P[rows - BACK]), 2, 0), np.ones((len(rows), len(self.men)))
        total, of = np.cumsum(np.concatenate([S[:1] * 0, S]), 0), rows[:, None, None]
        x = np.concatenate([np.stack([p / R[rows, None], g / R[rows, None], (p - was_p) / BACK, (g - was_g) / BACK, p / np.maximum(g, 1) * (g > 0), one * before[:, 0], one * before[:, 1], np.sqrt(value[rows] / 1e6)], 2),
                            N[rows], (total[rows] + N[rows]) / (of + 1), (total[rows] - total[rows - BACK + 1] + N[rows]) / BACK, np.broadcast_to(place, (len(rows), *place.shape))], 2)
        def ahead(i: Any, ks: Any, r: Any) -> Any:
            """What is known of each of the men ks at round i (the last news of him from the ninth on, his start chance first), with the fixture of r rounds later scaled by the start chance, and the news once more as it fades with every round."""
            of, c = np.minimum(r, H), club[i, ks]
            out = np.empty((len(ks), x.shape[2] + 11))
            out[:, :-11] = x.reshape(-1, x.shape[2]).take((i - BACK) * x.shape[1] + ks, 0)
            a = out[:, 8:14]
            out[:, -11:-5], out[:, -5], out[:, -1] = a / of[:, None], of, 1.0
            out[:, -4], out[:, -3], out[:, -2] = a[:, 0] * home[R[i] + r, c], a[:, 0] * power[i, c], a[:, 0] * power[i, rival[R[i] + r, c]]
            return out
        n, i = np.array([(n, i) for n in range(BACK + 1, last + 1) if R[n] - R[n - 1] == 1 for i in range(max(BACK, n - H), n)]).T
        played = (score > ends[:-1, None, None]) & (score <= ends[1:, None, None])
        once = np.column_stack([(played.sum(1) == 1) & played[np.arange(last), R[1:]], np.zeros(last, bool)])
        at, ks = np.nonzero(known & there[i] & there[n] & there[n - 1] & np.take_along_axis(once[n - 1], club[i], 1))
        n, i, who = n[at], i[at], np.flatnonzero(known & there[last])
        w = learn(ahead(i, ks, R[n] - R[i]), P[n, ks, 0] - P[n - 1, ks, 0], n)
        rounds = np.arange(1, horizon + 1)
        points = (ahead(np.full(len(who) * horizon, last), np.repeat(who, horizon), np.tile(rounds, len(who))) @ w).reshape(len(who), horizon)
        return who, np.maximum(0.0, points) * plays[R[last] + rounds][:, club[last, who]].T

class Prices:
    """The market values of each day and app player, asked in time order, and what moves them, `features`: how far his log value and his record of points and games have moved in the last day, the last three and the last week, his start chance, and one. An evening
    adds its day, and what the links it changes say of the days before: `A` and `B` are the sums of the fit over the weeks whose end is a day gone by."""
    def __init__(self, s: Season) -> None:
        self.season, size = s, len(s.apps)
        self.days, self.links = np.unique(s.prices.seen // data.DAY), np.full((2, size), -1)
        self.series, self.features, self.n = np.full((len(self.days), size, 3), np.nan), np.full((len(self.days), size, 11), np.nan), 0
        self.A, self.B = np.zeros((22, 22)), np.zeros((22, 23))

    def fill(self, first: int, now: float, who: Any) -> None:
        """The days from the first on, for the players `who`, as they stood at the end of each, the last one `now`."""
        t, (by, slug), s = np.arange(first, self.n), self.links[:, who], self.season
        ends = np.minimum((self.days[t] + 1) * data.DAY - 1, now)
        self.series[t[:, None], who] = np.concatenate([np.log(s.prices.at(ends)[:, who]), np.nan_to_num(s.points.at(ends)[:, by])], 2)
        moved = [self.series[t[:, None], who] - np.where((t >= g)[:, None, None], self.series[(t - g)[:, None], who], np.nan) for g in (1, 3, WEEK)]
        self.features[t[:, None], who] = np.concatenate([*moved, s.news(ends, slug)[..., :1], np.ones((len(t), len(who), 1))], 2)

    def twice(self, t: Any, who: Any) -> Any:
        """The features of the players on the days t, and each once more times the log value: a dear player moves otherwise than a cheap one."""
        x = self.features[t][:, who]
        return np.concatenate([x, x * self.series[t][:, who, :1]], 2)

    def sums(self, end: int, first: int, who: Any) -> tuple[Any, Any]:
        """The sums of the fit over the players `who` and the weeks that end on the days from `first` up to `end`: from the features at the start of the week to the share his value changes by and the features at its end, each player counting by his value."""
        A, B = np.zeros_like(self.A), np.zeros_like(self.B)
        for t in (np.arange(a, min(a + 2 * WEEK, end)) for a in range(max(first, WEEK), end if len(who) else 0, 2 * WEEK)):
            X, Y, was = self.twice(t - WEEK, who), self.twice(t, who), self.series[t - WEEK][:, who, 0]
            ok = np.isfinite(X).all(2) & np.isfinite(Y).all(2)
            weighed = (X[ok] * np.exp(was[ok])[:, None] / 1e6).T
            A += weighed @ X[ok]
            B += weighed @ np.column_stack([np.expm1((self.series[t][:, who, 0] - was)[ok]), Y[ok]])
        return A, B

    def step(self, now: float, by: Any, slug: Any) -> None:
        """On to `now`, when each app player is the man `by` and each man has the team-page slug `slug`."""
        links, everyone, gone = np.array([by, np.append(slug, -1)[by]]), np.arange(len(by)), max(self.n - 1, 0)
        other = np.flatnonzero((links != self.links).any(0))
        self.A, self.B = (x - y for x, y in zip((self.A, self.B), self.sums(gone, 0, other)))
        self.links, self.n = links, int(np.searchsorted(self.days, self.season.prices.seen[self.season.prices.seen <= now][-1] // data.DAY, "right"))
        self.fill(0, now, other)
        self.fill(gone, now, everyone)
        for first, end, who in ((0, gone, other), (gone, self.n - 1, everyone)):
            self.A, self.B = (x + y for x, y in zip((self.A, self.B), self.sums(end, first, who)))

    def values(self, days: tuple[int, ...]) -> list[Any]:
        """The expected market value of each app player each of `days` days, whole weeks, after the last snapshot (0: now), week after week: one ridge on every week of the log gives the share his value changes by in a week and the features at its end,
        from those at its start. All the values together stay as they are, as the game's do: what one gains others lose."""
        everyone = np.arange(self.links.shape[1])
        A, B = (x + y for x, y in zip((self.A, self.B), self.sums(self.n, self.n - 1, everyone)))
        w, x, path = np.linalg.solve(A + RIDGE * np.eye(len(A)), B), np.nan_to_num(self.twice(np.array([self.n - 1]), everyone)[0]), [np.exp(self.series[self.n - 1, :, 0])]
        for _ in range(max(days) // WEEK):
            change, x = np.split(x @ w, [1], 1)
            then = path[-1] * (1 + change[:, 0])
            path.append(then * np.nansum(path[-1]) / np.nansum(then))
        return [path[n // WEEK] for n in days]
