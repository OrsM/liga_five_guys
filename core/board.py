"""The plan in the shape the service reads (`decisions.json`): cash, the next deadlines, one row for each player on sale and each standing offer, what to do now (the rows of the plan, sales first, then the placed bids to withdraw, bids by what each adds, and once no close is left before the lock the swaps from the eleven set to the best one), and the squad with its best eleven. Players are named as the app shows them. The moves are the plan's; what is decided here is whether a placed bid stands, and which swaps lead to that eleven."""
from typing import Any
import datetime as dt
import numpy as np
from . import decide, lineup

def utc(t: dt.datetime) -> str:
    """An aware moment as the board writes it."""
    return t.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%MZ")

def make(p: dict[str, Any]) -> dict[str, Any]:
    """The board dict for plan `p` (from plan.make). `placed` is our bid as it stands, `value` the bid the app proposes, `settled` when its chance, in whole percent, is not below the advised one or the advised bid adds less than a move has to, `at_value` when that holds of the value and it costs no more. Once no close is left before the lock, an offer that `pays` is one of the sales that clear the debt at the least cost: only those leave the eleven, any other can wait for after the lock. With no points ahead of anybody, the season over, no swap is made."""
    acc, last, (worth, (sold, bought)) = p["acc"], p["lock"] <= p["close"], p["chosen"]
    table, shown, ids = decide.Table([p]), *({r["player_name_full"]: r[x] for r in acc["squad"] + acc["market"]} for x in ("player_name", "player_id"))
    pays = table.names[0][table.owed()[0] & last].tolist()
    def gain(other: decide.Plan, plan: bool, left: dict[str, Any] | None = None) -> float | None:
        """The worth of the chosen plan with a move less without it, the other moves unchanged, `other` being the plan on the other side of the move, our bid on `left` as it was placed; None when that is not allowed."""
        without = decide.worth(dict(p, market=[dict(r, price=r["placed"], win=r["placed_win"]) if left and r is left else r for r in p["market"]]), other)
        return None if without is None else (worth - without) * (1 if plan else -1)
    def eleven(name: str) -> float | None:
        """The points our elevens gain up to the horizon by the plan's move on a man, a sale's a loss, were every bid won: the part of its worth that is not money."""
        ours, without = (decide.worth(dict(p, beta=0.0, market=[dict(r, win=1.0) for r in p["market"]]), q) for q in ((sold, bought), (sold - {name}, bought - {name})))
        return None if ours is None or without is None else ours - without
    def ways(m: dict[str, Any], gained: float | None) -> list[dict[str, float]]:
        """The bids there are to choose from for a man of the plan, cheapest first, one for each ten percent of chance: the advised one, and `m['ways']`, each with the points it adds as the advised one's are counted."""
        some = {round(10 * win): (amount, win, decide.worth(dict(p, market=[dict(r, price=amount, win=win) if r is m else r for r in p["market"]]), (sold, bought))) for amount, win in [*reversed(m["ways"]), (m["price"], m["win"])]}
        return sorted((dict(amount=a, win=win, gain=gained + w - worth) for a, win, w in some.values() if w is not None and gained is not None), key=lambda x: x["amount"])
    def row(what: str, name: str, amount: float, until: str) -> dict[str, Any]:
        return dict(what=what, id=ids[name], name=shown[name], amount=amount, until=utc(dt.datetime.fromisoformat(until)))
    buys = [dict(row("bid", m["name"], m["price"], m["expires_at"]), pos=m["pos"], asking=m["ask"], win=m["win"], placed=m["placed"], placed_win=m["placed_win"], value=m["value"],
                 value_win=m["value_win"], settled=ok, at_value=value_ok and m["value"] <= m["price"], plan=m["name"] in bought, gain=gain((sold, bought), True, m) if m["name"] in bought and m["placed"] and not ok else gain((sold, bought ^ {m["name"]}), m["name"] in bought)) for m in p["market"] for as_good, value_ok in [[m[bid] > 0 and round(100 * m[bid + "_win"]) >= round(100 * m["win"]) for bid in ("placed", "value")]] for more in [gain((sold, bought), True, m) if m["placed"] > 0 and m["name"] in bought else None] for ok in [as_good or more is not None and more < decide.SHOWN]]
    buys = [dict(r, others=m.get("others", 0), later=m["end"], **(dict(ways=ways(m, r["gain"]), eleven=eleven(m["name"])) if r["plan"] else dict(ways=[]))) for r, m in zip(buys, p["market"])]
    sells = [dict(row("sell", r["name"], o["money"], o["expires_at"]), pos=r["pos"], plan=r["name"] in sold, pays=r["name"] in pays, later=r["end"], eleven=eleven(r["name"]) if r["name"] in sold else None, gain=gain((sold ^ {r["name"]}, bought), r["name"] in sold)) for r in p["squad"] for o in p["offers"] if o["name"] == r["name"]]
    do = [r for r in sells if r["plan"] or r["pays"]] + [dict(row("withdraw", m["name"], m["placed"], m["expires_at"]), gain=gain((sold, bought | {m["name"]}), True, m)) for m in p["market"] if m["placed"] and m["name"] not in bought]
    do += sorted((r for r in buys if r["plan"]), key=lambda r: -(r["gain"] or 0.0))
    men = [r for r in p["squad"] if r["name"] not in pays]
    points, plays = lineup.best(np.array([r["pos"] for r in men]), np.array([r["e"][0] for r in men]))
    xi = {r["name"] for r, x in zip(men, plays) if x}
    formations = ["-".join(str(sum(r["name"] in men and r["pos"] == place for r in p["squad"])) for place in lineup.PLACES[:3]) for men in (xi, acc["eleven"])]
    enter, leave = ([shown[r["name"]] for r in sorted(p["squad"], key=lambda r: str(r["pos"])) if r["name"] in ours and r["name"] not in other] for ours, other in ((xi, acc["eleven"]), (acc["eleven"], xi)))
    do += [dict(what="field", name=n, out=out, until=utc(p["lock"])) for n, out in zip(enter, [*leave, *[None] * len(enter)]) if last and any(r["e"][0] for r in p["squad"])]
    return dict(close=utc(p["close"]), lock=utc(p["lock"]), jornada=int(p["jornada"]), cash=acc["cash"], can_bid=acc["cash"] + p["credit"], do=do, buys=buys, sells=sells,
                squad=[dict(name=shown[r["name"]], id=ids[r["name"]], pos=r["pos"], next=float(r["e"][0]), xi=r["name"] in xi) for r in p["squad"]],
                lineup=dict(points=points, formation=formations[0], set_formation=formations[1], set=[shown[n] for n in acc["eleven"]], unmapped=[shown[r["name"]] for r in p["squad"] if not r["pos"]]))
