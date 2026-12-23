"""The best eleven, of one squad or of many at once, and what it is with one man less or one more, without counting it anew."""
from typing import Any
import numpy as np

PLACES = np.array(["DEF", "MED", "DEL", "POR"])
FORMATIONS = np.array([(3, 4, 3, 1), (3, 5, 2, 1), (4, 3, 3, 1), (4, 4, 2, 1), (4, 5, 1, 1), (5, 3, 2, 1), (5, 4, 1, 1)])
NONE, MOST = -200.0, FORMATIONS.max(0)
FIELD, FIRST = np.concatenate([np.arange(most + 1) < FORMATIONS[:, q, None] for q, most in enumerate(MOST)], 1).T.astype(np.float32), np.cumsum([0, *MOST + 1])
WAYS = [(np.array([np.resize(np.flatnonzero(FORMATIONS[:, q] == n), 7 if q == 3 else 3) for n in np.unique(FORMATIONS[:, q])]), FIRST[q] + np.unique(FORMATIONS[:, q]) - 1) for q in range(4)]

def elevens(top: Any) -> Any:
    """The points of each formation, given the best men of each place (`decide.Table.tops`): [formation, squad, round]."""
    return (top.reshape(-1, len(FIELD)) @ FIELD).T.reshape(len(FORMATIONS), *top.shape[:2])

def paid(points: Any) -> Any:
    """What the best of `points`, by its first axis, brings: nothing with a man short, and a thousandth of what it is short of less, so that each man who fills a place counts though he makes no eleven alone."""
    return np.maximum(best := points.max(0), best / 1000)

def changed(top: Any, men: list[Any], more: bool) -> Any:
    """What each of `men` ([squad, round, man] for each place) one `more`, or gone and the next best in his place, changes in what the best eleven of each squad is `paid` in all rounds, given its `tops`: [squad, man]."""
    points, out = elevens(top), []
    for (some, last), e in zip(WAYS, men):
        ways, seat = points[some].max(1)[..., None], top[:, :, last + (not more)].transpose(2, 0, 1)[..., None]
        out.append(paid(ways + (np.maximum(0, e - seat) if more else np.minimum(0, seat - e))) - paid(points)[..., None])
    return np.concatenate(out, 2).sum(1, dtype=float)

def best(pos: Any, e: Any) -> tuple[float, Any]:
    """The best eleven of one squad in one round: its points and who plays; with no eleven 0 and nobody, as the game pays it. `pos` and `e` (points) have a row a player."""
    before = (pos[:, None] == pos) & ((e > e[:, None]) | (e == e[:, None]) & np.tri(len(e), k=-1, dtype=bool))
    ways = before.sum(1) < FORMATIONS @ (PLACES[:, None] == pos)
    points = np.where(ways.sum(1) == 11, ways @ e, -np.inf)
    return max(0.0, float(points.max())), ways[points.argmax()] & (points.max() > -np.inf)
