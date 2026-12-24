"""The season 2024-25 as a log for tools/replay.py: a second season to judge the engine on, played to its last jornada.

    python tools/past.py LOG ARCHIVE OUT [SEED]

ARCHIVE holds days.jsonl and weeks.jsonl (github.com/Mixtomeister/laliga-fantasy-api-archive, MIT, cut to what is read here) and es1.json (openfootball's fixtures). From them come the value, club, place and
status of each man a day, his points and minutes in each jornada, and the matches. What the archive lacks is drawn from how LOG, the season being played, went: which free men are on sale, by how dear they are; the bids shown
and what another paid, from the sales there most like each; the start chance the club pages give, by who then played and who had the jornada before; the offers over value; and the five squads and the cash as they stand now, by the rank in value of the men in them. These squads never trade."""
import datetime as dt
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / x) for x in (".", "src")]
from core import clearing, data, forecast, state  # noqa: E402
from ffcore.store import Store  # noqa: E402

MADRID = ZoneInfo("Europe/Madrid")
CLUBS = {"2": ("atletico", "Club Atlético de Madrid"), "3": ("athletic", "Athletic Club"), "4": ("barcelona", "FC Barcelona"), "5": ("betis", "Real Betis Balompié"), "6": ("celta", "RC Celta de Vigo"), "8": ("espanyol", "RCD Espanyol de Barcelona"),
         "9": ("getafe", "Getafe CF"), "13": ("osasuna", "CA Osasuna"), "14": ("rayo-vallecano", "Rayo Vallecano de Madrid"), "15": ("real-madrid", "Real Madrid CF"), "16": ("real-sociedad", "Real Sociedad de Fútbol"), "17": ("sevilla", "Sevilla FC"),
         "18": ("valencia", "Valencia CF"), "19": ("valladolid", "Real Valladolid CF"), "20": ("villarreal", "Villarreal CF"), "21": ("alaves", "Deportivo Alavés"), "28": ("girona", "Girona FC"), "31": ("las-palmas", "UD Las Palmas"), "33": ("mallorca", "RCD Mallorca"), "54": ("leganes", "CD Leganés")}
PLACES = {1: "portero", 2: "defensa", 3: "mediocampista", 4: "delantero"}
STATUS = {"ok": "ok", "injured": "injured", "doubtful": "doubt", "suspended": "suspended"}
LIKE = 15


def rank(values: Any) -> Any:
    """Where each value stands among them, 0 the cheapest and 1 the dearest."""
    return np.argsort(np.argsort(values)) / max(1, len(values) - 1)


class Now:
    """What the season being played teaches of what the archive lacks."""

    def __init__(self, log: str) -> None:
        d = data.load(log)
        s = forecast.Season(d)
        prices = forecast.Prices(s)
        men, ends, bids, over, dear = clearing.Auctions(d, s.apps).known(np.inf)
        rows = []
        for p, end, shown, paid in zip(men.tolist(), ends.tolist(), bids.tolist(), (over / dear).tolist()):
            t = int(np.searchsorted(prices.days, end // data.DAY))
            if t < len(prices.days) and np.isfinite(paid + prices.moves[t, p, 2]):
                known = np.flatnonzero(np.isfinite(prices.logs[t]))
                rows.append((rank(prices.logs[t][known])[known == p][0], prices.moves[t, p, 2], shown, paid))
        self.sales = np.array(rows)
        self.bins = np.histogram(self.sales[:, 0], 20, (0, 1))[0] / len(self.sales)
        self.news = defaultdict[tuple[bool, ...], list[float]](list)
        rounds = s.rounds(np.inf)
        for (_, z), (_, a), (_, b) in zip(rounds, rounds[1:], rounds[2:]):
            was, x, y = (np.nan_to_num(q[:-1, 1]) for q in s.points.at(np.array([z, a, b])))
            page = s.team.at(np.array([a + 2 * data.DAY]))[0][s.slug]
            for k in np.flatnonzero((s.slug >= 0) & np.isfinite(page[:, 0])).tolist():
                self.news[bool(y[k] > x[k]), bool(x[k] > was[k]), bool(page[k, 3] > 0)].append(float(page[k, 0]) * 100)
        place, team = rank(np.nan_to_num(prices.panel.at(np.inf)[:-1, 0])), data.at(d, "api_teams")
        self.cash = float(data.at(d, "api_leagues")["money"][0])
        self.squads = {m: [(float(place[p]), str(s.pos[s.by[p]])) for p, who in zip(s.apps.of(team, "player_id").tolist(), team["manager"].tolist()) if who == m and p >= 0 and s.by[p] >= 0] for m in sorted(set(team["manager"].tolist()))}
        value = {t: v for t, v in zip(d["api_teams"]["player_team_id"].tolist(), d["api_teams"]["market_value"].tolist()) if v}
        self.offers = [m / value[t] for t, m in zip(d["api_offer"]["player_team_id"].tolist(), d["api_offer"]["money"].tolist()) if m > 0 and t in value and .8 < m / value[t] < 1.25]


def main(log: str, archive: str, out: str, seed: str = "0") -> None:
    rng, now, folder = np.random.default_rng(int(seed)), Now(log), Path(archive)
    days = [json.loads(x) for x in (folder / "days.jsonl").open()]
    days = [(dt.date(int(x["day"][8:12]), int(x["day"][12:14]), int(x["day"][15:17])), x["rows"]) for x in days if x["day"] < "archive/202506/01"]
    slugs = {name: slug for slug, name in CLUBS.values()}
    matches = [(i, int(m["round"].split()[1]), slugs[m["team1"]], slugs[m["team2"]], dt.datetime.fromisoformat(m["date"] + "T" + m.get("time", "21:00")).replace(tzinfo=MADRID), "%d-%d" % tuple(m["score"]["ft"]))
               for i, m in enumerate(json.loads((folder / "es1.json").read_text())["matches"])]
    kick = {(n, c): k for _, n, home, away, k, _ in matches for c in (home, away)}
    weeks = {p: {n: (got, mins) for n, got, mins in q} for p, q in next(w["rows"] for w in map(json.loads, (folder / "weeks.jsonl").open()) if w["day"].startswith("archive/202505"))}
    luck: dict[tuple[str, int], float] = defaultdict(rng.random)
    store = Store(Path(out), state.TABLES, state.NUMBERS, anew=True)
    values: dict[dt.date, dict[str, float]] = {}
    squads: dict[str, list[Any]] = {}
    buys = list[dict[str, Any]]()
    for day, rows in days:
        at = dt.datetime.combine(day, dt.time(21, 45), MADRID)
        stamp = at.astimezone(dt.UTC).strftime("%Y-%m-%dT%H%MZ")
        men = {r[0]: r for r in rows if r[2] in PLACES and r[3] in CLUBS and r[5]}
        values[day] = {p: float(r[5]) for p, r in men.items()}
        ids, place = list(men), rank(np.array([r[5] for r in men.values()], float))
        standing = dict(zip(ids, place.tolist()))
        if not squads:
            taken = set[str]()
            for m, want in now.squads.items():
                squads[m] = []
                for q, pos in want:
                    p = min((p for p in ids if p not in taken and forecast.POSITIONS[PLACES[men[p][2]]] == pos), key=lambda p: abs(standing[p] - q))
                    taken.add(p)
                    squads[m].append(men[p])
        store.cover(stamp, 0)

        def show(page: str, got: list[dict[str, Any]], stamp: str = stamp) -> None:
            store.show(stamp, page, stamp, got)

        show("calendario", [dict(match_id=i, jornada=n, home=h, away=a, score=score if k + dt.timedelta(hours=2) < at else "", kickoff=k.isoformat()) for i, n, h, a, k, score in matches])
        show("market", [dict(ff_id=p, name=r[1], position=PLACES[r[2]], value=r[5], club=CLUBS[r[3]][0]) for p, r in men.items()])
        show("api_players_all", [dict(player_id=p, team_id=r[3], market_value=r[5], weeks="") for p, r in men.items()])
        points = []
        for p, r in men.items():
            done = [x for n, x in weeks.get(p, {}).items() if kick[n, CLUBS[r[3]][0]] + dt.timedelta(hours=2) < at]
            points += [dict(ff_id=p, points=sum(x[0] for x in done), games=sum(x[1] > 0 for x in done), season="2024-25", player_name_full=r[1]), dict(ff_id=p, points=r[7] or 0, games="", season="2023-24", player_name_full=r[1])]
        show("points", points)
        for _, (club, _) in CLUBS.items():
            n = min((n for n in range(1, 39) if kick[n, club] > at), key=lambda n: kick[n, club], default=38)
            page = []
            for p, r in men.items():
                if CLUBS[r[3]][0] == club:
                    fit = r[4] == "ok"
                    say = sorted(now.news[weeks.get(p, {}).get(n, (0, 0))[1] > 0, weeks.get(p, {}).get(n - 1, (0, 0))[1] > 0, fit] or [0.0])
                    page.append((say[int(luck[p, n] * len(say))], p, r))
            page.sort(key=lambda x: (-x[0], x[1]))
            show("team_" + club, [dict(team_slug=club, player_slug=p, player_name=r[1], role="starter" if i < 11 else "sub", start_pct=chance, status=STATUS.get(r[4], "ok")) for i, (chance, p, r) in enumerate(page)])
        held = {r[0] for squad in squads.values() for r in squad}
        free = [p for p in ids if p not in held]
        weight = np.array([now.bins[min(19, int(standing[p] * 20))] for p in free])
        crowd = np.histogram([standing[p] for p in free], 20, (0, 1))[0]
        weight = weight / np.maximum(1, crowd[[min(19, int(standing[p] * 20)) for p in free]])
        close, week = dt.datetime.combine(day, dt.time(22, 24), MADRID), values.get(day - dt.timedelta(days=7), {})
        market = []
        for p in rng.choice(free, 13, False, weight / weight.sum()).tolist():
            moved = float(np.log(men[p][5] / week[p])) if week.get(p) else 0.0
            far = ((now.sales[:, 0] - standing[p]) / now.sales[:, 0].std()) ** 2 + ((now.sales[:, 1] - moved) / now.sales[:, 1].std()) ** 2
            _, _, shown, over = now.sales[rng.choice(np.argsort(far)[:LIKE])]
            market.append(dict(market_id="%s-%s" % (day, p), player_id=p, player_name=men[p][1], player_name_full=men[p][1], market_value=men[p][5], sale_price=men[p][5], seller=state.GAME, status="on_sale", expires_at=close.isoformat(), bids=shown, bid_money=""))
            if over > 0:
                buys.append(dict(kind="buy", player_id=p, at=(close + dt.timedelta(minutes=1)).isoformat(), amount=round(over * men[p][5])))
        show("api_market", market)
        show("api_activity_0", [b for b in buys if b["at"] < at.isoformat()][-60:] or [dict(kind="joined", player_id="", at=at.isoformat(), amount="")])
        show("api_leagues", [dict(money=now.cash, team_value="")])
        teams = [dict(manager=m, player_id=r[0], player_name=r[1], player_name_full=r[1], market_value=values[day].get(r[0], r[5]), player_team_id="t" + r[0]) for m, squad in squads.items() for r in squad]
        show("api_teams", teams)
        show("api_offer_1", [dict(player_team_id=r["player_team_id"], money=round(r["market_value"] * o), status="drawn", expires_at="") for r, o in zip(teams, rng.choice(now.offers, len(teams)).tolist())])
        show("api_lineup_1", [dict(player_id=r["player_id"]) for r in teams if r["manager"] == state.ME][:11])
    store.save()
    print("%s: %d days, %d sales another won of %d" % (out, len(days), len(buys), 13 * len(days)))


if __name__ == "__main__":
    main(*sys.argv[1:])
