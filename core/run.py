"""One run: log -> plan, printed as JSON."""
from typing import Any
import json
import sys
from . import board, data, plan, state

def main(path: str, cache: str, out: str | None = None) -> None:
    d = data.load(path, state.TABLES, cache, history=("points", "team", "api_players_all", "calendario", "api_market", "api_activity"))
    acc = state.account(d)
    p = plan.make(d, left=acc["rounds_left"])
    bid = {m["name"]: m for m in p["market"]}
    if out:
        json.dump(board.make(p, acc["cut"]), open(out, "w"), indent=1, ensure_ascii=False, default=float)
    def show(w: float, x: Any) -> dict[str, Any]:
        return dict(gain=round(w - p["stand"], 1), accept=sorted(x[0]), buy=[dict(name=n, bid=round(bid[n]["price"]), over_ask=round(bid[n]["bid"], 3), win=round(bid[n]["win"], 2)) for n in sorted(x[1])])
    print(json.dumps(dict(cut=acc["cut"], cash=acc["cash"], rounds_left=acc["rounds_left"], beta=round(p["beta"], 3), unlinked=[r["name"] for r in p["squad"] if not r["pos"]],
                          opponent_listings=sorted(m["name"] for m in p["shown"]), best=show(*p["chosen"]), next=[show(*t) for t in p["top"][1:6]]), indent=1, ensure_ascii=False))

if __name__ == "__main__":
    main(*sys.argv[1:4])
