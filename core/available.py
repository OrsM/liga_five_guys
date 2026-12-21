"""What can be bought, apart from what anyone is worth. A player is buyable when he is listed at a price and no other manager owns him; an opponent's listing is on show only, since he lists a
player to sell him back to the game and not to us. Values and forecasts never see this module: it only says which players the decision may choose from."""
from typing import Any

def buyable(listings: list[dict[str, Any]], mine: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(rows we can buy, rows on show only): the market listings split by who owns the player; a player already ours is neither."""
    ours = set(mine)
    rest = [m for m in listings if m["player_name_full"] not in ours]
    return [m for m in rest if not m["by_opponent"]], [m for m in rest if m["by_opponent"]]
