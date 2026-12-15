"""What a unit of variance of the lead is worth in points, and how often that price would change what the board advises (#166 U1, grading: an
on-demand report, `python src/winprice.py CUT...` prints one line per cut and a total; it reads the store and the parse cache, writes nothing, takes
no lock and is no run stage; nothing in decision reads it. Run it on a scratch copy under tools/locked-run).

The price. The title chance of a coach is W; a move that adds mean d and a random part with variance V changes it by lambda_win x (d + theta x V)
to second order (#166 section 1), theta = -f'(0) / (2 f(0)) in points of mean per unit of variance of the lead G. The stored Gaussian value is
theta_G = -lead_mean / (2 lead_sd^2) (odds.Price measured by the title odds stage as params, component odds); the kernel theta of the same
draws is the audit of it. The premium of buying `bought` for `sold` is theta x (V(bought) - V(sold)), V the season variance of a player's own error
(the persistent error held over every round and the points noise of each round, every sd times the noise scale). It is an estimate that overcounts:
it ignores whether the player is fielded, the round shocks and the overlap with the leader. It does not depend on the noise scale (theta_G falls
with lead_sd^2 as V grows with the scale^2).

The advised set is the opportunities the board put a bid on (bid not None); the candidates of every kind are reported beside it, labelled as such.

Named rules, each tested:
  theta_is_minus_lead_over_twice_variance: theta_of is -lead_mean / (2 lead_sd^2) of the stored terms, and 0 when the coach has no stored price or
    its kernel theta_se exceeds THETA_SE_MAX (too few draws near a tie: the price is not known). THETA_SE_MAX is provisional: one stated constant,
    0.001, five times the theta_se of the leader's price (about 0.0002 at 20,000 draws), not derived; a theta_se equal to it still counts.
  premium_is_theta_times_the_variance_gained: premium_gap is theta x (V(bought) - V(sold)); 0 at theta 0 and when the two have the same rounds;
    minus itself when the two exchange places; the same when the noise scale and the lead's sd are both multiplied by any k; only the rounds from the
    opportunity's from_j count.
  a_flip_is_a_verdict_or_a_top_pick_that_changes: a candidate is an opportunity with a value above 0 (its net when the board stated one, else its
    gain); it is dropped when value + premium is 0 or less; the top is flipped when the greatest value + premium is another player's than the greatest
    value; nothing flips at theta 0, and the counts do not depend on the order of the rows.
  the_bound_is_in_points_and_points_of_title_chance: the premiums of the candidates are summarised by their largest and 95th percentile magnitude, in
    points and in percentage points of title chance (x lambda_win)."""
from __future__ import annotations

import sys
from collections import defaultdict
from collections.abc import Iterable, Sequence
from typing import NamedTuple

import numpy as np

import odds
from ffcore import league, loader, state, store
from ffcore.parse import snapshot_stamp
from ffcore.records import DecOpportunity, Param
from ffcore.store import RunRecords

__all__ = ["Terms", "Stored", "Premium", "Flips", "Bound", "Report", "terms_in", "theta_of", "kernel_gap", "season_variance", "premium_gap", "priced", "advised_of", "flips",
           "flips_of", "bound_of", "line", "total_line", "report"]

THETA_SE_MAX = 0.001
WALK_RUNS = 12
NEEDED = ("lambda_win", "theta", "theta_se", "lead_mean", "lead_sd")


class Terms(NamedTuple):
    """The stored price of one coach at a cut (odds.Price as params): lam title chance per point, kernel theta and its se, the lead's mean and sd."""
    lam: float
    theta: float
    theta_se: float
    lead_mean: float
    lead_sd: float


class Stored(NamedTuple):
    """Terms and the `as_of` of the run that stored them."""
    terms: Terms
    as_of: str


class Premium(NamedTuple):
    """An opportunity with its `value` in points (its net when stated, else its gain) and the `premium` of its variance at theta."""
    opportunity: DecOpportunity
    value: float
    premium: float


class Flips(NamedTuple):
    """Of a group of opportunities: its `candidates` (value above 0), how many `dropped` (value + premium 0 or less) and whether the `top` pick
    changes."""
    candidates: int
    dropped: int
    top: bool


class Bound(NamedTuple):
    """The magnitude of the premiums of the candidates: their `largest` and 95th percentile, in points and in points of title chance (pp), and the
    median value of the candidates."""
    largest: float
    p95: float
    largest_pp: float
    p95_pp: float
    median_value: float


class Report(NamedTuple):
    """One cut: the `theta` used, the kernel's `theta_se`, `kernel_z` (kernel_gap) and whether it was `walked` back from an earlier run's price; the
    advised set's Flips, Bound and the decisions (player, replaced) it has and `dropped`; and the Flips by kind and the Bound of all candidates."""
    cut: str
    theta: float
    theta_se: float
    kernel_z: float
    walked: bool
    advised: Flips
    advised_bound: Bound | None
    decisions: frozenset[tuple[str, str | None]]
    dropped: frozenset[tuple[str, str | None]]
    kinds: dict[str, Flips]
    bound: Bound | None


def terms_in(rows: Iterable[Param], coach: str) -> Terms | None:
    """The Terms of the coach among measured params rows of component odds (the newest run's when several runs have them, a run that lacks any of
    NEEDED does not count); None with none."""
    by_run: dict[int, dict[str, float]] = defaultdict(dict)
    for p in rows:
        if p.component == "odds" and p.kind == "measured" and p.term.endswith(":" + coach) and p.term.rpartition(":")[0] in NEEDED:
            by_run[p.run_id][p.term.rpartition(":")[0]] = p.value
    full = [r for r, got in by_run.items() if all(k in got for k in NEEDED)]
    if not full:
        return None
    got = by_run[max(full)]
    return Terms(got["lambda_win"], got["theta"], got["theta_se"], got["lead_mean"], got["lead_sd"])


def theta_of(terms: Terms | None) -> float:
    """theta_G = -lead_mean / (2 lead_sd^2); 0 with no terms, no spread, or a kernel theta_se above THETA_SE_MAX."""
    if terms is None or terms.lead_sd <= 0.0 or not terms.theta_se <= THETA_SE_MAX:
        return 0.0
    return -terms.lead_mean / (2.0 * terms.lead_sd ** 2)


def kernel_gap(terms: Terms) -> float:
    """The kernel theta less theta_G in units of the kernel's standard error (inf when it has none): the audit of the Gaussian value."""
    return abs(terms.theta - theta_of(terms._replace(theta_se=0.0))) / terms.theta_se if terms.theta_se > 0 else float("inf")


def season_variance(noise: odds.Noise, e_by_round: Sequence[float]) -> float:
    """The variance of one player's own error over the rounds with e given: scale^2 x (sum over rounds of odds.variance + tau^2 x (sum of e)^2); never
    below 0."""
    e = np.maximum(np.asarray(e_by_round, dtype=np.float64), 0.0)
    return float(noise.scale ** 2 * (odds.variance(noise, e).sum() + noise.tau ** 2 * e.sum() ** 2))


def premium_gap(theta: float, noise: odds.Noise, bought: Sequence[float], sold: Sequence[float]) -> float:
    """theta x (season_variance of bought less that of sold), the points a unit of variance price gives a move."""
    return theta * (season_variance(noise, bought) - season_variance(noise, sold))


def priced(opportunities: Iterable[DecOpportunity], rounds: Sequence[odds.Round], noise: odds.Noise, theta: float) -> list[Premium]:
    """The Premium of each opportunity, the player it brings in against the one it replaces (none replaced: nothing sold), over the rounds from its
    from_j."""
    def series(player: str | None, from_j: int) -> list[float]:
        return [] if player is None else [r.e.get(player, 0.0) for r in rounds if r.jornada >= from_j]
    return [Premium(o, o.gain if o.net is None else o.net, premium_gap(theta, noise, series(o.player, o.from_j), series(o.replaces, o.from_j))) for o in opportunities]


def advised_of(rows: Iterable[Premium]) -> list[Premium]:
    """The rows the board put a bid on."""
    return [r for r in rows if r.opportunity.bid is not None]


def top_of(rows: Sequence[tuple[str, float]]) -> str | None:
    """The player of the greatest value (the least player id among equals); None with no rows."""
    return min(rows, key=lambda r: (-r[1], r[0]))[0] if rows else None


def is_dropped(r: Premium) -> bool:
    """Whether value + premium is 0 or less."""
    return r.value + r.premium <= 0


def flips(rows: Iterable[Premium]) -> Flips:
    """The Flips of the rows."""
    g = [r for r in rows if r.value > 0]
    return Flips(len(g), sum(1 for r in g if is_dropped(r)),
                 top_of([(r.opportunity.player, r.value) for r in g]) != top_of([(r.opportunity.player, r.value + r.premium) for r in g]))


def flips_of(rows: Iterable[Premium]) -> dict[str, Flips]:
    """The Flips of each kind (status) of opportunity among rows that has a candidate."""
    kinds: dict[str, list[Premium]] = defaultdict(list)
    for r in rows:
        kinds[r.opportunity.status].append(r)
    return {k: f for k, g in sorted(kinds.items()) if (f := flips(g)).candidates}


def bound_of(rows: Iterable[Premium], lam: float) -> Bound | None:
    """The Bound of the premiums of the candidates (value above 0) at the price lam per point; None with no candidate."""
    got = [r for r in rows if r.value > 0]
    if not got:
        return None
    mags = np.abs([r.premium for r in got])
    big, p95 = float(mags.max()), float(np.percentile(mags, 95))
    return Bound(big, p95, 100.0 * lam * big, 100.0 * lam * p95, float(np.median([r.value for r in got])))


def decision_of(r: Premium) -> tuple[str, str | None]:
    """The decision of a row: the player brought in and the one replaced."""
    return (r.opportunity.player, r.opportunity.replaces)


def made_report(at: str, stored: Stored | None, rows: Sequence[Premium]) -> Report:
    """The Report of the cut from the stored price and the priced opportunities (no price: theta 0 and no title chance per point)."""
    terms = None if stored is None else stored.terms
    lam = 0.0 if terms is None else terms.lam
    advised = [r for r in advised_of(rows) if r.value > 0]
    return Report(at, theta_of(terms), float("nan") if terms is None else terms.theta_se, float("nan") if terms is None else kernel_gap(terms),
                  stored is not None and stored.as_of != at, flips(advised), bound_of(advised, lam), frozenset(decision_of(r) for r in advised),
                  frozenset(decision_of(r) for r in advised if is_dropped(r)), flips_of(rows), bound_of(rows, lam))


def bound_text(b: Bound | None) -> str:
    """A Bound as words."""
    return "no candidate" if b is None else "p95 %.2f points (%.2f pp), largest %.2f points (%.2f pp), median value %.2f" % (b.p95, b.p95_pp, b.largest, b.largest_pp, b.median_value)


def line(r: Report) -> str:
    """The line of a cut: theta with the kernel's se and z (and the age of a walked-back price), the advised bids dropped over advised and their bound,
    then the same for all candidates by kind."""
    kinds = ", ".join("%s %d/%d dropped%s" % (k, f.dropped, f.candidates, ", top changes" if f.top else "") for k, f in r.kinds.items())
    return "win premium: cut %s theta %+.4f (kernel se %.4f, z %.1f%s); advised bids: %d/%d dropped%s, premium %s; all candidates: %s, premium %s" % (
        r.cut, r.theta, r.theta_se, r.kernel_z, ", WALKED BACK to an earlier run's price" if r.walked else "", r.advised.dropped, r.advised.candidates,
        ", top changes" if r.advised.top else "", bound_text(r.advised_bound), kinds or "none", bound_text(r.bound))


def total_line(reports: Iterable[Report]) -> str:
    """Over the cuts: the distinct decisions (player, replaced) advised and the distinct ones dropped at some cut, the cuts where the advised top
    changes and the cuts that used a walked-back price."""
    got = list(reports)
    return "win premium total: %d cuts, %d distinct advised decisions, %d dropped at some cut, advised top changes at %d cuts, %d cuts on a walked-back price" % (
        len(got), len(frozenset().union(*(r.decisions for r in got))), len(frozenset().union(*(r.dropped for r in got))), sum(r.advised.top for r in got),
        sum(r.walked for r in got))


def stored_terms(at: str, coach: str) -> Stored | None:
    """The Terms of the coach at the cut: the newest of the last WALK_RUNS runs as of the cut or before that stored a full price."""
    cutoff = snapshot_stamp(at)
    for r in sorted((r for r in store.runs() if (a := snapshot_stamp(r.as_of)) is not None and cutoff is not None and a <= cutoff), key=lambda r: r.run_id, reverse=True)[:WALK_RUNS]:
        if (found := terms_in(store.run_records(r.run_id, "params", b'"measured"'), coach)) is not None:
            return Stored(found, r.as_of)
    return None


def opportunities_at(at: str) -> list[DecOpportunity]:
    """The opportunity rows of the cut from the newest stored run that has any."""
    for r in sorted((r for r in store.runs() if r.as_of == at), key=lambda r: r.run_id, reverse=True):
        if found := [o for o in store.run_records(r.run_id, "dec_opportunity", b'"%s"' % at.encode()) if o.cut == at]:
            return found
    return []


def report(at: str, loaded: loader.Loaded, records: RunRecords, me: str) -> Report | None:
    """The Report of the cut `at` (the opportunities of its board priced at my stored theta, over odds.read's rounds and noise); None when the cut has
    no odds inputs or no opportunity."""
    got = odds.read(loaded, state.world_at(loaded.obs, at), records)
    opportunities = opportunities_at(at)
    if got is None or not opportunities:
        return None
    stored = stored_terms(at, me)
    return made_report(at, stored, priced(opportunities, got.inputs.rounds, got.inputs.noise, theta_of(None if stored is None else stored.terms)))


def _selftest() -> None:
    import random

    noise = odds.Noise(3.0, 0.05, 0.8, 0.15, 0.2, 0.2, 0.0, {})
    rng = random.Random(5)

    def series() -> list[float]:
        return [rng.uniform(0.0, 7.0) for _ in range(rng.randint(1, 20))]

    def param(run: int, term: str, value: float, kind: str = "measured") -> Param:
        return Param(run, "odds", term, value, kind, 20000)

    def stored(run: int, coach: str, mean: float, sd: float, se: float = 0.0002) -> list[Param]:
        return [param(run, "%s:%s" % (t, coach), v) for t, v in (("lambda_win", 0.002), ("theta", -mean / (2 * sd * sd)), ("theta_se", se), ("lead_mean", mean), ("lead_sd", sd))]

    for mean in (-150.0, -20.0, 0.0, 40.0, 120.0):
        t = terms_in(stored(3, "A", mean, 130.0), "A")
        assert t is not None and abs(theta_of(t) + mean / (2 * 130.0 ** 2)) < 1e-15 and (theta_of(t) > 0) == (mean < 0), "theta_is_minus_lead_over_twice_variance"
        assert kernel_gap(t) < 1e-6
    t = terms_in(stored(3, "A", -100.0, 130.0), "A")
    assert t is not None and theta_of(t._replace(theta_se=2 * THETA_SE_MAX)) == 0.0 and theta_of(None) == 0.0 and theta_of(t._replace(theta_se=float("nan"))) == 0.0
    assert kernel_gap(t._replace(theta=t.theta + 3 * t.theta_se)) > 2.9
    assert terms_in(stored(3, "A", -100.0, 130.0), "B") is None and terms_in(stored(3, "A", -1.0, 1.0)[:-1], "A") is None, "a coach or a term that was not stored has no terms"
    assert terms_in([*stored(3, "A", -100.0, 130.0), *stored(5, "A", -50.0, 130.0)], "A") == terms_in(stored(5, "A", -50.0, 130.0), "A"), "the newest run's terms"
    assert terms_in([param(3, "theta:A", 1.0, "fitted")], "A") is None

    for _ in range(50):
        a, b, theta = series(), series(), rng.uniform(-0.01, 0.01)
        assert season_variance(noise, a) >= 0.0 and season_variance(noise, []) == 0.0
        assert premium_gap(0.0, noise, a, b) == 0.0 and premium_gap(theta, noise, a, a) == 0.0, "premium_is_theta_times_the_variance_gained"
        assert abs(premium_gap(theta, noise, a, b) + premium_gap(theta, noise, b, a)) < 1e-9
        assert season_variance(noise, a + a) > 2 * season_variance(noise, a) > 0.0, "a_persistent_error_makes_two_rounds_of_one_player_more_than_twice_one"
        assert abs(season_variance(noise._replace(tau=0.0), a + a) - 2 * season_variance(noise._replace(tau=0.0), a)) < 1e-9
        more = [x + 1.0 for x in a]
        assert season_variance(noise, more) > season_variance(noise, a), "a_player_who_scores_more_has_more_variance"
        k, sd = rng.uniform(0.3, 3.0), rng.uniform(40.0, 200.0)
        mean = rng.uniform(-200.0, 100.0)
        scaled = noise._replace(scale=noise.scale * k)
        was = theta_of(Terms(0.002, 0.0, 0.0, mean, sd)) * (season_variance(noise, a) - season_variance(noise, b))
        now = theta_of(Terms(0.002, 0.0, 0.0, mean, sd * k)) * (season_variance(scaled, a) - season_variance(scaled, b))
        assert abs(was - now) < 1e-9 * (1 + abs(was)), "the_premium_does_not_depend_on_the_noise_scale"

    rounds = tuple(odds.Round(j, {"x": 3.0, "y": 2.0, "z": 0.5, "w": 6.0}, j, {}) for j in (5, 6, 7))

    def opp(player: str, replaces: str | None, status: str = "market", gain: float = 1.0, bid: float | None = 5e6, net: float | None = None, from_j: int = 5) -> DecOpportunity:
        return DecOpportunity("c", player, "MED", status, None, None, from_j, replaces, gain, None, None, None, bid, None, None, net)

    def row(player: str, value: float, premium: float, status: str = "market", bid: float | None = 5e6) -> Premium:
        return Premium(opp(player, "y", status, bid=bid), value, premium)

    assert flips([row("a", 1.0, -2.0)]).dropped == 1 and flips([row("a", 1.0, 2.0)]).dropped == 0, "a_flip_is_a_verdict_or_a_top_pick_that_changes: dropped_is_value_plus_premium"
    assert flips([row("a", 1.0, -1.0)]).dropped == 1 and flips([row("a", 1.0, -0.99)]).dropped == 0, "a_premium_that_takes_the_value_to_0_drops_it"
    assert flips([row("a", 5.0, -4.0), row("b", 3.0, 0.0)]).top and not flips([row("a", 5.0, 0.0), row("b", 3.0, -4.0)]).top, "the_top_is_by_value_plus_premium"
    assert not flips([row("a", 5.0, 4.0), row("b", 3.0, 0.0)]).top
    assert flips([row("a", 0.0, 3.0), row("b", 1e-9, 0.0)]).candidates == 1 and flips([row("a", 0.0, 3.0)]) == Flips(0, 0, False), "a_candidate_has_a_value_above_0"
    assert bound_of([row("a", 0.0, 9.0)], 0.002) is None and bound_of([row("a", 0.1, 9.0)], 0.002) is not None
    assert flips_of([row("a", 0.0, 0.0), row("b", 1.0, 0.0, status="rival")]).keys() == {"rival"}
    assert [r.opportunity.player for r in advised_of([row("a", 1.0, 0.0), row("b", 1.0, 0.0, bid=None)])] == ["a"], "advised_is_what_the_board_put_a_bid_on"

    early, late = (priced([opp("x", "z", from_j=j)], rounds, noise, 0.01)[0].premium for j in (5, 7))
    assert early > late > 0.0 and priced([opp("x", "z", from_j=8)], rounds, noise, 0.01)[0].premium == 0.0, "only_the_rounds_from_from_j_count"
    assert priced([opp("x", None)], rounds, noise, 0.01)[0].premium == premium_gap(0.01, noise, [3.0, 3.0, 3.0], []), "nothing_replaced_sells_nothing"
    assert priced([opp("x", "y", gain=2.0), opp("x", "y", gain=2.0, net=0.5)], rounds, noise, 0.0)[1].value == 0.5, "a_stated_net_is_the_value"

    mixed = [opp("x", "y", gain=4.0), opp("w", "z", status="rival", gain=6.0, bid=None), opp("y", "z", status="unlisted", gain=0.4, bid=None), opp("z", "y", gain=1.0, bid=None)]
    for theta in (0.0, -3.0, 3.0):
        got = priced(mixed, rounds, noise, theta)
        assert flips_of(priced(list(reversed(mixed)), rounds, noise, theta)) == flips_of(got), "the_counts_do_not_depend_on_the_order"
        assert theta != 0.0 or all(f.dropped == 0 and not f.top for f in flips_of(got).values()), "nothing_flips_at_theta_0"
    assert made_report("c", None, priced(mixed, rounds, noise, 0.0)).theta == 0.0
    ahead = made_report("c", Stored(Terms(0.002, 0.0, 0.0002, 50.0, 100.0), "c"), priced(mixed, rounds, noise, theta_of(Terms(0.002, 0.0, 0.0002, 50.0, 100.0))))
    assert ahead.advised.candidates == 1 and ahead.decisions == {("x", "y")} and not ahead.walked and ahead.theta < 0.0
    walked = made_report("c", Stored(Terms(0.002, 0.0, 0.0002, 50.0, 100.0), "b"), [])
    assert walked.walked and "WALKED BACK" in line(walked) and "no candidate" in line(walked) and "advised bids: 0/0" in line(walked)
    assert "2 cuts, 1 distinct advised decisions" in total_line([ahead, ahead._replace(cut="d")]) and "1 cuts on a walked-back" in total_line([walked, ahead])

    big = Terms(0.002, 0.0, THETA_SE_MAX, -100.0, 130.0)
    assert theta_of(big) > 0.0 and theta_of(big._replace(theta_se=THETA_SE_MAX * (1 - 1e-9))) > 0.0 and theta_of(big._replace(theta_se=THETA_SE_MAX * (1 + 1e-9))) == 0.0, \
        "theta_se_at_the_limit_counts_just_over_it_is_theta_0"
    bound = bound_of(priced([opp("x", "y", gain=4.0), opp("w", "z", gain=1.0)], rounds, noise, 0.004), 0.002)
    assert bound is not None and 0 < bound.p95 <= bound.largest and abs(bound.largest_pp - 0.2 * bound.largest) < 1e-12 and bound_of([], 0.002) is None


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
        print("winprice selftest OK")
    else:
        config = league.load_config()
        everything = loader.load(config)
        made = []
        for stamp_ in sys.argv[1:]:
            if (one := report(stamp_, everything, RunRecords.after_latest("winprice"), config.me)) is None:
                print("win premium: nothing measured at %s" % stamp_, flush=True)
            else:
                made.append(one)
                print(line(one), flush=True)
        print(total_line(made))
