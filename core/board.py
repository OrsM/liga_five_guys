"""The plan in the shape the service reads (`decisions.json`): cash, what to do now (sales first, then bids by what each adds), the buys and sells with their reasons, and the squad with its best eleven. Nothing is decided here."""
from typing import Any
import datetime as dt
import math
from . import lineup

def _utc(s: str) -> str:
    return dt.datetime.fromisoformat(s).astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")

def make(p: dict[str, Any], stamp: str) -> dict[str, Any]:
    """The board dict for plan `p` (from plan.make) generated at `stamp`."""
    acc, (_, (sold, bought)) = p["acc"], p["chosen"]
    sq = [(r["name"], r["pos"], r["e"]) for r in p["squad"] if r["pos"]]
    def gain(s: Any, b: Any) -> float | None:
        """The expected gain of a plan over standing still, None when it is not allowed or leaves no legal eleven."""
        plan = (frozenset(s), frozenset(b))
        g = p["search"].worth(plan) - p["stand"] if p["search"].allowed(plan) else math.inf
        return g if math.isfinite(g) else None
    buys, all_in = [], gain(sold, bought) or 0.0
    for m in p["market"]:
        g = all_in - (gain(sold, bought - {m["name"]}) or 0.0) if m["name"] in bought else gain((), {m["name"]})
        if g and g > 0:
            buys.append(dict(name=m["name"], pos=m["pos"], what="buy", label="buy " + m["name"], step="bid", price=m["ask"], asking=m["ask"], amount=round(m["price"]), win=m["win"], gain=g, net=g,
                         closes=_utc(m["expires_at"]), key=m["app"], plan=m["name"] in bought, done=False))
    do = [dict(what="sell", label="accept %.1f million for %s by %s" % (o["money"] / 1e6, r["name"], _utc(o["expires_at"])), step="take offer", name=r["name"], key=r["app"], pos=r["pos"], amount=o["money"], win=1.0,
               gain=None if (g := gain(sold - {r["name"]}, bought)) is None else all_in - g, net=None, until=_utc(o["expires_at"]), done=False, accepts=[]) for r in p["squad"] for o in p["offers"] if o["name"] == r["name"] and r["name"] in sold]
    do += [dict(what="bid", label="bid %.1f million on %s by %s" % (m["amount"] / 1e6, m["name"], m["closes"]), step="bid", name=m["name"], key=m["key"], pos=m["pos"], amount=m["amount"], win=m["win"],
               gain=m["gain"], net=m["net"], until=m["closes"], done=False, accepts=[]) for m in sorted(buys, key=lambda m: -m["gain"]) if m["plan"]]
    sells = [dict(name=r["name"], pos=r["pos"], what="sell", label="sell " + r["name"], step="take offer", offer=o["money"], amount=o["money"], key=r["app"], done=False, verdict="sell" if r["name"] in sold else "keep",
                  gain=gain(sold ^ {r["name"]}, bought) if r["name"] in sold else gain(sold | {r["name"]}, bought)) for r in p["squad"] for o in p["offers"] if o["name"] == r["name"]]
    pts, xi = (lambda b: (b[0], {x[0] for x in b[1]}))(lineup.best([(n, q, float(e[0])) for n, q, e in sq]))
    def iso(t: str) -> str:
        return t[:13] + ":" + t[13:]
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    sources = [dict(src=t, at=iso(a), hours=round((now - dt.datetime.strptime(a, "%Y-%m-%dT%H%MZ")).total_seconds() / 3600, 1), status="ok" if now - dt.datetime.strptime(a, "%Y-%m-%dT%H%MZ") < dt.timedelta(hours=26) else "stale") for t, a in sorted(p["seen"].items())]
    return dict(sources=sources, generated_at=iso(stamp), market_at=iso(acc["cut"]), cash=acc["cash"], can_bid=acc["cash"] + p["search"].credit, do=do, buys=buys, sells=sells, squad=[dict(name=r["name"], pos=r["pos"], next=float(r["e"][0]), xi=r["name"] in xi, best=r["name"] in xi, sold=r["name"] in sold) for r in p["squad"]],
                lineup=dict(eleven=sorted(xi), points=pts, best=pts, unmapped=[r["name"] for r in p["squad"] if not r["pos"]]))
