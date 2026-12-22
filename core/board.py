"""The plan in the shape the service reads (`decisions.json`): cash, the next deadlines, one row for each player on sale and each standing offer, what to do now (the rows of the plan, sales first, then
the placed bids to withdraw, bids by what each adds, and once no close is left before the lock the swaps from the eleven set to the best one), and the squad with its best eleven. Players are named as the app shows them. The moves are the plan's; what is decided here is whether a placed bid stands, and which swaps lead to that eleven."""
from typing import Any
import datetime as dt
import numpy as np
from . import decide, lineup

def utc(t: dt.datetime) -> str:
    """An aware moment as the board writes it."""
    return t.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%MZ")

def make(p: dict[str, Any]) -> dict[str, Any]:
    """The board dict for plan `p` (from plan.make). An amount to bid is rounded up to 0.01 million; `placed` is our bid as it stands, `value` the bid the app proposes, `settled` when its chance, in whole percent, is not below the advised one, `at_value` when that holds of the value and it costs no more. Once no close is left before the lock, an offer that `pays` is one of the sales that clear the debt at the least cost: only those leave the eleven, any other can wait for after the lock. With no points ahead of anybody, the season over, no swap is made."""
    acc, search, last, (worth, (sold, bought)) = p["acc"], p["search"], not decide.closes(p["close"], p["lock"]), p["chosen"]
    pays, shown = search.owed() if last else frozenset[str](), {r["player_name_full"]: r["player_name"] for r in acc["squad"] + acc["market"]}
    def gain(other: decide.Plan, plan: bool, left: dict[str, Any] | None = None) -> float | None:
        """The worth of the chosen plan with a move less without it, the other moves unchanged, `other` being the plan on the other side of the move, our bid on `left` as it was placed; None when that is not allowed."""
        at = decide.Search(search.squad, p["offers"], [dict(r, price=r["placed"], win=r["placed_win"]) if r is left else r for r in p["market"]], *search.rest) if left else search
        return (worth - at.worths([other])[0]) * (1 if plan else -1) if at.allowed(other) else None
    def row(what: str, label: str, name: str, amount: float, until: str) -> dict[str, Any]:
        return dict(what=what, name=shown[name], amount=amount, until=utc(dt.datetime.fromisoformat(until)), label=label % (amount / 1e6, shown[name]))
    buys = [dict(row("bid", "bid %.2f million on %s", m["name"], amount, m["expires_at"]), pos=m["pos"], asking=m["ask"], win=m["win"], placed=m["placed"], placed_win=m["placed_win"], value=m["value"],
                 value_win=m["value_win"], settled=ok, at_value=value_ok and m["value"] <= amount, plan=m["name"] in bought, gain=gain((sold, bought), True, m) if m["name"] in bought and m["placed"] and not ok else gain((sold, bought ^ {m["name"]}), m["name"] in bought)) for m in p["market"] for amount in [-(-round(m["price"]) // 10000) * 10000] for ok, value_ok in [[m[bid] > 0 and round(100 * m[bid + "_win"]) >= round(100 * m["win"]) for bid in ("placed", "value")]]]
    sells = [dict(row("sell", "accept %.2f million for %s", r["name"], o["money"], o["expires_at"]), pos=r["pos"], plan=r["name"] in sold, pays=r["name"] in pays, gain=gain((sold ^ {r["name"]}, bought), r["name"] in sold)) for r in p["squad"] for o in p["offers"] if o["name"] == r["name"]]
    do = [r for r in sells if r["plan"] or r["pays"]] + [dict(row("withdraw", "withdraw %.2f million on %s", m["name"], m["placed"], m["expires_at"]), gain=gain((sold, bought | {m["name"]}), True, m)) for m in p["market"] if m["placed"] and m["name"] not in bought]
    do += sorted((r for r in buys if r["plan"]), key=lambda r: -(r["gain"] or 0.0))
    points, plays = lineup.best(np.array([r["pos"] for r in p["squad"]]), np.array([r["e"] for r in p["squad"]]), np.array([[r["name"] not in pays for r in p["squad"]]]), False)
    xi = {r["name"] for r, x in zip(p["squad"], plays[0]) if x}
    formations = ["-".join(str(sum(r["name"] in men and r["pos"] == place for r in p["squad"])) for place in lineup.PLACES[:3]) for men in (xi, acc["eleven"])]
    enter, leave = ([shown[r["name"]] for r in sorted(p["squad"], key=lambda r: str(r["pos"])) if r["name"] in ours and r["name"] not in other] for ours, other in ((xi, acc["eleven"]), (acc["eleven"], xi)))
    do += [dict(what="field", name=n, out=out, until=utc(p["lock"]), label="Field " + n + (" for " + out if out else "")) for n, out in zip(enter, [*leave, *[None] * len(enter)]) if last and any(r["e"][0] for r in p["squad"])]
    return dict(close=utc(p["close"]), lock=utc(p["lock"]), jornada=int(p["jornada"]), cash=acc["cash"], can_bid=acc["cash"] + search.credit, do=do, buys=buys, sells=sells,
                squad=[dict(name=shown[r["name"]], pos=r["pos"], next=float(r["e"][0]), xi=r["name"] in xi) for r in p["squad"]],
                lineup=dict(points=float(points[0, 0]), formation=formations[0], set_formation=formations[1], set=[shown[n] for n in acc["eleven"]], unmapped=[shown[r["name"]] for r in p["squad"] if not r["pos"]]))
