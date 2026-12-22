"""The best eleven, of one squad or of many at once."""
from typing import Any
import numpy as np

PLACES = np.array(["DEF", "MED", "DEL", "POR"])
FORMATIONS = np.array([(3, 4, 3, 1), (3, 5, 2, 1), (4, 3, 3, 1), (4, 4, 2, 1), (4, 5, 1, 1), (5, 3, 2, 1), (5, 4, 1, 1)])

def best(pos: Any, e: Any, has: Any, later: bool) -> tuple[Any, Any]:
    """The best eleven of each squad: (its points in each round, who plays the first). `pos` and `e` (points a round) have a row a player, `has` a row a squad, true for its players; the answers are [squad, round] and [squad, player].
    A man missing scores 0 where one can still be bought in time: in every round but the first and, if a close comes `later` than this one and before its lock, there too. A round with no eleven scores 0 and nobody plays, as the game pays it."""
    gap, lines = np.where((np.arange(e.shape[1]) > 0) | later, 0.0, -np.inf), []
    for place, most in zip(PLACES, FORMATIONS.max(0).tolist()):
        at = np.flatnonzero(pos == place)
        _, first, same = np.unique(has[:, at] @ 2.0 ** np.arange(len(at)), return_index=True, return_inverse=True)
        men = np.where(has[first][:, at].T[..., None], e[at, None], -np.inf)
        lines.append(-np.sort(-np.concatenate([men, np.broadcast_to(gap, (most, *men.shape[1:]))]), 0)[:most].cumsum(0).take(same, 1))
    totals = np.array([lines[0][a - 1] + lines[1][b - 1] + lines[2][c - 1] for a, b, c, _ in FORMATIONS])
    points, places, turn = totals.max(0) + lines[3][0], FORMATIONS[totals[..., 0].argmax(0)] @ (PLACES[:, None] == pos), np.argsort(np.argsort(-e[:, 0], kind="stable"))
    better = has @ ((pos[:, None] == pos) & (turn[:, None] < turn)).astype(float)
    return np.maximum(0.0, points), has & (better < places) & (points[:, :1] > -np.inf)
