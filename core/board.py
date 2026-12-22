"""The plan in the shape the service reads (`decisions.json`): cash, the next deadlines, one row for each player on sale and each standing offer, what to do now (the rows of the plan, sales first, then
bids by what each adds, the placed bids to withdraw, and once no close is left before the lock the swaps from the eleven set to the best one), and the squad with its best eleven. Nothing is decided here."""
from typing import Any
import datetime as dt
import math
from . import decide, lineup

def utc(t: dt.datetime) -> str:
    """An aware moment as the board writes it."""
    return t.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%MZ")

def make(p: dict[str, Any]) -> dict[str, Any]:
    """The board dict for plan `p` (from plan.make). An amount to bid is rounded up to 0.01 million; `placed` is our bid as it stands, `settled` when its chance, in whole percent, is not below the advised one. The eleven is of the players the plan keeps once nobody more can be won before the lock."""
    acc, search, (worth, (sold, bought)) = p["acc"], p["search"], p["chosen"]
    def gain(other: decide.Plan, plan: bool) -> float | None:
        """The worth of the chosen plan with a move less without it, the other moves unchanged, `other` being the plan on the other side of the move; None when that is not allowed."""
        return (worth - search.worths([other])[0]) * (1 if plan else -1) if search.allowed(other) else None
    def row(what: str, label: str, name: str, amount: float, until: str) -> dict[str, Any]:
        return dict(what=what, name=name, amount=amount, until=utc(dt.datetime.fromisoformat(until)), label=label % (amount / 1e6, name))
    buys = [dict(row("bid", "bid %.2f million on %s", m["name"], math.ceil(round(m["price"]) / 1e4) * 10000, m["expires_at"]), pos=m["pos"], asking=m["ask"], win=m["win"], placed=m["placed"], placed_win=m["placed_win"],
                 settled=m["placed"] > 0 and round(100 * m["placed_win"]) >= round(100 * m["win"]), plan=m["name"] in bought, gain=gain((sold, bought ^ {m["name"]}), m["name"] in bought)) for m in p["market"]]
    sells = [dict(row("sell", "accept %.2f million for %s", r["name"], o["money"], o["expires_at"]), pos=r["pos"], offer=o["money"], plan=r["name"] in sold, verdict="sell" if r["name"] in sold else "keep",
                  gain=gain((sold ^ {r["name"]}, bought), r["name"] in sold)) for r in p["squad"] for o in p["offers"] if o["name"] == r["name"]]
    do = [r for r in (*sells, *sorted(buys, key=lambda r: -(r["gain"] or 0.0))) if r["plan"]]
    do += [row("withdraw", "withdraw %.2f million on %s", m["name"], m["placed"], m["expires_at"]) for m in p["market"] if m["placed"] and m["name"] not in bought]
    last, men, old = p["close"] >= p["lock"], sorted(p["squad"], key=lambda r: str(r["pos"])), acc["eleven"]
    points, eleven = lineup.best([(r["name"], r["pos"], float(r["e"][0])) for r in men if r["pos"] and not (last and r["name"] in sold)])
    xi = {x[0] for x in eleven}
    enter, leave = ([r["name"] for r in men if r["name"] in ours and r["name"] not in other] for ours, other in ((xi, old), (old, xi)))
    do += [dict(what="field", name=n, out=out, until=utc(p["lock"]), label="Field " + n + (" for " + out if out else "")) for n, out in zip(enter, [*leave, *[None] * len(enter)]) if last]
    return dict(close=utc(p["close"]), lock=utc(p["lock"]), jornada=int(p["jornada"]), cash=acc["cash"], can_bid=acc["cash"] + search.credit, do=do, buys=buys, sells=sells,
                squad=[dict(name=r["name"], pos=r["pos"], next=float(r["e"][0]), xi=r["name"] in xi) for r in p["squad"]],
                lineup=dict(points=points, set=old, unmapped=[r["name"] for r in p["squad"] if not r["pos"]]))
