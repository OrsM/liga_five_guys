"""What to fetch, and which parser reads each page. The parsers live with
their provider: ffcore.futbolfantasy, ffcore.laliga_api."""
from __future__ import annotations

from functools import lru_cache

from ffcore.futbolfantasy import (CAL_KEY, FF_CAL_URL, MARKET_URL, POINTS_URL,
                                  TEAM_URL, TEAMS, match_source,
                                  parse_calendar, parse_market, parse_points,
                                  parse_team, played_sources)
from ffcore.laliga_api import (API_LEAGUES_KEY, API_LEAGUES_URL,
                               league_sources, API_PLAYERS_ALL_URL, api_source,
                               parse_api_leagues,
                               parse_api_players_all)
from ffcore.source import Source

__all__ = ["Source", "sources", "source", "source_for"]


@lru_cache(maxsize=None)
def sources(enabled_only: bool = True) -> list[Source]:
    out = [
        Source("market", MARKET_URL, parse_market),
        Source("points", POINTS_URL, parse_points),
    ]
    out += [Source(f"team_{s}", TEAM_URL.format(slug=s),
                   parse_team, cadence="twice_daily")
            for s in TEAMS]
    out += [Source(CAL_KEY, FF_CAL_URL, parse_calendar,
                   cadence="daily", follow=played_sources)]
    out += [Source(API_LEAGUES_KEY, API_LEAGUES_URL,
                   parse_api_leagues, auth=True, follow=league_sources)]
    out += [Source("api_players_all", API_PLAYERS_ALL_URL,
                   parse_api_players_all,
                   cadence="daily", auth=True)]
    return [s for s in out if s.enabled or not enabled_only]


def source_for(key: str) -> Source | None:
    for s in sources(enabled_only=False):
        if s.key == key:
            return s
    return match_source(key) or api_source(key)


def source(key: str) -> Source:
    """The source behind a page fetched before: one must exist."""
    s = source_for(key)
    if s is None:
        raise KeyError("no source for page %r" % key)
    return s


def _selftest() -> None:
    from ffcore.futbolfantasy import (_CAL_FIXTURE, _FIXTURE, _MARKET_FIXTURE,
                                      _POINTS_FIXTURE, parse_starters)
    from ffcore.laliga_api import (_API_LEAGUES_FIXTURE, _API_PLAYERS_ALL_FIXTURE,
                                   parse_api_lineup, parse_api_market,
                                   parse_api_offer)

    assert source("api_market").parse is parse_api_market

    assert not any(s.auth for s in sources() if not s.key.startswith("api_"))
    assert source("api_players_all").parse is parse_api_players_all
    assert source("api_players_all").cadence == "daily"
    assert source("api_players_all").auth is True
    assert source("api_offer_24338726").parse is parse_api_offer
    assert source("match_22421-alaves-getafe").parse is parse_starters
    assert source("api_lineup_38").parse is parse_api_lineup

    follow = source(CAL_KEY).follow
    assert follow is not None
    cal = follow(_CAL_FIXTURE)
    assert [s.key for s in cal] == [s.key for s in played_sources(_CAL_FIXTURE)] \
        and cal, "the calendar follows to the matches it says were played"
    follow = source(API_LEAGUES_KEY).follow
    assert follow is not None
    lgs = follow(_API_LEAGUES_FIXTURE)
    assert [s.key for s in lgs] == [s.key for s in league_sources(
        _API_LEAGUES_FIXTURE)] and lgs, "the leagues list follows to its pages"
    assert all(s.follow is None for s in sources()
               if s.key not in (CAL_KEY, API_LEAGUES_KEY))

    reg = sources()
    assert len(reg) == 5 + len(TEAMS) == 25, len(reg)
    assert {s.cadence for s in reg if s.key.startswith("team_")} \
        == {"twice_daily"}
    assert {s.cadence for s in reg if s.key in ("market", "points")} \
        == {"every_run"}
    assert {s.key for s in reg} >= {"market", "points", "team_barcelona"}
    assert len({s.key for s in reg}) == len(reg)
    assert source("team_celta").parse is parse_team
    assert source_for("gone") is None

    samples = {"market": _MARKET_FIXTURE, "points": _POINTS_FIXTURE,
               CAL_KEY: _CAL_FIXTURE, API_LEAGUES_KEY: _API_LEAGUES_FIXTURE,
               "api_players_all": _API_PLAYERS_ALL_FIXTURE}
    for s in reg:
        html = samples.get(s.key, _FIXTURE)
        assert s.parse(html, "2026-01-01T0000Z", s.key), s.key

    print("sources.py self-test OK")


if __name__ == "__main__":
    _selftest()
