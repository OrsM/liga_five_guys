"""The best eleven, of one squad or of many at once, and what it is with one man less or one more, without counting it anew."""
from typing import Any
import numpy as np

PLACES = np.array(["DEF", "MED", "DEL", "POR"])
FORMATIONS = np.array([(3, 4, 3, 1), (3, 5, 2, 1), (4, 3, 3, 1), (4, 4, 2, 1), (4, 5, 1, 1), (5, 3, 2, 1), (5, 4, 1, 1)])
NONE, APART, MOST = -200.0, np.float32(1000), FORMATIONS.max(0)
PLACE, RANK = np.repeat(np.arange(4), MOST + 1), np.concatenate([np.arange(m + 1) for m in MOST])
FIELD, LAST = (RANK < FORMATIONS[:, PLACE]).T.astype(np.float32), np.cumsum([0, *MOST + 1])[:4, None] + FORMATIONS.T - 1

def places(pos: Any) -> Any:
    """The number of each place in PLACES."""
    return (np.asarray(pos)[:, None] == PLACES).argmax(1)

def tops(pos: Any, e: Any, has: Any, later: bool) -> tuple[Any, Any]:
    """The points of the best men of each squad for each place, best first, one more than an eleven fields, and of each formation: [squad, round, man] and [squad, round, formation]. `pos` and `e` (points a round) have a row a player, `has` a row a squad, true for its players.
    A man missing scores 0 where one can still be bought in time: in every round but the first and, if a close comes `later` than this one and before its lock, there too. Elsewhere he scores NONE, more than an eleven can make up for."""
    gap, at = np.where((np.arange(e.shape[1]) > 0) | later, 0, NONE).astype(np.float32), np.append(places(pos), PLACE)
    men = np.where(np.append(has, np.zeros((len(has), len(PLACE)), bool), 1)[:, None], np.append(e, np.zeros((len(PLACE), e.shape[1])), 0).T.astype(np.float32), gap[:, None])
    top = APART * PLACE - np.sort(APART * at - men, 2)[:, :, np.searchsorted(np.sort(at), PLACE) + RANK]
    return top, top @ FIELD

def less(top: Any, at: Any, e: Any) -> Any:
    """What each formation loses with each man, of place `at`, when the next best takes his: [squad, round, man, formation]. `e` is [squad or 1, round, man], what he scores there, NONE where the squad lacks him."""
    return np.minimum(0, top[:, :, LAST[at] + 1] - e[..., None])

def more(top: Any, at: Any, e: Any) -> Any:
    """What each formation gains with each man more, as `less` has them."""
    return np.maximum(0, e[..., None] - top[:, :, LAST[at]])

def best(pos: Any, e: Any, has: Any, later: bool) -> tuple[Any, Any]:
    """The best eleven of each squad: (its points in each round, who plays the first): [squad, round] and [squad, player]. A round with no eleven (see `tops`) scores 0 and nobody plays, as the game pays it."""
    points = tops(pos, e, has, later)[1]
    places, turn = FORMATIONS[points[:, 0].argmax(1)] @ (PLACES[:, None] == pos), np.argsort(np.argsort(-e[:, 0], kind="stable"))
    better = has @ ((pos[:, None] == pos) & (turn[:, None] < turn)).astype(float)
    return np.maximum(0.0, points.max(2)), has & (better < places) & (points[:, :1].max(2) > NONE / 2)
