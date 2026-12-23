"""The best eleven, of one squad or of many at once, and what it is with one man less or one more, without counting it anew."""
from typing import Any
import numpy as np

PLACES = np.array(["DEF", "MED", "DEL", "POR"])
FORMATIONS = np.array([(3, 4, 3, 1), (3, 5, 2, 1), (4, 3, 3, 1), (4, 4, 2, 1), (4, 5, 1, 1), (5, 3, 2, 1), (5, 4, 1, 1)])
NONE, MOST = -200.0, FORMATIONS.max(0)
PLACE, RANK = np.repeat(np.arange(4), MOST + 1), np.concatenate([np.arange(m + 1) for m in MOST])
FIELD, LAST = (RANK < FORMATIONS[:, PLACE]).T.astype(np.float32), np.cumsum([0, *MOST + 1])[:4, None] + FORMATIONS.T - 1
WAYS = [(np.array([np.resize(np.flatnonzero(FORMATIONS[:, q] == n), 7 if q == 3 else 3) for n in np.unique(FORMATIONS[:, q])]), np.unique(LAST[q])) for q in range(4)]

def places(pos: Any) -> Any:
    """The number of each place in PLACES."""
    return (pos[:, None] == PLACES).argmax(1)

def tops(men: list[Any]) -> tuple[Any, Any]:
    """The points of the best men of each squad for each place, best first, one more than an eleven fields, and of each formation: [squad, round, man] and [squad, round, formation]. `men` has the points of the men for each place, [squad, round, man], at least one more than an eleven fields.
    A man missing scores 0 where one can still be bought in time: in every round but the first and, if a close comes later than this one and before its lock, there too. Elsewhere he scores NONE, more than an eleven can make up for."""
    top = np.concatenate([-np.sort(-x, 2)[:, :, :most + 1] for x, most in zip(men, MOST)], 2)
    return top, (top.reshape(-1, len(PLACE)) @ FIELD).reshape(*top.shape[:2], -1)

def changed(top: Any, points: Any, men: list[Any], more: bool) -> Any:
    """The points of the best eleven of each squad with each of `men` ([squad, round, man] for each place, given the `tops`) one `more`, or gone and the next best in his place: [squad, round, man]."""
    out, points = [], points.transpose(2, 0, 1)
    for (some, last), e in zip(WAYS, men):
        ways, seat = points[some].max(1)[..., None], top[:, :, last + (not more)].transpose(2, 0, 1)[..., None]
        out.append((ways + (np.maximum(0, e - seat) if more else np.minimum(0, seat - e))).max(0))
    return np.concatenate(out, 2)

def best(pos: Any, e: Any, has: Any, later: bool) -> tuple[Any, Any]:
    """The best eleven of each squad: (its points in each round, who plays the first): [squad, round] and [squad, player]. `pos` and `e` (points a round) have a row a player, `has` a row a squad. A round with no eleven (see `tops`) scores 0 and nobody plays, as the game pays it."""
    gap = np.where((np.arange(e.shape[1]) > 0) | later, 0.0, NONE)[:, None]
    points = tops([np.concatenate([np.where(has[:, None, pos == q], e[pos == q].T, gap), np.broadcast_to(gap, (len(has), len(gap), most + 1))], 2, dtype=np.float32) for q, most in zip(PLACES, MOST)])[1]
    places, turn = FORMATIONS[points[:, 0].argmax(1)] @ (PLACES[:, None] == pos), np.argsort(np.argsort(-e[:, 0], kind="stable"))
    better = has @ ((pos[:, None] == pos) & (turn[:, None] < turn)).astype(float)
    return np.maximum(0.0, points.max(2)), has & (better < places) & (points[:, :1].max(2) > NONE / 2)
