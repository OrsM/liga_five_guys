"""The chance of each manager to finish the league first (#164), from the table, the squads as they stand and what this league and the season replays have shown of how a squad's strength turns into points.

A squad's `strength` is what the engine expects its best eleven to make a jornada, over the horizon. The lead of one squad on another is worth WORTH points a jornada for each point of strength (fitted on J8-J16 of 2026-27, five managers,
23 Dec 2026: .92, se .18, the same one jornada ahead and eight), and it CLOSES by that factor each jornada: the engine played from today's squads to the end of 2024-25 (three markets, five starts) left the owner's 3.9 a jornada behind
Burton's over 21 jornadas where they start 11.4 behind, for a squad near the best there is has less to gain. LUCK is the spread of one manager's points in one jornada about that, DRIFT how far a squad's strength strays from its course.
So it says what happens if the owner makes the board's moves and the others trade as well as they have so far; at the owner's own pace of August to December the lead of the first would grow instead."""
from collections.abc import Sequence
from typing import Any

import ingest
from unlike import unlike  # noqa: F401  # puts core/ on the path
import numpy as np
from core import data, forecast, lineup, plan, state

WORTH, WORTH_SE, CLOSES, LUCK, DRIFT = 0.92, 0.18, 0.87, 10.4, 3.0
JORNADAS, DRAWS = 38, 40000


def strengths(names: list[str]) -> tuple[list[float], int]:
    """(the strength of the squad of each of the managers, the jornadas left), from the log as it stands. A squad short of an eleven has that of the men it has."""
    d = data.load(str(ingest.TIDY / ingest.LOG))
    known: dict[str, Any] = next(plan.walk(forecast.Season(d), plan.looks(d)[-1:]))

    def of(name: str) -> float:
        men = [known["by"].get(r["player_id"]) for r in state.account(d, who=name)["squad"]]
        men = [k for k in men if k in known["e"]]
        pos, e = np.array([known["pos"][k] for k in men]), np.array([known["e"][k] for k in men])
        return float(np.mean([lineup.best(pos, e[:, n])[0] or e[:, n].sum() for n in range(known["horizon"])])) if men else 0.0
    return [of(n) for n in names], JORNADAS - int(known["jornada"]) + 1


def chances(points: Sequence[float], strength: Sequence[float], left: int) -> list[float]:
    """The chance of each to have the most points after the `left` jornadas, over DRAWS seasons, the same draws every time."""
    rng, n = np.random.default_rng(164), len(points)
    lead = np.array(strength) - np.mean(strength)
    worth = rng.normal(WORTH, WORTH_SE, (DRAWS, 1))
    course = float(np.sum(CLOSES ** np.arange(1, left + 1)))
    end = np.array(points) + worth * (lead * course + rng.normal(0, DRIFT, (DRAWS, n)) * left) + rng.normal(0, LUCK * max(left, 1e-9) ** 0.5, (DRAWS, n))
    return [float(x) for x in np.bincount(end.argmax(1), minlength=n) / DRAWS]


def title(table: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The league table (act.race) with each manager's `strength` and `first`, the chance to finish first."""
    strength, left = strengths([t["name"] for t in table])
    return [dict(t, strength=s, first=c) for t, s, c in zip(table, strength, chances([t["points"] for t in table], strength, left))]


def _selftest() -> None:
    even = chances([100, 100], [60, 60], 20)
    assert abs(even[0] - 0.5) < 0.01 and abs(sum(even) - 1) < 1e-9
    assert chances([100, 100], [60, 60], 20) == even, "the same squads give the same chance"
    behind, stronger, late = (chances(p, s, n)[0] for p, s, n in (([88, 100], [60, 60], 20), ([88, 100], [75, 60], 20), ([88, 100], [60, 60], 1)))
    assert late < behind < 0.5 < stronger, (late, behind, stronger)
    assert chances([99, 100], [90, 50], 0) == [0.0, 1.0], "after the last jornada the table is the answer"
    print("odds self-test OK")


if __name__ == "__main__":
    _selftest()
