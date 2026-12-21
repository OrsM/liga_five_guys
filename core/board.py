"""The plan in the shape the service reads (`decisions.json`): cash, what to do now, the buys and sells with their reasons, and the squad with its best eleven in the next round most of it has still to play. Nothing is decided here."""
from typing import Any
import datetime as dt
import math
from . import decide, lineup

def _utc(s: str) -> str:
    return dt.datetime.fromisoformat(s).astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")

def make(p: dict[str, Any], stamp: str) -> dict[str, Any]:
    """The board dict for plan `p` (from plan.make) generated at `stamp`."""
    acc, (_, (sold, bought)) = p["acc"], p["chosen"]
    sq = [(r["name"], r["pos"], r["e"]) for r in p["squad"] if r["pos"]]
    def gain(s: Any, b: Any) -> float | None:
        got = decide.apply((frozenset(s), frozenset(b)), sq, p["offers"], p["market"], acc["cash"])
        g = decide.worth(*got, p["end"], p["beta"]) - p["stand"] if got else 0.0
        return g if math.isfinite(g) else None
    listing = {m["player_name_full"]: m for m in acc["market"]}
    buys = []
    for m in p["market"]:
        g = gain(sold, bought) if m["name"] in bought else gain((), {m["name"]})
        if g and g > 0:
            buys.append(dict(name=m["name"], pos=m["pos"], what="buy", label="buy " + m["name"], step="bid", price=m["ask"], asking=m["ask"], amount=round(m["price"]), win=m["win"], gain=g, net=None if g is None else g * m["win"],
                         closes=_utc(listing[m["name"]]["expires_at"]), key=m["app"], plan=m["name"] in bought, done=False))
    do = [dict(what="bid", label="bid %.1f million on %s by %s%s" % (m["amount"] / 1e6, m["name"], m["closes"], "; accept the offers for " + ", ".join(sorted(sold)) if sold else ""), step="bid", name=m["name"], key=m["key"], pos=m["pos"], amount=m["amount"], win=m["win"],
               gain=m["gain"], net=m["net"], until=m["closes"], done=False, accepts=[]) for m in buys if m["plan"]]
    sells = [dict(name=r["name"], pos=r["pos"], what="sell", label="sell " + r["name"], step="take offer", offer=o["money"], amount=o["money"], key=r["app"], done=False, verdict="sell" if r["name"] in sold else "keep",
                  gain=gain(sold ^ {r["name"]}, bought) if r["name"] in sold else gain(sold | {r["name"]}, bought)) for r in p["squad"] for o in p["offers"] if o["name"] == r["name"]]
    nxt = next((r for r in range(len(sq[0][2])) if 2 * sum(e[r] > 0 for _, _, e in sq) > len(sq)), 0)
    pts, xi = (lambda b: (b[0], {x[0] for x in b[1]}))(lineup.best([(n, q, float(e[nxt])) for n, q, e in sq]))
    def iso(t: str) -> str:
        return t[:13] + ":" + t[13:]
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    sources = [dict(src=t, at=iso(a), hours=round((now - dt.datetime.strptime(a, "%Y-%m-%dT%H%MZ")).total_seconds() / 3600, 1), status="ok" if now - dt.datetime.strptime(a, "%Y-%m-%dT%H%MZ") < dt.timedelta(hours=26) else "stale") for t, a in sorted(p["seen"].items())]
    return dict(sources=sources, generated_at=iso(stamp), market_at=iso(acc["cut"]), cash=acc["cash"], can_bid=acc["cash"], do=do, buys=buys, sells=sells, squad=[dict(name=r["name"], pos=r["pos"], next=float(r["e"][nxt]), xi=r["name"] in xi, best=r["name"] in xi, sold=r["name"] in sold) for r in p["squad"]],
                lineup=dict(eleven=sorted(xi), points=pts, best=pts, unmapped=[r["name"] for r in p["squad"] if not r["pos"]]))
