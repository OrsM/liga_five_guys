"""The board stage: decisions.json, the phone's copy of the board, from the league at t. Your cash and what you can
bid, your squad with its eleven, the players on the market who would add points to it (buys, most first, each with
the bid to make, the sales that fund it and the net points it adds to doing nothing: approach.approach), and each standing offer on your
players ranked by what taking it costs your eleven (valuation.read). The one line act.py takes is do: list your unlisted players at
their value."""
from __future__ import annotations

import datetime as dt
import json
import math
import random
import itertools
from itertools import combinations
import sys
import traceback
import types
from pathlib import Path
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, NamedTuple, cast

import cashloss
import decision
import eleven
import hurdle
import offers
import shadow
import worth
from shadow import Base, Ladder
from cashaudit import Held, audit_cash, cash_audit, lost_of
from approach import Approach, Bidding, Club, Cover, Money, Offer, Option, Plan, Reserve, Role, Rounds, Spend, Stand, approach, bidding, cover_cost, funded_room, given, given_at, plan, prices, pricing_of, replacement, secure, stand, won_club
from recourse import Side, cover
from ffcore import current, league, loader, price_fold, state
from ffcore import forecast as model, pricing, rules, tidy
from ffcore import observations as ob
from ffcore import records as rec
from ffcore.auction import Curve, chance
from ffcore.clock import MADRID, Clock, cut, set_now, shown
from ffcore.parse import snapshot_stamp
from ffcore.store import RunRecords
from ffcore.rules import POSITIONS, bid_limit
from ffcore.source_health import Health
import valuation
from inflow import NONE, Credit, Inflow, inflow_of, risk_of
from valuation import READERS, Window
from ffcore.tidy import REPORTS
from stats import percentile

__all__ = ["board", "main"]

Doc = dict[str, Any]
TOP_BUYS = 10
EVALUATED_BUYS = 10
GAIN_ONLY = "gain before sales"
UNFUNDED = "cannot be funded"
FUNDED_FLOOR = 0.5
EVALUATED_NOTE = "not evaluated: it is beyond the best listings by gain that are"
REASONS = {"no_curve": "no chance of winning is known for this auction", "no_win_chance": "no bid has the chance %.0f%% needed" % (100 * hurdle.WIN_FLOOR),
           "unfundable": "no sales fund even the asking price", "net_not_positive": "its funded net is not above the floor of %.1f points" % FUNDED_FLOOR,
           "not_evaluated": EVALUATED_NOTE, "covered": "it takes a place another buy already takes",
           "cash_set": "the cash at the lock does not carry it with the other bids"}
TOP_TARGETS = 10
TOP_REPLACEMENTS = 8
EXAMINED_REPLACEMENTS = 40
TOP_SWAPS = 3
EXAMINED_SWAPS = 8
SOLD_VALUE = -1e-6


def stamped(t: str) -> str:
    """A stamp with its colon (YYYY-MM-DDTHH:MMZ), from either form."""
    return t if ":" in t[11:] else t[:13] + ":" + t[13:]


def next_value(inp: decision.Inputs) -> dict[str, float]:
    _, cells = decision.cells_of(inp)
    return cells.get(min((x.jornada for x in inp.locks), default=min(cells, default=0)), {})


def squad_without(inp: decision.Inputs, sold: frozenset[str]) -> frozenset[str]:
    """Your squad less the players of sold (the sales the board makes before the lock): the squad that plays it."""
    return decision.squad_of(inp) - sold


def best_without(inp: decision.Inputs, sold: frozenset[str]) -> eleven.Settled | None:
    """The best eleven of squad_without(sold) for the next jornada and the swaps that reach it from the app's eleven
    (eleven.best_eleven; a player of sold the app fields is valued SOLD_VALUE, under any player's forecast, so the swaps
    take him out first); from eleven.build when the app has no legal eleven. None when no legal eleven is reached."""
    pos, _ = decision.cells_of(inp)
    e = next_value(inp)
    fielded = decision.lineup_of(inp, pos).eleven
    if fielded is None:
        return eleven.best_eleven(squad_without(inp, sold), pos, e)
    gone = fielded & sold
    return eleven.best_eleven(squad_without(inp, sold) | gone, pos, {**e, **{k: SOLD_VALUE for k in gone}}, fielded)


def the_eleven(inp: decision.Inputs, sold: frozenset[str] = frozenset()) -> frozenset[str]:
    """The eleven of the decision: the app's lineup when it has a legal one, else the best eleven of squad_without(sold) (empty when none).
    Who is "in the eleven" is read here and nowhere else."""
    pos, _ = decision.cells_of(inp)
    fielded = decision.lineup_of(inp, pos).eleven
    if fielded is not None:
        return fielded
    settled = best_without(inp, sold)
    return settled.eleven if settled else frozenset()


def squad_rows(inp: decision.Inputs, names: dict[str, str], sold: frozenset[str] = frozenset()) -> list[Doc]:
    """Your squad, a row each: xi in the eleven of the decision (the_eleven), best in the best eleven of squad_without(sold), sold in sold."""
    pos, _ = decision.cells_of(inp)
    mine = decision.squad_of(inp)
    e = next_value(inp)
    settled = best_without(inp, sold)
    best = settled.eleven if settled else frozenset()
    xi = the_eleven(inp, sold)
    order = sorted(mine, key=lambda k: (k not in xi, POSITIONS.index(pos[k]) if k in pos else len(POSITIONS), -e.get(k, 0.0), k))
    return [{"name": names.get(k, k), "pos": pos.get(k, ""), "next": e.get(k, 0.0), "xi": k in xi, "best": k in best,
             "sold": k in sold, "key": k} for k in order]


def advice(swaps: tuple[tuple[str, str, float], ...], names: dict[str, str]) -> list[Doc]:
    steps: list[list[Any]] = []
    for into, out, gain in swaps:
        for step in steps:
            if step[0] == out:
                step[0], step[2] = into, step[2] + gain
                break
        else:
            steps.append([into, out, gain])
    return [{"in": names.get(i, i), "out": names.get(o, o), "gain": g} for i, o, g in steps if g > 0]


def lineup_doc(inp: decision.Inputs, names: dict[str, str], sold: frozenset[str] = frozenset()) -> Doc:
    """The lineup of the squad as the app has it and the swaps that improve it among the squad that plays the lock
    (squad_without(sold)), so no advice brings in a player sold; points those of the app's eleven, a player sold scoring
    none; stale when the app's eleven is not that best eleven."""
    pos, _ = decision.cells_of(inp)
    e = next_value(inp)
    got = decision.lineup_of(inp, pos)
    settled = best_without(inp, sold)
    if got.eleven is None or settled is None:
        return {"eleven": None, "message": got.message or "the squad cannot field a legal eleven", "unmapped": list(got.unmapped),
                "points": None, "best": eleven.total(settled.eleven, e) if settled else None, "advice": [], "stale": True}
    slots = {s.player: s.slot for s in inp.lineup}
    order = sorted(got.eleven, key=lambda k: (POSITIONS.index(slots[k]) if slots[k] in POSITIONS else len(POSITIONS), -e.get(k, 0.0), k))
    return {"eleven": [names.get(k, k) for k in order], "message": "", "unmapped": list(got.unmapped),
            "points": eleven.total(got.eleven - sold, e), "best": eleven.total(settled.eleven, e), "advice": advice(settled.swaps, names),
            "stale": got.eleven != settled.eleven}


def context(inp: decision.Inputs, model: offers.OfferModel, rate: float = hurdle.FALLBACK_LAMBDA, closes: int = 0) -> worth.Context:
    pos, cells = decision.cells_of(inp)
    locks = decision.lock_times(inp)
    return worth.Context(pos, decision.window_of(locks, cells, None), inp.money.cash, model, rate,
                         decision.squad_of(inp), cells, locks, closes)


def standing(inp: decision.Inputs, player: str, value: float, offer: float | None) -> worth.Standing:
    """The offer on a player as the sale rules read it: his decision.exit_of."""
    return worth.Standing(player, decision.exit_of(inp, player, value), offer)


def offers_at(world: state.World, exists: float) -> offers.OfferModel:
    """The offer model of the world (offers.from_world) with `exists` the chance a listed player has an offer at the close: the world's ratios whatever the read."""
    return offers.with_exists(offers.from_world(world, loader.PRIOR_READS), exists)


def offers_of(loaded: loader.Loaded, world: state.World) -> offers.OfferModel:
    """The offer model of the world with the existence the Loaded reads (offers.from_world over loaded.fitted)."""
    return offers.from_world(world, loaded.fitted)


def delta_doc(sale: valuation.Reading) -> Doc:
    """The Delta of a move as the document states it: points (the season), window (points over each of valuation.READERS)
    and gap (the jornadas the move leaves without a legal eleven); every number null when the squad after the move has none."""
    return {"points": sale.points, "window": dict(sale.window), "gap": list(sale.gap)}


def offer_lines(inp: decision.Inputs, names: dict[str, str], got: list[decision.Offer], known: dict[str, decision.Fact],
                model: offers.OfferModel, rate: float = hurdle.FALLBACK_LAMBDA, closes: int = 0,
                at: Sequence[str] = ()) -> list[Doc]:
    """A sells row for each standing offer, judged by worth.LIVE at rate with `closes` left before the lock: verdict sell (the offer reaches the reserve),
    hold, or needs_replacement (no legal eleven without him), before settle; None with `your_call` set and `call` its words for a player in the
    eleven of the decision (the_eleven; #69: the numbers are the row's, the choice is the owner's, no advice), his sale being a cost when the cover needs it; lost the points the sale loses (None: no
    Delta) as points_lost, rent the points the money earns at rate over the jornadas of the sale; by per_million (points lost per
    million raised), lowest first. `reserves` the least offer worth.waiting_reserve accepts until each of the moments `at` (untils_of: the closes, then the lock; the
    last with no draw after it)."""
    ctx = context(inp, model, rate, closes)
    n = ctx.jornadas()
    xi = the_eleven(inp)
    out = []
    for offer in got:
        k, value, money = offer.player, offer.value, offer.money
        fact = known.get(k, decision.UNKNOWN)
        verdict = worth.LIVE(standing(inp, k, value, money), ctx)
        sale = verdict.sale
        lost = None if sale.points is None else 0.0 - sale.points
        ratio = money / value if value else None
        share = None if ratio is None else offers.percentile(model, ratio)
        name = names.get(k, k)
        yours = k in xi and verdict.key is not None
        rent = rate * n * money / 1e6
        fall = hurdle.expected_fall(standing(inp, k, value, money).exit)
        out.append({
            "name": name, "pos": fact.pos or ctx.pos.get(k, ""), "what": "sell", "label": "sell " + name, "step": "take offer",
            "offer": money, "waiting": None, "trend": fact.trend, "plan": False, "amount": money, "done": False, "key": k,
            "gain": sale.points, "per": "season", "more": False, "detail": None, "trace": None, "flip": None,
            "ratio": ratio, "delta": delta_doc(sale),
            "feasible": sale.points is not None, "why_infeasible": None if sale.points is not None else "no_eleven",
            "replacement": None, "replacement_why_not": None,
            "offer_percentile": share, "offers_seen": offers.seen(model),
            "per_million": None if lost is None or not money else lost / (money / 1e6),
            "verdict": None if yours else "needs_replacement" if verdict.key is None else "sell" if verdict.key <= 0 else "hold",
            "your_call": yours, "call": your_call_text(lost, money, ratio, rent, fall, value, verdict.reserve) if yours else None,
            "points_lost": lost, "rent": rent, "reserve": verdict.reserve,
            "reserves": reserves_doc(at, [worth.waiting_reserve(standing(inp, k, value, money), model, len(at) - 1 - j) for j in range(len(at))]),
            "facts": [["value", value, "money"], ["offer", money, "money"], ["offer over value", ratio, "ratio"],
                      ["offer percentile", share, "chance"], ["offers seen", offers.seen(model), "count"],
                      *[["points, " + name, sale.window[name], "points"] for name in READERS]],
            "accepts": [], "act": []})
    return sorted(out, key=lambda d: (d["per_million"] is None, d["per_million"], d["key"]))


def your_call_text(lost: float | None, money: float, ratio: float | None, rent: float, fall: float, value: float, reserve: float | None) -> str:
    """The words of a sale of a player in the eleven, the numbers the rule used and no advice: the points the sale loses over the season, the money
    raised (over his value) and what it earns at the rate (rent, in points), the price fall the rule expects of him over hurdle.HOLD_NIGHTS
    nights (hurdle.expected_fall, in % and euros; none when he has no fall), the rule's break-even offer (the row's reserve) and whether the
    offer is above or below it; then that the choice is the owner's."""
    verdict = "" if reserve is None else "; the rule's break-even offer is %.1fM, and this offer is %s it" % (reserve / 1e6, "above" if money >= reserve else "below")
    return "your call: selling him loses %s points over the season; the %.1fM%s earns %.1f points at the rate; %s%s" % (
        "?" if lost is None else "%.1f" % lost, money / 1e6, "" if ratio is None else " (%.0f%% of his value)" % (100 * ratio), rent,
        "he is expected to fall %.1f%% (%.1fM) over %d nights" % (-100 * fall, -fall * value / 1e6, hurdle.HOLD_NIGHTS) if fall < 0 else "no fall is expected of him", verdict)


class Shown(NamedTuple):
    """A line of a sells row's facts: its label, value and kind."""
    label: str
    value: Any
    kind: str


class Stood(NamedTuple):
    """A standing offer of the game on one of my players: the player, the money and the app's id and creation stamp."""
    player: str
    money: float
    offer_id: str
    created_at: str


def stood_offers(held: Iterable[decision.Held], offers: Iterable[current.Offer]) -> list[Stood]:
    """The pending offers of the game on the players held (by player_team_id), each with its player."""
    team = {h.player_team: h.player for h in held}
    return [Stood(team[o.player_team_id], o.money, o.offer_id, o.created_at) for o in offers
            if o.status == "pending" and o.money is not None and o.player_team_id in team]


def offer_rows(at: str, sells: Sequence[Doc], stood: Iterable[Stood]) -> list[dict[str, Any]]:
    """The dec_offer rows of the cut: one per row of the sells document, in its order, every field the document's (the
    value from its facts, delta_next4 and delta_season its Delta's, fields whether the sale leaves a legal eleven, gap the jornadas it
    leaves without one joined by ';', funds the names of its "for" joined by ';') and the offer's id and
    creation stamp from the stood offer of that player and money (the lowest id first when several are alike); verdict the row's verdict as settled and
    reserve its sale rule's reserve."""
    waiting: dict[tuple[str, float], list[Stood]] = {}
    for x in sorted(stood, key=lambda s: s.offer_id):
        waiting.setdefault((x.player, x.money), []).append(x)
    rows = []
    for sale in sells:
        given = waiting[(sale["key"], sale["offer"])].pop(0)
        value = next(f.value for f in map(lambda f: Shown(*f), sale["facts"]) if f.label == "value")
        delta = sale["delta"]
        rows.append({"cut": at, "player": sale["key"], "offer_id": given.offer_id, "created_at": given.created_at,
                     "offer": sale["offer"], "value": value, "ratio": sale["ratio"], "percentile": sale["offer_percentile"],
                     "offers_seen": sale["offers_seen"], "delta_next4": delta["window"]["next4"],
                     "delta_season": delta["points"], "fields": sale["feasible"], "gap": ";".join(map(str, delta["gap"])),
                     "funds": ";".join(sale["for"]), "trend": sale["trend"], "verdict": sale["verdict"], "reserve": sale["reserve"]})
    return rows


def not_listed_doc(club: Club, names: dict[str, str], sold: Iterable[str]) -> list[str]:
    """The names of the players among `sold` who are not listed (club.unlisted), in name order."""
    return sorted(names.get(k, k) for k in club.unlisted.intersection(sold))


def funding_doc(club: Club, names: dict[str, str], found: Approach | None, bid: float) -> Doc:
    """The funding of a bid as a document: what is sold tonight and after its result, the room, the cash and points either way, and
    `not_listed` the names sold after its result who are not listed (no offer is drawn for them)."""
    if found is None:
        return {"feasible": False, "short": None}
    if not found.feasible:
        return {"feasible": False, "short": found.short, "gain": found.gain}
    tonight = sorted(found.tonight, key=lambda k: (-club.offers[k], k))
    return {"feasible": True, "short": 0.0,
            "tonight": [{"name": names.get(k, k), "offer": club.offers[k],
                         "ratio": club.offers[k] / club.worth[k] if club.worth[k] else None} for k in tonight],
            "raises": found.raised, "margin": found.margin, "lock_margin": found.lock_margin,
            "lock_margin_low": found.lock_margin_low,
            "if_won": [names.get(k, k) for k in sorted(found.if_won)], "if_lost": [names.get(k, k) for k in sorted(found.if_lost)],
            "held": [names.get(k, k) for k in sorted(found.held)], "cash_if_lost": found.cash_if_lost,
            "not_listed": not_listed_doc(club, names, found.if_won | found.if_lost),
            "gain": found.gain, "points_lost_if_won": found.cost_won, "points_lost_if_lost": found.cost_lost, "net": found.net,
            "base": found.base}


def base_cost(found: Approach | None) -> float:
    """The points of the cheapest plan with no buy (`found` the approach with no player): what it sells to bring cash to 0
    or more costs; 0 when there is no such plan or no eleven."""
    return found.cost_lost if found is not None and found.feasible else 0.0


def plan_points(base: Approach | None, found: Plan | None, club: Club) -> float:
    """The points of the plan with no buy: the expected points of the secured plan (approach.secure) when cash is below 0 and it has
    options, else base_cost."""
    return found.cost if found is not None and found.secured(club) else base_cost(base)


def plan_cost(base: Approach | None, found: Plan | None, club: Club) -> float:
    """The cost of the plan with no buy a buy is netted against, in the one objective: points lost less the money value of what its sales fetch
    over the players' expected offers (the secured plan's Option.net when cash is below 0 and it has options, else the base approach's)."""
    if found is not None and found.secured(club):
        return found.best(club).net
    return -base.net if base is not None and base.feasible else 0.0


def risk_doc(club: Club, cash: float) -> Doc:
    """The risk the credit due before the lock leaves for `cash` at the lock before it lands (inflow.risk_of): low_inflow, p_short,
    shortfall_if_low and below_points; {} when no credit is due."""
    if not club.inflow.jornadas:
        return {}
    return {"risk": risk_of(club.inflow, cash)._asdict()}


def risk_clause(club: Club, cash: float) -> str:
    """The words that tell the risk: when the credit due leaves cash short with some chance, the points under which the eleven leaves
    the lock cash below 0; "" otherwise."""
    if not club.inflow.jornadas or risk_of(club.inflow, cash).p_short <= 0.0:
        return ""
    return "; if the eleven scores under %.0f points the lock cash stays below 0; there is time to fix by hand" % (
        risk_of(club.inflow, cash).below_points)


def base_doc(club: Club, names: dict[str, str], base: Approach | None, found: Plan | None) -> Doc:
    """The funding document of the plan with no buy, with its cost in points, `cost`, the cash it starts from and, when a credit is due
    before the lock, its `risk` (risk_doc) on the cash the plan leaves before it. With cash below 0 and a secured plan (approach.secure)
    its sales, cost and cash replace the approach's: one plan in the document."""
    secured = found is not None and found.secured(club)
    before = club.lock_cash(found.raised, credit=0.0) if secured and found is not None else \
        club.cash if base is None or not base.feasible else base.cash_if_lost - club.inflow.expected
    doc = {**funding_doc(club, names, base, 0.0), "cost": plan_points(base, found, club), "cash": club.cash, **risk_doc(club, before)}
    if secured and found is not None and base is not None and base.feasible:
        after = found.after(club)
        waiting = [names.get(k, k) for k in sorted(found.waiting_players)]
        doc |= {"tonight": [{"name": names.get(k, k), "offer": club.offers[k], "ratio": club.offers[k] / club.worth[k] if club.worth[k] else None}
                            for k in sorted(found.now, key=lambda k: (-club.offers[k], k))],
                "raises": sum(club.offers[k] for k in found.now), "if_won": waiting, "if_lost": waiting, "cash_if_lost": after.lock_cash(),
                "not_listed": not_listed_doc(club, names, found.waiting_players),
                "held": [names.get(k, k) for k in sorted(found.cover.held(frozenset(club.offers) & club.squad))],
                "lock_margin": after.lock_cash(), "points_lost_if_won": found.cost, "points_lost_if_lost": found.cost, "net": -found.cost}
    return doc


class Stance(NamedTuple):
    """Where a buy's bid stands: the bid the line is on (yours once one is placed, else the advised) and its chance,
    the bid advised and its chance (a fact of the listing: the same with a bid placed on it or not), the move and `to`, the amount a lower or a raise
    moves a placed bid to (else None), `to_win` the chance at `to` (None with no `to`).
    The move of a listing with no bid placed is bid, or pass (none advised: not a buy). The move of a bid placed is
    approach.stand's: hold, lower, withdraw or raise, read from the funded net. With no
    curve for his auction no chance is known (None) and nothing is advised: a bid placed is held,
    and a listing with none placed is unknown. `found` is the Approach the bid is shown with (None with none)."""
    amount: float | None
    win: float | None
    advised: float | None
    advised_win: float | None
    move: str
    to: float | None = None
    cut: float | None = None
    spent: Spend = Spend()
    found: Approach | None = None
    to_win: float | None = None


def millions(x: float) -> str:
    """An amount in euros in words, in millions to one decimal."""
    return "%.1f million" % (x / 1e6)


def over_walk_away(amount: float | None, cap: float | None) -> bool:
    """Whether a bid is above the walk-away price (False with no bid or no price)."""
    return amount is not None and cap is not None and amount > cap


def net_words(net: float | None, label: str | None) -> str:
    """The net of a bid in words: the expected points against the plan with no buy, the chance of winning counted, or its
    label (cannot be funded, gain only) when it has none."""
    return " Counting its chance of winning it nets %+.1f points against the plan with no buy." % net if net is not None else " Its net is not known (%s)." % label


def stance_why(at: Stance, walk: float | None, rate_yield: float | None, net: float | None, label: str | None, best: Offer | None) -> str | None:
    """The words for a bid placed, from the same funded net the move is chosen by: the amount and its chance, the zero-net price (`walk`) and the
    yield, the net of the bid (`net`, or its `label` when it has none), then the move (hold, lower or raise to the bid of the greatest net `best`
    with its chance and net, or withdraw: no bid nets above 0). None for a listing with no bid placed."""
    if at.amount is None or at.move in ("bid", "pass", "unknown"):
        return None
    away = "no zero-net price" if walk is None else "a zero-net price of " + millions(walk)
    yld = "" if rate_yield is None else " and a yield of %.3f points per million per jornada" % rate_yield
    text = "Your bid of %s has %s, against %s%s.%s " % (millions(at.amount), "an unknown chance" if at.win is None else "a %.0f%% chance" % (100 * at.win), away, yld,
                                                      net_words(net, label))
    if at.move == "withdraw":
        return text + "No bid on this auction nets above 0: withdraw it."
    if at.cut is not None and best is not None:
        short = "A bid of %s has a %.0f%% chance and nets %+.1f points, but the cash at the lock (or the bid limit), with the raises already advised on the other bids placed, does not cover it" % (
            millions(at.cut), 100 * best.win, best.found.net)
        return text + short + (": raise it only to %s." % millions(at.to) if at.to is not None else ": Keep it.")
    if at.move in ("lower", "raise") and best is not None and at.to is not None:
        return text + "A bid of %s has a %.0f%% chance and nets %+.1f points: %s it to %s." % (millions(at.to), 100 * best.win, best.found.net, at.move, millions(at.to))
    return text + ("Keep it: no chance is known for this auction." if at.win is None else "Keep it.")


def outcomes(found: Approach) -> tuple[float, float]:
    """The points a funded bid adds to the plan with no buy if it is won and if it is lost (the net is their average at the chance of winning)."""
    return (round(found.gain - found.paid - (found.cost_won - found.credit_won - found.base), 9) + 0.0,
            round(-(found.cost_lost - found.credit_lost - found.base), 9) + 0.0)


def sells_words(funding: Doc) -> str:
    """The sales of a funding in words: tonight's, then those after the result; empty when the funding sells nobody (cash carries the bid)."""
    tonight = "tonight " + ", ".join(t["name"] for t in funding["tonight"]) if funding["tonight"] else ""
    after = "; ".join(x for x in (", ".join(funding["if_won"]) + " if won" if funding["if_won"] else "",
                                  ", ".join(funding["if_lost"]) + " if lost" if funding["if_lost"] else "") if x)
    return ", then ".join(x for x in (tonight, after) if x)


def plan_line(b: Doc) -> str:
    """The funded plan of a buy line as one sentence: the bid and its chance, the sales that fund it tonight and after the result, the expected
    net, what it adds if won and costs if lost, and what it displaces."""
    f = b["funding"]
    return "buy %s at %s (%.0f%% to win), funded by selling %s: %+.1f points expected (%+.1f if won, %+.1f if lost); displaces %s." % (
        b["name"], millions(b["amount"]), 100 * b["win"], sells_words(f) or "nobody (cash covers it)", b["net"], b["if_won_points"], b["if_lost_points"],
        ", ".join(b["displaces"]) or "nobody") + (
        " Cash at the lock %s if won, %s if lost; worst case %+.1f points." % (millions(f["lock_margin"]), millions(f["cash_if_lost"]),
                                                                          min(b["if_won_points"], b["if_lost_points"])))


def bid_items(buys: Sequence[Doc], lock_at: str | None) -> list[Doc]:
    """The lines of do that name a bid to place or raise, one for each open listing of `buys` the owner can act on, by close then net: a bid
    placed that the board advises to raise, "raise to X by T" with X its `to` (raise-only, already cut to the cash at the lock and the walk-away:
    the amount bidlimit.bid_limit allows on the same board); a listing with no bid and nothing that binds (why_not_placed `person`: the chance, the
    limit, the squad and the lock cash allow it), "bid X by T" with X the bid advised, `why` the funded plan in words and, when sales fund it,
    that they are to be made before the lock (`lock_at`, a stamp) for the cash at the lock to stay 0 or more, whatever the cash at the cut. T is the listing's close.
    `net` is the funded net of the advised bid (X is that bid or its cut-back, `win` the chance at X). The items read the buy lines and compute
    nothing; a line held, lowered, withdrawn or refused has none, and sending stays with the owner (the `act` block names the app's ids). Each item is
    judged by its own line: the advised buys share the joint chain and the cash audit, but the bid limit and the squad places are per line (not joint,
    as buy_lines says), so the owner may find a place or the limit missing for the last of several."""
    out = []
    for b in sorted(buys, key=lambda b: (b["closes"] or "", -(b["advised_net"] or 0.0), b["key"])):
        raising = b["done"] and b["move"] == "raise" and b["to"] is not None
        if not (raising or not b["done"] and b["move"] == "bid" and b["why_not_placed"] == PERSON):
            continue
        amount, win = (b["to"], b["to_win"]) if raising else (b["amount"], b["win"])
        close = snapshot_stamp(b["closes"] or "")
        by = "" if close is None else " by " + shown(close, "%d %b %H:%M")
        sales = "" if raising else sells_words(b["funding"])
        lock = snapshot_stamp(lock_at or "")
        what = "raise" if raising else "bid"
        label = "raise %s to %s%s" % (b["name"], millions(amount), by) if raising else "bid %s on %s%s" % (millions(amount), b["name"], by)
        out.append({"what": what, "label": label, "step": what, "name": b["name"], "key": b["key"], "pos": b["pos"], "amount": amount, "win": win, "gain": b["gain"],
                    "net": b["advised_net"], "until": b["closes"], "done": False, "accepts": [], "needed": False,
                    "why": b["why"] if raising else b["line"] + (" Place it now and make the sales before the lock%s: the cash at the lock is 0 or more only if they are made." % ("" if lock is None else " (" + shown(lock) + ")") if sales else ""),
                    "act": b["act"]})
    return out


def rejected_line(b: Doc) -> Doc:
    """The compact row of a candidate that is not a funded plan: who, why (a code and words), the net where it has one and the gain."""
    alone = b["net_alone"] is not None and b["net"] is not None and abs(b["net_alone"] - b["net"]) > 5e-3
    return {"name": b["name"], "key": b["key"], "pos": b["pos"], "asking": b["asking"], "gain": b["gain"], "net": b["net"], "net_alone": b["net_alone"],
            "covered_by": b["covered_by"], "reason": b["reason"],
            "why": REASONS[b["reason"]] + (" (covered by %s)" % b["covered_by"] if b["reason"] == "covered" and b["covered_by"] else "")
            + (" (the bids together cost the eleven more in sales to cover the cash than it adds: the joint net of the whole audited set is %+.1f with it, %+.1f without%s)"
               % (b["audit"].j_with, b["audit"].j_without, ", it competes with " + ", ".join(b["audit"].rivals) if b["audit"].rivals else "") if b["reason"] == "cash_set" else "")
            + ("" if b["net"] is None else " (net %+.1f%s)" % (b["net"], ", %+.1f alone" % b["net_alone"] if alone else ""))}


def displaced(names: dict[str, str], sold: Iterable[str], replaces: str | None) -> list[str]:
    """Who a funded plan displaces: the players it sells after the result, then the one of the eleven the buy takes the place of."""
    return [names.get(k, k) for k in sorted(sold)] + ([names.get(replaces, replaces)] if replaces else [])


def stance_of(r: decision.Prospect, curve: Curve | None, trying: bool, bid: Bidding, advised: float | None, advised_win: float | None,
              fund: Callable[[float, float], Approach | None], spent: Spend = Spend()) -> Stance:
    """The Stance of a listing, shown with its funded Approach. With a bid placed it is approach.stand (the funded net of the placed bid against
    the best of the Bidding: hold, lower, withdraw or raise; hold when no Bidding was made or no curve is known), funded at the placed amount;
    otherwise the best Offer's bid when it is advised (bid), else pass. The raises of the bids placed are cumulative (`spent`, approach.Spend: the raises
    advised before this one): a raise the cash at the lock does not cover is cut back or held (approach.stand), which `to` and `cut` say; the bid
    advised and its chance stay the best bid's: how the room is shared among the bids placed is no evidence about the listing."""
    placed = r.placed
    if placed is None:
        return Stance(bid.best.amount if bid.best else None, bid.best.win if bid.best else None, advised, advised_win, "bid" if advised is not None else "pass",
                      found=bid.best.found if bid.best else None)
    if curve is None:
        return Stance(placed, None, None, None, "hold")
    win = chance(curve, placed / r.ask)
    here = fund(placed, win)
    got = stand(bid, here, placed, spent) if trying else Stand("hold", None)
    return Stance(placed, win, advised, advised_win, got.move, got.to, got.cut, got.spent, here, None if got.to is None else chance(curve, got.to / r.ask))


class Buys(NamedTuple):
    """What buy_lines makes of the market: the `lines` (advised buys and bids placed), the funded `plans`, the candidates `left` out and the
    `ladders` of every candidate looked at (shadow.Ladder: the bids tried and the Approach of each), the input of the shadow price."""
    lines: list[Doc]
    plans: list[Doc]
    left: list[Doc]
    ladders: list[Ladder]


def resale_of(row: decision.Prospect) -> float:
    """What a buy of this opportunity row for his points is expected to fetch: hurdle.draw of his worth (his asking price with none) less the
    fall the row's Stake charges (hurdle.falls). The one resale the funded net's buys and replacements read."""
    return hurdle.draw(row.value or row.ask) + hurdle.falls(row.stake)


class Case(NamedTuple):
    """A candidate of buy_lines looked at alone: its opportunity row `r`, `curve`, whether it was `trying`, its Bidding `bid` against the plan with
    no buy, the `fund` of one bid and its `money`."""
    r: decision.Prospect
    curve: Curve | None
    trying: bool
    bid: Bidding
    fund: Callable[[float, float], Approach | None]
    money: Money


def reason_of(curve: Curve | None, trying: bool, bid: Bidding, low: str) -> str | None:
    """Why a listing has no funded plan, one of REASONS (None: it has one, the net of its best bid above FUNDED_FLOOR); `low` is the reason of a best
    net not above it."""
    best = bid.best
    return ("no_curve" if curve is None else "not_evaluated" if not trying else "no_win_chance" if not any(p >= hurdle.WIN_FLOOR and ratio >= 1.0 for ratio, p in curve)
            else "unfundable" if best is None else low if not best.found.net > FUNDED_FLOOR else None)


def placed_win(c: Case) -> float:
    """The chance of the bid placed on a candidate at its amount (1 when no chance is known for the auction)."""
    assert c.r.placed is not None
    return 1.0 if c.curve is None else chance(c.curve, c.r.placed / c.r.ask)


class Joint(NamedTuple):
    """A candidate judged in the chain: its Bidding `bid` given the better ones chosen before it, the `loss` (points, win-weighted per unit of win
    chance) its gain fell by, and `by` the chosen buy that covers it most (None unless it is left out as covered)."""
    bid: Bidding
    loss: float
    by: str | None


def joint_chain(squad: frozenset[str], pos: dict[str, str], cells: valuation.Cells, pool: list[Case], memo: valuation.Memo) -> dict[str, Joint]:
    """The Joint of each candidate of `pool` (the bids placed and the buys funded alone, each with its Bidding alone): the greedy chain, the one place
    the board's nets are made joint (grading reads it through buy_lines). Each step takes the candidate of the greatest marginal net (approach.given:
    its net with the points it adds lowered to what it adds to the squad plus the buys chosen so far, win-weighted, valuation.expected_gain), a
    bid placed among them, judged given only the better ones chosen before it; a bid placed with no Bidding goes first. A free candidate
    is chosen only while its marginal is above FUNDED_FLOOR, then the rest of the free are left out, covered (`by` the chosen buy that takes
    most of their gain); a bid placed is always in the chain. A chosen buy is held at the chance of its bid (a placed bid's chance at its amount, 1
    when none is known) unless it is a hold (sold again) or a placed bid whose marginal net is not above 0 (`stand` withdraws it). The marginals
    sum to the set's net in any order and none exceeds the net alone. Cost: each candidate is looked at once per step over at most 2^JOINT_MAX
    squads (valuation.JOINT_MAX of the buys held), each squad and gain remembered in `memo`: about the candidates x 2^7 gains."""
    held: dict[str, float] = {}
    left = {c.r.player: c for c in pool}
    final: dict[str, Joint] = {}
    out: list[str] = []

    def marginal(k: str) -> Joint:
        c = left[k]
        loss = c.r.gain - valuation.expected_gain(squad, k, held, c.r.window, pos, cells, memo)
        return Joint(given(c.bid, loss, c.money.kappa), loss, None)

    def net(k: str, j: Joint) -> float:
        return j.bid.best.found.net if j.bid.best is not None else float("inf") if left[k].r.placed is not None else float("-inf")

    while left:
        step = {k: marginal(k) for k in left}
        first = min(step, key=lambda k: (-net(k, step[k]), -left[k].r.gain, k))
        c, got = left[first], step[first]
        if c.r.placed is None and not net(first, got) > FUNDED_FLOOR:
            for k in [k for k, x in left.items() if x.r.placed is None]:
                out.append(k)
                del left[k]
            continue
        final[first] = got
        top = got.bid.best
        if c.r.profit <= 0 and (c.r.placed is None or top is None or top.found.net > 0):
            held[first] = placed_win(c) if c.r.placed is not None else top.win if top is not None else 0.0
        del left[first]
    for k in out:
        c = next(x for x in pool if x.r.player == k)
        loss = c.r.gain - valuation.expected_gain(squad, k, held, c.r.window, pos, cells, memo)
        cover = {x: valuation.expected_gain(squad, k, {x: w}, c.r.window, pos, cells, memo) for x, w in held.items()}
        final[k] = Joint(given(c.bid, loss, c.money.kappa), loss, min(cover, key=lambda x: (cover[x], x)) if cover and loss > 1e-9 else None)
    return final


def stance_in(c: Case, joint: Joint, spent: Spend) -> Stance:
    """The Stance of a case judged in the chain (its Bidding given the better buys, `joint`): the one place the advised bid and the funding given
    the others are made. The raises of the bids placed share the cash at the lock, spent in the ORDER OF THE CHAIN (marginal net, best first;
    buy_lines threads `spent` through it), so a bid of a lower marginal net never takes the room of one of a higher."""
    best = joint.bid.best
    clears = best is not None and best.found.net > FUNDED_FLOOR

    def given_fund(amount: float, win: float) -> Approach | None:
        return given_at(c.fund(amount, win), win, joint.loss)
    return stance_of(c.r, c.curve, c.trying, joint.bid, best.amount if best is not None and clears else None, best.win if best is not None and clears else None,
                     given_fund, spent)


def placed_stances(cases: list[Case], chain: dict[str, Joint]) -> dict[str, Stance]:
    """The Stance of each bid placed among `cases`, judged in the order of `chain` (the order the joint chain chose them in: marginal net, best first),
    each raise spending the cash at the lock the earlier ones left (approach.Spend)."""
    out: dict[str, Stance] = {}
    spent = Spend()
    for k in chain:
        c = next((x for x in cases if x.r.player == k), None)
        if c is not None and c.r.placed is not None:
            out[k] = stance_in(c, chain[k], spent)
            if out[k].move == "raise":
                spent = out[k].spent
    return out


def held_of(lines: Sequence[Doc], rows: dict[str, decision.Prospect]) -> list[Held]:
    """The bids the audit weighs from the lines of the board (the bids placed that are not withdrawn, the advised ones): each at the amount and chance the
    line leaves it at (a raise or a lower at its `to`), the chance of a bid placed 1 when unknown."""
    out = []
    for b in lines:
        if b["move"] == "withdraw" or b["amount"] is None:
            continue
        moved = b["move"] in ("raise", "lower") and b["to"] is not None
        win = b["to_win"] if moved else b["win"]
        r = rows[b["key"]]
        out.append(Held(b["key"], b["to"] if moved else b["amount"], 1.0 if win is None and b["done"] else win or 0.0, b["net_alone"] or 0.0, r.window, r.value or r.ask, b["done"], r.close_at))
    return out


def terms_of(inp: decision.Inputs, club: Club, rate: float, closes: int) -> Callable[[decision.Prospect, float | None], tuple[Club, Rounds, Money]]:
    """The terms a buy of a Prospect is funded on, given what he is expected to fetch (`resale`): the Club with the bids pending but his, the Rounds of
    his window (his sales over the jornadas the next lock counts for) with `closes` the closes left, and the Money at `rate`."""
    _, cells = decision.cells_of(inp)
    locks = decision.lock_times(inp)
    bids = {b.player: b.amount for b in inp.bids}
    window = decision.window_of(locks, cells, None)

    def terms(r: decision.Prospect, resale: float | None) -> tuple[Club, Rounds, Money]:
        return (club._replace(pending=(len(bids) - (r.player in bids), sum(bids.values()) - bids.get(r.player, 0.0))), Rounds(cells, window, r.window, closes),
                Money(rate, len(window), resale))
    return terms


def buy_lines(inp: decision.Inputs, names: dict[str, str], club: Club, got: list[decision.Prospect], cost0: float, rate: float, n_closes: int, audited: bool = True) -> Buys:
    """The buys of the board, the funded plans and the candidates left out. Every player on the market with an asking price and a gain (or a bid
    placed; one who adds no points is no candidate) is a candidate, best gain first; the first EVALUATED_BUYS get a Bidding (approach.bidding): the funded net of each bid of the auction
    curve against the plan with no buy (`cost0`, its cost in the one objective), the bid being the one of the greatest net and the walk-away price
    the one at which it is 0. A plan whose best net is above FUNDED_FLOOR is a funded plan (`plans`, by net, one `line` each); of them those whose
    is above FUNDED_FLOOR is advised (`buys`, with the bids placed first, a bid placed whatever its net: a move of hold, lower,
    withdraw or raise, a `why` in words, approach.stand on the funded net). Every other candidate is in `rejected` with its `reason` and net;
    none is dropped without being counted. Nets are joint (joint_chain): a placed bid's net is judged given the other bids placed, an advised
    buy's given the bids placed and the better advised ones; `net_alone` keeps the net funded alone, and a candidate whose net given them is not
    above FUNDED_FLOOR is rejected as `covered`, naming the buy that covers it. The bids placed are candidates of the same chain (judged given the
    better ones before them, not given all the others). Joint in cash (cash_audit, after the chain; `audited` False leaves it out): each plan is funded alone against the full cash, so the set is audited:
    the bids placed and the best advised ones (at most JOINT_MAX in all: the one cap, the chain's, so the exact expectation is over at most 2^JOINT_MAX
    sets won; the advised beyond it are not audited until a drop promotes them, and the audit runs again until it drops none) that close before a lock whose
    cash their winning together leaves below 0 are priced by the cover of each set won (approach.cover_cost: never secure, the club that has won it), and
    the keep-set of the advised bids of the greatest joint net J is kept (audit_cash): the others are rejected as `cash_set`, their `why` giving J with and
    without and the bids they compete with; a bid placed is never dropped, and a set whose cash at the lock is 0 or more is left as the chain made it.
    Not joint: the bid limit and the squad slots; the sales and credit of a later lock; a bid placed whose chance is unknown counts as won; only the JOINT_MAX likeliest buys
    held are conditioned on (the rest ignored, ties by key), which can only overstate a gain. `n_closes` the closes left before the lock: a sale after a result is priced at the last (approach.prices)."""
    pos, cells = decision.cells_of(inp)
    curves = decision.curves_of(inp)
    seen = {a.player: a for a in inp.auctions}
    terms = terms_of(inp, club, rate, n_closes)
    sides: dict[tuple[frozenset[str], tuple[int, ...]], Side] = {}
    market = [r for r in got if r.buyable and (r.gain + r.profit > 0 or r.placed is not None)]
    mine = [r for r in market if r.placed is not None]
    wanted = mine + [r for r in market if r.placed is None]
    cases: list[Case] = []
    for i, r in enumerate(wanted):
        k = r.player
        curve = curves.get(k)
        held_club, rounds, money = terms(r, None if r.profit > 0 else resale_of(r))

        def fund(amount: float, win: float, r: decision.Prospect = r, k: str = k, held_club: Club = held_club, rounds: Rounds = rounds,
                 money: Money = money) -> Approach | None:
            earns = hurdle.profit(r.stake, amount)
            return approach(held_club, k, amount, win, rounds, cost0, sides, earns, money)
        trying = i < EVALUATED_BUYS and curve is not None
        bid = bidding(curve, r.ask, fund, money.kappa) if trying and curve is not None else Bidding((), None, None)
        cases.append(Case(r, curve, trying, bid, fund, money))
    squad = decision.squad_of(inp)
    memo = valuation.Memo()
    chain = joint_chain(squad, pos, cells, [c for c in cases if c.r.placed is not None or reason_of(c.curve, c.trying, c.bid, "net_not_positive") is None], memo)
    out: list[Doc] = []
    ladders: list[Ladder] = []
    stances = placed_stances(cases, chain)
    for c in cases:
        r, curve, trying, alone = c.r, c.curve, c.trying, c.bid
        k, placed = r.player, r.placed
        name = names.get(k, k)
        auction_reason = reason_of(curve, trying, alone, "net_not_positive")
        ladders.append(Ladder(k, name, r.replaces, auction_reason, alone, r.close_at))
        joint = chain.get(k, Joint(alone, 0.0, None))
        loss, bid = joint.loss, joint.bid
        if placed is not None:
            reason = reason_of(curve, trying, bid, "net_not_positive")
        else:
            reason = auction_reason if auction_reason is not None else reason_of(curve, trying, bid, "covered")
        best = bid.best
        walk = bid.walk_away if best is not None else None
        at = stances[k] if placed is not None else stance_in(c, joint, Spend())
        shown = at.found
        amount, win = at.amount, at.win
        found = shown if shown is not None and shown.feasible else None
        funding = None if shown is None or amount is None else funding_doc(club, names, shown, amount)
        shown_net = found.net if found is not None else None
        net_alone = (shown_net + at.win * loss if shown_net is not None and at.win is not None else None) if placed is not None else \
            (alone.best.found.net if alone.best is not None else None)
        label = None if shown_net is not None else UNFUNDED if shown is not None else GAIN_ONLY
        auction = seen.get(k)
        won_pts, lost_pts = outcomes(found) if found is not None else (None, None)
        covering = names.get(joint.by, joint.by) if joint.by else None
        out.append({
            "name": name, "pos": r.pos, "what": "buy", "label": "buy " + name, "step": "placed" if placed is not None else "bid",
            "price": r.asking, "asking": r.asking, "amount": amount, "win": win, "advised": at.advised, "advised_win": at.advised_win,
            "advised_net": best.found.net if best is not None and at.advised is not None else None,
            "move": at.move, "to": at.to, "to_win": at.to_win, "closes": r.close_at,
            "why": stance_why(at, walk, r.per_jornada, shown_net, label, best),
            "plan": False, "done": placed is not None,
            "key": k, "gain": r.gain, "net": shown_net, "net_alone": net_alone, "covered_by": covering, "net_label": label, "per": "season", "more": False, "detail": None, "trace": None, "flip": None,
            "replaces": names.get(r.replaces, r.replaces) if r.replaces else None, "per_million": r.per_million, "n": r.stake.n, "yield": r.per_jornada, "walk_away": walk,
            "reason": reason, "if_won_points": won_pts, "if_lost_points": lost_pts,
            "displaces": [] if found is None else displaced(names, found.if_won, r.replaces),
            "price_next": r.price_next, "price_lock": r.price_lock,
            "facts": [["asking", r.asking, "money"], ["walk-away price", walk, "money"], ["bid", amount, "money"],
                      ["chance to win", win, "chance"]]
            + ([["advised bid", at.advised, "money"], ["chance at the advised bid", at.advised_win, "chance"]] if placed is not None else [])
            + [["points added", r.gain, "points"]]
            + ([["net if bought alone", net_alone, "points"]] if net_alone is not None and shown_net is not None and abs(net_alone - shown_net) > 5e-3 else [])
            + ([["price expected after the hold", r.stake.proceeds, "money"], ["points the hold earns", hurdle.profit(r.stake, amount) if amount else 0.0, "points"]]
               if r.stake.k < r.stake.n and amount else []),
            "bids": auction.bids if auction else None,
            "auction": {"yours": bool(auction.mine), "listings": auction.n, "thin": bool(auction.thin), "cell": auction.cell}
            if auction else {"yours": False, "listings": 0, "thin": True, "cell": ""},
            "funding": funding, "accepts": [], "act": []})
    placed_lines = [b for b in out if b["done"]]
    free = [b for b in out if not b["done"]]
    funded_plans = sorted((b for b in free if b["reason"] is None), key=lambda b: (-b["net"], -b["gain"], b["name"]))
    rows = {r.player: r for r in got}
    memo_covers: dict[frozenset[str], float] = {}
    while audited:
        ranked = sorted(placed_lines, key=lambda b: (-(b["net"] or 0.0), b["key"])) + sorted(funded_plans[:TOP_BUYS], key=lambda b: (-b["net"], b["key"]))
        gone = cash_audit(inp, club, rate, held_of(ranked[:valuation.JOINT_MAX], rows), memo_covers)
        for b in free:
            if b["key"] in gone:
                b["reason"], b["audit"] = "cash_set", gone[b["key"]]._replace(rivals=tuple(names.get(k, k) for k in gone[b["key"]].rivals))
        funded_plans = [b for b in funded_plans if b["reason"] is None]
        audited = bool(gone)
    for b in funded_plans:
        b["line"] = plan_line(b)
    advised_lines = funded_plans[:TOP_BUYS]
    left = [rejected_line(b) for b in free if b["reason"] is not None]
    lines = placed_lines + advised_lines
    overlapped(inp, lines, rows)
    plans = [{"name": b["name"], "key": b["key"], "pos": b["pos"], "asking": b["asking"], "bid": b["amount"], "win": b["win"], "walk_away": b["walk_away"],
              "net": b["net"], "net_alone": b["net_alone"], "gain": b["gain"], "if_won_points": b["if_won_points"],
              "if_lost_points": b["if_lost_points"], "worst": min(b["if_won_points"], b["if_lost_points"]), "displaces": b["displaces"],
              "cash_if_won": b["funding"]["lock_margin"], "cash_if_lost": b["funding"]["cash_if_lost"], "funding": b["funding"], "line": b["line"]}
             for b in funded_plans]
    return Buys(lines, plans, left, ladders)


PERSON = "person"
WHY_NOT = ("bid_limit", "slots", "cash", "win_chance", PERSON)


class Room(NamedTuple):
    """What an advised bid is placed against, each read from where the board already has it: `can_bid` the bid limit left (the can_bid of the
    document), `slots` the squad places left (decision.funds_of), `owned` the keys whose money the lock cover owns (the shadow's `cash_binding`
    candidates). The cash is the line's own funding (its cash at the lock), not a fact of the room."""
    can_bid: float
    slots: int
    owned: frozenset[str]


def why_not_placed(line: Doc, room: Room) -> str | None:
    """Why an advised buy is not placed, one of WHY_NOT, None for a bid placed. The first that holds, in this order (a bid the rules of the game refuse
    says so even when cash is also short, the judgement of the board next, the person last): `bid_limit` (the bid is above what bids can total:
    room.can_bid), `slots` (no squad place is left), `cash` (the line's funded plan does not carry the cash at the lock: approach.funded_room below 0,
    which an unfunded plan is, or the cover owns the money the bid needs; cash below 0 at the cut is not a reason, the plan's sales fund it before the
    lock; the plan charges the bid to the next lock whenever it closes, which can only make `cash` too early, never too late), `win_chance` (the chance at the advised bid is under hurdle.WIN_FLOOR),
    else `person`: nothing binds, the advice stands and it is for you to place it."""
    if line["done"]:
        return None
    if line["amount"] is not None and line["amount"] > room.can_bid:
        return "bid_limit"
    if room.slots <= 0:
        return "slots"
    if funded_room(line.get("funding") or {}) < 0 or line["key"] in room.owned:
        return "cash"
    if line["win"] is None or line["win"] < hurdle.WIN_FLOOR:
        return "win_chance"
    return PERSON


def overlapped(inp: decision.Inputs, lines: list[Doc], got: dict[str, decision.Prospect]) -> None:
    """Sets `gain_with_better` on each buy line: the points he adds over his window to the squad plus the buys above him that are
    not holds; adds a fact when it is below his `gain`. The first line's is its own gain."""
    pos, cells = decision.cells_of(inp)
    squad = decision.squad_of(inp)
    above: frozenset[str] = frozenset()
    for b in lines:
        r = got[b["key"]]
        b["gain_with_better"] = valuation.Buyer(squad | above, r.window, pos, cells).gain(b["key"])
        if b["gain_with_better"] < b["gain"]:
            b["facts"].append(["points added if the buys above are won too", b["gain_with_better"], "points"])
        if r.profit <= 0:
            above = above | {b["key"]}


def target_lines(names: dict[str, str], got: list[decision.Prospect]) -> list[Doc]:
    return [{"name": names.get(r.player, r.player), "pos": r.pos, "status": r.status, "gain": r.gain,
             "asking": r.asking, "bid": r.bid, "win": r.win, "placed": r.placed,
             "replaces": names.get(r.replaces, r.replaces) if r.replaces else None,
             "per_million": r.per_million, "price_next": r.price_next, "price_lock": r.price_lock, "n": r.stake.n, "yield": r.per_jornada,
             "available": r.status == "market"}
            for r in [r for r in got if r.gain > 0][:TOP_TARGETS]]


def list_line(inp: decision.Inputs, names: dict[str, str], extras: decision.Extras) -> list[Doc]:
    mine = decision.squad_of(inp)
    got = {h.player: h for h in extras.held}
    known = extras.known
    todo = sorted(current.offer_cover(mine, extras.listed, ()).unlisted, key=lambda k: (names.get(k, k), k))
    if not todo:
        return []
    label = "list " + ", ".join(names.get(k, k) for k in todo)
    return [{"name": ", ".join(names.get(k, k) for k in todo), "pos": "", "what": "list", "label": label, "step": "list",
             "amount": None, "done": False, "accepts": [None], "gain": None, "per": None, "facts": [], "more": False,
             "detail": None, "trace": None, "flip": None, "plan": False,
             "act": [{"player_team": got[k].player_team, "player": got[k].player_id or k, "market": None, "bid": None,
                      "pos": known.get(k, decision.UNKNOWN).pos, "value": got[k].value} for k in todo if k in got]}]


def bid_act(placed: decision.Placed | None, pos: str) -> list[Doc]:
    """What acts on a bid of yours, as the app knows it (the shape of a list line's `act`): [] when none stands on the market, else its one entry with
    the app's player id, market id and bid id (the app's, never the line's key)."""
    return [] if placed is None else [{"player_team": None, "player": placed.player_id, "market": placed.market, "bid": placed.bid, "pos": pos,
                                       "value": None}]


def replacement_row(inp: decision.Inputs, names: dict[str, str], club: Club, sold: str, r: decision.Prospect, offer: Offer) -> Doc:
    """The row of the pair that sells `sold` and buys the market row r, funded as found says: the buy's asking and bid and chance,
    the pair's Delta (valuation.read, the buy arriving at its close) and its net (Approach.net, the bid lost counted), the cash at
    the lock if the bid is won and the funding."""
    pos, cells = decision.cells_of(inp)
    locks = decision.lock_times(inp)
    k, found = r.player, offer.found
    pair = valuation.read(club.squad, valuation.Move(frozenset({sold}), frozenset({k}), None, r.close_at), decision.window_of(locks, cells, None),
                          locks, pos, cells)
    return {"what": "replace", "name": names.get(k, k), "key": k, "pos": r.pos, "sell": names.get(sold, sold),
            "asking": r.asking, "bid": offer.amount, "win": offer.win, "gain": found.gain, "net": found.net, "delta": delta_doc(pair),
            "cash_after": found.lock_margin, "feasible": True, "why_infeasible": None,
            "facts": [["asking", r.asking, "money"], ["bid", offer.amount, "money"], ["chance to win", offer.win, "chance"],
                      ["net points", found.net, "points"]],
            "funding": funding_doc(club, names, found, offer.amount)}


def replacement_rows(inp: decision.Inputs, names: dict[str, str], club: Club, got: Sequence[decision.Prospect], sells: Sequence[Doc],
                     rate: float, cost0: float, n_closes: int) -> None:
    """Sets, on every row of sells whose sale leaves no legal eleven, "replacement": the best pair (replacement_row) that sells the
    player and buys a player of the market with a bid advised (his row of got) in the positions that make the squad legal again, the
    most net points (Approach.net against the plan with no buy, `cost0`, and at the bid of the greatest net: approach.bidding) of those approach.replacement funds, among the TOP_REPLACEMENTS best forecast of the
    EXAMINED_REPLACEMENTS best forecast that fit; or None
    with "replacement_why_not" "no_candidate" (no such player on the market) or "no_cash" (none is funded)."""
    pos, cells = decision.cells_of(inp)
    curves = decision.curves_of(inp)
    terms = terms_of(inp, club, rate, n_closes)
    for sale in sells:
        if sale["feasible"]:
            continue
        sold = sale["key"]
        fits = [r for r in got if r.buyable and r.player in curves and r.player not in club.squad
                and eleven.points((club.squad - {sold}) | {r.player}, pos, {}) is not None]
        ahead = {r.player: sum(cells[j].get(r.player, 0.0) for j in r.window) for r in fits}
        best: tuple[float, str, decision.Prospect, Offer] | None = None
        funded_n = 0
        for r in sorted(fits, key=lambda r: (-ahead[r.player], r.player))[:EXAMINED_REPLACEMENTS]:
            k = r.player
            held_club, rounds, money = terms(r, resale_of(r))

            def fund(amount: float, win: float, k: str = k, held_club: Club = held_club, rounds: Rounds = rounds, money: Money = money) -> Approach:
                return replacement(held_club, sold, k, amount, win, rounds, money, cost0)
            offer = bidding(curves[k], r.ask, fund, money.kappa).best
            if offer is None:
                continue
            funded_n += 1
            if best is None or (offer.found.net, k) > best[:2]:
                best = (offer.found.net, k, r, offer)
            if funded_n == TOP_REPLACEMENTS:
                break
        if best is None:
            sale["replacement_why_not"] = "no_cash" if fits else "no_candidate"
        else:
            sale["replacement"] = replacement_row(inp, names, club, sold, best[2], best[3])


def cash_loss_rows(at: str, club: Club, rounds: Rounds, rate: float, held: Sequence[Held], locks: Iterable[str], base: Club | None = None) -> list[rec.CashLossRow]:
    """The CashLossRow of each of `locks` (stamps with their colon), ascending, of the `club` (cashloss.cash_loss at the cash it plans for the lock, `club.lock_cash()`, before
    the bids) and, as `base_cash`, `base_at` and `base_slope`, of the `base` (the club before any cover, its cash short when the plan is a cover; the `club` itself when None),
    read by the same selectors at its own lock cash: the loss and the slope of the cut's cash before the cover is made. The bids are the `held` ones (a player once, the last entry standing), those closing before the lock or with no close counting for it (cash_audit's rule). The
    row's lock is stamped as the cut is. Pure; the same rows in whatever order the bids are given, one entry a player."""
    bids = {h.key: cashloss.Bid(h.win, h.amount, h.value) for h in held}
    closing = {h.key: h.close for h in held}
    base = club if base is None else base
    cash, base_cash = club.lock_cash(), base.lock_cash()
    out = []
    for lock in sorted(set(locks)):
        ahead = frozenset(k for k, close in closing.items() if close is None or close < lock)
        measure = cashloss.cash_loss(club, rounds, rate, bids, {lock: ahead})
        before = measure if base is club else cashloss.cash_loss(base, rounds, rate, bids, {lock: ahead})
        out.append(rec.CashLossRow(at, lock.replace(":", ""), cash, measure.at(lock, cash), measure.slope(lock, cash), measure.p_short(lock, cash),
                                   base_cash, before.at(lock, base_cash), before.slope(lock, base_cash)))
    return out


def locks_reached(locks: Iterable[str], stamps: Iterable[str]) -> list[str]:
    """The `locks` (stamps, ascending) the cut can tell apart: those up to the first at or after the latest of `stamps` (the closes of the bids it holds), and the first lock
    when there are none; a later lock reads the same bids and cash as that one, so its row would repeat it."""
    ordered = sorted(set(locks))
    last = max(stamps, default="")
    return [lock for i, lock in enumerate(ordered) if i == 0 or ordered[i - 1] < last]


def shadow_base(club: Club, base: Approach | None, found: Plan | None, locks: Iterable[str], ladders: Sequence[Ladder]) -> shadow.Base | None:
    """The Base the shadow prices (shadow.base_of) with the deadlines the cut can tell apart, the cash audit's lock structure (locks_reached by the closes of the ladders that have a bid):
    the cash at each is the one lock cash, a bid is charged to the locks after its close."""
    return shadow.base_of(club, base, found, locks_reached(locks, [x.close for x in ladders if x.close and x.bidding.offers]))


def cash_loss_records(at: str, inp: decision.Inputs, made: Board, got: Sequence[decision.Prospect], rate: float) -> list[rec.CashLossRow]:
    """The cash_loss records of the cut, a shadow nothing reads: cash_loss_rows of the club the board's cover leaves (approach.Plan.after: the sales of the cover made, so `at`
    excludes the cover's own cost, `found.cost`; the base_* fields are those of the club before the cover, `made.club`), for each deadline the cut can tell apart (locks_reached by the closes of the bids), the bids weighed being held_of the document's
    buys (the bids placed and the advised ones, at most TOP_BUYS of them), where cash_audit weighs the first JOINT_MAX of those ranked, at the rate the board was made with. The
    cash at every lock is the one lock cash: the credits of the inputs all land by the first deadline (decision.credits_of)."""
    held = held_of(made.doc["buys"], {r.player: r for r in got})
    after = made.club if made.found is None else made.found.after(made.club)
    return cash_loss_rows(at, after, made.rounds, rate, held, locks_reached(decision.deadline_times(inp).values(), [h.close for h in held if h.close]), made.club)


def swap_records(at: str, inp: decision.Inputs, made: Board, got: Sequence[decision.Prospect], rate: float) -> list[rec.DecSwap]:
    """The dec_swap records of the cut, a shadow nothing reads: for each player of the squad whose hold is a fall (hurdle.Exit), the TOP_SWAPS best of the
    EXAMINED_SWAPS best forecast listed players of his position (a buy of `got` with a curve) by the net with the fall credited (DecSwap.net1), each
    the pair that sells him (at his standing offer, else at his draw) and buys the other, funded as replacement_row funds a pair (approach.replacement,
    against the cost of the plan with no buy), its points from valuation.read; the player alone (`into` None) when none is funded. The funded net
    as the board makes it today is net0; net1 adds the credited falls of both (hurdle.fall, as hurdle.resale reads them), which no decision reads."""
    club, rounds = made.club, made.rounds
    pos, cells = decision.cells_of(inp)
    curves = decision.curves_of(inp)
    locks = decision.lock_times(inp)
    window = decision.window_of(locks, cells, None)
    terms = terms_of(inp, club, rate, rounds.closes)
    kappa = Money(rate, len(window)).kappa
    eleven_now = the_eleven(inp)
    shadow_s = made.doc["shadow"]["s"]
    market = {r.player: r for r in got if r.buyable and r.player in curves and r.player not in club.squad}
    ahead = {k: sum(cells[j].get(k, 0.0) for j in r.window) for k, r in market.items()}
    steps = decision.rises_of(inp)
    held = {k: e for k, e in exits_of(inp, club.worth, steps).items() if hurdle.expected_fall(e) < 0}
    out: list[rec.DecSwap] = []
    for x, ex in sorted(held.items()):
        fx = decision.fall_of(inp, ex)
        owed = kappa * hurdle.draw(ex.value) * -fx.credited
        alone = rec.DecSwap(at, x, None, club.pos.get(x, ""), x in eleven_now, ex.value, fx.fit, fx.ratio, fx.credited, None, None, None, None, None, None,
                            None, len(window), rate, kappa, None, None, None, owed, None, None, None, shadow_s)
        rivals = sorted((k for k, r in market.items() if r.pos == club.pos.get(x)), key=lambda k: (-ahead[k], k))[:EXAMINED_SWAPS]
        exits = exits_of(inp, {k: market[k].value or market[k].ask for k in rivals}, steps)
        swaps = []
        for k in rivals:
            r = market[k]
            held_club, rounds_k, money = terms(r, resale_of(r))
            if x not in held_club.offers:
                held_club = held_club._replace(offers={**held_club.offers, x: hurdle.draw(ex.value)})

            def fund(amount: float, win: float, k: str = k, held_club: Club = held_club, rounds_k: Rounds = rounds_k, money: Money = money) -> Approach:
                return replacement(held_club, x, k, amount, win, rounds_k, money, made.cost0)
            offer = bidding(curves[k], r.ask, fund, money.kappa).best
            if offer is None:
                continue
            fy = decision.fall_of(inp, exits[k])
            gain_y = kappa * (hurdle.resale(exits[k]._replace(hold=fy.credited)) - resale_of(r))
            pair = valuation.read(club.squad, valuation.Move(frozenset({x}), frozenset({k}), None, r.close_at), window, locks, pos, cells)
            swaps.append(alone._replace(into=k, value_y=exits[k].value, ask_y=r.ask, close_y=r.close_at, fit_y=fy.fit, ratio_y=fy.ratio, credited_y=fy.credited,
                                        points=pair.points, bid=offer.amount, win=offer.win, money_today=kappa * (resale_of(r) - offer.amount),
                                        money_credit_y=gain_y, net0=offer.found.net, net1=offer.found.net + owed + gain_y))
        out += sorted(swaps, key=lambda s: (-(s.net1 or 0.0), s.into or ""))[:TOP_SWAPS] or [alone]
    return out


def funds(buys: list[Doc], sells: list[Doc]) -> None:
    for sale in sells:
        sale["for"] = [b["name"] for b in buys
                       if any(t["name"] == sale["name"] for t in (b.get("funding") or {}).get("tonight", []))]


def settle(sells: list[Doc], cover: frozenset[str], now: frozenset[str] = frozenset()) -> None:
    """The verdicts of the sells rows once the cash's uses are known (rows with "for" set by funds; cover the sales of the
    plan that brings cash to 0 at the lock, now those of them taken at their standing offer): a sale that loses points is a sell
    only when its cash has a use (it funds a buy tonight or is in cover), else hold; a sell not taken tonight (worth.take_now)
    is wait; a sale in now is a sell, but a row that is the owner's call (your_call) keeps no verdict: a sale the cover needs is a cost
    (cover_lines), not advice. Then sells first, by per_million."""
    for sale in sells:
        if sale["verdict"] == "sell" and (sale["points_lost"] or 0.0) > worth.NO_LOSS and not sale["for"] and sale["key"] not in cover:
            sale["verdict"] = "hold"
        if sale["verdict"] == "sell" and not worth.take_now(sale["ratio"], sale["offer_percentile"], bool(sale["for"])):
            sale["verdict"] = "wait"
        if sale["key"] in now and sale["verdict"] != "needs_replacement" and not sale["your_call"]:
            sale["verdict"] = "sell"
    sells.sort(key=lambda d: (d["verdict"] != "sell", d["per_million"] is None, d["per_million"], d["key"]))


def credit_line(club: Club) -> Doc:
    """The "wait" line of cash below 0 that the credit due before the lock covers, at its expected: the credit expected and at its low
    case, when it lands and the jornadas it pays for, the risk it runs (risk_doc); nothing to sell."""
    inflow = club.inflow
    landing = snapshot_stamp(inflow.at) if inflow.at else None
    return {
        "what": "wait", "label": "wait for the credit of jornada " + ", ".join(map(str, inflow.jornadas)), "step": "wait", "needed": False,
        "n_closes": None, "expected_cover": [], "expected_raised": 0.0, "need": 0.0, "cost_points": 0.0, "last_close": None,
        "credit_expected": inflow.expected, "credit_low": inflow.low, "credit_at": inflow.at,
        "credit_jornadas": list(inflow.jornadas), **risk_doc(club, club.cash),
        "why": "cash %.0f is below 0 now; jornada%s %s credits about %.0f (%.0f at the low case) at %s, before the lock: "
               "nothing to sell%s" % (club.cash, "s" if len(inflow.jornadas) > 1 else "", ", ".join(map(str, inflow.jornadas)), inflow.expected,
                                      inflow.low, shown(landing) if landing else "", risk_clause(club, club.cash)),
        "accepts": [], "act": []}


WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def untils_of(clock: Clock) -> list[str]:
    """The moments an offer can be accepted until, as stamps (YYYY-MM-DDTHH:MMZ): each close left, then the lock (the offer created at the
    last close is shown on the lock's day); none when no lock is ahead."""
    return [stamped(c) for c in clock.closes] + ([stamped(clock.lock)] if clock.lock else [])


def reserves_doc(untils: Sequence[str], leasts: Sequence[float | None]) -> list[Doc]:
    """The reserve of a sells row: the least offer accepted until each moment (None: the offer is not taken)."""
    return [{"until": u, "least": x if x is None or math.isfinite(x) else None} for u, x in zip(untils, leasts)]


def local(stamp_text: str) -> dt.datetime:
    """A stamp as Madrid time."""
    when = snapshot_stamp(stamp_text)
    assert when is not None, stamp_text
    return when.astimezone(MADRID)


def day_text(when: dt.datetime) -> str:
    """The day as '25 Nov'."""
    return "%d %s" % (when.day, MONTHS[when.month - 1])


def clock_text(when: dt.datetime) -> str:
    """The time as '22:24'."""
    return when.strftime("%H:%M")


def lock_text(when: dt.datetime) -> str:
    """The lock as 'Fri 27 Nov 21:00'."""
    return "%s %s %s" % (WEEKDAYS[when.weekday()], day_text(when), clock_text(when))


def price_text(x: float) -> str:
    """An amount in millions to two decimals, as '30.62M'."""
    return "%.2fM" % (x / 1e6)


def terms(club: Club, option: Option, names: dict[str, str], untils: Sequence[str]) -> list[Doc]:
    """What `option` asks of each sale, by name: accept now (kind "accept", `least` the standing offer, `until` the first moment, when the
    offer expires) or wait (kind "wait", `reserves` the least offer accepted until each moment, none for today's standing offer)."""
    cover = option.cover
    out = [{"name": names.get(k, k), "key": k, "kind": "accept", "least": club.offers[k], "until": untils[0] if untils else None}
           for k in sorted(cover.now, key=lambda k: (-club.offers[k], k))]
    return out + [{"name": names.get(r.player, r.player), "key": r.player, "kind": "wait", "least": r.least[0] if math.isfinite(r.least[0]) else None,
                   "reserves": reserves_doc(untils, [None, *r.least]), "until": untils[-1] if untils else None} for r in cover.waiting]


def option_doc(club: Club, option: Option, names: dict[str, str], untils: Sequence[str]) -> Doc:
    """An Option as a document: `take_now` and `wait` (terms), `fallback` the names of the cheapest players sold for any cash still missing,
    points_lost and cash_at_lock the expectations, `worst` its points and chance."""
    moves = terms(club, option, names, untils)
    return {"take_now": [t for t in moves if t["kind"] == "accept"], "wait": [t for t in moves if t["kind"] == "wait"],
            "fallback": [names.get(k, k) for k in option.cover.emergency], "points_lost": option.points, "cash_at_lock": option.cash,
            "worst": {"points": option.worst, "p": option.p_worst}}


def days_text(days: Sequence[dt.datetime]) -> str:
    """The days as '25 Nov', '25 and 26 Nov' or '24, 25 and 26 Nov' (the month of each when they differ)."""
    shown_days = [str(d.day) if d.month == days[-1].month else day_text(d) for d in days[:-1]] + [day_text(days[-1])]
    return shown_days[0] if len(shown_days) == 1 else "%s and %s" % (", ".join(shown_days[:-1]), shown_days[-1])


def waiting_days(closes: Sequence[str]) -> list[dt.datetime]:
    """The days the offers drawn at the closes are shown: the day after each close."""
    return [local(c) + dt.timedelta(days=1) for c in closes]


def offer_text(least: float) -> str:
    """What a reserve accepts in words: any offer (least under a euro), an offer of `least` or more, or none (infinite: he is kept)."""
    return "any offer" if least < 1.0 else "an offer of %s or more" % price_text(least) if math.isfinite(least) else "no offer"


def new_offer_text(least: float) -> str:
    """What a reserve before the last close does with that day's new offer, in words (offer_text decides how a reserve reads)."""
    return "accept any new offer" if least < 1.0 else "accept his new offer if it is %s or more" % price_text(least) if math.isfinite(least) else "refuse his new offer, whatever it is"


def waiting_text(name: str, standing: float | None, least: Sequence[float], closes: Sequence[str], lock: str) -> str:
    """The sentence of a player waited for: his standing offer is not taken, the new offers are accepted at their least on the days it
    applies (the offers before the last), and at the lock the last close's (offer_text)."""
    days, end = waiting_days(closes), local(lock)
    first = "Do NOT take %s's offer of %s today. " % (name, price_text(standing)) if standing is not None else "Wait for the offers of %s. " % name
    body = least[:-1]
    last = "on %s, before %s, accept %s." % (day_text(days[-1]), clock_text(end), offer_text(least[-1]))
    if not body:
        return first + last.capitalize()
    if max(body) - min(body) < 1.0:
        return first + "On %s %s; %s" % (days_text(days[:len(body)]), new_offer_text(body[0]), last)
    return first + "%s; %s" % ("; ".join("on %s %s" % (day_text(d), new_offer_text(x)) for d, x in zip(days, body)), last)


def waiting_why(least: Sequence[float], closes: Sequence[str]) -> str:
    """A waiting player's row in words: the least offer accepted on the days it applies, the last close's rule on the last day before the lock."""
    days, body = waiting_days(closes), least[:-1]
    last = "%s on %s before the lock" % (offer_text(least[-1]), day_text(days[-1]))
    return last.capitalize() if not body else "accept %s on %s, %s" % (
        offer_text(max(body)), " or ".join(day_text(d) for d in days[:len(body)]), last)


def advice_text(club: Club, names: dict[str, str], best: Option, second: Option | None, clock: Clock, at: dt.datetime) -> str:
    """The cover in words for a reader: cash and lock, what to accept now (before which close), for each player waited for what to refuse
    and accept day by day, the fallback if cash is still short, the points expected and the worst case; the players of the plan not listed (club.unlisted) are named,
    no offer being drawn for them."""
    lock = local(clock.lock) if clock.lock else None
    today = at.astimezone(MADRID).date()
    out = ["Cash %.1fM%s." % (club.cash / 1e6, "; lock " + lock_text(lock) if lock else "")]
    step = 0
    cover = best.cover
    for k in sorted(cover.now, key=lambda k: (-club.offers[k], k)):
        step += 1
        close = local(clock.closes[0]) if clock.closes else None
        when = "tonight" if close is None or close.date() == today else "on " + day_text(close)
        out.append("%d) Accept %s's offer of %s before %s %s." % (step, names.get(k, k), price_text(club.offers[k]), clock_text(close) if close else "the close", when))
    for r in cover.waiting:
        step += 1
        out.append("%d) %s" % (step, waiting_text(names.get(r.player, r.player), club.offers.get(r.player), r.least, clock.closes, clock.lock or "")))
    if cover.waiting and cover.emergency:
        step += 1
        first = cover.emergency[0]
        out.append("%d) If cash is still below 0 after that, sell %s (offer %s), then, if still short, the cheapest other player." % (
            step, names.get(first, first), price_text(pricing_of(club)[first].now)))
    instead = ""
    if second is not None and second.cover.now - cover.now:
        instead = " (selling %s today instead: %.1f)" % (" and ".join(names.get(k, k) for k in sorted(second.cover.now - cover.now)), second.points)
    out.append("Expected: %.1f points lost%s. Worst case %.1f points, chance %.1f%%." % (best.points, instead, best.worst, 100.0 * best.p_worst))
    unlisted = sorted(club.unlisted & (cover.waiting_players | frozenset(cover.emergency)))
    if unlisted:
        out.append("Not listed, so no offer is drawn at the close for: %s." % ", ".join(names.get(k, k) for k in unlisted))
    return " ".join(out)


def act_rows(club: Club, plan: Plan, sells: Sequence[Doc], names: dict[str, str], clock: Clock) -> None:
    """Set `action` on each sells row, for a lock ahead with cash below 0: what the user does with the offer by the recommended option (kind
    accept, `until` when the offer expires; wait, until the lock, the reserves in the row's `reserves`; fallback, sell him if the offers fall
    short; keep), and with it the row's `reserves`: the option's for the players it sells, the least each moment for a player accepted now."""
    best = plan.best(club) if plan.secured(club) else None
    cover = best.cover if best else None
    least = {w.player: w.least for w in cover.waiting} if cover else {}
    untils, clock_closes = untils_of(clock), clock.closes
    by = {t["key"]: t for t in terms(club, best, names, untils)} if best else {}
    for r in sells:
        t = by.get(r["key"])
        if t is not None:
            r["reserves"] = t["reserves"] if t["kind"] == "wait" else reserves_doc(untils[:1], [t["least"]])
            r["action"] = {"kind": t["kind"], "until": t["until"],
                           "why": "in the cover of the cash at the lock: accept the offer of %s before the close" % price_text(t["least"]) if t["kind"] == "accept"
                           else waiting_why(least[r["key"]], clock_closes)}
        elif r["verdict"] == "sell":
            r["action"] = {"kind": "accept", "until": untils[0] if untils else None, "why": "loses no points; his sale is not needed for cash"}
        elif cover is not None and r["key"] in cover.emergency:
            r["action"] = {"kind": "fallback", "until": untils[-1] if untils else None,
                           "why": "sell him if the offers fall short of the deficit: the cheapest next (%s points lost)" % ("none" if r["points_lost"] is None else "%.1f" % r["points_lost"])}
        else:
            lost = r["points_lost"]
            r["action"] = {"kind": "keep", "until": None,
                           "why": "no legal eleven without him; a replacement must be bought first" if lost is None
                           else "keeping him protects %.1f points and the cash at the lock is covered without him" % lost}


def cover_lines(names: dict[str, str], club: Club, plan: Plan | None, clock: Clock, sells: Sequence[Doc], at: dt.datetime) -> list[Doc]:
    """The lines of do that bring cash to 0 or more at the lock when it is below 0, from the plan (approach.plan, then approach.secure): one
    "cover" line first for the recommended option (`why` the advice in words, advice_text; `sells` its terms, `options` all the options,
    points_lost and cash_after its expectations, `worst` its worst case with its chance); a "sell" line for each of its sales taken now
    (plan.now), a copy of its row of sells marked "needed" with the points it loses (set_points_lost) and the cash after (set_cash_after), the
    largest offer first; then one "wait" line (n_closes, expected_cover the names waited for, need the money they must raise, cost_points,
    until the lock) when some sale waits for offers. One "short" line with the money the pool lacks when no plan exists. When the credit due
    before the lock (club.inflow, at its expected) brings cash to 0 or more with no sale, one "wait" line for the credit (credit_line). No
    lines when cash is 0 or more or no eleven is fielded."""
    if plan is None or club.cash >= 0:
        return []
    if plan.feasible and not plan.sold and club.inflow.jornadas:
        return [credit_line(club)]
    if not plan.feasible:
        why = "cash %.0f is below 0 and the offers lack %.0f" % (club.cash, plan.short) if plan.short \
            else "cash %.0f is below 0 and no set of the offers brings it to 0 and keeps an eleven" % club.cash
        return [{"what": "short", "label": "short of cash at the lock", "step": "list", "needed": True, "short": plan.short,
                 "why": why, "accepts": [], "act": []}]
    rows = {r["key"]: r for r in sells}
    untils = untils_of(clock)
    taken = sorted((r for k in plan.now if (r := rows.get(k)) is not None), key=lambda r: (-r["offer"], r["key"]))
    best = plan.best(club)
    second = plan.options[1] if len(plan.options) > 1 else None
    before = club.lock_cash(plan.raised, credit=0.0)
    now_names, later_names = [names.get(k, k) for k in sorted(plan.now)], [names.get(k, k) for k in sorted(plan.waiting_players)]
    why = "cash %.1fM; sells %s; expects %+.2fM at the lock%s" % (
        club.cash / 1e6, ", ".join([*("%s now" % n for n in now_names), *("%s later" % n for n in later_names)]), best.cash / 1e6, risk_clause(club, before))
    moves = terms(club, best, names, untils)
    head = {"what": "cover", "label": "cover the cash: " + ", ".join(t["name"] for t in moves), "step": "plan", "needed": True,
            "sells": moves, "options": [option_doc(club, o, names, untils) for o in plan.options], "points_lost": best.points, "cash": club.cash,
            "cash_after": best.cash, "worst": {"points": best.worst, "p": best.p_worst}, "lock": clock.lock,
            "why": advice_text(club, names, best, second, clock, at), "accepts": [], "act": []}
    out = [head] + [{**r, "needed": True, "why": why, "set_points_lost": plan.cost, "set_cash_after": best.cash, **risk_doc(club, before)} for r in taken]
    waiting = sorted(plan.waiting_players)
    if waiting and clock.lock:
        names_waiting = [names.get(k, k) for k in waiting]
        out.append({
            "what": "wait", "label": "wait for the offers of " + ", ".join(names_waiting), "step": "wait", "needed": True,
            "n_closes": clock.n_closes, "expected_cover": names_waiting, "until": stamped(clock.lock),
            "need": max(0.0, -club.lock_cash(sum(club.offers[k] for k in plan.now))),
            "cost_points": plan.cost, **risk_doc(club, before),
            "why": "cash %.1fM; %s waits for the offers still to come (%d closes), each at its reserve or more, at the lock too%s" % (
                club.cash / 1e6, ", ".join(names_waiting), clock.n_closes, risk_clause(club, before)),
            "accepts": [], "act": []})
    return out


def market_at(read: str | None) -> str | None:
    return stamped(read) if read else None


def sources(health: Iterable[Health]) -> list[Doc]:
    """The sources block of the document: a line for each source health judges, by source."""
    return [{"src": x.src, "at": stamped(x.last_at), "hours": x.hours_since, "status": x.status} for x in sorted(health, key=lambda h: h.src)]


def with_plans(got: Sequence[decision.Prospect], buys: Sequence[Doc], plans: Sequence[Doc]) -> list[decision.Prospect]:
    """The rows of got with their `bid`, `win` and `net`: the bid of the greatest funded net that is advised (the funded plan of a player with no bid of his
    own placed, the `advised` of the line of one with), its chance and its funded net, None for a player with none. The one bid a row carries: alerts,
    targets and the record of the opportunities read it, never a price rule of their own."""
    said = {p["key"]: (p["bid"], p["win"], p["net"]) for p in plans} | {b["key"]: (b["advised"], b["advised_win"], b["advised_net"]) for b in buys if b["done"]}
    return [r._replace(bid=bid, win=win, net=net) for r in got for bid, win, net in [said.get(r.player, (None, None, None))]]


def exits_of(inp: decision.Inputs, values: Mapping[str, float], steps: Mapping[str, Mapping[int, float]] | None = None) -> dict[str, hurdle.Exit]:
    """The hurdle.Exit (decision.exit_of) of each player of `values`, of his value there, the price forecast's rows read once (`steps`: decision.rises_of
    of the inputs when the caller has it, read here when None)."""
    steps = decision.rises_of(inp) if steps is None else steps
    return {k: decision.exit_of(inp, k, v, steps.get(k, {})) for k, v in values.items()}


def club_at(inp: decision.Inputs, extras: decision.Extras) -> tuple[Club, Rounds]:
    """The Club of the inputs (squad, positions, worths, standing offers, cash, bids pending, the credit due, who is not listed, each player's drift) and the Rounds its sales
    are valued over (the jornadas the next lock counts for, one window for the sales and the buys)."""
    mine = decision.squad_of(inp)
    pos = {p.player: p.pos for p in inp.players if p.pos in POSITIONS}
    _, cells = decision.cells_of(inp)
    worth = {h.player: h.value for h in extras.held}
    exits = exits_of(inp, {k: v for k, v in worth.items() if k in mine})
    cover = current.offer_cover(mine, extras.listed, ((o.player, o.money) for o in extras.offers))
    club = Club(mine, pos, worth, cover.offers, inp.money.cash,
                inp.money.team_value, (len(inp.bids), sum(b.amount for b in inp.bids)), debt=inp.money.debt, inflow=inflow_of(inp.credits, mine, pos, cells),
                unlisted=cover.unlisted, drift={k: hurdle.drift(e) for k, e in exits.items()})
    window = decision.window_of(decision.lock_times(inp), cells, None)
    return club, Rounds(cells, window, window)


def cover_of(inp: decision.Inputs, extras: decision.Extras, model: offers.OfferModel, rate: float, at: str | None = None
             ) -> tuple[Club, Rounds, Approach | None, Plan | None, Clock]:
    """The club of the cut, its rounds, the plan with no buy (`approach` with no player: the one n of the board's money, the sale window) and
    the cover that plan is secured to (`plan`, then `secure` when cash is below 0), and the clock at `at` (the cut when None): what every buy is measured against. The rounds carry the closes left (`Rounds.closes`, at least 1: with none left a sale after a result is priced as tonight's)."""
    club, rounds = club_at(inp, extras)
    base = approach(club, None, 0.0, 1.0, rounds, money=Money(rate, len(rounds.arrives)))
    clock = decision.clock_of(inp, at)
    side = Side(club.squad, club.pos, rounds.cells, rounds.arrives)
    found = plan(club, base, rounds, clock.n_closes, side, rate=rate)
    return club, rounds._replace(closes=max(1, clock.n_closes)), base, None if found is None else secure(club, found, side, model, clock.n_closes, rate), clock


def alerts_of(names: dict[str, str], got: Sequence[decision.Prospect], previous: Sequence[rec.DecOpportunity]) -> list[Doc]:
    """The alerts: the (at most TOP_TARGETS) players of `got` who arrived on the market since the newest cut of `previous` (decision.arrivals: best first), each
    with his gain, asking price, bid, chance and any bid placed."""
    return [{"name": names.get(r.player, r.player), "gain": r.gain, "asking": r.asking, "bid": r.bid, "win": r.win, "placed": r.placed}
            for r in decision.arrivals(got, previous)[:TOP_TARGETS]]


def opportunity_record(cut: str, r: decision.Prospect) -> rec.DecOpportunity:
    """The record a run keeps of Prospect r at its cut."""
    return rec.DecOpportunity(cut, r.player, r.pos, r.status, r.asking, r.close_at, r.from_j, r.replaces, r.gain, r.per_million, r.price_next, r.price_lock,
                              r.bid, r.win, r.placed, r.net)


class Board(NamedTuple):
    """The cut's decisions document `doc` and what it was made from: the `club` and `rounds` of the cut and `cost0`, the cost of the plan with no buy, and the `found` plan that secures
    it (None when there is none)."""
    doc: Doc
    club: Club
    rounds: Rounds
    cost0: float
    found: Plan | None


def board(inp: decision.Inputs, got: list[decision.Prospect], previous: Sequence[rec.DecOpportunity],
          extras: decision.Extras, health: Iterable[Health], model: offers.OfferModel,
          rate: float = hurdle.FALLBACK_LAMBDA) -> Doc:
    """The decisions document of board_of."""
    return board_of(inp, got, previous, extras, health, model, rate).doc


def board_of(inp: decision.Inputs, got: list[decision.Prospect], previous: Sequence[rec.DecOpportunity],
             extras: decision.Extras, health: Iterable[Health], model: offers.OfferModel,
             rate: float = hurdle.FALLBACK_LAMBDA) -> Board:
    """The decisions document of the cut over its Prospects `got` (alerts: those that arrived since `previous`, the opportunity records of earlier cuts); extras are what the World gives beside the inputs, health the status of each
    source (source_health.parser_health over the loaded snapshots), model the nightly offers seen by the cut (offers_at) and
    rate the exchange rate LAMBDA the buys and sales are read at (hurdle.lam), stated as `lambda`."""
    cash = inp.money.cash
    locks = list(decision.deadline_times(inp).values())
    lock_at = min(locks) if locks else None
    bids = sum(b.amount for b in inp.bids)
    known = extras.known
    names = {k: fact.name for k, fact in known.items()}
    offered = extras.offers
    club, rounds, base, found, clock = cover_of(inp, extras, model, rate)
    cost0 = plan_cost(base, found, club)
    bought = buy_lines(inp, names, club, got, cost0, rate, rounds.closes)
    buys, plans, rejected = bought.lines, bought.plans, bought.left
    got = with_plans(got, buys, plans)
    price_of_cash = shadow.report(club, Side(club.squad, club.pos, rounds.cells, rounds.arrives), shadow_base(club, base, found, locks, bought.ladders),
                                  Money(rate, len(rounds.arrives)), bought.ladders, names)
    alerts = alerts_of(names, got, previous)
    sells = offer_lines(inp, names, offered, known, model, rate, clock.n_closes, untils_of(clock))
    can_bid = max(0.0, bid_limit(cash, club.team_value, club.debt) - bids)
    room = Room(can_bid, decision.funds_of(inp).slots, frozenset(c["key"] for c in price_of_cash.get("candidates", []) if c.get("reason") == shadow.BINDING))
    on_market = {x.player: x for x in extras.placed}
    for b in buys:
        b["why_not_placed"] = why_not_placed(b, room)
        b["act"] = bid_act(on_market.get(b["key"]), b["pos"])
    funds(buys, sells)
    replacement_rows(inp, names, club, got, sells, rate, cost0, rounds.closes)
    settle(sells, found.sold if found is not None and found.feasible else frozenset(), found.now if found is not None else frozenset())
    at = snapshot_stamp(cut())
    assert at is not None
    owed = cover_lines(names, club, found, clock, sells, at) if locks else []
    if locks and club.cash < 0 and found is not None:
        act_rows(club, found, sells, names, clock)
    sold = (found.sold if found is not None and found.feasible else frozenset()) | {s["key"] for s in sells if s["verdict"] == "sell"}
    squad = squad_rows(inp, names, sold)
    return Board({
        "generated_at": stamped(cut()), "market_at": market_at(extras.market_read), "sources": sources(health),
        "lock_at": lock_at.replace("Z", ":00+00:00") if lock_at else None,
        "cash": cash, "cash_locked": bids, "can_bid": can_bid,
        "ping": "on the market: " + ", ".join("%s (+%.0f points)" % (a["name"], a["gain"]) for a in alerts) if alerts else "",
        "do": owed + list_line(inp, names, extras) + bid_items(buys, lock_at), "lineup": lineup_doc(inp, names, sold), "buys": buys, "plans": plans, "rejected": rejected, "shadow": price_of_cash,
        "base": base_doc(club, names, base, found), "targets": target_lines(names, got), "lambda": rate,
        "alerts": alerts,
        "sells": sells,
        "squad": [{k: v for k, v in r.items() if k != "key"} for r in squad]}, club, rounds, cost0, found)


# The constants a run is built with, by module: what params records as such.
NAMES: dict[str, tuple[str, ...]] = {
    "tidy": ("APP_FRESH_HOURS", ),
    "forecast": ("ABSENT_START", "FIXTURE_K", "MIN_POOL", "NEUTRAL_START", "PERSISTENT_SHARE", "PICK_K", "P_DECAY", "P_LIFT", "P_LISTING", "SHRINK_K"),
    "pricing": ("AUCTION_MIN", "CLIP", "PRICE_FOCUS", "PRICE_W0", "PRICE_W1", "PRICE_W2", "PRICE_WINDOW"),
    "rules": ("DEBT_SHARE", "MATCH_LEN"),
    "hurdle": ("FALLBACK_LAMBDA", "WIN_FLOOR", "POOL_DAYS", "MIN_DAYS", "TREND_CAP"),
}
MODULES: dict[str, Any] = {"tidy": tidy, "forecast": model, "pricing": pricing,
                           "rules": rules, "hurdle": hurdle}


def constants() -> dict[str, dict[str, float]]:
    """The constants in force now, by module (a variant applies its own)."""
    return {m: {n: getattr(MODULES[m], n) for n in names} for m, names in NAMES.items()}


def params(fits: Sequence[dict[str, Any]], ratios: Sequence[float],
           carry: Sequence[float]) -> list[dict[str, Any]]:
    """Every constant and fitted value a run is built with, one row each:
    (component, term, value, kind, n); fits are the forecast's, as fit_rows gives them."""
    return ([_param(m, name, v, "constant") for m, names in constants().items()
             for name, v in names.items()]
            + list(fits)
            + [_param("pricing.offer_ratios", t, percentile(ratios, p), n=len(ratios))
               for t, p in (("p10", 10), ("median", 50), ("p90", 90)) if ratios]
            + [_param("pricing.carry", str(h), v) for h, v in enumerate(carry, 1)])


def fit_rows(ratings: Iterable[Any]) -> list[dict[str, Any]]:
    """One params row for each club's attack and defence, clubs in club order; ratings have club, attack, defence."""
    return [_param("forecast.%s" % t, r.club, v) for r in sorted(ratings, key=lambda r: r.club)
            for t, v in (("attack", r.attack), ("defence", r.defence))]


def world_params(world: state.World, fc: Any) -> list[dict[str, Any]]:
    """params of the cut at the World: the forecast's club ratings (fc.rating), the offers over value
    (current.offer_ratios) and the share of a price trend made after each update (price_fold.price_carry, by horizon)."""
    carry = tuple(c.carry for c in sorted(price_fold.price_carry(price_fold.price_state(world)), key=lambda c: c.h))
    return params(fit_rows(fc.rating.values()), [r.ratio for r in current.offer_ratios(world)], carry)


class Moment(NamedTuple):
    """The cut's decision (Decided, or Stale with its reason) and the params it is made with ([] when stale)."""
    decided: decision.Decided | decision.Stale
    params: list[dict[str, Any]]


def moment_at(loaded: loader.Loaded, world: state.World) -> Moment:
    """decision.decision_at and, for a decision made, its params, from one World."""
    d = decision.decision_at(loaded, world)
    return Moment(d, [] if isinstance(d, decision.Stale) else world_params(world, d.fc))


def _param(component: str, term: str, value: float, kind: str = "fitted",
           n: int | None = None) -> dict[str, Any]:
    return {"component": component, "term": term, "value": float(value), "kind": kind, "n": n}


def publish(records: RunRecords, doc: Doc, shadows: Mapping[str, Callable[[], Iterable[Any]]]) -> dict[str, float]:
    """decisions.json written from doc, then each (kind, make) of shadows added to records as the rows make() gives. A shadow is read by no decision
    and so never gates the board: the decisions are written before any shadow runs, and one that raises, or gives a row the records refuse, adds no rows and is reported (its traceback
    and a line naming it on the log, `shadow_failed` in the stage's run_measures) while the others run on. Returns the stage's counts."""
    REPORTS.mkdir(exist_ok=True)
    path = REPORTS / "decisions.json"
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("wrote %s" % path)
    failed = 0
    for kind, make in shadows.items():
        try:
            records.add(kind, list(make()))
        except Exception:
            traceback.print_exc()
            print("board: shadow %s FAILED (decisions.json is written; no %s rows this run)" % (kind, kind))
            failed += 1
    return {"shadow_failed": float(failed)}


def shadows_of(at: str, inp: decision.Inputs, made: Board, got: Sequence[decision.Prospect], rate: float) -> dict[str, Callable[[], Iterable[Any]]]:
    """The shadows the board publishes with its decisions (publish), by record kind: dec_swap and cash_loss."""
    return {"dec_swap": lambda: swap_records(at, inp, made, got, rate), "cash_loss": lambda: cash_loss_records(at, inp, made, got, rate)}


def main(records: RunRecords | None = None, obs: ob.Observations | None = None) -> dict[str, float] | None:
    """The board stage: decisions.json of the cut, and the run's params, opportunity and offer records added to records (the
    board is the run's: run it as run.py board); obs is the parse cache as parsed.read gives it, read here when None. Returns publish's counts."""
    if records is None:
        raise SystemExit("board: the board is the run's: run it as run.py board")
    loaded = loader.load(league.load_config(), cut(), previous=loader.previous_opportunities(), obs=obs)
    [((d, rows), offers, standing)] = state.sweep(
        loaded.obs, [cut()], lambda world: (moment_at(loaded, world), offers_of(loaded, world), current.offers(world)))
    if isinstance(d, decision.Stale):
        raise SystemExit(d.reason)
    managers = len(d.seen.cash)
    left = d.rounds_left
    if managers < 2 or not left:
        print("board: nothing to decide (%d managers, %d jornadas left)" % (managers, len(left)))
        return None
    _, cells = decision.cells_of(d.inputs)
    rate = hurdle.lam(loader.daily_opportunities(hurdle.since(cut()), cut()), cut(), max(cells, default=0))
    records.add("params", rows + [_param("hurdle", "lambda", rate)])
    got = decision.prospects(d.inputs, rate)
    made = board_of(d.inputs, got, loaded.previous, d.extras, loader.health_at(loaded, cut()), offers, rate)
    doc = made.doc
    records.add("dec_opportunity", [opportunity_record(cut(), r) for r in with_plans(got, doc["buys"], doc["plans"])])
    records.add("dec_offer", offer_rows(cut(), doc["sells"], stood_offers(d.extras.held, standing)))
    return publish(records, doc, shadows_of(cut(), d.inputs, made, got, rate))


def _selftest_params() -> None:
    rows = params([_param("forecast.attack", "a", 1.2), _param("forecast.defence", "a", 0.8)],
                  (0.9, 1.0, 1.1), (0.5, 1.0))
    got = {(r["component"], r["term"]): r for r in rows}
    assert len(got) == len(rows), "one row a parameter"
    assert {r["kind"] for r in rows} == {"fitted", "constant"}
    for key, value in [(("pricing.offer_ratios", "median"), 1.0),
                       (("pricing.carry", "2"), 1.0),
                       (("forecast.attack", "a"), 1.2),
                       (("forecast.defence", "a"), 0.8),
                       (("rules", "DEBT_SHARE"), rules.DEBT_SHARE)]:
        assert got[key]["value"] == value, (key, got.get(key))
    assert got[("pricing.offer_ratios", "median")]["n"] == 3
    assert got[("rules", "DEBT_SHARE")]["kind"] == "constant"


def _selftest_world() -> None:
    """The params and the extras read from a World are the selectors' own values, and any cut alone equals the cut inside
    a sweep."""
    from ffcore import forecast_facts
    from ffcore.decision_facts import _CUTS, _ST, _scratch
    obs, ident, lg = _scratch()
    loaded = loader.Loaded(obs, ident, lg, forecast_facts.knobs(), ())
    world = state.world_at(obs, _ST)
    got = moment_at(loaded, world)
    d = got.decided
    assert isinstance(d, decision.Decided) and got.params == world_params(world, d.fc)
    clubs = sorted(d.fc.rating)
    assert [r["term"] for r in got.params if r["component"] == "forecast.attack"] == clubs, "a row a club, in club order"
    assert [r["value"] for r in got.params if r["component"] == "forecast.defence"] == [d.fc.rating[c].defence for c in clubs]
    ratios = [r.ratio for r in current.offer_ratios(world)]
    assert [r for r in got.params if r["component"] == "pricing.offer_ratios"] == [
        r for r in params([], ratios, ()) if r["component"] == "pricing.offer_ratios"]
    carry = price_fold.price_carry(price_fold.price_state(world))
    assert [r["value"] for r in got.params if r["component"] == "pricing.carry"] == [c.carry for c in sorted(carry, key=lambda c: c.h)]
    assert d.inputs.ratios == price_fold.price_ratios(price_fold.price_state(world)), "the inputs carry the price fold's ratios of the cut"
    assert state.sweep(obs, _CUTS, lambda w: moment_at(loaded, w)) == [moment_at(loaded, state.world_at(obs, c)) for c in _CUTS]
    assert isinstance(moment_at(loaded, state.world_at(obs, _CUTS[0])).decided, decision.Stale)
    assert moment_at(loaded, state.world_at(obs, _CUTS[0])).params == [], "no decision, no params"
    mine = decision.squad_of(d.inputs)
    hand = decision.Extras(dict(d.extras.known), frozenset(d.extras.held_names), list(d.extras.offers), list(d.extras.held),
                           frozenset(d.extras.listed), d.extras.market_read, d.extras.placed)
    names = {k: f.name for k, f in hand.known.items()}
    assert list_line(d.inputs, names, hand) == list_line(d.inputs, names, d.extras)
    assert bid_act(None, "MED") == [] and bid_act(decision.Placed("k", "app1", "m1", "b1"), "MED") == [
        {"player_team": None, "player": "app1", "market": "m1", "bid": "b1", "pos": "MED", "value": None}], "a bid act carries the app's ids, not the key"
    assert hand.placed == d.extras.placed
    listed_all = hand._replace(listed=frozenset(mine))
    assert list_line(d.inputs, names, listed_all) == [], "every player of yours listed: nothing to list"
    for stamp in _CUTS:
        w = state.world_at(obs, stamp)
        if isinstance(moment := moment_at(loaded, w).decided, decision.Decided):
            cover = current.offer_cover_at(w, ident, lg.me)
            club = club_at(moment.inputs, moment.extras)[0]
            assert (cover.squad, cover.unlisted, cover.offers) == (club.squad, club.unlisted, club.offers), "the club and the world's selector say the same who is listed with an offer"
    assert market_at(None) is None and market_at("2026-10-30T1809Z") == "2026-10-30T18:09Z"


def _selftest_offer_exists() -> None:
    """The board's offer existence is what loader.estimate reads: the prior for a shadow or absent read, the measured value for a
    live one, the ratios the same either way."""
    from ffcore import fitted, forecast_facts
    from ffcore.decision_facts import _ST, _scratch
    from ffcore.records import Param, Run
    obs, ident, lg = _scratch()
    world = state.world_at(obs, _ST)
    prior = rules.PRIORS[rules.EXISTS]
    base = offers_at(world, prior.value)
    stamp = "2026-12-01T0900Z"
    runs = [Run(1, stamp, stamp, "service", "c", None, 1, 1.0)]
    measured = 0.5 * (prior.lo + prior.hi) if prior.value < 0.5 * (prior.lo + prior.hi) else 0.5 * prior.lo + 0.5 * prior.value
    rows = [Param(1, "offer", "exists", measured, "measured", prior.n_min * 10, 0.01, prior.rev)]
    tables = {"shadow": rules.PRIORS, "live": {**rules.PRIORS, rules.EXISTS: prior._replace(live=True)}}
    for kind, table in tables.items():
        reads = fitted.fitted_before(rows, runs, "2026-12-06T0904Z", table=table)
        loaded = loader.Loaded(obs, ident, lg, forecast_facts.knobs(), (), fitted=reads)
        got = offers_of(loaded, world)
        assert got.ratios == base.ratios, "only exists differs"
        assert prior.lo <= got.exists <= prior.hi, "exists inside the Prior's bounds"
        assert reads[rules.EXISTS].measured == measured, "the row is read in both tables"
        assert got.exists == (prior.value if kind == "shadow" else reads[rules.EXISTS].value), kind
        assert (got.exists != prior.value) == (kind == "live"), kind
    assert offers_of(loader.Loaded(obs, ident, lg, forecast_facts.knobs(), ()), world) == base, "a Loaded with no fitted reads the prior"


def _selftest_offer_model() -> None:
    """The board's offer model is the world's offers over the players' values and the existence it is given or reads, whatever the world and the existence: offers_at is
    offers.from_world with that existence, offers_of the read of the Loaded; and the sells rows show the model through its selectors (offers seen, percentile of the offer)."""
    from ffcore import forecast_facts
    from ffcore.decision_facts import _scratch
    _, ident, lg = _scratch()
    rng = random.Random(21)
    for _ in range(25):
        n = rng.randint(0, 40)
        values = [rng.uniform(1.0, 50.0) for _ in range(n)]
        money = [rng.uniform(0.6, 1.4) * v for v in values]
        rows: dict[str, list[Any]] = {"api_teams": [ob.ApiTeams("01", "laliga", v, 1.0, 0.0, "a%d" % i, "", "ann", "", "", "", "t%d" % i) for i, v in enumerate(values)],
                                      "api_offers": [ob.ApiOffers("01", "laliga", x, "t%d" % i, "o%d" % i, "", "c%d" % i, "", "true") for i, x in enumerate(money)]}
        world, e = state.world_at(ob.of(rows), "01"), rng.random()
        want = offers.OfferModel(tuple(sorted(x / v for x, v in zip(money, values))), e)
        assert offers_at(world, e) == want and offers_at(world, 0.0).ratios == want.ratios and offers_at(world, 1.0).exists == 1.0, "the world's ratios, the existence given"
        loaded = loader.Loaded(ob.of(rows), ident, lg, forecast_facts.knobs(), (), fitted={rules.EXISTS: loader.PRIOR_READS[rules.EXISTS]._replace(value=e)})
        assert offers_of(loaded, world) == want == offers.from_world(world, loaded.fitted), "the Loaded's read of existence"
        assert offers.seen(want) == n
        if n:
            inp = _inp_of({"P%d" % i: "MED" for i in range(3)})
            ratio = rng.uniform(0.6, 1.4)
            offer = decision.Offer("P0", 5e6, 5e6 * ratio)
            (row,) = offer_lines(inp, {"P0": "P0"}, [offer], {}, want)
            assert row["offers_seen"] == n and row["offer_percentile"] == sum(r <= 5e6 * ratio / 5e6 for r in want.ratios) / n, "the rows read the model through its selectors"
            (bare,) = offer_lines(inp, {"P0": "P0"}, [offer], {}, offers.prior_model())
            assert bare["offers_seen"] == 0 and bare["offer_percentile"] is None, "no offer seen: no percentile"


def _row(k: str, pos: str = "MED", gain: float = 0.0, asking: float = 10e6, stake: hurdle.Stake | None = None, rate: float = 0.045, n: int = 26,
         held: int | None = None, **kw: Any) -> decision.Prospect:
    """A buyable Prospect of player k with `gain` points over a one-jornada window; unless given, his Stake is those points over n jornadas at rate, held for `held` of them (n)."""
    return decision.Prospect(k, pos, kw.pop("status", "market"), asking, kw.pop("value", asking), kw.pop("window", Window((1,))), 1, gain,
                             stake or hurdle.stake(gain, n, rate, hurdle.Exit(asking), n if held is None else held), **kw)


def _inp_of(squad: dict[str, str], market: dict[str, str] | None = None) -> decision.Inputs:
    ks = sorted(squad) + sorted(market or {})
    pos = squad | (market or {})
    return decision.Inputs(decision.Money(0.0, 0.0, 0.0, 0, 0),
                           players=[decision.Player(k, pos[k], int(k in squad), None if k in squad else 1e6) for k in ks],
                           cells=[decision.Cell(k, j, 1.0 + i % 7 + j / 10) for i, k in enumerate(ks) for j in range(1, 11)])


def _sells_of(squad: dict[str, str], offered: Iterable[str]) -> list[Doc]:
    names = {k: k for k in squad}
    return offer_lines(_inp_of(squad), names, [decision.Offer(k, 5e6, 5e6 + 1e5 * i) for i, k in enumerate(offered)], {}, offers.prior_model())


def _selftest_sells() -> None:
    shape = {"POR": 1, "DEF": 4, "MED": 4, "DEL": 2}
    squad = {"%s%d" % (p, i): p for p, n in shape.items() for i in range(n)}
    bare = _sells_of(squad, squad)
    assert len(bare) == len(squad) and all(r["gain"] is None and r["per_million"] is None for r in bare), \
        "eleven players only: no row carries a number"
    assert all(r["delta"]["points"] is None and set(r["delta"]["window"]) == set(READERS) and set(r["delta"]["window"].values()) == {None}
               and not r["feasible"] and r["why_infeasible"] == "no_eleven" for r in bare), \
        "a squad of exactly 11: every sale says no legal eleven, with no number and so never two equal ones"
    assert all(f[1] is None for r in bare for f in r["facts"] if f[2] == "points"), "no points in the facts of a sale with no Delta"
    assert not any(k in r for r in bare for k in ("note", "lost")), "the page reads fields, never prose"
    assert [r["key"] for r in bare] == sorted(squad), "rows with no figure: in key order"
    rows = [{"what": "sell", "key": r["key"], "delta": r["delta"], "feasible": r["feasible"], "offer": r["offer"], "facts": r["facts"],
             "ratio": r["ratio"], "offer_percentile": None, "offers_seen": 0, "trend": None, "for": [], "verdict": r["verdict"],
             "reserve": r["reserve"]} for r in bare]
    made = offer_rows("cut", rows, [Stood(r["key"], r["offer"], "id" + r["key"], "c") for r in rows])
    assert all(m["delta_next4"] is None and m["delta_season"] is None and m["fields"] is False and m["gap"] for m in made), \
        "the record states no number and no legal eleven for a sale with none, and the jornadas it leaves without"
    backed = {**squad, "DEF9": "DEF", "MED9": "MED"}
    rows = _sells_of(backed, backed)
    figures = [r for r in rows if r["feasible"]]
    assert figures and rows[:len(figures)] == figures and not any(r["feasible"] for r in rows[len(figures):]), "figures first"
    assert all(r["per"] == "season" and r["gain"] == r["delta"]["points"] for r in figures), "one window in a row"
    assert len({tuple(r["delta"]["window"].values()) for r in figures}) > 1, "the figures differ per player"
    assert not next(r for r in rows if r["key"] == "POR0")["feasible"], "the only keeper with no bench keeper"
    for r in rows:
        d = r["delta"]
        assert r["feasible"] == (d["points"] is not None) and (r["why_infeasible"] is None) == r["feasible"], "typed and untyped agree"
        if d["points"] is None:
            assert d["gap"] and set(d["window"].values()) == {None}
            continue
        assert d["points"] == d["window"]["season"] == r["gain"] and d["gap"] == [] and all(v <= 1e-9 for v in d["window"].values())
    made = offer_rows("cut", [{**r, "for": []} for r in rows], [Stood(r["key"], r["offer"], "id" + r["key"], "c") for r in rows])
    assert [m["delta_season"] for m in made] == [r["delta"]["points"] for r in rows]
    assert [m["fields"] for m in made] == [r["feasible"] for r in rows]
    assert all(set(m) == set(rec.DecOffer._fields) for m in made)


def _selftest_settle() -> None:
    rng = random.Random(21)
    for _ in range(400):
        rows: list[Doc] = [{"key": "p%d" % i, "verdict": rng.choice(["sell", "hold", "needs_replacement", None]), "points_lost": rng.choice([0.0, 2.0, None]),
                            "for": rng.choice([[], ["B"]]), "ratio": rng.choice([0.9, 1.0, 1.1, None]), "offer_percentile": rng.choice([0.1, 0.5, None]),
                            "per_million": rng.choice([None, 0.0, 1.0, 2.0])} for i in range(rng.randint(0, 8))]
        for r in rows:
            r["your_call"] = r["verdict"] is None
        before = {r["key"]: r["verdict"] for r in rows}
        cover = frozenset(r["key"] for r in rows if rng.random() < 0.3)
        settle(rows, cover)
        for r in rows:
            assert (r["verdict"] is None) == r["your_call"], "a player in the eleven keeps no verdict, whatever the cover and the sales taken now"
            assert r["verdict"] == before[r["key"]] or before[r["key"]] == "sell", "only a sell is settled"
            if r["verdict"] in ("sell", "wait") and (r["points_lost"] or 0.0) > 0:
                assert r["for"] or r["key"] in cover, "a sale that loses points is made only when its cash has a use"
            if r["verdict"] == "sell":
                assert worth.take_now(r["ratio"], r["offer_percentile"], bool(r["for"])), "a sell is taken tonight"
        assert [r["verdict"] == "sell" for r in rows] == sorted((r["verdict"] == "sell" for r in rows), reverse=True), "sells first"


def _selftest_your_call() -> None:
    rng = random.Random(69)
    for _ in range(40):
        shape = rng.choice([{"POR": 1, "DEF": 4, "MED": 4, "DEL": 2}, {"POR": 1, "DEF": 3, "MED": 4, "DEL": 3}, {"POR": 1, "DEF": 4, "MED": 3, "DEL": 3}])
        bench = {"%s9%d" % (p, i): p for i, p in enumerate(rng.sample(["POR", "DEF", "DEF", "MED", "MED", "DEL", "DEL"], rng.randint(2, 5)))}
        squad = {"%s%d" % (p, i): p for p, n in shape.items() for i in range(n)} | bench
        base = _inp_of(squad)
        app = [decision.Slot("s" + k, k, squad[k], k) for k in sorted(squad) if k not in bench] if rng.random() < 0.7 else []
        inp = base._replace(lineup=app)
        xi = the_eleven(inp)
        assert len(xi) == 11 and (not app or xi == frozenset(s.player for s in app)), "the eleven is the app's when it has one, else the best"
        rows = offer_lines(inp, {k: k for k in squad}, [decision.Offer(k, 5e6, 5.1e6) for k in sorted(squad)], {}, offers.prior_model())
        assert {r["key"] for r in rows} == set(squad)
        for r in rows:
            if r["verdict"] == "needs_replacement":
                assert not r["feasible"] and not r["your_call"]
            elif r["key"] in xi:
                assert r["verdict"] is None and r["your_call"] and "your call" in r["call"], "an eleven sale: numbers and your call, no verdict"
                assert all(x in r["call"] for x in ("%.1f points over the season" % r["points_lost"], "%.1f points at the rate" % r["rent"], "break-even offer is %.1fM" % (r["reserve"] / 1e6))) and \
                    (("above" if r["offer"] >= r["reserve"] else "below") + " it") in r["call"], "the call states the row's own numbers: points lost, rent, break-even, which side the offer is"
                assert ("expected to fall" in r["call"]) == (hurdle.expected_fall(standing(inp, r["key"], 5e6, r["offer"]).exit) < 0), "a fall is stated when the rule expects one"
                assert r["delta"]["points"] is not None and r["points_lost"] is not None and r["offer"] and r["ratio"] is not None, "the numbers stay"
            else:
                assert r["verdict"] in ("sell", "hold") and not r["your_call"] and r["call"] is None, "a bench sale keeps its verdict"
        drop = rng.uniform(0.05, 0.4)
        falling = offer_lines(inp._replace(prices=[decision.Price(k, h, 5e6 * (1 - drop * h / hurdle.HOLD_NIGHTS), 5e6) for k in squad for h in (1, hurdle.HOLD_NIGHTS)]),
                              {k: k for k in squad}, [decision.Offer(k, 5e6, 5.1e6) for k in sorted(squad)], {}, offers.prior_model())
        for r, flat in zip(sorted(falling, key=lambda r: r["key"]), sorted(rows, key=lambda r: r["key"])):
            if r["your_call"]:
                assert "expected to fall %.1f%% (%.1fM) over %d nights" % (100 * drop, 5 * drop, hurdle.HOLD_NIGHTS) in r["call"], "the fall the rule expects, in % and euros"
                assert r["reserve"] <= flat["reserve"] + 1e-6 and r["points_lost"] == flat["points_lost"], "a fall never raises the break-even offer and moves no points"
        for r in rows:
            r["for"] = []
        settle(rows, frozenset(r["key"] for r in rows), frozenset(r["key"] for r in rows))
        assert all((r["verdict"] is None) == (r["key"] in xi and r["verdict"] != "needs_replacement") or r["verdict"] == "needs_replacement" for r in rows)
        assert all(r["verdict"] == "sell" for r in rows if r["key"] not in xi and r["feasible"]), "the cover's sales of the bench are still sales"


def _selftest_replacements() -> None:
    shape = {"POR": 1, "DEF": 4, "MED": 4, "DEL": 2}
    squad = {"%s%d" % (p, i): p for p, n in shape.items() for i in range(n)}
    market = {"%s%d" % (p, i): p for p in shape for i in range(10, 12)}
    inp = _inp_of(squad, market)._replace(curves=[decision.CurvePoint(k, r, p) for k in sorted(market) for r, p in ((1.0, 0.5), (1.2, 0.8), (1.5, 1.0))])
    names = {k: k for k in squad | market}
    pos, cells = decision.cells_of(inp)
    got = [_row(k, p, 5.0, 1e6, window=decision.window_of(decision.lock_times(inp), cells, None)) for k, p in sorted(market.items())]
    offered = {k: 5e6 + 1e5 * i for i, k in enumerate(sorted(squad))}
    for cash, why in ((50e6, None), (-50e6, "no_cash")):
        club = Club(frozenset(squad), pos, {k: 4e6 for k in squad}, offered, cash, 1e8)
        rows = offer_lines(inp, names, [decision.Offer(k, 4e6, offered[k]) for k in sorted(squad)], {}, offers.prior_model())
        replacement_rows(inp, names, club, got, rows, 0.0, 0.0, 1)
        for r in rows:
            assert r["feasible"] or r["replacement"] is not None or r["replacement_why_not"], "a number, a replacement or the reason why not"
            assert r["replacement_why_not"] == why and (r["replacement"] is None) == (why is not None)
            if why is not None:
                continue
            pair = r["replacement"]
            assert pair["sell"] == r["name"] and pair["feasible"] and pair["why_infeasible"] is None
            bought = pair["key"]
            assert eleven.points((frozenset(squad) - {r["key"]}) | {bought}, pos, {}) is not None, "the pair leaves a legal eleven"
            window = decision.window_of({}, cells, None)
            curves = decision.curves_of(inp)

            def net_of(g: decision.Prospect, r: Doc = r) -> float | None:
                def fund(amount: float, win: float) -> Approach:
                    return replacement(club, r["key"], g.player, amount, win, Rounds(cells, window, window))
                offer = bidding(curves[g.player], 1e6, fund, 0.0).best
                return None if offer is None else offer.found.net
            best = max(x for g in got if eleven.points((frozenset(squad) - {r["key"]}) | {g.player}, pos, {}) is not None
                       and (x := net_of(g)) is not None)
            assert abs(pair["net"] - best) < 1e-9, "the pair is the best net of the candidates"
            assert pair["delta"]["points"] is not None and pair["funding"]["feasible"] and pair["cash_after"] >= -1e-6
    none = offer_lines(inp, names, [decision.Offer("POR0", 4e6, 4e6)], {}, offers.prior_model())
    replacement_rows(inp, names, Club(frozenset(squad), pos, {k: 4e6 for k in squad}, {"POR0": 4e6}, 5e7, 1e8), [], none, 0.0, 0.0, 1)
    assert none[0]["replacement"] is None and none[0]["replacement_why_not"] == "no_candidate", "no player of the market fits"


def _selftest_swaps() -> None:
    """The dec_swap records are a shadow of the board: a player of the squad whose hold is a fall has one record alone or up to TOP_SWAPS with a listed
    player of his position; net1 is net0 plus what the credit adds on each side, which is kappa x the draw x the credited fall (none at a ratio of 0, all of
    the fit at 1); net0 is the funded net (approach.replacement) of the bid logged; the decisions document is the one board() makes; nothing the records
    read is changed."""
    shape = {"POR": 1, "DEF": 4, "MED": 4, "DEL": 2}
    squad = {"%s%d" % (p, i): p for p, n in shape.items() for i in range(n)}
    market = {"%s%d" % (p, i): p for p in shape for i in range(10, 13)}
    value, rate = 20e6, 0.045
    fits = {"DEF0": 0.85, "MED1": 0.9, "DEL0": 0.95, "DEF1": 1.1}
    ask = 1e6
    market_fits = {"DEF10": 0.8, "MED10": 0.85, "MED11": 0.95, "DEL10": 0.9, "DEF11": 1.1}
    inp = _inp_of(squad, market)._replace(curves=[decision.CurvePoint(k, r, p) for k in sorted(market) for r, p in ((1.0, 0.5), (1.2, 0.8), (1.5, 1.0))],
                                          prices=[decision.Price(k, hurdle.HOLD_NIGHTS, f * v, v) for fs, v in ((fits, value), (market_fits, ask)) for k, f in fs.items()])
    pos, cells = decision.cells_of(inp)
    locks = decision.lock_times(inp)
    window = decision.window_of(locks, cells, None)
    got = [_row(k, p, 5.0, ask, window=window) for k, p in sorted(market.items())]
    club = Club(frozenset(squad), pos, {k: value for k in squad}, {"DEF0": 19e6}, 50e6, 1e9)
    kappa = hurdle.in_points(1.0, len(window), rate)
    priced_y = 0
    for ratio in (None, 1.0, 0.5, 0.25, 0.0):
        sized = inp._replace(ratios=[] if ratio is None else [price_fold.Ratio(price_fold.band_of(v), "fall", h, price_fold.RATIO_MIN_N, ratio)
                                                              for v in (value, ask) for h in price_fold.GRADE_HORIZONS])
        made = Board({"shadow": {"s": 0.3}}, club, Rounds(cells, window, window, 1), 0.0, None)
        reads: list[decision.Inputs] = []
        real = decision.rises_of

        def counted(i: decision.Inputs) -> dict[str, dict[int, float]]:
            reads.append(i)
            return real(i)
        decision.rises_of = counted  # type: ignore[assignment]
        try:
            out = swap_records("2026-11-01T1000Z", sized, made, got, rate)
        finally:
            decision.rises_of = real
        assert len(reads) == 1, "the price forecast's rows are read once, not for each player who falls"
        assert out == swap_records("2026-11-01T1000Z", sized, made, got[::-1], rate) and out, "the same for the candidates in any order"
        assert {r.out for r in out} == {k for k, f in fits.items() if f < 1}, "a record for each player whose hold is a fall, none for the others"
        assert all(r.shadow_s == 0.3 and r.cut == "2026-11-01T1000Z" and r.n == len(window) and abs(r.kappa - kappa) < 1e-18 and r.rate == rate for r in out)
        for x in {r.out for r in out}:
            mine = [r for r in out if r.out == x]
            assert len(mine) <= TOP_SWAPS and (len(mine) == 1 or all(r.into is not None for r in mine)), "TOP_SWAPS at most, or the player alone"
            assert [r.net1 for r in mine] == sorted((r.net1 for r in mine), key=lambda v: -(v or 0.0)) or mine[0].into is None, "the greatest net1 first"
        for r in out:
            fit = fits[r.out] - 1.0
            shown = hurdle.ratio_at(sized.ratios, value, hurdle.HOLD_NIGHTS)
            assert abs(r.fit_x - fit) < 1e-12 and abs(r.ratio_x - shown) < 1e-12 and abs(r.credited_x - fit * shown) < 1e-12 and r.in_eleven == (r.out in the_eleven(sized))
            assert abs(r.money_credit - kappa * hurdle.draw(value) * -r.credited_x) < 1e-9 and (ratio != 0.0 or r.money_credit == 0.0), "what the credit adds is kappa x draw x the fall"
            assert ratio is None or ratio != 1.0 or abs(r.credited_x - r.fit_x) < 1e-12, "a ratio of 1 credits the whole fit"
            if r.into is None:
                assert r.net0 is None and r.net1 is None and r.bid is None and r.points is None
                continue
            assert r.into in market and market[r.into] == squad[r.out] == r.pos and r.into not in squad, "a listed player of his position"
            assert r.net0 is not None and r.net1 is not None and r.money_credit_y is not None and r.credited_y is not None and r.fit_y is not None and r.ratio_y is not None
            row = next(g for g in got if g.player == r.into)
            fit_y = min(0.0, market_fits.get(r.into, 1.0) - 1.0)
            shown_y = hurdle.ratio_at(sized.ratios, ask, hurdle.HOLD_NIGHTS)
            assert abs(r.fit_y - fit_y) < 1e-12 and abs(r.ratio_y - shown_y) < 1e-12 and abs(r.credited_y - fit_y * shown_y) < 1e-12, "the Y side is read as the X side is"
            assert abs(r.money_credit_y - kappa * (hurdle.draw(ask) * (1 + r.credited_y) - resale_of(row))) < 1e-9, "what the credit does to `into` is its resale with the fall credited, less today's"
            assert (r.money_credit_y != 0.0) == (r.credited_y != 0.0) and r.money_credit_y <= 1e-9, "a listed player's credited fall lowers what he fetches, and nothing else does"
            assert abs(r.net1 - (r.net0 + r.money_credit + r.money_credit_y)) < 1e-9, "net1 is net0 and what the credit adds on both sides"
            priced_y += r.credited_y < 0
            assert ratio != 1.0 or abs(r.credited_y - r.fit_y) < 1e-12, "a ratio of 1 credits the whole fit of `into` too"
            held_club, rounds_k, money = terms_of(sized, club, rate, 1)(row, resale_of(row))
            held_club = held_club if r.out in held_club.offers else held_club._replace(offers={**held_club.offers, r.out: hurdle.draw(value)})
            funded = replacement(held_club, r.out, r.into, r.bid or 0.0, r.win or 0.0, rounds_k, money, 0.0)
            assert funded.feasible and abs(funded.net - (r.net0 or 0.0)) < 1e-9, "net0 is the funded net of the bid logged, the board's own pair"
            assert abs((r.money_today or 0.0) - kappa * (resale_of(row) - (r.bid or 0.0))) < 1e-9
            pair = valuation.read(club.squad, valuation.Move(frozenset({r.out}), frozenset({r.into}), None, row.close_at), window, locks, pos, cells)
            assert r.points == pair.points and r.ask_y == row.ask
    alone = swap_records("c", inp, made, [], rate)
    assert alone and all(r.into is None for r in alone) and {r.out for r in alone} == {r.out for r in out}, "no listing: each player alone"
    assert sum(r.into is not None for r in out) >= 3, "the scenario funds swaps"
    assert priced_y > 0, "the scenario swaps for players who are expected to fall: the Y side is exercised"


def _selftest_cash_loss() -> None:
    """The cash_loss rows: one a lock the bids tell apart, ascending, stamped as the cut is, with a loss and slope of 0 or more and a chance (loss nonincreasing in the cash),
    all at the one lock cash of the club the cover leaves (its credit counted once); a bid counts only for the locks it closes strictly before (none given: all), a player once
    (the last entry standing), whatever the order of the bids; the bid of a line is the amount it is held at with the chance of that amount (a raise at its `to`), never the
    advised one; the board's `found` is the plan it was made with, its rows are those of the club that plan leaves, and its shadows are published whatever one of them does."""
    import contextlib
    import io
    import tempfile
    shape = {"POR": 2, "DEF": 5, "MED": 5, "DEL": 3}
    squad = {"%s%d" % (p, i): p for p, n in shape.items() for i in range(n)}
    first, second = "2026-11-23T19:00Z", "2026-11-30T19:00Z"
    set_now(snapshot_stamp("2026-11-20T0900Z"))
    inp = _inp_of(squad, {"MA0": "MED"})._replace(locks=[decision.Lock(1, first), decision.Lock(2, second), decision.Lock(3, second), decision.Lock(4, "2026-12-07T19:00Z")])
    pos, cells = decision.cells_of(inp)
    window = decision.window_of(decision.lock_times(inp), cells, None)
    credit = Inflow(3e6, 1e6, None, ())
    club = Club(frozenset(squad), pos, {k: 4e6 for k in squad}, {}, 20e6, 1e8, inflow=credit)
    rounds = Rounds(cells, window, window, 1)
    row = _row("MA0", "MED", 2.0, 8e6, close_at="2026-11-25T10:00Z", window=window)

    def line(move: str, amount: float, win: float, to: float | None = None, to_win: float | None = None, done: bool = True) -> Doc:
        return {"key": "MA0", "move": move, "amount": amount, "to": to, "to_win": to_win, "win": win, "done": done, "net_alone": 1.0, "advised": 5e6, "advised_win": 0.5}

    def rows_of(*lines: Doc) -> list[rec.CashLossRow]:
        return cash_loss_records("2026-11-20T0900Z", inp, Board({"buys": list(lines)}, club, rounds, 0.0, None), [row], 0.045)
    short = rows_of(line("hold", 45e6, 1.0))
    assert [r.lock for r in short] == ["2026-11-23T1900Z", "2026-11-30T1900Z"] and all(r.cut == "2026-11-20T0900Z" for r in short), "a row a deadline the bid tells apart, ascending, stamped as the cut"
    assert all(r.at >= 0.0 and r.slope >= 0.0 and 0.0 <= r.p_short <= 1.0 and r.cash == 23e6 for r in short), "a loss, a slope and a chance; the one lock cash, the credit once"
    assert locks_reached(["b", "a", "c", "a"], []) == ["a"] and locks_reached("abcd", ["b"]) == ["a", "b"] and locks_reached("abcd", ["bb"]) == ["a", "b", "c"] and locks_reached("abcd", ["z"]) == list("abcd"), \
        "the locks up to the first at or after the last stamp, once each"
    assert [r.p_short for r in short] == [0.0, 1.0], "a bid closing between the locks is the later lock's, won for certain it leaves it short"
    assert len(rows_of()) == 1, "no bid: one row"
    assert rows_of(line("hold", 45e6, 1.0)) == short and rows_of(line("hold", 45e6, 1.0), line("hold", 45e6, 1.0)) == short, "the same rows again; a player once"
    assert short == rows_of(line("raise", 5e6, 0.2, to=45e6, to_win=1.0)), "a raise is held at its `to` with its chance"
    assert short != rows_of(line("hold", 5e6, 0.5)), "the amount held is the one used, not the advised"
    assert rows_of(line("withdraw", 45e6, 1.0))[0].p_short == 0.0 and rows_of() == rows_of(line("withdraw", 45e6, 1.0)) and rows_of()[0] == rows_of(line("hold", 45e6, 0.0, done=False))[0], "a bid withdrawn or that is never won changes nothing"
    held = [Held("a", 45e6, 1.0, 1.0, (), 5e6, True, None), Held("b", 45e6, 1.0, 1.0, (), 5e6, False, first), Held("c", 2e6, 0.5, 1.0, (), 5e6, False, second)]
    locks = [first, second]
    got = cash_loss_rows("c", club, rounds, 0.045, held, locks)
    assert [r.p_short for r in got] == [1.0, 1.0] and got[0].cash == got[1].cash, "a bid with no close counts for every lock"
    assert cash_loss_rows("c", club, rounds, 0.045, held[1:], locks)[0].p_short == 0.0, "a bid closing at the lock is not before it"
    assert all(cash_loss_rows("c", club, rounds, 0.045, list(order), locks) == got for order in itertools.permutations(held)), "the order of the bids does not matter"
    small = Held("a", 1e6, 1.0, 1.0, (), 5e6, True, None)
    assert cash_loss_rows("c", club, rounds, 0.045, [held[0], small], locks) == cash_loss_rows("c", club, rounds, 0.045, [small], locks), "the last entry of a player stands"
    cuts = [cash_loss_rows("c", club._replace(cash=c), rounds, 0.045, [], [first])[0].at for c in (-30e6, -10e6, -1e6, 0.0, 5e6)]
    assert all(a >= b for a, b in zip(cuts, cuts[1:])) and cuts[0] > 0.0 and cuts[-1] == 0.0, "the loss never rises with the cash, and is 0 with cash enough"
    grid = [-40e6 + 0.5e6 * i for i in range(81)]
    by_cash = {c: cash_loss_rows("c", club._replace(cash=c - credit.expected), rounds, 0.045, [], [first])[0] for c in grid}
    assert all(r.cash == c for c, r in by_cash.items()) and by_cash[grid[0]].at > 0.0 and by_cash[0.0].at == 0.0, "the grid is read at the cash it names, short at one end and carried at the other"
    for c, r in by_cash.items():
        before, after = by_cash.get(c - 1e6), by_cash.get(c + 1e6)
        if before is not None and after is not None:
            assert abs(r.slope - max(0.0, (before.at - after.at) / 2e6)) < 1e-15, "the slope is the central difference of the loss over 1M"
    assert any(r.slope > 0.0 for r in by_cash.values()) and any(r.slope == 0.0 and r.at > 0.0 for r in by_cash.values()), "across a step of the cover the slope is positive; on a plateau it is 0 (mostly 0)"
    owing = decision.Money(-4e6, 0.0, 0.0, 0, 0)
    inp_owing = inp._replace(money=owing, credits=[Credit(1, "2026-11-22T10:00Z", 0.0, tuple(sorted(squad)))])
    extras = decision.Extras({}, frozenset(), [decision.Offer("DEF0", 4e6, 5e6)], [decision.Held(k, "t", k, 4e6) for k in squad], frozenset(squad), None)
    made = board_of(inp_owing, decision.prospects(inp_owing, hurdle.FALLBACK_LAMBDA), [], extras, [], offers.prior_model())
    assert made.found == cover_of(inp_owing, extras, offers.prior_model(), hurdle.FALLBACK_LAMBDA)[3], \
        "the board keeps the plan it was made with"
    assert made.found is not None and made.found.secured(made.club) and made.club.inflow.expected > 0.0, "a secured plan with a credit due"
    left = cash_loss_records("c", inp_owing, made, [], 0.045)
    assert left and left[0].cash == made.found.best(made.club).cash and left[0].cash != made.found.best(made.club).cash + made.club.inflow.expected, "the cash of the cover's club, the credit counted once"
    sold = cash_loss_records("c", inp_owing, made._replace(found=None), [], 0.045)
    assert sold[0].cash == made.club.lock_cash() < left[0].cash, "with no plan the club is its own"
    assert all(r.base_cash == made.club.lock_cash() < r.cash and r.base_at >= 0.0 for r in left), "the base is the club before the cover, whose cash the cover raises"
    first_lock = min(decision.deadline_times(inp_owing).values())
    assert left[0].base_at == cashloss.cash_loss(made.club, made.rounds, 0.045, {}, {first_lock: frozenset()}).at(first_lock, left[0].base_cash) and left[0].base_slope >= 0.0, \
        "the base fields are the one selector at the base's own cash, no rebuilt club"
    assert all((r.base_cash, r.base_at, r.base_slope) == (r.cash, r.at, r.slope) for r in sold), "with no cover the base is the club"
    poor = club._replace(cash=-30e6)
    covered = cash_loss_rows("c", club, rounds, 0.045, [], [first], poor)[0]
    assert covered.base_cash == poor.lock_cash() < covered.cash and covered.base_at > covered.at == 0.0 and covered.base_slope >= 0.0, "a base short of cash loses points before the cover that the club after it does not"
    sold_out = sorted(squad)[:4]
    thinner = poor._replace(squad=poor.squad - set(sold_out), offers={k: v for k, v in poor.offers.items() if k not in sold_out}, cash=20e6, inflow=Inflow(0.0, 0.0, None, ()))
    roster = cash_loss_rows("c", thinner, rounds, 0.045, [], [first], poor)[0]
    own = cashloss.cash_loss(poor, rounds, 0.045, {}, {first: frozenset()}).at(first, poor.lock_cash())
    assert roster.base_at == own != cashloss.cash_loss(thinner, rounds, 0.045, {}, {first: frozenset()}).at(first, poor.lock_cash()), "the base loss is of the base's roster, not of the club the cover leaves read at the base's cash"
    by_base = {c: cash_loss_rows("c", club, rounds, 0.045, [], [first], club._replace(cash=c - credit.expected))[0] for c in grid}
    for c, r in by_base.items():
        before, after = by_base.get(c - 1e6), by_base.get(c + 1e6)
        if before is not None and after is not None:
            assert abs(r.base_slope - max(0.0, (before.base_at - after.base_at) / 2e6)) < 1e-15, "the base slope is the central difference of the base loss over 1M"
    assert any(r.base_slope > 0.0 for r in by_base.values()), "across a step of the cover the base slope is positive"
    assert cash_loss_rows("c", club, rounds, 0.045, [], [first], poor)[0][:6] == cash_loss_rows("c", club, rounds, 0.045, [], [first])[0][:6], "the base changes only its own fields"
    here = globals()["REPORTS"]
    try:
        with tempfile.TemporaryDirectory() as tmp:
            globals()["REPORTS"] = Path(tmp)
            shadows = shadows_of("c", inp_owing, made, [], 0.045)
            assert set(shadows) == {"dec_swap", "cash_loss"}, "the shadows the board publishes"
            records = RunRecords(1, "x")
            broken: dict[str, Callable[[], Iterable[Any]]] = {**shadows, "cash_loss": lambda: [{"cut": "c"}]}
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                assert publish(records, {"buys": []}, broken) == {"shadow_failed": 1.0} and records.rows("cash_loss") == [], "a malformed row adds none and fails nothing else"
                assert publish(records, {"buys": []}, {"cash_loss": shadows["cash_loss"]}) == {"shadow_failed": 0.0} and len(records.rows("cash_loss")) == len(left)
    finally:
        globals()["REPORTS"] = here


def _selftest_shadow_base() -> None:
    """The shadow's Base reads the lock structure of the cash audit: the deadlines up to the first at or after the latest close of a ladder that has a bid (a ladder with none, or no
    close, tells nothing), once each; the cover's cash and sales are shadow.base_of's whatever the locks, and with none it is None."""
    def ladder(close: str | None, bids: int) -> Ladder:
        return Ladder("k", "k", None, None, Bidding(tuple(Offer(1.0, 0.5, cast(Approach, None)) for _ in range(bids)), None, None), close)
    shape = {"POR": 2, "DEF": 5, "MED": 5, "DEL": 3}
    squad = {"%s%d" % (p, i): p for p, n in shape.items() for i in range(n)}
    window = valuation.Window((1, 2))
    club = Club(frozenset(squad), squad, {k: 4e6 for k in squad}, {}, 5e6, 1e8)
    rounds = Rounds({j: {k: 2.0 for k in squad} for j in (1, 2)}, window, window, 1)
    base = approach(club, None, 0.0, 1.0, rounds, money=Money(0.045, 2))
    assert base is not None
    side = Side(club.squad, club.pos, rounds.cells, rounds.arrives)
    draft = plan(club, base, rounds, 1, side, rate=0.045)
    assert draft is not None
    found = secure(club, draft, side, offers.prior_model(), 1, 0.045)
    plain = shadow.base_of(club, base, found)
    locks = ["2026-12-10T10:00Z", "2026-12-13T10:00Z", "2026-12-16T10:00Z"]
    for ladders, want in (([], locks[:1]), ([ladder(None, 2)], locks[:1]), ([ladder("2026-12-11T08:00Z", 0)], locks[:1]), ([ladder("2026-12-11T08:00Z", 1)], locks[:2]),
                          ([ladder("2026-12-11T08:00Z", 1), ladder("2026-12-14T08:00Z", 3)], locks), ([ladder("2026-12-14T08:00Z", 3), ladder("2026-12-09T08:00Z", 1)], locks)):
        for order in (locks, locks[::-1]):
            got = shadow_base(club, base, found, order, ladders)
            assert got is not None and plain is not None and list(got.locks) == want and got[:3] == plain[:3], "the audit's locks, in order; the cash and sales are the base plan's"
    assert shadow_base(club, base, found, [], [ladder("2026-12-11T08:00Z", 1)]) == plain and plain is not None and plain.locks == (), "no deadline ahead: none"
    for close in (None, "2026-12-09T08:00Z", locks[0], "2026-12-11T08:00Z", locks[1], "2026-12-14T08:00Z", locks[2], "2026-12-20T08:00Z"):
        audit = cash_loss_rows("c", club, rounds, 0.045, [Held("k", 1e9, 1.0, 1.0, (1, 2), 4e6, True, close)], locks)
        charged = shadow.per_lock(Base(frozenset(), 0.0, 0, tuple(locks)), 1.0, close)
        assert [r.p_short == 1.0 for r in audit] == [charged[shadow.lock_cash(i)] != 0.0 for i in range(len(locks))], "a bid weighs on the locks after its close, for the cash audit and the shadow alike: one rule"
    assert shadow_base(club, None, found, locks, []) is None and shadow_base(club, base, None, locks, []) is None, "no base plan, or no cover, has no price"


def _selftest_shadow_feed() -> None:
    """The board hands the shadow its locks: a listing whose auction closes between two deadlines is charged to the later one alone, and the shadow's `prices` names the constraints
    the cut can tell apart, whatever the close (none: the first lock only)."""
    shape = {"POR": 2, "DEF": 5, "MED": 5, "DEL": 3}
    squad = {"%s%d" % (p, i): p for p, n in shape.items() for i in range(n)}
    market = {"MA0": "MED"}
    set_now(snapshot_stamp("2026-11-20T0900Z"))
    try:
        rng = random.Random(3)
        level = {k: rng.uniform(2.0, 9.0) for k in squad} | {"MA0": 11.0}
        first, second, third = "2026-11-23T1900Z", "2026-11-30T1900Z", "2026-12-07T1900Z"
        base = _inp_of(squad, market)
        inp = base._replace(cells=[decision.Cell(k, j, level[k]) for k in level for j in range(1, 11)],
                            locks=[decision.Lock(1, first), decision.Lock(2, second), decision.Lock(3, third)],
                            curves=[decision.CurvePoint("MA0", r, 0.9 if r < 1.0 else 1.0) for r in (0.9, 1.0, 1.05, 1.1, 1.2)],
                            money=decision.Money(30e6, 0.0, 0.0, 0, 0))
        pos, cells = decision.cells_of(inp)
        extras = decision.Extras({}, frozenset(), [], [decision.Held(k, "t", k, 4e6) for k in squad], frozenset(squad), None)
        for close, locks, charged in (("2026-11-21T2124Z", [[first]], [True]), (None, [[first]], [True]), ("2026-11-25T1000Z", [[first], [second]], [False, True]),
                                      (second, [[first, second]], [False]), ("2026-12-02T1000Z", [[first, second], [third]], [False, True]),
                                      ("2026-12-20T1000Z", [[first, second, third]], [False])):
            window = decision.window_of(decision.lock_times(inp), cells, close)
            buyer = valuation.Buyer(frozenset(squad), window, pos, cells)
            row = _row("MA0", "MED", buyer.gain("MA0"), close_at=close, replaces="MED0", window=window, n=hurdle.remaining(1, max(cells)), held=1)
            made = board_of(inp, [row], [], extras, [], offers.prior_model())
            got = made.doc["shadow"]["prices"]
            assert got is not None and made.doc["shadow"]["funded"] and got["funded"] == ["MA0"], "the listing is funded"
            assert got["locks"] == locks and [u > 0.0 for u in got["used"]] == charged, \
                "the board's call reaches the shadow: the deadlines up to the first at or after the close (those the bid does not tell apart are one constraint), the bid charged to those after it (none at or past the last known one)"
    finally:
        set_now(None)


def _selftest_publish() -> None:
    """A shadow never gates the board: decisions.json is written, whole and the same, before any shadow runs and whatever a shadow does; a shadow that
    raises adds no rows, is named on the log and counted, and the shadows after it run."""
    import contextlib
    import io
    import tempfile
    doc = {"buys": [{"name": "Ñ"}], "plans": []}
    seen: list[bytes] = []
    here = globals()["REPORTS"]

    def broken() -> list[Any]:
        raise KeyError("a shadow field")

    def probe() -> list[Any]:
        seen.append((REPORTS / "decisions.json").read_bytes())
        return []
    try:
        with tempfile.TemporaryDirectory() as tmp:
            outs = []
            for n, shadows in enumerate(({}, {"dec_swap": probe}, {"dec_swap": broken, "dec_offer": probe}, {"dec_offer": broken, "dec_swap": broken})):
                globals()["REPORTS"] = Path(tmp) / str(n)
                records = RunRecords(1, "x")
                log = io.StringIO()
                with contextlib.redirect_stdout(log), contextlib.redirect_stderr(io.StringIO()):
                    counts = publish(records, doc, shadows)
                outs.append((REPORTS / "decisions.json").read_bytes())
                failing = sum(m is broken for m in shadows.values())
                assert counts == {"shadow_failed": float(failing)} and log.getvalue().count("FAILED") == failing, "a failed shadow is counted and on the log"
                assert all(records.rows(k) == [] for k in shadows), "a shadow that raised, or gave none, adds no rows"
    finally:
        globals()["REPORTS"] = here
    assert len(set(outs)) == 1 and json.loads(outs[0]) == doc, "decisions.json is the same bytes whatever the shadows do"
    assert len(seen) == 2 and set(seen) == set(outs), "a shadow runs after decisions.json is written, and one that fails does not stop the next"


def _selftest_one_meaning() -> None:
    for seed in range(60):
        for ties in (False, True):
            fielded, bench, pos, value = eleven.random_league(random.Random(seed), ties)
            squad = fielded | bench
            cells = {1: value, 2: {k: 9.0 - v for k, v in value.items()}, 3: {k: float(i % 5) for i, k in enumerate(sorted(value))}}
            window = (1, 2, 3)
            side = Side(squad, pos, cells, window)
            for p in squad:
                sale = valuation.Move(frozenset([p]), frozenset(), None, None)
                got = valuation.delta(squad, sale, window, {}, pos, cells).points
                paid = side.cost(frozenset([p]))
                assert (got is None) == (paid is None), "no legal eleven without him: one meaning in worth and approach"
                if got is not None and paid is not None:
                    assert abs(paid + got) < 1e-9, "the memo's cost is the Delta of the sale, negated"


def _selftest_alerts() -> None:
    rng = random.Random(4)
    many = 0
    for _ in range(60):
        rows = [_row("p%02d" % i, gain=rng.choice([0.0, 1.0, 2.0, 5.0]), asking=rng.choice([1e6, 2e6]), status=rng.choice(["market", "market", "rival"]),
                     bid=rng.choice([None, 1.1e6]), win=0.5) for i in range(rng.randint(0, 2 * TOP_TARGETS + 6))]
        names = {r.player: r.player.upper() for r in rows}

        def record(cut: str, r: decision.Prospect) -> rec.DecOpportunity:
            return opportunity_record(cut, r)._replace(status=rng.choice(["market", "rival"]))
        previous = [record(rng.choice("12"), r) for r in rows if rng.random() < 0.7]
        on_market = {o.player for o in previous if o.cut == max((x.cut for x in previous), default="") and o.status == "market"}
        want = sorted((r for r in rows if previous and r.status == "market" and r.gain > 0 and r.player not in on_market), key=lambda r: (-r.gain, r.player))
        got = alerts_of(names, rows, previous)
        assert [a["name"] for a in got] == [names[r.player] for r in want][:TOP_TARGETS], "the arrivals since the newest cut, gain then name, capped"
        assert len(got) == min(TOP_TARGETS, len(want))
        assert alerts_of(names, rows, []) == [], "no earlier record, no alerts"
        many += len(want) > TOP_TARGETS
    assert many > 0, "more arrivals than alerts were exercised"


def _selftest_overlap() -> None:
    rng = random.Random(5)
    shape = {"POR": 1, "DEF": 4, "MED": 4, "DEL": 2}
    squad = {"%s%d" % (p, i): p for p, n in shape.items() for i in range(n)}
    market = {"%s%d" % (p, i): p for p in shape for i in range(10, 13)}
    falls = 0
    for _ in range(30):
        inp = _inp_of(squad, market)
        late = rng.choice(sorted(market))
        inp = inp._replace(universe=[decision.Candidate(k, p, "market", 1e6, 1e6) for k, p in market.items()],
                           locks=[decision.Lock(1, "2026-11-06T20:00Z"), decision.Lock(2, "2026-11-13T20:00Z")],
                           closes=[decision.Close(late, "2026-11-06T21:24Z")],
                           cells=[decision.Cell(c.player, c.jornada, rng.choice([0.0, 1.0, 3.0, 6.0, 9.0])) for c in inp.cells])
        rows = decision.prospects(inp)
        got = {r.player: r for r in rows}
        lines: list[Doc] = [{"key": r.player, "gain": r.gain, "facts": []} for r in rows]
        overlapped(inp, lines, got)
        if not lines:
            continue
        assert lines[0]["gain_with_better"] == lines[0]["gain"] and not lines[0]["facts"], "the first line is its own gain"
        pos, cells = decision.cells_of(inp)
        mine = decision.squad_of(inp)
        for i, b in enumerate(lines):
            above = frozenset(x["key"] for x in lines[:i])
            window = got[b["key"]].window

            def value(extra: frozenset[str]) -> float:
                return sum(eleven.points(mine | extra, pos, cells[j]) or 0.0 for j in window)

            assert abs(b["gain_with_better"] - (value(above | {b["key"]}) - value(above))) < 1e-9, "the gain over the squad with the buys above, over his own window"
            assert b["gain_with_better"] >= -1e-9 and (b["gain_with_better"] < b["gain"]) == bool(b["facts"]), "a fact exactly when the gain falls"
            falls += bool(b["facts"])
    assert falls > 0, "an overlap was exercised"


def _selftest_placed() -> None:
    rng = random.Random(21)
    shape = {"POR": 2, "DEF": 5, "MED": 5, "DEL": 3}
    squad = {"%s%d" % (p, i): p for p, n in shape.items() for i in range(n)}
    market = {"%s%d" % (p, i): p for p in shape for i in range(10, 14)}
    names = {k: k for k in squad | market}
    ratios = (0.9, 1.0, 1.02, 1.05, 1.1, 1.2, 1.3, 1.5)
    moves: set[str] = set()
    reasons: set[str | None] = set()
    overs = nolabel = advised_n = raises = 0
    for _ in range(40):
        keys = sorted(market)
        curves = [decision.CurvePoint(k, r, min(1.0, rng.choice([0.0, 0.1, 0.3]) + (r - 1.0) * rng.choice([0.5, 2.0, 5.0]))) for k in keys for r in ratios]
        mine = {k: rng.choice([10e6, 10.4e6, 13e6, 25e6]) for k in rng.sample(keys, rng.randint(0, len(keys)))}
        inp = _inp_of(squad, market)._replace(curves=curves, bids=[decision.Bid(k, a) for k, a in sorted(mine.items())])
        pos, cells = decision.cells_of(inp)
        offered = rng.sample(sorted(squad), 5)
        club = Club(frozenset(squad), pos, {k: 4e6 for k in squad}, {k: rng.choice([3.5e6, 4e6, 4.5e6]) for k in offered}, rng.choice([5e7, 0.0, -1e7]), 1e8)
        rate = rng.choice([0.0, 0.045, 0.1, 0.3])
        got = []
        for k in keys:
            value, gain = rng.choice([10e6, 10e6, 6e6, 4.3e6]), rng.choice([0.0, 0.5, 3.0, 20.0, 60.0])
            got.append(_row(k, market[k], gain, value=value, placed=mine.get(k), replaces="POR0", window=decision.window_of({}, cells, None),
                            rate=rate or 0.045, n=hurdle.remaining(1, max(cells)), held=1))
        bought = buy_lines(inp, names, club, got, 0.0, rate, 1)
        shown, plans, left = bought.lines, bought.plans, bought.left
        assert [b["key"] for b in shown if b["done"]] == [b["key"] for b in shown[:len(mine)]], "a bid placed comes before the ranked rows"
        assert {b["key"] for b in shown if b["done"]} == set(mine), "a bid placed is always a row of the buys"
        free = [r.player for r in got if r.placed is None and r.gain > 0]
        assert sorted([p["key"] for p in plans] + [x["key"] for x in left]) == sorted(free), "every candidate is a funded plan or in the rejected, once: none dropped silently"
        assert all(x["reason"] in REASONS and x["why"] for x in left), "a rejected candidate says why"
        reasons |= {x["reason"] for x in left}
        assert all(p["net"] > FUNDED_FLOOR and p["line"] for p in plans), "a funded plan nets above the floor and is one line"
        assert [(-p["net"], -p["gain"], p["name"]) for p in plans] == sorted((-p["net"], -p["gain"], p["name"]) for p in plans), "ranked by net"
        assert [b["key"] for b in shown if not b["done"]] == [p["key"] for p in plans][:TOP_BUYS], "the buys are the funded plans, best first"
        advised_n += len(plans)
        priced_rows = {r.player: r for r in with_plans(got, shown, plans)}
        assert {k for k, r in priced_rows.items() if r.bid is not None} == {p["key"] for p in plans} | {b["key"] for b in shown if b["done"] and b["advised"] is not None}, \
            "a row carries a bid iff its player has a funded plan or an advised bid placed"
        assert all((priced_rows[p["key"]].bid, priced_rows[p["key"]].win) == (p["bid"], p["win"]) for p in plans), "and it is the plan's"
        assert all(b["advised_net"] == b["net"] == p["net"] for b in shown if not b["done"] for p in plans if p["key"] == b["key"]), \
            "the net of the advised bid is one fact: the plan's, the line's and the advised_net the record keeps, whether or not a bid is placed"
        assert all(p["walk_away"] is None or p["bid"] <= p["walk_away"] + 1e-6 or p["net"] >= 0 for p in plans), "a plan is never bid above its zero-net price while the net there is negative"
        curve_of = decision.curves_of(inp)
        for b in shown[:len(mine)]:
            placed = mine[b["key"]]
            assert b["amount"] == placed and b["move"] in ("hold", "lower", "withdraw", "raise") and (b["to"] is None) == (b["move"] in ("hold", "withdraw"))
            assert b["win"] == chance(curve_of[b["key"]], placed / 10e6) and b["why"] and b["yield"] is None
            if b["move"] != "withdraw" and b["advised"] is not None:
                assert b["move"] != "lower" or b["to"] == b["advised"] < placed, "a bid placed is lowered to the bid of the greatest funded net"
                assert b["move"] != "raise" or b["to"] in (b["advised"], hurdle.cleared(placed)) and b["to"] > placed, "or raised to it, or to its own cleared amount (just under a round number)"
                assert b["move"] != "raise" or b["walk_away"] is None or b["to"] <= b["walk_away"] + 1e-6, "a raise never goes above the walk-away: the item names what the sender allows"
            if b["advised"] is not None:
                assert b["move"] != "withdraw", "a bid of a net above the floor somewhere on the grid is never withdrawn"
                if b["net"] is not None and b["net"] <= 0 and b["advised"] != placed:
                    assert b["move"] in ("lower", "raise"), "a bid placed whose own net is not above 0 is moved to the best"
            if b["move"] == "hold" and b["advised"] is not None and b["net"] is not None:
                assert b["net"] > 0 or b["advised"] == placed, "a bid placed is held while its net is above 0"
            assert not any(w in b["why"].lower() for w in ("take", "sell it")), "no verdict word the page forbids"
            cap = b["walk_away"] if b["walk_away"] is not None else 0.0
            over = over_walk_away(b["amount"], cap)
            assert ("%+.1f" % b["net"] in b["why"]) if b["net"] is not None else ("(%s)" % b["net_label"] in b["why"]), "a bid placed says its net or why it has none"
            assert ("Keep it" in b["why"]) == (b["move"] == "hold") and ("withdraw it" in b["why"]) == (b["move"] == "withdraw"), "the words are the move's"
            overs += over and b["net"] is not None
            nolabel += over and b["net"] is None
            moves.add(b["move"])
        assert all(b["why"] is None for b in shown[len(mine):]), "no words for a bid not placed"
        raising = [b for b in shown[:len(mine)] if b["move"] == "raise"]
        extra = sum(b["to"] - b["amount"] for b in raising)
        assert all(extra <= min(b["funding"]["lock_margin"], b["funding"]["margin"]) + 1e-6 for b in raising if b["funding"]["feasible"]), \
            "the raises advised together never spend more than the cash at the lock (or the bid limit) any of them has left"
        raises += len(raising)
    assert raises > 0, "raises were exercised"
    assert moves >= {"hold", "lower", "withdraw"}, moves
    assert overs > 0, "the net of a bid over the walk-away was exercised"
    assert nolabel > 0, "a bid over the walk-away with no net was exercised"
    assert {None, "net_not_positive"} <= reasons or {"net_not_positive", "unfundable"} <= reasons or len(reasons) >= 2, reasons
    assert advised_n > 0 and "net_not_positive" in reasons, "funded plans and a rejected net were exercised"


def _selftest_chain_room() -> None:
    """Two bids placed that both want a raise, the cash at the lock for one: the one the chain puts first (the greater marginal net) keeps its raise,
    in either input order and at any scale; the raises together never pass the room; a bid of a lower net never takes the room of a higher."""
    curve: Curve = ((1.0, 0.2), (1.1, 0.6), (1.3, 1.0))
    squeezed = 0
    for scale in (1.0, 4.0, 0.3):
        asking = 10e6 * scale
        for room_of in (0.2, 0.7, 1.5, 100.0):
            left = room_of * 0.1 * asking
            cases = {}
            for key, top in (("hi", 9.0), ("lo", 4.0)):
                def fund(amount: float, win: float, top: float = top, left: float = left) -> Approach:
                    return Approach(True, 0.0, frozenset(), frozenset(), frozenset(), frozenset(), 0.0, left, left, left, 0.0, 0.0, 0.0, 0.0,
                                    win * (top - (amount - asking) / asking * 3.0) - 1.0)
                r = _row(key, gain=1.0, asking=asking, placed=asking * 0.98)
                cases[key] = Case(r, curve, True, bidding(curve, asking, fund, 0.0), fund, Money())
            chain = {k: Joint(cases[k].bid, 0.0, None) for k in ("hi", "lo")}
            hi, lo = cases["hi"].bid.best, cases["lo"].bid.best
            assert hi is not None and lo is not None and hi.found.net > lo.found.net
            for order in (["hi", "lo"], ["lo", "hi"]):
                moves = placed_stances([cases[k] for k in order], chain)
                assert list(moves) == ["hi", "lo"], "judged in the chain's order, not the input's"
                spend = sum(m.to - asking * 0.98 for m in moves.values() if m.move == "raise" and m.to is not None)
                assert spend <= left + 1e-6, "the raises together stay within the cash at the lock"
                if moves["lo"].move == "raise":
                    assert moves["hi"].move == "raise", "a lower net never raises while the higher is held"
                squeezed += moves["hi"].move == "raise" and moves["lo"].move != "raise"
                alone = placed_stances([cases["hi"]], {"hi": chain["hi"]})["hi"]
                assert (moves["hi"].move, moves["hi"].to) == (alone.move, alone.to), "the higher net's raise is as if it were alone"
                if left > 1.2 * (alone.to or 0.0) - 1.2 * asking * 0.98 and alone.move == "raise" and room_of >= 100:
                    assert moves["lo"].move == "raise", "room for both: both raise"
    assert squeezed >= 3, "room for one of the two was exercised at every scale"


def _selftest_worked_case() -> None:
    """The case that opened #154: a listing whose asking price is over its W walk-away price (the old screen dropped it, so no plan was
    ever looked at) is funded by a sale after the result and listed with its net, bid and zero-net price."""
    shape = {"POR": 2, "DEF": 5, "MED": 5, "DEL": 3}
    squad = {"%s%d" % (p, i): p for p, n in shape.items() for i in range(n)}
    market = {"star": "DEL"}
    names = {k: k for k in squad | market}
    rows = {k: 4.0 for k in squad} | {"DEL0": 14.0, "DEL1": 13.0, "DEL2": 12.0, "MED0": 9.0, "star": 15.5}
    inp = _inp_of(squad, market)._replace(
        cells=[decision.Cell(k, j, v) for k, v in rows.items() for j in range(1, 11)],
        curves=[decision.CurvePoint("star", r, p) for r, p in ((1.0, 0.95), (1.05, 0.98), (1.1, 1.0), (1.3, 1.0))])
    pos, cells = decision.cells_of(inp)
    n, rate, asking = 10, 0.3, 40e6
    club = Club(frozenset(squad), pos, {k: 20e6 for k in squad}, {"DEL2": 20e6}, -2e6, 4e8)
    window = decision.window_of({}, cells, None)
    gain = valuation.Buyer(club.squad, window, pos, cells).gain("star")
    stake = hurdle.stake(gain, n, rate, hurdle.Exit(asking, 1, 0.0), n)
    assert hurdle.cap(stake) < asking, "the old screen would drop him: his walk-away price is under his asking price"
    row = _row("star", "DEL", gain, asking, stake, replaces="DEL2", per_million=gain / (asking / 1e6), window=window)
    bought = buy_lines(inp, names, club, [row], 0.0, rate, 1)
    plans, left = bought.plans, bought.left
    assert left == [] and [p["key"] for p in plans] == ["star"], "he is a funded plan, not a count of the considered"
    (plan_,) = plans
    assert plan_["net"] > FUNDED_FLOOR and plan_["bid"] >= asking and plan_["walk_away"] > asking, "a net above the floor at the asking price and a zero-net price over it"
    assert plan_["funding"]["if_won"] or plan_["funding"]["tonight"], "his plan sells somebody"
    assert plan_["line"].startswith("buy star at") and "funded by selling" in plan_["line"]
    before = plan_
    for fall in (0.02, 0.1):
        faller = row._replace(stake=stake._replace(drift=-fall * asking))
        assert resale_of(row) == hurdle.draw(asking) >= resale_of(faller) and resale_of(row._replace(stake=stake._replace(drift=fall * asking))) == resale_of(row), "a fall lowers the resale, a rise does not raise it"
        after = buy_lines(inp, names, club, [faller], 0.0, rate, 1).plans
        assert all(x["net"] <= before["net"] + 1e-9 and x["bid"] <= before["bid"] + 1e-6 and x["walk_away"] <= before["walk_away"] + 1e-6 for x in after), "a forecast fall never raises a bid's net, the bid or its walk-away"
        before = after[0] if after else before


def _selftest_cover() -> None:
    inp = decision.Inputs(decision.Money(0.0, 0.0, 0.0, 0, 0))
    rng = random.Random(14)
    shape = ["POR"] * 2 + ["DEF"] * 4 + ["MED"] * 4 + ["DEL"] * 3
    seen_take = seen_wait = seen_empty = seen_credit = 0
    for case in range(120):
        own = {"m%02d" % i: p for i, p in enumerate(shape)}
        points = {k: rng.choice([0.0, 0.0, 1.0, 2.0, 4.0]) for k in own}
        value = {k: rng.choice([2e6, 4e6, 6e6]) for k in own}
        offered = {k: value[k] * rng.choice([0.9, 1.0, 1.1]) for k in rng.sample(sorted(own), rng.randint(0, 7))}
        cash = rng.choice([-9e6, -5e6, -1e6, 0.0, 2e6])
        due = rng.choice([1e6, 3e6, 6e6, 12e6])
        spread = rng.choice([0.0, 2e6, 5e6])
        club = Club(frozenset(own), own, value, offered, cash, 5e7,
                    inflow=rng.choice([NONE, Inflow(due, max(0.0, due - spread), "2026-11-24T03:40Z", (13,), spread / 1.2816)]))
        low = club.inflow.expected
        n_closes = rng.choice([0, 1, 3, 6])
        clock = Clock("2026-11-27T2000Z", tuple("2026-11-%02dT2124Z" % (26 - n_closes + 1 + i) for i in range(n_closes)))
        dist = rng.choice([offers.prior_model(), offers.OfferModel((0.9, 0.95, 1.0, 1.0, 1.05, 1.1), offers.prior_model().exists)])
        rounds = Rounds({1: points}, valuation.Window((1,)), valuation.Window((1,)))
        base_plan = plan(club, approach(club, None, 0.0, 1.0, rounds), rounds, n_closes, rate=hurdle.FALLBACK_LAMBDA)
        assert base_plan is not None
        sells = [{"what": "sell", "key": k, "name": k, "offer": offered[k], "verdict": "sell", "points_lost": 0.0,
                  "for": [k] if rng.random() < 0.15 else []} for k in sorted(offered)]
        found = secure(club, base_plan, Side(club.squad, own, {1: points}, (1,)), dist, n_closes)
        listed = frozenset(offered) | frozenset(rng.sample(sorted(own), rng.randint(0, len(own))))
        club = club._replace(unlisted=current.offer_cover(frozenset(own), listed, ()).unlisted)
        at = dt.datetime(2026, 11, 26 - n_closes, 9, 0, tzinfo=dt.timezone.utc)
        rows = cover_lines({k: k for k in own}, club, found, clock, sells, at)
        if cash >= 0:
            assert rows == [], "cash 0 or more: no line, the board is unchanged"
            seen_empty += 1
            continue
        if not found.feasible:
            assert [r["what"] for r in rows] == ["short"] and rows[0]["short"] == found.short >= 0
            continue
        if cash + low >= 0:
            assert not found.sold and rows == [credit_line(club)] and club.inflow.jornadas, \
                "the credit due, expected, brings cash to 0 or more: nothing to sell, one line that says why"
            assert rows[0]["credit_expected"] >= -cash and rows[0]["credit_expected"] >= rows[0]["credit_low"] and not rows[0]["needed"]
            risk = rows[0]["risk"]
            assert 0.0 <= risk["p_short"] <= 1.0 and risk["shortfall_if_low"] == max(0.0, -cash - club.inflow.low) and risk["low_inflow"] == club.inflow.low
            assert (risk["shortfall_if_low"] > 0) <= ("stays below 0" in rows[0]["why"]), "a shortfall at the low case is told in words"
            seen_credit += 1
            continue
        side = Side(club.squad, own, {1: points}, (1,))
        head, *rest = rows
        assert head["what"] == "cover" and abs(head["points_lost"] - found.cost) < 1e-9, "the recommended option is the headline"
        takes_ = [r for r in rest if r["what"] == "sell"]
        waits = [r for r in rest if r["what"] == "wait"]
        assert len(waits) <= 1 and len(takes_) + len(waits) == len(rest)
        assert len(head["options"]) == len(found.options) and all(a["points_lost"] == b.points for a, b in zip(head["options"], found.options))
        assert found.sold >= found.now and found.now <= frozenset(offered)
        assert all(o["cash_at_lock"] >= -1e-6 for o in head["options"]), "every option leaves cash 0 or more at the lock in expectation"
        assert all(len(w["reserves"]) == n_closes + 1 and w["reserves"][0]["least"] is None and w["reserves"][-1]["until"] == "2026-11-27T20:00Z"
                   for o in head["options"] for w in o["wait"]), "a reserve for each offer still to come, none for today's, the last until the lock"
        assert head["why"].startswith("Cash ") and "Expected: " in head["why"], "the advice in words"
        if found.options:
            unlisted = (found.waiting_players | frozenset(found.cover.emergency)) - listed
            assert ("Not listed" in head["why"]) == bool(unlisted), "the advice names what is not listed"
        assert {r["key"] for r in takes_} == found.now and all(r["set_points_lost"] == found.cost for r in takes_)
        assert [r["offer"] for r in takes_] == sorted((r["offer"] for r in takes_), reverse=True), "the largest offer first"
        assert all(r["offer"] > 0 for r in takes_), "a sale that raises no cash is not in the cover"
        assert {t["key"] for t in head["sells"]} == found.cover.sold and all(t["least"] is None or t["least"] >= 0 for t in head["sells"])
        assert all(t["until"] == (untils_of(clock)[0] if t["kind"] == "accept" else untils_of(clock)[-1]) for t in head["sells"])
        if n_closes == 0:
            assert not waits and {r["key"] for r in takes_} == found.sold <= frozenset(offered), "no close left: every sale of the plan is taken"
            pool = sorted(offered)
            owed = [c for m in range(len(pool) + 1) for b in combinations(pool, m)
                    if sum(offered[k] for k in b) >= -(cash + low) - 1e-6 and (c := side.cost(frozenset(b))) is not None]
            assert abs(base_plan.cost - min(owed)) < 1e-9, "at n_closes 0 the chosen set is the cheapest over the standing offered"
        for w in waits:
            assert n_closes >= 1 and w["n_closes"] == n_closes and w["until"] == "2026-11-27T20:00Z"
            assert w["cost_points"] == found.cost and w["need"] >= 0
            assert set(w["expected_cover"]) == found.waiting_players
            seen_wait += 1
        seen_take += len(takes_)
    assert seen_take >= 5 and seen_wait >= 3 and seen_empty >= 5 and seen_credit >= 3, (seen_take, seen_wait, seen_empty, seen_credit)
    never, late = Reserve("a", (math.inf, math.inf)), Reserve("b", (math.inf, 5e6))
    untils = ["2026-11-26T20:00Z", "2026-11-27T20:00Z", "2026-11-28T20:00Z"]
    option = Option(Cover.of((), (never, late)), 0.0, 0.0, 0.0, 0.0)
    row = terms(types.SimpleNamespace(offers={}), option, {}, untils)  # type: ignore[arg-type]
    assert [t["key"] for t in row] == ["b"], "a player no offer reaches is kept: no row asks anything of him"
    strict = json.loads(json.dumps(row, allow_nan=False), parse_constant=lambda c: 1 / 0)
    assert strict[0]["least"] is None and [r["least"] for r in strict[0]["reserves"]] == [None, None, 5e6], "a reserve no offer reaches is None in the document, never Infinity"
    closes = ["2026-11-25T21:24Z", "2026-11-26T21:24Z", "2026-11-27T19:00Z"]
    for reserves in itertools.product((0.0, 5e6, math.inf), repeat=3):
        for text in (waiting_text("A", 4e6, reserves, closes, "2026-11-27T20:00Z"), waiting_text("A", None, reserves, closes, "2026-11-27T20:00Z"), waiting_why(reserves, closes)):
            assert "inf" not in text.lower() and "nan" not in text.lower(), "a reserve of any size, none or infinite reads in words, never as a number: " + text
    squad = {"%s%d" % (p, i): p for p, n in {"POR": 2, "DEF": 5, "MED": 5, "DEL": 3}.items() for i in range(n)}
    inp = _inp_of(squad)
    names = {k: k for k in squad}
    for case in range(20):
        rng = random.Random(case)
        sold = frozenset(rng.sample(sorted(squad), 3))
        formation = {"POR": 1, "DEF": 4, "MED": 4, "DEL": 2}
        fielded = [k for p, n in formation.items() for k in rng.sample(sorted(k for k in squad if squad[k] == p), n)]
        inp = inp._replace(lineup=[decision.Slot(k, k, squad[k], k) for k in fielded]) if case % 2 else _inp_of(squad)
        doc = lineup_doc(inp, names, sold)
        rows = squad_rows(inp, names, sold)
        assert not {a["in"] for a in doc["advice"]} & sold, "no advice brings in a player the plan sells"
        best = {r["key"] for r in rows if r["best"]}
        xi = {r["key"] for r in rows if r["xi"]}
        assert {r["key"] for r in rows if r["sold"]} == sold
        if eleven.points(squad_without(inp, sold), squad, {}) is not None:
            assert not best & sold, "a player sold is never in the best eleven"
        assert (xi - {a["out"] for a in doc["advice"]}) | {a["in"] for a in doc["advice"]} == best, "the advice takes the app's eleven to the best"
        assert doc["stale"] == (doc["eleven"] is None or xi != best), "stale iff the app has no eleven or not the best"
    assert lineup_doc(inp, names) == lineup_doc(inp, names, frozenset()), "no sales: the lineup of the squad"


def _selftest_cover_roles() -> None:
    own = {"m%02d" % i: p for i, p in enumerate(["POR"] * 2 + ["DEF"] * 4 + ["MED"] * 4 + ["DEL"] * 3)}
    names = {k: k.upper() for k in own}
    club = Club(frozenset(own), own, {k: 4e6 for k in own}, {k: 4e6 for k in ("m00", "m01", "m02", "m03", "m04")}, -5e6, 5e7, unlisted=frozenset({"m01", "m02", "m03"}))
    clock = Clock("2026-11-27T2000Z", ("2026-11-26T2124Z", "2026-11-27T1900Z"))
    untils = untils_of(clock)
    at = dt.datetime(2026, 11, 26, 9, 0, tzinfo=dt.timezone.utc)
    cover = Cover.of(["m00"], [Reserve("m01", (1e6, 2e6)), Reserve("m02", (math.inf, math.inf))], ["m03"])
    option = Option(cover, 1.0, 1e6, 2.0, 0.1)
    stale = frozenset({"m00", "m04", "m05"})
    plain = Cover.of({"m00"}, [Reserve(k, (0.0, 0.0)) for k in sorted(stale - {"m00"})])
    secured = Plan(True, 0.0, 1.0, 4e6, plain, (option,))
    rows: list[Doc] = [{"what": "sell", "key": k, "name": names[k], "offer": club.offers[k], "verdict": "keep", "points_lost": 1.0, "for": []} for k in sorted(club.offers)]
    head, *rest = cover_lines(names, club, secured, clock, rows, at)
    sold = {t["key"] for t in head["sells"]}
    assert sold == cover.sold and "M02" not in head["label"] + head["why"], "the document names the cover's players: the protected one is in no text"
    waits = [r for r in rest if r["what"] == "wait"]
    assert [r["key"] for r in rest if r["what"] == "sell"] == sorted(cover.now) and [w["expected_cover"] for w in waits] == [["M01"]]
    assert "M01" in waits[0]["label"] and "M02" not in waits[0]["why"] + waits[0]["label"], "the wait line is the cover's waiting players"
    shown = head["why"].split("Not listed")[1]
    assert "M01" in shown and "M03" in shown and "M02" not in shown, "a protected player is not named as unlisted"
    rounds = Rounds({1: {k: 1.0 for k in own}}, valuation.Window((1,)), valuation.Window((1,)))
    base = approach(club, None, 0.0, 1.0, rounds)
    assert base is not None and base.feasible, "the fixture has a base plan"
    funding = base_doc(club, names, base, secured)
    assert funding["if_won"] == funding["if_lost"] == ["M01"] and set(funding["if_won"]) <= {names[k] for k in secured.waiting_players}
    listed = [funding[key] for key in ("if_won", "if_lost", "not_listed", "held")]
    assert all(names[k] not in [*itertools.chain.from_iterable(listed), *(t["name"] for t in funding["tonight"])] for k in secured.cover.protected) and secured.cover.protected, \
        "a protected player is in no list of the funding: not sold, not waited for, not held, not unlisted"
    assert set(funding["held"]) == {names[k] for k in club.offers if secured.cover.role_of(k) in (Role.WAIT, Role.POOL)} == {"M01", "M03", "M04"}, \
        "held: the standing offers the cover does not take tonight and does not protect"
    assert funding["not_listed"] == ["M01"] and funding["raises"] == club.offers["m00"]
    rows.append({"what": "sell", "key": "m05", "name": "M05", "offer": 1e6, "verdict": "sell", "points_lost": 0.0, "for": []})
    act_rows(club, secured, rows, names, clock)
    kinds = {r["key"]: r["action"]["kind"] for r in rows}
    assert kinds == {"m00": "accept", "m01": "wait", "m02": "keep", "m03": "fallback", "m04": "keep", "m05": "accept"}, "one action for each role"
    assert [t["key"] for t in terms(club, option, names, untils)] == ["m00", "m01"], "a protected player asks nothing"
    bare = Plan(True, 0.0, 1.5, 4e6, plain)
    head, *rest = cover_lines(names, club, bare, clock, rows, at)
    assert head["sells"] == terms(club, bare.best(club), names, untils) and [w["expected_cover"] for w in rest if w["what"] == "wait"] == [["M04", "M05"]], \
        "an unsecured plan owes its sells less its now: the Plan's sold"
    owed = [w for w in rest if w["what"] == "wait"]
    assert head["label"] == "cover the cash: M00, M04, M05" and [(t["key"], t["kind"], t["least"]) for t in head["sells"]] == [("m00", "accept", 4e6), ("m04", "wait", 0.0), ("m05", "wait", 0.0)]
    assert all([r["least"] for r in t["reserves"]] == [None, 0.0, 0.0] for t in head["sells"] if t["kind"] == "wait"), "the owed are waited for at any offer at every close"
    owing = "On 27 Nov accept any new offer; on 28 Nov, before 21:00, accept any offer."
    assert head["why"] == ("Cash -5.0M; lock Fri 27 Nov 21:00. 1) Accept M00's offer of 4.00M before 22:24 tonight. 2) Do NOT take M04's offer of 4.00M today. %s "
                           "3) Wait for the offers of M05. %s Expected: 1.5 points lost. Worst case 1.5 points, chance 100.0%%." % (owing, owing)), "the owed are named, any offer"
    assert [w["expected_cover"] for w in owed] == [["M04", "M05"]] and bare.best(club).points == bare.cost == 1.5 and bare.raised == 4e6 and bare.best(club).cash == club.lock_cash(4e6), \
        "the numbers are the plan's: its cost, what it raises and the cash that leaves"
    for x in (0.0, 0.5, 3e6, math.inf):
        said = new_offer_text(x) + " | " + offer_text(x)
        assert ("0.00M" not in said) and (("any" in said) == (x < 1.0)) and ((price_text(x) in said) == (1.0 <= x < math.inf)) and (("refuse" in said and "no offer" in said) == (x == math.inf)), said
    assert not bare.secured(club) and secured.secured(club) and not secured.secured(club._replace(cash=0.0))


def _selftest_not_listed() -> None:
    rng = random.Random(148)
    seen = 0
    for _ in range(40):
        own = {"m%02d" % i: p for i, p in enumerate(["POR"] * 2 + ["DEF"] * 5 + ["MED"] * 5 + ["DEL"] * 3)}
        pos = own | {"star": "DEL"}
        cells = {j: {k: rng.choice([0, 1, 2, 3, 5]) * 1.0 for k in own} | {"star": 18.0} for j in (1, 2, 3)}
        worth = {k: rng.choice([2e6, 4e6, 6e6]) for k in own} | {"star": 9e6}
        offers = {k: worth[k] * 1.0 for k in rng.sample(sorted(own), 5)}
        gone = frozenset(rng.sample(sorted(own), rng.randint(0, len(own))))
        club = Club(frozenset(own), pos, worth, offers, rng.choice([-5e6, 0.0, 4e6]), 5e7, unlisted=gone)
        rounds = Rounds(cells, valuation.Window((1, 2, 3)), valuation.Window((2, 3)))
        found = approach(club, "star", 9e6, 0.6, rounds)
        names = {k: k.upper() for k in own}
        doc = funding_doc(club, names, found, 9e6)
        if found is None or not found.feasible:
            continue
        sold_after = found.if_won | found.if_lost
        assert doc["not_listed"] == sorted(names[k] for k in sold_after & gone), "the funding names every sale after the result who is not listed"
        assert set(doc["not_listed"]) <= set(doc["if_won"]) | set(doc["if_lost"]), "and only those"
        assert not_listed_doc(club._replace(unlisted=frozenset()), names, sold_after) == [], "everyone listed: nothing said"
        seen += bool(doc["not_listed"])
    assert seen > 0, "the cases include a sale of a player not listed"


def _joint_case(k: str, gain: float, wins: Sequence[float], window: tuple[int, ...], profit: float = 0.0, placed: float | None = None) -> Case:
    offers = tuple(Offer(1e7 * (1 + 0.1 * i), w, Approach(True, 0.0, frozenset(), frozenset(), frozenset(), frozenset(), 0.0, 0.0, 0.0, 0.0, 0.0, gain,
                                                         0.0, 0.0, w * gain - 2.0 * (1 + i))) for i, w in enumerate(wins))
    bid = Bidding(offers, min(offers, key=lambda o: (-o.found.net, o.amount)), None)
    row = _row(k, gain=gain, asking=1e7, profit=profit, window=Window(window), placed=None if placed is None else 1e7)
    return Case(row, ((1.0, 1.0 if placed is None else placed),), True, bid, lambda amount, win: None, Money(0.045, 1, None))


def _best(b: Bidding) -> Offer:
    assert b.best is not None
    return b.best


def _selftest_joint() -> None:
    rng = random.Random(27)
    window = (5, 6, 7)
    covered = chained = 0
    for case in range(120):
        sizes = rng.choice([{"POR": 2, "DEF": 5, "MED": 5, "DEL": 3}, {"POR": 1, "DEF": 4, "MED": 4, "DEL": 2}, {"POR": 2, "DEF": 6, "MED": 4, "DEL": 4}])
        market = {"M%d" % i: rng.choice(list(sizes)) for i in range(7)}
        pos = {"%s%d" % (p, i): p for p, n in sizes.items() for i in range(n)} | market
        cells = {j: {k: float(rng.randint(0, 6)) if case % 2 else rng.uniform(0, 9) for k in pos} for j in window}
        squad = frozenset(k for k in pos if k not in market)
        buyer = valuation.Buyer(squad, window, pos, cells)
        pool = [_joint_case(k, buyer.gain(k), sorted(rng.sample([0.3, 0.5, 0.7, 0.9, 1.0], 3)), window, rng.choice([0.0, 0.0, 0.0, 1.0]))
                for k in sorted(market) if buyer.gain(k) > 0]
        if not pool:
            continue
        out = joint_chain(squad, pos, cells, pool, valuation.Memo())
        alone = {c.r.player: c for c in pool}
        assert set(out) == set(alone), "every candidate of the pool gets a Bidding"
        assert all(_best(out[k].bid).found.net <= _best(alone[k].bid).found.net + 1e-9 for k in out), "a net given other buys is never above the net alone"
        chain = sorted((k for k in out if _best(out[k].bid).found.net > FUNDED_FLOOR), key=lambda k: -_best(out[k].bid).found.net)
        nets = [_best(out[k].bid).found.net for k in chain]
        assert nets == sorted(nets, reverse=True), "marginal nets of the chain fall"
        again = joint_chain(squad, pos, cells, list(reversed(pool)), valuation.Memo())
        assert {k: (_best(b.bid).amount, _best(b.bid).found.net) for k, b in again.items()} == {k: (_best(b.bid).amount, _best(b.bid).found.net) for k, b in out.items()}, \
            "the chain does not depend on the order the pool is listed in"
        first = max(pool, key=lambda c: (_best(c.bid).found.net, c.r.player))
        solo = joint_chain(squad, pos, cells, [first], valuation.Memo())[first.r.player]
        assert abs(_best(solo.bid).found.net - _best(first.bid).found.net) < 1e-9, "a set of one is judged as it is alone"
        covered += len(set(out) - set(chain))
        chained += len(chain) > 1
        bought = {k: _best(out[k].bid).win for k in chain if alone[k].r.profit <= 0}
        if len(bought) == len(chain) and all(_best(out[k].bid).amount == _best(alone[k].bid).amount for k in chain):
            held: dict[str, float] = {}
            lost = 0.0
            for k in chain:
                lost += _best(alone[k].bid).found.net - _best(out[k].bid).found.net
                held[k] = bought[k]
            keys = sorted(bought)
            worth_of = 0.0
            for mask in range(1 << len(keys)):
                p, won = 1.0, set()
                for i, k in enumerate(keys):
                    p *= bought[k] if mask >> i & 1 else 1.0 - bought[k]
                    if mask >> i & 1:
                        won.add(k)
                worth_of += p * sum((eleven.points(squad | won, pos, cells[j]) or 0.0) - (eleven.points(squad, pos, cells[j]) or 0.0) for j in window)
            assert abs(lost - (sum(bought[k] * alone[k].r.gain for k in chain) - worth_of)) < 1e-6, \
                "the nets fall together by exactly what the set is worth less than the sum of its gains"
            by_key = {k: Held(k, _best(out[k].bid).amount, bought[k], _best(alone[k].bid).found.net, window, 1e7, alone[k].r.placed is not None, None) for k in chain}
            totals = [audit_cash(list(by_key.values()), lost_of(squad, pos, cells, by_key, cover)).j_with for cover in (lambda won: 0.0, lambda won: 7.0 * len(won))]
            assert abs(totals[0] - sum(_best(out[k].bid).found.net for k in chain)) < 1e-6, "no cover to buy, one window: the marginals of the chain sum to J* of the set"
            assert abs(totals[0] - totals[1]) < 1e-6, "a cover that is additive in the bids costs the set nothing more than each costs alone: J* unchanged"
    assert covered > 0 and chained > 10, "overlap and a chain of more than one were exercised"
    pos = {"POR0": "POR", "POR1": "POR", "POR2": "POR", **{"%s%d" % (p, i): p for p, n in {"DEF": 4, "MED": 4, "DEL": 2}.items() for i in range(n)}}
    cells = {j: {k: 5.0 for k in pos} | {"POR0": 1.0, "POR1": 7.0, "POR2": 6.5} for j in window}
    squad = frozenset(k for k in pos if k not in ("POR1", "POR2"))
    two = [_joint_case("POR1", 18.0, [1.0], window), _joint_case("POR2", 16.5, [1.0], window)]
    out = joint_chain(squad, pos, cells, two, valuation.Memo())
    assert _best(out["POR1"].bid).found.net > FUNDED_FLOOR, "the better keeper is bought"
    assert not _best(out["POR2"].bid).found.net > FUNDED_FLOOR and _best(out["POR2"].bid).found.net < _best(two[1].bid).found.net - 5.0, \
        "the keeper who takes the same place is covered, his net far below the net alone"
    keepers = frozenset(k for k in pos if k not in ("POR1", "POR2", "POR3"))
    pos3 = pos | {"POR3": "POR"}
    cells3 = {j: row | {"POR3": 7.0} for j, row in cells.items()}
    twin = [_joint_case("POR1", 18.0, [1.0], window, placed=1.0), _joint_case("POR3", 18.0, [1.0], window, placed=1.0)]
    out = joint_chain(keepers, pos3, cells3, twin, valuation.Memo())
    nets = sorted(_best(out[k].bid).found.net for k in out)
    assert nets[1] > FUNDED_FLOOR and nets[0] <= 0, "two identical placed keepers: one is kept, the other nets nothing given it"
    assert sorted(stand(out[k].bid, _best(out[k].bid).found, 1e7).move for k in out) == ["hold", "withdraw"], "and exactly one is advised to hold"
    for order in (twin, twin[::-1]):
        again = joint_chain(keepers, pos3, cells3, order, valuation.Memo())
        assert {k: _best(b.bid).found.net for k, b in again.items()} == {k: _best(b.bid).found.net for k, b in out.items()}, "placed bids: the order listed does not matter"
    worse = _joint_case("POR2", 16.5, [0.5], window, placed=0.5)
    better = _joint_case("POR1", 18.0, [1.0], window)
    out = joint_chain(squad, pos, cells, [worse, better], valuation.Memo())
    assert _best(out["POR1"].bid).found.net == _best(better.bid).found.net and out["POR1"].loss == 0.0, "a worse placed bid does not cover a better advised line"
    assert _best(out["POR2"].bid).found.net < _best(worse.bid).found.net - 4.0, "the worse placed bid is judged given the better one"
    both = _joint_case("POR1", 18.0, [1.0], window, placed=1.0)
    out = joint_chain(squad, pos, cells, [worse, both], valuation.Memo())
    assert out["POR1"].loss == 0.0 and out["POR2"].loss > 0.0, "the better of two placed bids is judged alone"
    out = joint_chain(squad, pos, cells, [_joint_case("POR1", 18.0, [1.0], window), _joint_case("POR2", 16.5, [1.0], window)], valuation.Memo())
    assert out["POR2"].by == "POR1" and out["POR1"].by is None, "a covered candidate names the buy that covers it"


def _selftest_placed_covered() -> None:
    shape = {"POR": 1, "DEF": 4, "MED": 4, "DEL": 2}
    squad = {"%s%d" % (p, i): p for p, n in shape.items() for i in range(n)}
    market = {"POR10": "POR", "POR11": "POR", "POR12": "POR", "DEF10": "DEF"}
    names = {k: k for k in squad | market}
    base = _inp_of(squad, market)
    top = {"POR10": 12.0, "POR11": 12.0, "POR12": 11.0, "POR0": 1.0}
    inp = base._replace(cells=[decision.Cell(c.player, c.jornada, top.get(c.player, 3.0)) for c in base.cells],
                        curves=[decision.CurvePoint(k, r, 0.5 if r < 1.0 else 1.0) for k in market for r in (0.9, 1.0, 1.02, 1.05, 1.1, 1.2)],
                        bids=[decision.Bid("POR10", hurdle.cleared(10e6)), decision.Bid("POR11", hurdle.cleared(10e6))])
    pos, cells = decision.cells_of(inp)
    club = Club(frozenset(squad), pos, {k: 4e6 for k in squad}, {}, 5e7, 1e8)
    buyer = valuation.Buyer(frozenset(squad), decision.window_of({}, cells, None), pos, cells)
    got = [_row(k, market[k], buyer.gain(k), placed=hurdle.cleared(10e6) if k in ("POR10", "POR11") else None, replaces="POR0", window=decision.window_of({}, cells, None),
                n=hurdle.remaining(1, max(cells)), held=1) for k in sorted(market)]
    bought = buy_lines(inp, names, club, got, 0.0, 0.045, 1)
    shown = {b["key"]: b for b in bought.lines}
    moves = sorted(shown[k]["move"] for k in ("POR10", "POR11"))
    assert moves == ["hold", "withdraw"], "two identical placed keepers: one is kept, the other withdrawn"
    out = next(shown[k] for k in ("POR10", "POR11") if shown[k]["move"] == "withdraw")
    assert out["net"] < out["net_alone"] and "withdraw" in out["why"], "the withdrawn one says so in words"
    assert any(f[0] == "net if bought alone" for f in out["facts"]), "and shows the net it would have alone"
    assert all(x["key"] != "POR12" for x in bought.plans), "a keeper covered by the two placed is no funded plan"
    covered = [x for x in bought.left if x["key"] == "POR12"]
    assert covered and covered[0]["reason"] == "covered" and "covered by POR1" in covered[0]["why"], "and is rejected as covered, naming who covers it"


def _selftest_cash_cover() -> None:
    shape = {"POR": 2, "DEF": 5, "MED": 5, "DEL": 3}
    squad = {"%s%d" % (p, i): p for p, n in shape.items() for i in range(n)}
    bench = {"BE%d" % i: "MED" for i in range(3)}
    inp = _inp_of(squad | bench)
    pos, cells = decision.cells_of(inp)
    cells = {j: {k: (0.0 if k in bench else v) for k, v in row.items()} for j, row in cells.items()}
    window = decision.window_of({}, cells, None)
    rounds = Rounds(cells, window, window)
    first: list[float] = []
    for scale in (1.0, 3.0):
        club = Club(frozenset(squad), pos, {k: 4e6 * scale for k in squad}, {}, 1e6 * scale, 1e8 * scale)
        costs = [cover_cost(won_club(club, {k: (9e6 * scale, 1e6 * scale) for k in keys}), rounds, 0.0) for keys in ((), ("BE0",), ("BE0", "BE1"), tuple(bench))]
        assert costs == sorted(costs) and costs[-1] > costs[0], "a bid that adds no points: the cover of more of them costs the eleven no less"
        if scale == 1.0:
            first = costs
        else:
            assert all(abs(a - b) < 1e-9 for a, b in zip(first, costs)), "the cover cost is the same in other units of money (no exchange rate)"
    rich = Club(frozenset(squad), pos, {k: 4e6 for k in squad}, {}, 1e9, 1e8)
    assert won_club(rich, {k: (9e6, 1e6) for k in bench}).lock_cash() >= 0 and cover_cost(won_club(rich, {k: (9e6, 1e6) for k in bench}), rounds, 0.0) == 0.0, "cash at the lock is 0 or more: no cover"
    assert won_club(rich, {}) == rich._replace(pending=(0, 0.0)), "a club that has won nothing is the club"
    short = Club(frozenset(squad), pos, {k: 4e6 for k in squad}, {}, -12e6, 1e8)
    price = prices(short, False)
    exact = cover(Side(short.squad, pos, cells, window), frozenset(), short.squad, price, 12e6)
    assert exact is not None
    for steps in (0, 1, 5, 40, 100000):
        limited = cover(Side(short.squad, pos, cells, window), frozenset(), short.squad, price, 12e6, budget=steps)
        assert limited is not None and limited.cost >= exact.cost - 1e-9, "a cover that exists is never lost to the budget, and the budget never beats the exact one"
        assert limited == cover(Side(short.squad, pos, cells, window), frozenset(), short.squad, price, 12e6, budget=steps), "the same answer every time"
        proper = cover(Side(short.squad, pos, cells, window), frozenset(), short.squad, price, 12e6, None, True, steps)
        assert proper is not None and cover_cost(short, rounds, 0.0, steps) == proper.cost, \
            "every sale made (reliability 1): the cover cost is the proper cover's points, number for number"
        assert cover_cost(short, rounds, 0.0, steps) >= cover_cost(short, rounds, 0.0) - 1e-9 and cover_cost(short, rounds, 0.0, steps) < Side(short.squad, pos, cells, window).lapse(frozenset()) + 1e-9
    assert cover(Side(short.squad, pos, cells, window), frozenset(), short.squad, price, 12e6, budget=100000) == exact, "a budget the search does not need changes nothing"
    broke = Club(frozenset(squad), pos, {k: 4e6 for k in squad}, {}, -1e12, 1e8)
    assert cover_cost(broke, rounds, 0.0, 0) == Side(broke.squad, pos, cells, window).lapse(frozenset()), "no sale covers it, proven: the points of the jornada the lock voids"


def _selftest_cash_audit_board() -> None:
    shape = {"POR": 2, "DEF": 5, "MED": 5, "DEL": 3}
    squad = {"%s%d" % (p, i): p for p, n in shape.items() for i in range(n)}
    market = {"MA%d" % i: ("MED", "DEF", "DEL", "MED", "DEF")[i] for i in range(5)}
    names = {k: k for k in squad | market}
    set_now(snapshot_stamp("2026-11-20T0900Z"))
    taken = whole = 0
    try:
        for seed in range(6):
            rng = random.Random(seed)
            base = _inp_of(squad, market)
            level = {k: rng.uniform(2.0, 9.0) for k in squad} | {k: rng.uniform(7.0, 11.0) for k in market}
            inp = base._replace(cells=[decision.Cell(k, j, level[k]) for k in level for j in range(1, 11)],
                                locks=[decision.Lock(1, "2026-11-23T1900Z"), decision.Lock(2, "2026-11-30T1900Z")],
                                curves=[decision.CurvePoint(k, r, 0.9 if r < 1.0 else 1.0) for k in market for r in (0.9, 1.0, 1.05, 1.1, 1.2)])
            pos, cells = decision.cells_of(inp)
            window, close = decision.window_of(decision.lock_times(inp), cells, None), "2026-11-21T2124Z"
            buyer = valuation.Buyer(frozenset(squad), window, pos, cells)
            got = [_row(k, market[k], buyer.gain(k), close_at=close, replaces="MED0", window=decision.window_of(decision.lock_times(inp), cells, close), n=hurdle.remaining(1, max(cells)), held=1)
                   for k in sorted(market)]
            for cash in (1e9, 3e7, 8e6):
                club = Club(frozenset(squad), pos, {k: 4e6 for k in squad}, {}, cash, 1e8)
                after = buy_lines(inp, names, club, got, 0.0, 0.045, 5)
                before = buy_lines(inp, names, club, got, 0.0, 0.045, 5, audited=False)
                cashed = {x["key"] for x in after.left if x["reason"] == "cash_set"}
                assert {x.key: x.close for x in after.ladders} == {r.player: r.close_at for r in got}, "a ladder carries the close of the auction it is for"
                assert {b["key"] for b in after.lines} <= {b["key"] for b in before.lines}, "the audited set is a subset of the chain's"
                assert not cashed & {b["key"] for b in after.lines} and all("joint net" in x["why"] for x in after.left if x["reason"] == "cash_set"), "what the audit takes out is rejected as cash_set, with its why"
                assert {b["key"] for b in before.lines} - {b["key"] for b in after.lines} <= cashed, "a line is lost only to the audit"
                assert sorted([p["key"] for p in after.plans] + [x["key"] for x in after.left]) == sorted([p["key"] for p in before.plans] + [x["key"] for x in before.left]), "every candidate is still a funded plan or rejected, once"
                if cash == 1e9:
                    assert after == before, "cash for all of them: the decisions are the unaudited ones, byte for byte"
                    whole += 1
                taken += len(cashed)
    finally:
        set_now(None)
    assert whole and taken, "a set with cash for all is left whole, and one without loses a bid to the cash audit"


def _selftest_why_not() -> None:
    import itertools
    funded = {"feasible": True, "margin": 9e6, "lock_margin": 3e6}
    line = {"key": "k", "done": False, "amount": 5e6, "win": 0.9, "funding": funded}
    assert why_not_placed({**line, "done": True}, Room(0.0, 0, frozenset({"k"}))) is None, "a bid placed has no reason"
    # every shape of the four conditions: one reason of the closed set, the first by the documented order
    for short, owned, big, full, low in itertools.product((False, True), (False, True), (False, True), (False, True), (False, True)):
        room = Room(1e6 if big else 9e6, 0 if full else 3, frozenset({"k"}) if owned else frozenset())
        got = why_not_placed({**line, "win": 0.1 if low else 0.9, "funding": {**funded, "lock_margin": -1e6 if short else 3e6}}, room)
        want = [r for r, on in zip(WHY_NOT, (big, full, short or owned, low, True)) if on][0]
        assert got in WHY_NOT and got == want, "exactly one reason from the closed set: the first that binds, %s" % (got,)
    room = Room(9e6, 3, frozenset())
    assert why_not_placed({**line, "win": None}, room) == "win_chance", "no chance known is not placeable"
    assert why_not_placed({**line, "amount": 9e6}, room) == "person", "a bid at the limit is within it"
    assert why_not_placed({**line, "funding": {"feasible": False, "short": 1e6}}, room) == "cash", "a plan no sale funds is cash"
    assert why_not_placed(line, room) == "person", "cash below 0 at the cut is not a reason: the funded plan carries the lock (rule: cash 0 or more at the lock)"


def _selftest_items() -> None:
    funded = {"feasible": True, "margin": 9e6, "lock_margin": 3e6, "tonight": [], "if_won": [], "if_lost": []}
    base = {"what": "buy", "name": "N", "pos": "MED", "key": "k", "done": False, "move": "bid", "amount": 5e6, "to": None, "win": 0.9, "advised": 5e6, "advised_win": 0.9,
            "to_win": None, "net": 2.0, "advised_net": 2.5, "gain": 3.0, "walk_away": 8e6, "why_not_placed": "person", "closes": "2026-12-05T21:24Z", "funding": funded,
            "line": "buy N at 5.0 million", "why": None, "act": []}
    placed = {**base, "key": "p", "done": True, "move": "raise", "amount": 4e6, "to": 5e6, "win": 0.4, "to_win": 0.9, "why_not_placed": None,
              "why": "raise it", "line": None, "act": [{"player": "1", "market": "2", "bid": "3", "pos": "MED", "value": None, "player_team": None}]}
    sells = {**funded, "tonight": [{"name": "S", "offer": 4e6, "ratio": 1.0}], "if_won": ["T"]}
    lines = [base, placed, {**base, "key": "a", "why_not_placed": "cash"}, {**base, "key": "b", "why_not_placed": "bid_limit"},
             {**placed, "key": "h", "move": "hold", "to": None, "to_win": None}, {**placed, "key": "w", "move": "withdraw", "to": None, "to_win": None},
             {**placed, "key": "l", "move": "lower", "to": 3e6, "amount": 4e6}, {**base, "key": "f", "funding": sells, "closes": "2026-12-05T20:00Z"}]
    items = bid_items(lines, "2026-12-11T20:00Z")
    assert [i["key"] for i in items] == ["f", "k", "p"], "one item per open listing the owner can act on: a bid to place or a raise, by close then net; refused, held, lowered or withdrawn lines have none"
    for i in items:
        b = next(x for x in lines if x["key"] == i["key"])
        assert i["what"] == ("raise" if b["done"] else "bid") and i["until"] == b["closes"] and i["accepts"] == [] and i["done"] is False
        assert i["amount"] == (b["to"] if b["done"] else b["amount"]) and (not b["done"] or i["amount"] > b["amount"]), "X is the line's own bid or its `to`, raise-only on a pending bid"
        assert i["amount"] <= b["walk_away"] and i["act"] == b["act"] and i["win"] == (b["to_win"] if b["done"] else b["win"])
    assert "before the lock (" in items[0]["why"], "a bid the sales fund says they are to be made before the lock"
    assert "before the lock" not in items[1]["why"], "a bid cash carries has no sale to wait for"
    assert bid_items(lines[::-1], "2026-12-11T20:00Z") == items, "the order of the lines does not matter"


def _selftest() -> None:
    _selftest_items()
    _selftest_joint()
    _selftest_placed_covered()
    _selftest_cash_cover()
    _selftest_cash_audit_board()
    _selftest_why_not()
    _selftest_cover()
    _selftest_cover_roles()
    _selftest_not_listed()
    _selftest_params()
    _selftest_sells()
    _selftest_settle()
    _selftest_your_call()
    _selftest_replacements()
    _selftest_swaps()
    _selftest_publish()
    _selftest_shadow_base()
    _selftest_shadow_feed()
    _selftest_cash_loss()
    _selftest_one_meaning()
    _selftest_world()
    _selftest_offer_exists()
    _selftest_offer_model()
    assert stamped("2026-10-30T1809Z") == "2026-10-30T18:09Z"
    told = sources([Health("b", "2026-11-01T0900Z", 5, 10.0, 2.5, 1.0, "ok", "2026-11-01T0900Z"),
                    Health("a", "2026-10-31T0900Z", 5, 10.0, 26.0, 1.0, "stale", "2026-10-31T0900Z")])
    assert told == [{"src": "a", "at": "2026-10-31T09:00Z", "hours": 26.0, "status": "stale"},
                    {"src": "b", "at": "2026-11-01T09:00Z", "hours": 2.5, "status": "ok"}], "the sources block: by source, hours since the newest"
    buys: list[Doc] = [{"name": "Raphinha", "funding": {"tonight": [{"name": "Pepelu"}, {"name": "Alonso"}]}},
                       {"name": "Gueye", "funding": None}, {"name": "Nobody", "funding": {"feasible": False}}]
    sells: list[Doc] = [{"name": "Pepelu"}, {"name": "Ryan"}]
    funds(buys, sells)
    assert [s["for"] for s in sells] == [["Raphinha"], []], "an offer is taken tonight when a funded buy sells him tonight"
    money = decision.Money(0.0, 0.0, 0.0, 0, 0)
    assert standing(decision.Inputs(money), "p", 10.0, None).later == rules.SALE_ESTIMATE * 10.0, "no price row: the estimate"
    priced = decision.Inputs(money, prices=[decision.Price("p", 1, 10.5, 10.0), decision.Price("p", 3, 11.0, 10.0)])
    assert abs(standing(priced, "p", 10.0, None).later - rules.SALE_ESTIMATE * 10.0 * (1 + hurdle.TREND_CAP)) < 1e-9, "the price row furthest ahead, held within the cap"
    rng = random.Random(14)
    dist = offers.OfferModel(tuple(sorted(rng.uniform(0.9, 1.1) for _ in range(40))), offers.prior_model().exists)
    for _ in range(300):
        value, rate, n = rng.uniform(1e6, 4e7), rng.choice([0.02, 0.045]), rng.choice([1, 9, 26])
        rows = [decision.Price("p", h, value * (1 + rng.uniform(-0.1, 0.1) * rng.choice([0, 1])), value) for h in rng.sample(range(1, 12), rng.randint(0, 5))]
        s = standing(decision.Inputs(money, prices=rows), "p", value, None)
        e = s.exit
        f = hurdle.foreseen(e)
        assert abs(s.later / hurdle.draw(value) - 1 - f.rise) < 1e-9 and abs(hurdle.drift(e) * f.nights - f.rise) < 1e-12 and abs(e.rise) <= hurdle.TREND_CAP + 1e-12 \
            and (f.rise == hurdle.expected_fall(e) if hurdle.expected_fall(e) < 0 else f == e), \
            "the buy side's later price, the waiting cost and the sale reserve read one rise over one horizon: the expected fall of a faller, else the capped rise"
        points = rng.uniform(0, 20)
        assert worth.waiting_reserve(s, dist, 3) >= s.later
        flat = standing(decision.Inputs(money, prices=[decision.Price("p", h, value, value) for h in range(1, 6)]), "p", value, None)
        assert flat.exit == hurdle.Exit(value, 5, 0.0) and flat.later == hurdle.draw(value) and hurdle.drift(flat.exit) == 0.0, "no rise: today's draw"
        assert hurdle.reserve(hurdle.stake(points, n, rate, flat.exit)) == max(points * 1e6 / (n * rate) , hurdle.draw(value)), "no rise: no drift in the reserve"
    asked = [{"key": "p", "offer": 2.0, "ratio": 1.1, "offer_percentile": 0.8, "offers_seen": 5, "trend": None, "for": ["A", "B"],
              "verdict": "sell", "reserve": 1.5, "feasible": True, "delta": {"points": 0.0, "window": {"lock": 0.0, "next4": 0.0, "season": 0.0}, "gap": []},
              "facts": [["value", 1.8, "money"], ["offer", 2.0, "money"]]},
             {"key": "p", "offer": 2.0, "ratio": None, "offer_percentile": None, "offers_seen": 0, "trend": 0.5, "for": [],
              "verdict": "hold", "reserve": 9.0, "feasible": True, "delta": {"points": -3.0, "window": {"lock": -0.5, "next4": -1.0, "season": -3.0}, "gap": []},
              "facts": [["value", 0.0, "money"]]},
             {"key": "q", "offer": 3.0, "ratio": 1.0, "offer_percentile": 0.5, "offers_seen": 5, "trend": 1.0, "for": [],
              "verdict": "needs_replacement", "reserve": None, "feasible": False, "delta": {"points": None, "window": {"lock": None, "next4": None, "season": None}, "gap": [3, 4]},
              "facts": [["value", 3.0, "money"]]}]
    held = [decision.Held("p", "t1", None, 1.8), decision.Held("q", "t2", None, 3.0), decision.Held("r", "t3", None, 1.0)]
    pending = [current.Offer("20", "t1", "pending", 2.0, "c20", "", ""), current.Offer("10", "t1", "pending", 2.0, "c10", "", ""),
                current.Offer("30", "t2", "pending", 3.0, "c30", "", ""), current.Offer("40", "t3", "declined", 9.0, "c40", "", ""),
                current.Offer("50", "tx", "pending", 9.0, "c50", "", ""), current.Offer("60", "t3", "pending", None, "c60", "", "")]
    stood = stood_offers(held, pending)
    assert sorted(x.offer_id for x in stood) == ["10", "20", "30"], "pending, with money, on a player held"
    made = offer_rows("cut", asked, stood)
    assert [(m["player"], m["offer_id"], m["created_at"]) for m in made] == [("p", "10", "c10"), ("p", "20", "c20"), ("q", "30", "c30")]
    assert [m["offer_id"] for m in offer_rows("cut", asked, stood[::-1])] == ["10", "20", "30"], "the order of the standing offers does not matter"
    assert [(m["value"], m["funds"], m["delta_next4"], m["delta_season"], m["fields"], m["gap"]) for m in made] == [
        (1.8, "A;B", 0.0, 0.0, True, ""), (0.0, "", -1.0, -3.0, True, ""), (3.0, "", None, None, False, "3;4")]
    assert [(m["verdict"], m["reserve"]) for m in made] == [("sell", 1.5), ("hold", 9.0), ("needs_replacement", None)], "the verdict and reserve as the row states them"
    assert all(set(m) == set(rec.DecOffer._fields) for m in made), "a field for each field of the kind, no more"
    assert advice((("c", "b", 2.0), ("d", "c", 1.0), ("e", "x", 0.5)), {"d": "D"}) == [
        {"in": "D", "out": "b", "gain": 3.0}, {"in": "e", "out": "x", "gain": 0.5}], "a player swapped in and then out is one swap"
    curve: Curve = ((1.0, 0.2), (1.1, 0.6), (1.3, 1.0))
    asking = 10e6
    stub = Approach(True, 0.0, frozenset(), frozenset(), frozenset(), frozenset(), 0.0, 1e12, 1e12, 1e12, 0.0, 0.0, 0.0, 0.0, 0.0)

    def fund(amount: float, win: float) -> Approach:
        return stub._replace(net=win * (6.0 - (amount - asking) / 1e6 * 1.5) - 1.0)
    found = bidding(curve, asking, fund, 0.0)
    assert found.best is not None
    advised = found.best.amount
    for placed in (None, 10e6, 10.5e6, 11e6, 12e6, 13e6):
        row = _row("p", gain=1.0, asking=asking, placed=placed)
        blind = stance_of(row, None, True, Bidding((), None, None), None, None, fund)
        assert (blind.advised, blind.advised_win, blind.found) == (None, None, None), "no curve: nothing advised, nothing funded"
        assert (blind.amount, blind.win) == (placed, None) and blind.move == ("pass" if placed is None else "hold")
        at = stance_of(row, curve, True, found, advised, found.best.win, fund)
        none = stance_of(row, curve, True, Bidding((), None, None), None, None, fund)
        assert (at.advised, at.advised_win) == (advised, found.best.win), "the advised bid is said"
        if placed is None:
            assert none.move == "pass" and none.to is None and at.found == found.best.found
            assert (at.amount, at.win, at.move) == (advised, found.best.win, "bid"), "no bid placed: the advised one"
            continue
        here = fund(placed, chance(curve, placed / asking))
        want = stand(found, here, placed)
        assert (at.amount, at.win, at.move, at.to) == (placed, chance(curve, placed / asking), want.move, want.to), "a bid placed is judged by its funded net against the best's"
        assert at.found == here and none.move == "withdraw", "funded at the placed amount; no bid has a net: withdraw"
        assert stance_of(row, curve, False, Bidding((), None, None), None, None, fund).move == "hold", "not evaluated: held"
        assert (at.to is None) == (at.move in ("hold", "withdraw"))
        assert (here.net > 0) or at.move in ("lower", "raise", "withdraw"), "a bid placed with no net above 0 is moved to the best or withdrawn"
        (line,) = target_lines({}, [row._replace(bid=advised, win=found.best.win, replaces="x")])
        assert line["placed"] == placed, "a target with your bid on him says it beside the advised one"
    cuts = 0
    for left in (0.0, 0.2e6, 1e6, 1e12):
        for placed in (10e6, 10.5e6, 11e6, 12e6):
            def tight(amount: float, win: float, left: float = left) -> Approach:
                return fund(amount, win)._replace(margin=left, lock_margin=left)
            at = stance_of(_row("p", asking=asking, placed=placed), curve, True, found, advised, found.best.win, tight)
            assert (at.advised, at.advised_win) == (advised, found.best.win), "advice is a fact of the listing: a bid placed, cut back by the cash or not, does not move it"
            assert at.to_win == (None if at.to is None else chance(curve, at.to / asking)), "the chance at `to` is its own fact"
            assert at.move != "raise" or at.to is not None and at.to - placed <= left + 1e-6, "a raise never spends more than the cash at the lock has left"
            if at.cut is not None:
                cuts += 1
                assert at.cut == advised and (at.to_win is None) == (at.to is None) and (at.to is None or at.to_win == chance(curve, at.to / asking)), \
                    "a cut raise says where the move leaves the bid and its chance"
                why = stance_why(at, None, None, 1.0, None, found.best) or ""
                assert "does not cover" in why and (("Keep it" in why) == (at.move == "hold")), "and says so in words"
    assert cuts > 0, "a raise the cash does not cover was exercised"
    _selftest_chain_room()
    _selftest_alerts()
    _selftest_overlap()
    _selftest_placed()
    _selftest_worked_case()
    print("board self-test OK")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
        raise SystemExit(0)
    main()
