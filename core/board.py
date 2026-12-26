"""The plan in the shape the service reads (`decisions.json`): cash, the next deadlines, one row for each player on sale and each standing offer, what to do now (the rows of the plan, sales first, then the placed bids to withdraw, bids by what each adds, and once no close is left before the lock the swaps from the eleven set to the best one), and the squad with its best eleven. Players are named as the app shows them. The moves are the plan's; what is decided here is whether a placed bid stands, and which swaps lead to that eleven."""
from typing import Any
import datetime as dt
import numpy as np
from . import decide, lineup

def utc(t: dt.datetime) -> str:
    """An aware moment as the board writes it."""
    return t.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%MZ")

def make(p: dict[str, Any]) -> dict[str, Any]:
    """The board dict for plan `p` (from plan.make). The `gain` of a move of the plan is its worth less that of the best plan without the move, or with the bid as it was placed when it is to be raised, the other moves chosen anew. `placed` is our bid as it stands, `value` the bid the app proposes, `settled` when its chance, in whole percent, is not below the advised one or the advised bid adds less than a move has to, `at_value` when that holds of the value and it costs no more. Once no close is left before the lock, an offer that `pays` is one of the sales that clear the debt at the least cost: only those leave the eleven, any other can wait for after the lock. With no points ahead of anybody, the season over, no swap is made."""
    acc, last, (worth, (sold, bought)) = p["acc"], p["lock"] <= p["close"], p["chosen"]
    table, shown, ids = decide.Table([p]), *({r["player_name_full"]: r[x] for r in acc["squad"] + acc["market"]} for x in ("player_name", "player_id"))
    pays = table.names[0][table.owed()[0] & last].tolist()
    asks = {**{(n, 0.0): dict(p, offers=[o for o in p["offers"] if o["name"] != n], market=[m for m in p["market"] if m["name"] != n]) for n in sold | bought}, **{(m["name"], a): dict(p, market=[dict(r, price=a, win=w) if r is m else r for r in p["market"]]) for m in p["market"] if m["name"] in bought for a, w in [*m["ways"], (m["price"], m["win"]), (m["placed"], m["placed_win"])] if a}}
    best = dict(zip(asks, decide.Table([*asks.values()]).best())) if asks else {}
    def adds(other: decide.Plan) -> float | None:
        """What `other`, the chosen plan with one move more, is worth more than it, a bid that stands as it was placed; None when that is not allowed."""
        more = decide.worth(dict(p, market=[dict(r, price=r["placed"], win=r["placed_win"]) if r["placed"] and r["name"] not in bought else r for r in p["market"]]), other)
        return None if more is None else more - worth
    def eleven(name: str) -> float | None:
        """The points our elevens gain up to the horizon by the plan's move on a man, a sale's a loss, were every bid won: the part of its worth that is not money."""
        ours, without = (decide.worth(dict(p, beta=0.0, market=[dict(r, win=1.0) for r in p["market"]]), q) for q in ((sold, bought), (sold - {name}, bought - {name})))
        return None if ours is None or without is None else ours - without
    def ways(m: dict[str, Any], gained: float) -> list[dict[str, float]]:
        """The bids there are to choose from for a man of the plan, cheapest first, one for each ten percent of chance: the advised one, and `m['ways']`, each with the points it adds as the advised one's are counted."""
        some = {round(10 * win): (amount, win, w if m["name"] in plan[1] else decide.worth(asks[m["name"], amount], (sold, bought))) for amount, win in [*reversed(m["ways"]), (m["price"], m["win"])] for w, plan in [best[m["name"], amount]]}
        return sorted((dict(amount=a, win=win, gain=gained + w - worth) for a, win, w in some.values() if w is not None), key=lambda x: x["amount"])
    def row(what: str, name: str, amount: float, until: str) -> dict[str, Any]:
        return dict(what=what, id=ids[name], name=shown[name], amount=amount, until=utc(dt.datetime.fromisoformat(until)))
    buys = [dict(row("bid", m["name"], m["price"], m["expires_at"]), pos=m["pos"], asking=m["ask"], win=m["win"], placed=m["placed"], placed_win=m["placed_win"], value=m["value"], value_win=m["value_win"], settled=ok, at_value=value_ok and m["value"] <= m["price"], plan=m["name"] in bought, gain=adds((sold, bought | {m["name"]})) if m["name"] not in bought else worth - best[m["name"], 0.0][0] if ok or more is None else more) for m in p["market"] for as_good, value_ok in [[m[bid] > 0 and round(100 * m[bid + "_win"]) >= round(100 * m["win"]) for bid in ("placed", "value")]] for more in [worth - best[m["name"], m["placed"]][0] if m["placed"] and m["name"] in bought else None] for ok in [as_good or more is not None and more < decide.SHOWN]]
    buys = [dict(r, others=m.get("others", 0), later=m["end"], **(dict(ways=ways(m, r["gain"]), eleven=eleven(m["name"])) if r["plan"] else dict(ways=[]))) for r, m in zip(buys, p["market"])]
    sells = [dict(row("sell", r["name"], o["money"], o["expires_at"]), pos=r["pos"], plan=r["name"] in sold, pays=r["name"] in pays, later=r["end"], eleven=eleven(r["name"]) if r["name"] in sold else None, gain=worth - best[r["name"], 0.0][0] if r["name"] in sold else adds((sold | {r["name"]}, bought))) for r in p["squad"] for o in p["offers"] if o["name"] == r["name"]]
    do = [r for r in sells if r["plan"] or r["pays"]] + [dict(row("withdraw", m["name"], m["placed"], m["expires_at"]), gain=None if (more := adds((sold, bought | {m["name"]}))) is None else -more) for m in p["market"] if m["placed"] and m["name"] not in bought] + sorted((r for r in buys if r["plan"]), key=lambda r: -(r["gain"] or 0.0))
    men = [r for r in p["squad"] if r["name"] not in pays]
    points, plays = lineup.best(np.array([r["pos"] for r in men]), np.array([r["e"][0] for r in men]))
    xi = {r["name"] for r, x in zip(men, plays) if x}
    formations = ["-".join(str(sum(r["name"] in men and r["pos"] == place for r in p["squad"])) for place in lineup.PLACES[:3]) for men in (xi, acc["eleven"])]
    enter, leave = ([shown[r["name"]] for r in sorted(p["squad"], key=lambda r: str(r["pos"])) if r["name"] in ours and r["name"] not in other] for ours, other in ((xi, acc["eleven"]), (acc["eleven"], xi)))
    do += [dict(what="field", name=n, out=out, until=utc(p["lock"])) for n, out in zip(enter, [*leave, *[None] * len(enter)]) if last and any(r["e"][0] for r in p["squad"])]
    return dict(close=utc(p["close"]), lock=utc(p["lock"]), jornada=int(p["jornada"]), cash=acc["cash"], can_bid=acc["cash"] + p["credit"], do=do, buys=buys, sells=sells,
                squad=[dict(name=shown[r["name"]], id=ids[r["name"]], pos=r["pos"], next=float(r["e"][0]), xi=r["name"] in xi) for r in p["squad"]],
                lineup=dict(points=points, formation=formations[0], set_formation=formations[1], set=[shown[n] for n in acc["eleven"]], unmapped=[shown[r["name"]] for r in p["squad"] if not r["pos"]]))
