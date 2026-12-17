"""Title odds: the chance each coach finishes the league first, from the board's own forecast (#164; method and backtest in the odds analysis of
2026-12-06, ~/.cache/odds/report.md). A model of the points every coach scores in every jornada still to play, drawn many times.

A coach's round is the eleven of his squad (eleven.build over the board's cells, V = eleven.total) plus noise: each player's points about e
(variance kappa x (a e + b e^2), a share rho of it common to the players of one club in the round, a persistent draw per player of relative
sd tau held over every round, a league-wide round shock nu that moves only a player with points still to come), a lineup effect per coach and, in a
round still to lock, with probability p0 the whole round is lost (cash below 0 at the lock). A round under way is frozen: the eleven built at its lock,
only the e of the fixtures still to play counts (its played part is in the known points) and its lineup effect is scaled by the share still to play (the
e still to play over the e the lock cells gave it, known points of an advanced match included). Squads of the rounds ahead are the squads as they stand,
drifting at each coach's own gain rate: + g x min(lag, DRIFT_CAP) a round, lag in jornadas past the last lock. A coach's cash is worth the board's own rate: each round still to lock adds
rate x cash / 1e6 to his points (a debt subtracts; money is held, so a lost round or a coach with no legal eleven does not lose it), so selling a player at his worth and holding the money leaves the expected final as it was. Every noise sd is multiplied by
Noise.scale. The title is the greatest total of known points and drawn points; a tie shares it.

The noise is fitted at every cut from the board's graded forecasts (the grade_cell records, with the points the players and the coaches then scored);
the judgments the store cannot measure are named constants, listed with their source in docs/notes/lfg.md ("Title odds"), as are the named rules
the tests of this module state.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple, cast

import numpy as np
import numpy.typing as npt

import decision
import eleven
import grading
from ffcore import current, forecast_facts, ledger, league, loader, lockcheck, parsed, season_facts, state, store
from ffcore import observations as ob
from ffcore.clock import cut
from ffcore.parse import snapshot_stamp, stamp
from ffcore.records import GRADE_CELL_DTYPE, GradeCell, Run, TitleOddsRow, grade_cell_array, grade_cell_rows
from ffcore.store import RunRecords
from ffcore.tidy import REPORTS

__all__ = ["Price", "price_of", "lead_draws", "Efficiency", "Noise", "Frozen", "Round", "Inputs", "CoachOdds", "Gap", "TitleOdds", "title_odds", "SEED", "NOISE_SCALE", "DRIFT_CAP",
           "CHECK_AHEAD", "MIN_NEAR", "CHUNK", "GAP_QUANTILES", "History", "At", "Held", "Pair", "Fit", "fit", "main", "health", "health_line", "document", "rows_of"]

NOISE_SCALE = 0.75
DRIFT_CAP = 6
DRIFT_LAG_MAX = 6
DRIFT_SHRINK = 0.5
EFF_PSEUDO_DF = 8
LAPSE_SMOOTH = (0.5, 50)
KAPPA_CAP = 1.5
E_FLOOR = 0.2
E_CORE = 1.5
MIN_CELLS = 4
MIN_JORNADAS = 4
CHECK_AHEAD = 4
MIN_NEAR = 30
CHUNK = 5000
RATE_TERM = "rate"
SEED = 164
GAP_QUANTILES = (0.05, 0.25, 0.5, 0.75, 0.95)

Floats = npt.NDArray[np.float64]


class Efficiency(NamedTuple):
    """What a coach's real lineup choice adds to the best eleven by e at the lock: mean and sd of the points."""
    mean: float
    sd: float


class Noise(NamedTuple):
    """The noise of a round: a, b the variance of a player's points about e is kappa x (a e + b e^2); rho the share common to a club in a round;
    tau the relative sd of a player's persistent error; nu the sd of the league-wide round shock; p0 the chance a coach loses a round still to lock;
    eff each coach's lineup effect; scale multiplies every sd."""
    a: float
    b: float
    kappa: float
    rho: float
    tau: float
    nu: float
    p0: float
    eff: Mapping[str, Efficiency]
    scale: float = NOISE_SCALE


class Frozen(NamedTuple):
    """A coach's eleven in a round that has locked and is not done, and the share of its e at the lock that is still to play."""
    eleven: frozenset[str]
    share: float


class Round(NamedTuple):
    """A jornada still to play: `e` each player's expected points still to come in it, `lag` its jornadas past the last lock, `frozen` the elevens of
    the coaches in it when it has locked (empty when it has not)."""
    jornada: int
    e: Mapping[str, float]
    lag: int
    frozen: Mapping[str, Frozen]


class Inputs(NamedTuple):
    """Everything the odds read: `points` each coach's known points, `squads` as they stand, `pos` and `club` of the players, the `rounds` to play in
    order, the `noise`, `drift` each coach's gain in V per jornada of lag, `check` the jornada whose end the pairwise calls are about, `cash` each coach's
    money (a coach not named has none) and `rate` the points a million is worth a round still to lock (0: cash counts nothing)."""
    points: Mapping[str, float]
    squads: Mapping[str, frozenset[str]]
    pos: Mapping[str, str]
    club: Mapping[str, str]
    rounds: tuple[Round, ...]
    noise: Noise
    drift: Mapping[str, float]
    check: int
    cash: Mapping[str, float] = {}
    rate: float = 0.0


def cash_yield(inp: Inputs, coach: str, r: Round) -> float:
    """The points the coach's cash earns in round r: rate x cash / 1e6 while the round is still to lock for him, nothing once it has (a debt earns
    negative points, linearly)."""
    return 0.0 if coach in r.frozen else inp.rate * inp.cash.get(coach, 0.0) / 1e6


def cash_points(inp: Inputs, coach: str) -> float:
    """The points the coach's cash is worth over every round still to play: the sum of cash_yield."""
    return sum(cash_yield(inp, coach, r) for r in inp.rounds)


class CoachOdds(NamedTuple):
    """One coach's result: his chance of the title with its standard error over the draws, his expected final points and their sd."""
    coach: str
    points: float
    win: float
    win_se: float
    mean_final: float
    sd_final: float
    drift: float


class Gap(NamedTuple):
    """A coach's final less that of `rival`, the other coach of the greatest expected final: its value at each of GAP_QUANTILES (none for a league of
    one)."""
    coach: str
    rival: str
    quantiles: Mapping[float, float]


class Price(NamedTuple):
    """What a point and a unit of variance of a coach's lead G (his final less the best rival's) are worth in title chance, from the draws of G: its
    `mean` and `sd`, the kernel `bandwidth` used, `lam` = f(0) the density of G at 0 (title chance per final point) and `theta` = -f'(0) / (2 f(0)) (points
    of mean per unit of variance of the lead), each with its Monte Carlo standard error over the draws. The lead is against the best rival draw by draw
    (not the Gap's best rival by expected final). With few draws near 0 theta_se is large: a consumer must read it beside theta."""
    coach: str
    mean: float
    sd: float
    bandwidth: float
    lam: float
    lam_se: float
    theta: float
    theta_se: float


class TitleOdds(NamedTuple):
    """The odds of a league at one cut: a CoachOdds and a Gap per coach (by name), `ahead` P(a finishes `check` ahead of b) for each ordered pair, and
    what made them: draws, seed, the drift cap and the noise scale; `prices` the Price of each coach with a rival and a lead that is not constant."""
    coaches: tuple[CoachOdds, ...]
    gaps: tuple[Gap, ...]
    ahead: Mapping[Pair, float]
    check: int
    draws: int
    seed: int
    drift_cap: int
    scale: float
    prices: tuple[Price, ...] = ()


def variance(noise: Noise, e: Floats) -> Floats:
    """The variance of a player's points about e: kappa x (a e + b e^2), never below 0."""
    return np.maximum(noise.a * e + noise.b * e * e, 0.0) * noise.kappa


def elevens_of(inp: Inputs, names: Sequence[str]) -> list[dict[str, frozenset[str] | None]]:
    """For each round, each coach's eleven in it: the frozen one in a round that has locked, else the best of his squad by the round's e (None: no legal
    eleven)."""
    return [{m: r.frozen[m].eleven if m in r.frozen else eleven.build(inp.squads[m], inp.pos, r.e) for m in names} for r in inp.rounds]


class Columns(NamedTuple):
    """The players that score in one round, a column each, the coaches' in name order: `e`, `sd` (before the noise scale), `club` the column of the club
    factor (`has`: 1 when the club is known), `player` the column of his persistent draw and `span` the columns of each coach; per coach: `live` whether he
    has an eleven, `share` of the lineup effect that counts, `ahead` whether the round is still to lock for him and `gain` the drift added and `hold` the cash yield (not lapsed: money is held, not earned by playing)."""
    e: Floats
    sd: Floats
    club: npt.NDArray[np.intp]
    has: Floats
    player: npt.NDArray[np.intp]
    span: tuple[tuple[int, int], ...]
    live: npt.NDArray[np.bool_]
    share: Floats
    ahead: npt.NDArray[np.bool_]
    gain: Floats
    hold: Floats


class Draws(NamedTuple):
    """Draws of every coach's points (rows: draws, columns: coaches in name order): `total` over every round and `checked` the running total at the
    check jornada."""
    total: Floats
    checked: Floats


def columns_of(inp: Inputs, names: Sequence[str], elevens: Sequence[Mapping[str, frozenset[str] | None]], players: Mapping[str, int],
               clubs: Mapping[str, int]) -> list[Columns]:
    """The Columns of each round, from the elevens of its coaches."""
    out = []
    for r, el in zip(inp.rounds, elevens):
        keys: list[str] = []
        span = []
        for m in names:
            start = len(keys)
            keys += sorted(el[m] or ())
            span.append((start, len(keys)))
        e = np.array([r.e.get(p, 0.0) for p in keys])
        out.append(Columns(
            e=e, sd=np.sqrt(variance(inp.noise, e)), club=np.array([clubs.get(inp.club.get(p, ""), 0) for p in keys], dtype=np.intp),
            has=np.array([float(inp.club.get(p, "") in clubs) for p in keys]), player=np.array([players[p] for p in keys], dtype=np.intp), span=tuple(span),
            live=np.array([el[m] is not None for m in names]), share=np.array([r.frozen[m].share if m in r.frozen else 1.0 for m in names]),
            ahead=np.array([m not in r.frozen for m in names]), gain=np.array([inp.drift.get(m, 0.0) for m in names]) * min(max(r.lag, 0), DRIFT_CAP),
            hold=np.array([cash_yield(inp, m, r) for m in names])))
    return out


def simulate(inp: Inputs, plan: Sequence[Columns], names: Sequence[str], players: int, clubs: int, n: int, rng: np.random.Generator) -> Draws:
    """n Draws of each coach's points over the rounds (coaches in name order). The round shock moves only a player with e above 0 (one with nothing
    left to play in the round, or no cell, has no points to shift)."""
    noise, s = inp.noise, inp.noise.scale
    zeta = rng.standard_normal((n, players))
    mean = np.array([noise.eff.get(m, Efficiency(0.0, 0.0)).mean for m in names])
    sd = np.array([noise.eff.get(m, Efficiency(0.0, 0.0)).sd for m in names]) * s
    total = np.zeros((n, len(names)))
    checked = np.zeros((n, len(names)))
    for rnd, c in zip(inp.rounds, plan):
        shock = rng.standard_normal(n) * noise.nu * s
        factor = rng.standard_normal((n, clubs))
        lost = rng.random((n, len(names)))
        eta = rng.standard_normal((n, len(c.e)))
        z = math.sqrt(noise.rho) * factor[:, c.club] * c.has + math.sqrt(1 - noise.rho) * eta
        x = c.e + c.sd * s * z + c.e * noise.tau * s * zeta[:, c.player] + shock[:, None] * (c.e > 0)
        t = np.stack([x[:, a:b].sum(1) for a, b in c.span], 1) + c.share * (mean + sd * rng.standard_normal((n, len(names)))) + np.where(c.ahead, c.gain, 0.0)
        total += np.where(c.live, np.where(c.ahead & (lost < noise.p0), 0.0, t), 0.0) + c.hold
        if rnd.jornada <= inp.check:
            checked = total.copy()
    return Draws(total, checked)


def stir(inp: Inputs, n: int, seed: int) -> Draws:
    """simulate over ceil(n / CHUNK) chunks, the chunk c drawn from SeedSequence([seed, c]); the draws (a multiple of CHUNK at least n, in whole chunks)."""
    names = sorted(inp.points)
    elevens = elevens_of(inp, names)
    players = {p: i for i, p in enumerate(sorted({p for r in elevens for el in r.values() for p in el or ()}))}
    clubs = {c: i for i, c in enumerate(sorted({c for c in inp.club.values() if c}))}
    plan = columns_of(inp, names, elevens, players, clubs)
    chunks = max(1, -(-n // CHUNK))
    parts = [simulate(inp, plan, names, len(players), len(clubs), CHUNK, np.random.default_rng(np.random.SeedSequence([seed, c]))) for c in range(chunks)]
    return Draws(np.concatenate([p.total for p in parts]), np.concatenate([p.checked for p in parts]))


def shares(final: Floats) -> Floats:
    """The win chance of each coach (column) over the draws (row): 1 for the greatest total, split equally among equal ones."""
    top = final == final.max(1, keepdims=True)
    return np.asarray((top / top.sum(1, keepdims=True)).mean(0), dtype=np.float64)


def ahead_chance(a: Floats, b: Floats) -> float:
    """P(a > b) over the draws, a tie counting half."""
    return float((a > b).mean() + 0.5 * (a == b).mean())


def title_odds(inp: Inputs, seed: int = SEED, draws: int = CHUNK) -> TitleOdds:
    """The TitleOdds of the league: draws (rounded up to whole CHUNKs) of every coach's final points from the model above, deterministic for the
    seed and the same for any order of the coaches. Win chances sum to 1."""
    names = sorted(inp.points)
    drawn = stir(inp, draws, seed)
    n = len(drawn.total)
    base = np.array([inp.points[m] for m in names])
    final = drawn.total + base
    win = shares(final)
    mean = final.mean(0)
    coaches = tuple(CoachOdds(m, float(base[i]), float(win[i]), math.sqrt(win[i] * (1 - win[i]) / n), float(mean[i]), float(final[:, i].std()),
                              inp.drift.get(m, 0.0)) for i, m in enumerate(names))
    gaps = []
    for i, m in enumerate(names):
        rival = max((j for j in range(len(names)) if j != i), key=lambda j: (mean[j], names[j]), default=None)
        gaps.append(Gap(m, names[rival], dict(zip(GAP_QUANTILES, map(float, np.quantile(final[:, i] - final[:, rival], GAP_QUANTILES)))))
                    if rival is not None else Gap(m, m, {}))
    kept = drawn.checked + base
    ahead = {Pair(a, b): ahead_chance(kept[:, i], kept[:, j]) for i, a in enumerate(names) for j, b in enumerate(names) if i != j}
    prices = () if len(names) < 2 else tuple(p for i, m in enumerate(names) if (p := price_of(m, lead_draws(final, i))) is not None)
    return TitleOdds(coaches, tuple(gaps), ahead, inp.check, n, seed, DRIFT_CAP, inp.noise.scale, prices)


def lead_draws(final: Floats, i: int) -> Floats:
    """The lead G of coach (column) i over the draws (row) of final points: his total less the greatest of the others' (a league of one has none)."""
    return np.asarray(final[:, i] - np.delete(final, i, axis=1).max(1), dtype=np.float64)


def price_of(coach: str, g: Floats) -> Price | None:
    """The Price of the lead draws g (kernel of bandwidth sd(g) n^(-1/7)); None when g has no spread or fewer than MIN_NEAR draws lie within a
    bandwidth of 0. Both estimates are means over the draws, so their standard errors follow from the draws alone (the ratio's by the delta method)."""
    n, sd = len(g), float(g.std())
    if n < 2 or sd == 0.0:
        return None
    h = sd * n ** (-1 / 7)
    u = g / h
    k = np.exp(-0.5 * u * u) / math.sqrt(2 * math.pi)
    dens, slope = k / h, u * k / (h * h)
    if int((np.abs(g) < h).sum()) < MIN_NEAR:
        return None
    lam, df = float(dens.mean()), float(slope.mean())
    theta = -df / (2 * lam)
    return Price(coach, float(g.mean()), sd, h, lam, float(dens.std() / math.sqrt(n)), theta, float((slope + 2 * theta * dens).std() / (2 * lam * math.sqrt(n))))


class At(NamedTuple):
    """The forecast read at the lock of jornada `lock`, for jornada `jornada`."""
    lock: int
    jornada: int


class Held(NamedTuple):
    """A player in a jornada."""
    player: str
    jornada: int


class Pair(NamedTuple):
    """An ordered pair of coaches."""
    first: str
    second: str


class PlayerCell(NamedTuple):
    """The board's forecast of a player in a jornada at a lock: his chance of playing and his e."""
    p: float
    e: float


class Lock(NamedTuple):
    """The league a minute before a jornada's lock: every coach's squad and known points, and the points already paid to players (by player and
    jornada) for a match advanced before the lock (season_facts.known_points)."""
    squads: Mapping[str, frozenset[str]]
    points: Mapping[str, float]
    known: Mapping[Held, float]


class History(NamedTuple):
    """What the fit reads: the `locks` of the jornadas locked so far by jornada, the graded `forecast` ((from_j, jornada) -> player -> PlayerCell: the
    board's cells at the lock of from_j for each jornada done, decision.cells_at as they stood: the forecast's e plus the known points), `scored` the points of each player by jornada, `pos` and `club` of the players."""
    locks: Mapping[int, Lock]
    forecast: Mapping[At, Mapping[str, PlayerCell]]
    scored: Mapping[str, Mapping[int, float]]
    pos: Mapping[str, str]
    club: Mapping[str, str]


class Fielded(NamedTuple):
    """The eleven a coach's squad at the lock of `lock` gives by the forecast of that lock for `jornada`."""
    lock: int
    jornada: int
    coach: str
    players: tuple[str, ...]


class Fit(NamedTuple):
    """What the graded forecasts say: the noise, each coach's drift, and how many jornadas were graded."""
    noise: Noise
    drift: Mapping[str, float]
    jornadas: int


class Residual(NamedTuple):
    """A player at the lock of his own jornada: x - e, his e and his club."""
    jornada: int
    player: str
    club: str
    e: float
    r: float


def values_at(h: History, lock: int, jornada: int) -> dict[str, float]:
    """The e of each player at the lock of `lock` for `jornada` (the graded forecast)."""
    return {k: c.e for k, c in h.forecast.get(At(lock, jornada), {}).items()}


def realised(h: History, player: str, jornada: int) -> float:
    """What a player scored in a jornada: 0 when he has no row there."""
    return h.scored.get(player, {}).get(jornada, 0.0)


def jornada_points(h: History, coach: str, jornada: int) -> float | None:
    """What a coach scored in a jornada after its lock (lockcheck.points_between): his known points at the next lock, the one of jornada + 1 (the
    chronological next while locks ascend with the jornada, as lockcheck.due takes it), less those at its own; None without both."""
    a, b = h.locks.get(jornada), h.locks.get(jornada + 1)
    return lockcheck.points_between(None if a is None else a.points.get(coach), None if b is None else b.points.get(coach))


def graded_locks(h: History) -> list[int]:
    """The jornadas whose lock forecast was graded for the jornada itself, ascending."""
    return sorted(a.lock for a in h.forecast if a.lock == a.jornada and a.lock in h.locks)


def fielded(h: History) -> list[Fielded]:
    """Every coach's ex-ante eleven at each graded lock for each jornada the forecast of that lock was graded on."""
    out = []
    for at in sorted(h.forecast):
        if at.lock not in h.locks:
            continue
        value = values_at(h, at.lock, at.jornada)
        for coach in sorted(h.locks[at.lock].squads):
            el = eleven.build(h.locks[at.lock].squads[coach], h.pos, value)
            if el is not None:
                out.append(Fielded(at.lock, at.jornada, coach, tuple(sorted(el))))
    return out


class Played(NamedTuple):
    """A player of a fielded eleven: what the forecast said (p, e) and what he scored."""
    lock: int
    jornada: int
    player: str
    p: float
    e: float
    x: float


def played(h: History, fielded_: Iterable[Fielded]) -> list[Played]:
    """The Played rows of the players of the elevens, a row each time he is in one."""
    out = []
    for f in fielded_:
        cells = h.forecast[At(f.lock, f.jornada)]
        for pl in f.players:
            c = cells.get(pl, PlayerCell(0.0, 0.0))
            out.append(Played(f.lock, f.jornada, pl, c.p, c.e, realised(h, pl, f.jornada)))
    return out


def fit_variance(rows: Sequence[Played]) -> tuple[float, float]:
    """a, b of Var(x - e) = a e + b e^2 over the players of the elevens with e above E_FLOOR (least squares through the origin)."""
    use = [r for r in rows if r.e > E_FLOOR]
    if len(use) < 3:
        return 0.0, 0.0
    e = np.array([r.e for r in use])
    y = np.array([(r.x - r.e) ** 2 for r in use])
    a, b = np.linalg.lstsq(np.stack([e, e * e], 1), y, rcond=None)[0]
    return float(a), float(b)


def lock_residuals(h: History) -> list[Residual]:
    """The Residual of every player with a club and e above E_CORE at the lock of his own jornada."""
    return [Residual(j, pl, h.club[pl], c.e, realised(h, pl, j) - c.e) for j in graded_locks(h) for pl, c in sorted(h.forecast[At(j, j)].items())
            if c.e > E_CORE and h.club.get(pl)]


def fit_club(rows: Sequence[Residual]) -> float:
    """The intra-class correlation of residuals within a club in a jornada (analysis of variance estimator), 0 when it is below 0 or cannot be told."""
    groups: dict[tuple[int, str], list[float]] = {}
    for x in rows:
        groups.setdefault((x.jornada, x.club), []).append(x.r)
    gs = [np.array(v) for v in groups.values()]
    g, n = len(gs), sum(len(v) for v in gs)
    if g < 2 or n <= g:
        return 0.0
    grand = float(np.concatenate(gs).mean())
    msb = sum(len(v) * (v.mean() - grand) ** 2 for v in gs) / (g - 1)
    msw = sum(((v - v.mean()) ** 2).sum() for v in gs) / (n - g)
    k0 = (n - sum(len(v) ** 2 for v in gs) / n) / (g - 1)
    denom = msb + (k0 - 1) * msw
    return float(max((msb - msw) / denom, 0.0)) if denom > 0 else 0.0


def fit_kappa(h: History, fielded_: Iterable[Fielded], a: float, b: float, rho: float) -> float:
    """How much wider the modelled variance of a player is than the whole eleven's: the variance of the realised total about V over the mean modelled
    variance (the players' with the club correlation), at most KAPPA_CAP."""
    gaps, model = [], []
    for f in fielded_:
        cells = h.forecast[At(f.lock, f.jornada)]
        e = [cells.get(pl, PlayerCell(0.0, 0.0)).e for pl in f.players]
        sd = [math.sqrt(max(a * v + b * v * v, 0.0)) for v in e]
        by_club: dict[str, list[float]] = {}
        for pl, s in zip(f.players, sd):
            if h.club.get(pl):
                by_club.setdefault(h.club[pl], []).append(s)
        model.append(sum(s * s for s in sd) + rho * sum(sum(v) ** 2 - sum(t * t for t in v) for v in by_club.values()))
        gaps.append(sum(realised(h, pl, f.jornada) for pl in f.players) - sum(e))
    if len(gaps) < 2 or np.mean(model) <= 0:
        return 1.0
    return float(min(np.var(gaps, ddof=1) / np.mean(model), KAPPA_CAP))


def fit_persistent(rows: Sequence[Residual]) -> float:
    """tau: the sd of the players' mean residual net of sampling (players with MIN_CELLS cells or more), over their mean e."""
    by: dict[str, list[Residual]] = {}
    for x in rows:
        by.setdefault(x.player, []).append(x)
    keep = [v for v in by.values() if len(v) >= MIN_CELLS]
    if len(keep) < 2:
        return 0.0
    within = float(np.mean([np.var([x.r for x in v], ddof=1) for v in keep]))
    means = np.array([np.mean([x.r for x in v]) for v in keep])
    between = max(float(means.var(ddof=1)) - within / float(np.mean([len(v) for v in keep])), 0.0)
    return math.sqrt(between) / float(np.mean([np.mean([x.e for x in v]) for v in keep]))


def fit_shock(rows: Sequence[Residual], rho: float) -> float:
    """nu: the sd of the league's mean residual across jornadas, net of sampling (0 with fewer than three jornadas)."""
    by: dict[int, list[float]] = {}
    for x in rows:
        by.setdefault(x.jornada, []).append(x.r)
    if len(by) < 3:
        return 0.0
    sampling = float(np.var([x.r for x in rows], ddof=1)) / float(np.mean([len(v) for v in by.values()])) * (1 + rho * E_CORE)
    return math.sqrt(max(float(np.var([np.mean(v) for v in by.values()], ddof=1)) - sampling, 0.0))


def fit_lineups(h: History) -> tuple[dict[str, Efficiency], float]:
    """Each coach's lineup effect (actual jornada points less the realised points of the best eleven by e at the lock; his mean shrunk toward the
    pool by the empirical Bayes weight, his sd toward the pooled sd with EFF_PSEUDO_DF pseudo-degrees) and the lapse rate (a jornada of 0 points
    where the eleven scored, LAPSE_SMOOTH)."""
    gap: dict[str, list[float]] = {}
    zeros = total = 0
    for j in graded_locks(h):
        value = values_at(h, j, j)
        for coach in sorted(h.locks[j].squads):
            el = eleven.build(h.locks[j].squads[coach], h.pos, value)
            act = jornada_points(h, coach, j)
            if el is None or act is None:
                continue
            r = sum(realised(h, pl, j) for pl in el)
            total += 1
            if act == 0 and r > 0:
                zeros += 1
            else:
                gap.setdefault(coach, []).append(act - r)
    p0 = (zeros + LAPSE_SMOOTH[0]) / (total + LAPSE_SMOOTH[1])
    pooled = [v for vs in gap.values() for v in vs]
    if len(pooled) < 2:
        return {}, p0
    mu, sd_pool = float(np.mean(pooled)), float(np.std(pooled, ddof=1))
    means = {m: float(np.mean(v)) for m, v in gap.items()}
    sampling = float(np.mean([sd_pool ** 2 / len(v) for v in gap.values()]))
    spread = max(float(np.var(list(means.values()), ddof=1)) - sampling, 0.0) if len(means) > 1 else 0.0
    w = spread / (spread + sampling) if spread + sampling > 0 else 0.0
    dfs = {m: len(v) - 1 for m, v in gap.items()}
    own = {m: float(np.var(gap[m], ddof=1)) if dfs[m] > 0 else 0.0 for m in gap}
    pooled_var = sum(own[m] * dfs[m] for m in gap) / max(sum(dfs.values()), 1)
    return {m: Efficiency(mu + w * (means[m] - mu), math.sqrt((dfs[m] * own[m] + EFF_PSEUDO_DF * pooled_var) / (dfs[m] + EFF_PSEUDO_DF))) for m in gap}, p0


def fit_drift(h: History) -> dict[str, float]:
    """Each coach's gain in V per jornada of lag: the slope through the origin of V_j(squad at the lock of j) - V_j(squad at the lock of j - L) on
    L = 1..DRIFT_LAG_MAX under the forecast of the lock of j, over every graded lock, shrunk by DRIFT_SHRINK toward the league's mean slope."""
    num: dict[str, float] = {}
    den: dict[str, float] = {}
    for j in graded_locks(h):
        value = values_at(h, j, j)
        for lag in range(1, DRIFT_LAG_MAX + 1):
            if j - lag not in h.locks:
                continue
            for coach in sorted(h.locks[j].squads):
                if coach not in h.locks[j - lag].squads:
                    continue
                now = eleven.build(h.locks[j].squads[coach], h.pos, value)
                then = eleven.build(h.locks[j - lag].squads[coach], h.pos, value)
                if now is None or then is None:
                    continue
                num[coach] = num.get(coach, 0.0) + lag * (eleven.total(now, value) - eleven.total(then, value))
                den[coach] = den.get(coach, 0.0) + lag * lag
    raw = {m: num[m] / den[m] for m in den}
    pool = float(np.mean(list(raw.values()))) if raw else 0.0
    return {m: pool + (1 - DRIFT_SHRINK) * (raw[m] - pool) for m in raw}


def fit(h: History) -> Fit | None:
    """The Fit of the graded forecasts (each parameter as its fit_ function says), None when fewer than MIN_JORNADAS jornadas were graded."""
    graded = graded_locks(h)
    if len(graded) < MIN_JORNADAS:
        return None
    elevens = fielded(h)
    rows = lock_residuals(h)
    a, b = fit_variance(played(h, elevens))
    rho = fit_club(rows)
    eff, p0 = fit_lineups(h)
    return Fit(Noise(a, b, fit_kappa(h, elevens, a, b, rho), rho, fit_persistent(rows), fit_shock(rows, rho), p0, eff), fit_drift(h), len(graded))


class Backtest(NamedTuple):
    """The backtest of the method as the odds analysis measured it (cuts after jornadas 6 to 12, the outcome who finished ahead after jornada 14):
    the pairwise Brier of its calls and of points-so-far, over `cuts` overlapping cuts of one league path."""
    pair_brier: float
    points_so_far: float
    cuts: int
    source: str


BACKTEST = Backtest(0.071, 0.136, 7, "odds analysis 2026-12-06 (#164), ~/.cache/odds/report.md section 4")
DRAWS = 20_000
HISTORY_CUTS = 60
SLOT_HOURS = 6
HISTORY_DAYS = 20
SCORE_DAYS = 120
MIN_SCORED = 3
STALE_HOURS = 24
LEAGUE_FOLDS = grading.folds_of(("kickoffs", "first_results", "points_changes", "latest_market", "latest_matches", "latest_starters", "latest_api_teams",
                               "latest_api_standings"))
STANDINGS_ONLY = grading.folds_of(("latest_api_standings",))
MINUTE = dt.timedelta(minutes=1)


def squads_of(owners: Iterable[current.Owner], coaches: Iterable[str]) -> dict[str, frozenset[str]]:
    """Each coach's squad: the players the owners say he holds."""
    held: dict[str, set[str]] = {m: set() for m in coaches}
    for o in owners:
        if o.manager in held:
            held[o.manager].add(o.player)
    return {m: frozenset(v) for m, v in held.items()}


def known_points_of(standings: Iterable[current.Standing]) -> dict[str, float]:
    """Each coach's team points where the standings have them."""
    return {s.manager: s.team_points for s in standings if s.manager and s.team_points is not None}


def lock_time(lock: str) -> dt.datetime:
    """The instant a minute before a lock: where the league is read as the lock found it."""
    when = snapshot_stamp(lock)
    assert when is not None, lock
    return when - MINUTE


def lock_moment(lock: str) -> str:
    """lock_time as a stamp."""
    return stamp(lock_time(lock))


def locks_read(loaded: loader.Loaded, calendar: Iterable[season_facts.Calendar], at: str) -> dict[int, Lock]:
    """The Lock of every jornada whose lock is not after the cut, read a minute before it in one sweep of the folds it needs."""
    moments = {c.jornada: lock_moment(c.lock) for c in calendar if c.lock is not None and c.lock <= at}
    got = state.sweep(loaded.obs, list(moments.values()),
                      lambda w: (current.owners(w, loaded.identity), current.standings(w), season_facts.known_points(w, loaded.identity)), LEAGUE_FOLDS)
    out = {}
    for j, (owners, standings, known) in zip(moments, got):
        points = known_points_of(standings)
        out[j] = Lock(squads_of(owners, points), points, {Held(k.player, k.jornada): k.pts or 0.0 for k in known})
    return out


def forecast_read(cells: npt.NDArray[Any], locks: Mapping[int, Lock]) -> dict[At, dict[str, PlayerCell]]:
    """A grade_cell array as the graded forecast, as the board's cells stood at each lock: (from_j, jornada) -> player -> PlayerCell, the e the forecast's
    plus the points known then (a player with only known points has a cell of them; a chance of playing that is None is 0)."""
    out: dict[At, dict[str, PlayerCell]] = {}
    for c in grade_cell_rows(cells, 0):
        out.setdefault(At(c.from_j, c.jornada), {})[c.player] = PlayerCell(0.0 if c.plays is None else c.plays, c.predicted)
    for at, cell in out.items():
        for held, pts in (locks[at.lock].known.items() if at.lock in locks else ()):
            if held.jornada == at.jornada:
                was = cell.get(held.player, PlayerCell(0.0, 0.0))
                cell[held.player] = PlayerCell(was.p, was.e + pts)
    return out


def latest_grades(records: RunRecords) -> npt.NDArray[Any]:
    """The grade_cell array of this run when the grade stage made one, else the newest published run's that has any (empty when none)."""
    if rows := records.rows("grade_cell"):
        return grade_cell_array(rows)
    for run in reversed(store.runs()):
        if len(cells := store.grade_cells(run.run_id)):
            return cells
    return np.empty(0, dtype=GRADE_CELL_DTYPE)


def history_read(world: state.World, loaded: loader.Loaded, calendar: Sequence[season_facts.Calendar], pos: Mapping[str, str],
                 club: Mapping[str, str], records: RunRecords) -> History:
    """The History of the world: the locks so far, the graded forecast of the latest grades, what players scored."""
    scored: dict[str, dict[int, float]] = {}
    for p in season_facts.player_jornadas(world, loaded.identity):
        if p.pts is not None:
            scored.setdefault(p.player, {})[p.jornada] = p.pts
    locks = locks_read(loaded, calendar, world.cut)
    return History(locks, forecast_read(latest_grades(records), locks), scored, pos, club)


def frozen_read(loaded: loader.Loaded, world: state.World, calendar: Sequence[season_facts.Calendar], locks: Mapping[int, Lock], pos: Mapping[str, str],
                now: Mapping[int, Mapping[str, float]], me: str) -> dict[int, dict[str, Frozen]]:
    """For each jornada that has locked and is not done, each coach's Frozen eleven: the best of his squad at the lock by the forecast of the lock (mine:
    the eleven the app fielded when it is legal and of that squad), and the share of its e at the lock that is still to play now."""
    open_ = [c for c in calendar if c.lock is not None and c.lock <= world.cut and c.state != "done" and c.jornada in locks]
    moments = {c.jornada: lock_time(c.lock) for c in open_ if c.lock is not None}
    got = grading.moments_facts(loaded, moments.values(), lambda w: grading.lock_forecast(loaded, w), grading.LOCK_FOLDS)
    app = frozenset(a.player for a in current.app_lineup(world, loaded.identity) if a.player is not None)
    out: dict[int, dict[str, Frozen]] = {}
    for c in open_:
        at_lock = {x.player: x.e for x in got[moments[c.jornada]].cells if x.jornada == c.jornada}
        for held, pts in locks[c.jornada].known.items():
            if held.jornada == c.jornada:
                at_lock[held.player] = at_lock.get(held.player, 0.0) + pts
        out[c.jornada] = {}
        for coach, squad in sorted(locks[c.jornada].squads.items()):
            el = app if coach == me and eleven.legal(app, pos) and app <= squad else eleven.build(squad, pos, at_lock)
            if el is not None:
                planned = sum(at_lock.get(p, 0.0) for p in el)
                out[c.jornada][coach] = Frozen(el, sum(now[c.jornada].get(p, 0.0) for p in el) / planned if planned > 0 else 0.0)
    return out


def cash_of(cash: Iterable[ledger.Cash], coaches: Iterable[str]) -> dict[str, float]:
    """The ledger's cash of each of the coaches it has one for."""
    wanted = set(coaches)
    return {c.manager: c.cash for c in cash if c.manager in wanted}


def rate_read(records: RunRecords, at: str) -> float:
    """The board's rate of points per million per jornada for the cut `at`: the `odds` `rate` params row the run of that cut stored, else the hurdle
    lambda row of this run, else of the newest published run at or before the cut that has one, else 0 (cash then counts nothing). Read, never
    recomputed: a replay of an old cut reads the rate it had."""
    def row(rows: Iterable[Any], component: str, term: str) -> float | None:
        return next((float(p.value) for p in rows if (p.component, p.term) == (component, term)), None)
    before = [run for run in store.runs() if run.as_of <= at]
    if (kept := next((v for run in reversed(before) if run.as_of == at and (v := row(store.records("params", run.run_id), "odds", RATE_TERM)) is not None), None)) is not None:
        return kept
    if (own := row(records.rows("params"), "hurdle", "lambda")) is not None:
        return own
    return next((v for run in reversed(before) if (v := row(store.records("params", run.run_id), "hurdle", "lambda")) is not None), 0.0)


def check_of(rounds: Sequence[Round], last_lock: int) -> int:
    """The jornada whose end the pairwise calls are about: CHECK_AHEAD past the last locked one, or the last round."""
    return min(last_lock + CHECK_AHEAD, max((r.jornada for r in rounds), default=last_lock))


def settle_of(calendar: Iterable[season_facts.Calendar], check: int) -> str | None:
    """The stamp the standings settle the calls about `check` at: a minute before the lock of the next jornada, by when its matches are scored (the
    calendar stamps no moment a jornada is done, only its state at a cut). None when no jornada follows (the last) or the next one's lock is not known:
    such calls are never scored."""
    return next((lock_moment(c.lock) for c in calendar if c.jornada == check + 1 and c.lock is not None), None)


class Read(NamedTuple):
    """What the stage reads of the world: the odds' Inputs (cash and the board's rate with them), the settle stamp of its calls, the jornadas their noise was fitted on and the lag of the
    check jornada (its jornadas past the last lock)."""
    inputs: Inputs
    settle: str | None
    jornadas: int
    lag: int


def read(loaded: loader.Loaded, world: state.World, records: RunRecords) -> Read | None:
    """The Inputs of the odds at the world's cut, from the one World, the board's cells and the fit of the graded forecasts; None when there is no round
    to play, no coach with a squad and known points, or fewer than MIN_JORNADAS graded jornadas to fit."""
    calendar = season_facts.jornada_calendar(world)
    fc = forecast_facts.inputs(world, loaded.identity, loaded.knobs)
    pos = {c.player: c.pos for c in fc.clubs if c.pos}
    club = {c.player: c.club for c in fc.clubs if c.club}
    history = history_read(world, loaded, calendar, pos, club, records)
    fitted = fit(history)
    owners = current.owners(world, loaded.identity)
    points = known_points_of(current.standings(world))
    squads = squads_of(owners, points)
    left = [c for c in calendar if c.state != "done"]
    if fitted is None or not left or not any(squads.values()):
        return None
    now: dict[int, dict[str, float]] = {}
    for c in decision.cells_at(world, loaded.identity, fc):
        now.setdefault(c.jornada, {})[c.player] = c.e
    locked = [c.jornada for c in calendar if c.lock is not None and c.lock <= world.cut]
    last_lock = max(locked, default=0)
    frozen = frozen_read(loaded, world, calendar, history.locks, pos, now, loaded.league.me)
    rounds = tuple(Round(c.jornada, now.get(c.jornada, {}), c.jornada - last_lock, frozen.get(c.jornada, {})) for c in left)
    money = cash_of(ledger.cash(world, loaded.identity, loaded.league), squads)
    inp = Inputs({m: points[m] for m in squads}, squads, pos, club, rounds, fitted.noise, fitted.drift, check_of(rounds, last_lock), money, rate_read(records, world.cut))
    return Read(inp, settle_of(calendar, inp.check), fitted.jornadas, inp.check - last_lock)


def rows_of(cut: str, made: TitleOdds, settle: str | None, jornadas: int, lag: int) -> list[TitleOddsRow]:
    """The record rows of a TitleOdds, one per coach in name order."""
    gaps = {g.coach: g for g in made.gaps}
    out = []
    for c in made.coaches:
        g = gaps[c.coach]
        q = g.quantiles
        calls = {pair.second: p for pair, p in sorted(made.ahead.items()) if pair.first == c.coach}
        out.append(TitleOddsRow(cut, c.coach, c.points, c.win, c.win_se, c.mean_final, c.sd_final, g.rival, q.get(0.05, 0.0), q.get(0.25, 0.0), q.get(0.5, 0.0), q.get(0.75, 0.0),
                                q.get(0.95, 0.0), made.check, lag, settle,
                                json.dumps(calls), c.drift, made.drift_cap, made.scale, jornadas, made.draws, made.seed))
    return out


def ahead_of(row: TitleOddsRow) -> dict[str, float]:
    """The calls of a row: each other coach to the chance this coach finishes `check_j` ahead of him."""
    calls = json.loads(row.ahead)
    assert isinstance(calls, dict), row.ahead
    return {str(k): float(v) for k, v in calls.items()}


def params_of(fitted_noise: Noise, drift: Mapping[str, float], prices: Iterable[Price] = (), draws: int | None = None, rate: float | None = None) -> list[dict[str, object]]:
    """The fitted noise as `params` rows (component odds): one a term, plus eff_mean, eff_sd and drift per coach, and the `rate` the cash was valued at
    when given (kind constant); and, kind measured with n the draws, each Price's lambda_win, theta, their standard errors, the lead's mean and sd and
    the bandwidth, a term per coach."""
    terms = {"a": fitted_noise.a, "b": fitted_noise.b, "kappa": fitted_noise.kappa, "rho": fitted_noise.rho, "tau": fitted_noise.tau, "nu": fitted_noise.nu,
             "p0": fitted_noise.p0}
    terms |= {"eff_mean:" + m: e.mean for m, e in sorted(fitted_noise.eff.items())} | {"eff_sd:" + m: e.sd for m, e in sorted(fitted_noise.eff.items())}
    terms |= {"drift:" + m: g for m, g in sorted(drift.items())}
    rows: list[dict[str, object]] = [{"component": "odds", "term": t, "value": float(v), "kind": "fitted", "n": None} for t, v in terms.items()]
    if rate is not None:
        rows.append({"component": "odds", "term": RATE_TERM, "value": float(rate), "kind": "constant", "n": None})
    for p in prices:
        measured = {"lambda_win": p.lam, "lambda_win_se": p.lam_se, "theta": p.theta, "theta_se": p.theta_se, "lead_mean": p.mean, "lead_sd": p.sd, "bandwidth": p.bandwidth}
        rows += [{"component": "odds", "term": "%s:%s" % (t, p.coach), "value": float(v), "kind": "measured", "n": draws} for t, v in measured.items()]
    return rows


def hours_between(a: str, b: str) -> float:
    """The hours from stamp a to stamp b."""
    ta, tb = snapshot_stamp(a), snapshot_stamp(b)
    assert ta is not None and tb is not None, (a, b)
    return (tb - ta).total_seconds() / 3600


def runs_since(at: str, days: int) -> int:
    """The first run id whose as_of is within `days` before `at` (past the last run when none is): where to start reading records of that window."""
    runs = store.runs()
    first = snapshot_stamp(at)
    assert first is not None, at
    first -= dt.timedelta(days=days)
    return next((r.run_id for r in runs if (t := snapshot_stamp(r.as_of)) is not None and t >= first), runs[-1].run_id + 1 if runs else 0)


def logged(records: RunRecords | None, at: str, days: int) -> list[TitleOddsRow]:
    """The title_odds rows of the last `days` days up to the cut: the store's and this run's, oldest first (a cut's rows together)."""
    rows = [*store.records("title_odds", since=runs_since(at, days)), *(records.rows("title_odds") if records is not None else ())]
    return sorted((r for r in rows if r.cut <= at), key=lambda r: (r.cut, r.coach))


def slot_of(cut: str) -> int:
    """The SLOT_HOURS slot of a cut since the epoch."""
    when = snapshot_stamp(cut)
    assert when is not None, cut
    return int(when.timestamp() // (SLOT_HOURS * 3600))


def history_of(rows: Iterable[TitleOddsRow]) -> list[tuple[str, dict[str, float]]]:
    """The sparkline: the newest cut of each SLOT_HOURS slot among the rows, the last HISTORY_CUTS of them, oldest first; each with every coach's win chance."""
    by_cut: dict[str, dict[str, float]] = {}
    for r in slotted(rows):
        by_cut.setdefault(r.cut, {})[r.coach] = r.win
    return [(c, by_cut[c]) for c in sorted(by_cut)[-HISTORY_CUTS:]]


def cash_document(inp: Inputs) -> dict[str, object]:
    """The cash the odds counted: the rule, the board's `rate` (0: none counted) and per coach his `cash` and the `points` it is worth over the rounds
    still to lock."""
    return {"rule": "cash_is_worth_the_rate: each round still to lock adds rate x cash / 1e6 points to a coach, rate the board's lambda of the run",
            "rate": inp.rate, "coaches": {m: {"cash": inp.cash.get(m, 0.0), "points": cash_points(inp, m)} for m in sorted(inp.points)}}


def document(rows: Sequence[TitleOddsRow], me: str, cash: Mapping[str, object] | None = None) -> dict[str, object]:
    """reports/odds.json: the newest cut's odds per coach with expected final, the gap quantiles, the MC error and the drift assumption, the backtest
    line, the `cash_counted` block at that cut (null when not known) and the history (history_of) of every coach's win chance; the rows alone give the
    rest. The history and the backtest line keep the values of the model that made them (older cuts counted no cash)."""
    cut = max((r.cut for r in rows), default="")
    now = [r for r in rows if r.cut == cut]
    top = now[0] if now else None
    return {
        "cut": cut, "me": me,
        "draws": top.draws if top else 0, "seed": top.seed if top else 0, "scale": top.scale if top else 0.0,
        "jornadas_fitted": top.jornadas if top else 0,
        "check": {"jornada": top.check_j, "lag": top.lag, "settle": top.settle} if top else None,
        "drift": {"rule": "each coach's squad gains g x min(lag, cap) points a jornada, g his own measured rate", "cap": top.drift_cap if top else 0,
                  "rates": {r.coach: r.drift for r in now}},
        "backtest": {**BACKTEST._asdict(), "line": "pairwise Brier %.3f against %.3f for points so far, over %d overlapping cuts (thin)" % (
            BACKTEST.pair_brier, BACKTEST.points_so_far, BACKTEST.cuts)},
        "cash_counted": cash,
        "history_model": "stored cuts keep the values of the model that made them: cuts before 2026-12-17 counted no cash, and the backtest line describes that older model",
        "mc_se_max": max((r.win_se for r in now), default=0.0),
        "coaches": [{"coach": r.coach, "points": r.points, "win": r.win, "win_se": r.win_se, "mean_final": r.mean_final, "sd_final": r.sd_final,
                     "rival": r.rival, "gap": {"q05": r.gap_05, "q25": r.gap_25, "q50": r.gap_50, "q75": r.gap_75, "q95": r.gap_95}} for r in now],
        "history": [{"cut": c, "win": w} for c, w in history_of(rows)]}


def cash_kept(path: Path, cut: str) -> Mapping[str, object] | None:
    """The cash block of the odds.json at path when it is of the cut `cut`, else None."""
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return old.get("cash_counted") if isinstance(old, dict) and old.get("cut") == cut else None


def write(rows: Sequence[TitleOddsRow], me: str, counted: Inputs | None = None) -> Path:
    """document(rows, me, cash) written to REPORTS/odds.json through a temporary file renamed over it, so a reader sees the old file or the new, never half
    of one (the board's decisions.json is not touched). The cash block is that of `counted` (the Inputs a cut made now was made from), else the one the file
    already holds for the same cut: a held cut is not blanked."""
    REPORTS.mkdir(exist_ok=True)
    path = REPORTS / "odds.json"
    tmp = path.with_name(path.name + ".tmp")
    cut = max((r.cut for r in rows), default="")
    cash = cash_document(counted) if counted is not None else cash_kept(path, cut)
    tmp.write_text(json.dumps(document(rows, me, cash), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def publish(records: RunRecords, at: str, me: str, got: Read | None, held: Sequence[TitleOddsRow]) -> dict[str, float]:
    """The odds of `got` made at the cut as the run's records (one title_odds row per coach and the fitted noise as params rows) unless the cut already
    has rows among `held` (the logged rows up to the cut: the odds are a function of the cut) or there is nothing to make (got None), and
    reports/odds.json written from `held` and the new rows. Returns the stage's counts."""
    odds = None if got is None or any(r.cut == at for r in held) else title_odds(got.inputs, SEED, DRAWS)
    made = [] if got is None or odds is None else rows_of(at, odds, got.settle, got.jornadas, got.lag)
    if got is not None and odds is not None and made:
        records.add("title_odds", made)
        records.add("params", params_of(got.inputs.noise, got.inputs.drift, odds.prices, odds.draws, got.inputs.rate))
    rows = sorted([*held, *made], key=lambda r: (r.cut, r.coach))
    print("odds: wrote %s" % write(rows, me, got.inputs if got is not None and made else None))
    if made:
        print("odds: %d draws, win chance standard error at most %.2f points of a hundred" % (made[0].draws, 100 * max(r.win_se for r in made)))
    return {"made": float(bool(made)), "rows": float(len(rows)), "cuts": float(len({r.cut for r in rows}))}


def main(records: RunRecords, obs: ob.Observations | None = None) -> dict[str, float]:
    """The odds stage (run.py odds): the logged rows read once, the odds of the run's cut read from the one World (read; nothing is read when the cut
    already has rows) and published (publish). A cut with nothing to fit or to play makes no rows."""
    config = league.load_config()
    at = cut()
    held = logged(records, at, HISTORY_DAYS)
    got = None
    if not any(r.cut == at for r in held):
        loaded = loader.load(config, obs=obs)
        got = read(loaded, state.world_at(loaded.obs, at), records)
        if got is None:
            print("odds: nothing made at %s (no jornada left, no squads, or fewer than %d graded jornadas)" % (at, MIN_JORNADAS))
    return publish(records, at, config.me, got, held)


class Scored(NamedTuple):
    """The logged calls scored: how many pairwise calls, on how many check jornadas, their Brier and that of the points-so-far call (the coach ahead on
    points at the cut stays ahead), each the mean over the check jornadas of the mean over its calls (a jornada weighs the same however many cuts called
    it), and `by_lag` the Brier of the calls at each lag (check jornada less the last locked one)."""
    calls: int
    jornadas: int
    brier: float
    points_so_far: float
    by_lag: Mapping[int, float]


def slotted(rows: Iterable[TitleOddsRow]) -> list[TitleOddsRow]:
    """The rows of the newest cut of each SLOT_HOURS slot, by cut then coach."""
    held = list(rows)
    newest: dict[int, str] = {}
    for c in sorted({r.cut for r in held}):
        newest[slot_of(c)] = c
    keep = set(newest.values())
    return sorted((r for r in held if r.cut in keep), key=lambda r: (r.cut, r.coach))


class Call(NamedTuple):
    """One pairwise call scored: the check jornada and lag it was about, its squared error and the squared error of the points-so-far call."""
    jornada: int
    lag: int
    hit: float
    naive: float


def equal_weight(calls: Iterable[tuple[int, float]]) -> float:
    """The mean over the jornadas of the mean of each one's values."""
    by: dict[int, list[float]] = {}
    for j, v in calls:
        by.setdefault(j, []).append(v)
    return float(np.mean([np.mean(v) for v in by.values()]))


def score_calls(rows: Iterable[TitleOddsRow], points_at: Mapping[str, Mapping[str, float]]) -> Scored | None:
    """The Scored of the rows whose settle stamp has points in points_at (coach -> points then): for each pair once, the call that its first coach (in name
    order) finishes the check jornada ahead of the other against what the points then say (a tie half), the points-so-far call read at the same cut;
    None when no call can be scored."""
    held = list(rows)
    at_cut = {(r.cut, r.coach): r.points for r in held}
    calls = []
    for r in held:
        if r.settle is None or r.settle not in points_at:
            continue
        end = points_at[r.settle]
        for other, p in ahead_of(r).items():
            if r.coach < other and r.coach in end and other in end and (r.cut, other) in at_cut:
                y = 1.0 if end[r.coach] > end[other] else 0.5 if end[r.coach] == end[other] else 0.0
                before = at_cut[(r.cut, r.coach)] - at_cut[(r.cut, other)]
                calls.append(Call(r.check_j, r.lag, (p - y) ** 2, ((1.0 if before > 0 else 0.5 if before == 0 else 0.0) - y) ** 2))
    if not calls:
        return None
    lags = sorted({c.lag for c in calls})
    return Scored(len(calls), len({c.jornada for c in calls}), equal_weight((c.jornada, c.hit) for c in calls), equal_weight((c.jornada, c.naive) for c in calls),
                  {lag: equal_weight((c.jornada, c.hit) for c in calls if c.lag == lag) for lag in lags})


def points_settled(obs: ob.Observations, stamps: Iterable[str]) -> dict[str, dict[str, float]]:
    """Each coach's known points at each stamp (the standings as they stood then)."""
    asked = sorted(set(stamps))
    return dict(zip(asked, state.sweep(obs, asked, lambda w: known_points_of(current.standings(w)), STANDINGS_ONLY)))


def health_line(rows: Sequence[TitleOddsRow], scored: Scored | None, at: str) -> str:
    """The standing health line of the title odds: the newest logged cut and STALE when it is more than STALE_HOURS before `at`, then the calibration of
    the logged calls (Brier of the pairwise ahead-of calls, equal weight a check jornada, by lag when they have more than one; the points-so-far call and a
    coin beside it, with their count and jornadas), "too few jornadas yet" under MIN_SCORED."""
    if not rows:
        return "title odds: none logged yet"
    newest = max(r.cut for r in rows)
    age = hours_between(newest, at)
    fresh = "latest cut %s" % newest if age <= STALE_HOURS else "STALE: latest cut %s is %.0f h old" % (newest, age)
    if scored is None:
        return "title odds: %s; calibration: no call has settled yet (too few jornadas yet, %d needed)" % (fresh, MIN_SCORED)
    thin = "; too few jornadas yet (%d needed)" % MIN_SCORED if scored.jornadas < MIN_SCORED else ""
    lags = " by lag %s" % ", ".join("%d: %.3f" % (lag, b) for lag, b in sorted(scored.by_lag.items())) if len(scored.by_lag) > 1 else ""
    return "title odds: %s; pairwise ahead-of Brier %.3f over %d calls on %d jornada%s%s (points so far %.3f, coin 0.250)%s" % (
        fresh, scored.brier, scored.calls, scored.jornadas, "" if scored.jornadas == 1 else "s", lags, scored.points_so_far, thin)


def health(records: RunRecords | None = None, obs: ob.Observations | None = None) -> str:
    """health_line of the logged rows (the store's and this run's of the last SCORE_DAYS days) scored against the standings at their settle stamps."""
    at = cut()
    rows = logged(records, at, SCORE_DAYS)
    if obs is None:
        obs = parsed.read(parsed.paths_in(), ["api_standings"])
    kept = slotted(rows)
    due = {r.settle for r in kept if r.settle is not None and r.settle <= at}
    return health_line(rows, score_calls(kept, points_settled(obs, due)) if due else None, at)


POS_PATTERN = ("POR",) * 2 + ("DEF",) * 5 + ("MED",) * 5 + ("DEL",) * 3
QUIET = Noise(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, {})


def _league(coaches: Sequence[str] = ("A", "B", "C"), rounds: int = 6, noise: Noise | None = None, strength: Mapping[str, float] | None = None,
            points: Mapping[str, float] | None = None, check: int = 3, lag0: int = 1) -> Inputs:
    """A league of coaches with 15 players each (POR 2, DEF 5, MED 5, DEL 3), 6 clubs, the same e every round, coach c's players worth strength[c] x
    (2 + player rank) per round."""
    strength = strength or {c: 1.0 + 0.1 * i for i, c in enumerate(coaches)}
    squads, pos, club, e = {}, {}, {}, {}
    for c in coaches:
        keys = ["%s%d" % (c, i) for i in range(len(POS_PATTERN))]
        squads[c] = frozenset(keys)
        for i, k in enumerate(keys):
            pos[k], club[k], e[k] = POS_PATTERN[i], "club%d" % (i % 6), strength[c] * (2.0 + i % 5)
    rs = tuple(Round(lag0 + r, e, lag0 + r, {}) for r in range(rounds))
    return Inputs(points or {c: 100.0 for c in coaches}, squads, pos, club, rs, noise or Noise(3.0, 0.05, 0.8, 0.1, 0.2, 0.15, 0.01, {}), {}, check)


def _v(inp: Inputs, coach: str, upto: int | None = None) -> float:
    """The V (eleven.points) of a coach's squad summed over the rounds of the league (up to jornada `upto`)."""
    return sum(v for r in inp.rounds if upto is None or r.jornada <= upto if (v := eleven.points(inp.squads[coach], inp.pos, r.e)) is not None)


def _selftest_model() -> None:
    base = _league()
    got = title_odds(base, 7, CHUNK)
    assert abs(sum(c.win for c in got.coaches) - 1.0) < 1e-9 and all(0 <= c.win <= 1 for c in got.coaches), "odds_are_a_distribution"
    assert all(abs(c.win_se - math.sqrt(c.win * (1 - c.win) / got.draws)) < 1e-12 for c in got.coaches) and got.draws == CHUNK
    assert [c.coach for c in got.coaches] == ["A", "B", "C"] and got.coaches[2].win > got.coaches[0].win, "the stronger squad is likelier"
    assert all(c.mean_final > c.points for c in got.coaches) and all(c.sd_final > 0 for c in got.coaches)
    flipped = base._replace(points=dict(reversed(list(base.points.items()))), squads=dict(reversed(list(base.squads.items()))),
                            pos=dict(reversed(list(base.pos.items()))), club=dict(reversed(list(base.club.items()))), drift=dict(reversed(list(base.drift.items()))))
    assert title_odds(flipped, 7, CHUNK) == got, "odds_ignore_the_order_given"
    assert title_odds(base, 7, CHUNK) == got and title_odds(base, 8, CHUNK) != got, "odds_are_the_seeds"
    assert title_odds(base, 7, 2 * CHUNK).draws == 2 * CHUNK and title_odds(base, 7, CHUNK + 1).draws == 2 * CHUNK, "whole chunks"
    last = got
    for extra in (10.0, 40.0, 150.0):
        more = title_odds(base._replace(points={**base.points, "A": 100.0 + extra}), 7, CHUNK)
        by, prev = {c.coach: c.win for c in more.coaches}, {c.coach: c.win for c in last.coaches}
        assert by["A"] >= prev["A"] and by["B"] <= prev["B"] and by["C"] <= prev["C"], "more_points_never_lower_the_odds"
        last = more
    assert last.coaches[0].win > got.coaches[0].win

    flat = _league(noise=QUIET, strength={"A": 1.0, "B": 1.0, "C": 1.0}, points={"A": 100.0, "B": 100.0, "C": 90.0})
    tied = title_odds(flat, 1, CHUNK)
    assert [c.win for c in tied.coaches] == [0.5, 0.5, 0.0] and all(c.sd_final == 0.0 for c in tied.coaches), "no_noise_is_the_leader: a tie shares"
    clear = _league(noise=QUIET, points={"A": 100.0, "B": 100.0, "C": 100.0})
    sure = title_odds(clear, 1, CHUNK)
    v = {c: _v(clear, c) for c in "ABC"}
    assert [c.win for c in sure.coaches] == [0.0, 0.0, 1.0] and all(abs(c.mean_final - (100.0 + v[c.coach])) < 1e-9 for c in sure.coaches), \
        "expected final = points + the sum of V"
    behind = clear._replace(points={"A": 100.0 + v["C"] - v["A"] + 1.0, "B": 100.0, "C": 100.0})
    assert [c.win for c in title_odds(behind, 1, CHUNK).coaches] == [1.0, 0.0, 0.0], "known points count"

    drifting = clear._replace(drift={"A": 2.0})
    lag = sum(min(r.lag, DRIFT_CAP) for r in clear.rounds)
    assert abs(title_odds(drifting, 1, CHUNK).coaches[0].mean_final - sure.coaches[0].mean_final - 2.0 * lag) < 1e-9, "drift is g x min(lag, cap) a round"
    long_run = clear._replace(rounds=tuple(r._replace(lag=r.lag + 10) for r in clear.rounds), drift={"A": 2.0})
    assert abs(title_odds(long_run, 1, CHUNK).coaches[0].mean_final - sure.coaches[0].mean_final - 2.0 * DRIFT_CAP * len(clear.rounds)) < 1e-9, "capped"
    lapse = clear._replace(noise=QUIET._replace(p0=1.0))
    assert all(c.mean_final == c.points for c in title_odds(lapse, 1, CHUNK).coaches), "a lost round scores 0"
    eff = clear._replace(noise=QUIET._replace(eff={"A": Efficiency(-1.0, 0.0)}))
    assert abs(title_odds(eff, 1, CHUNK).coaches[0].mean_final - sure.coaches[0].mean_final + len(clear.rounds)) < 1e-9, "the lineup effect is added a round"

    el_a, el_b = (eleven.build(clear.squads[m], clear.pos, clear.rounds[0].e) for m in "AB")
    assert el_a is not None and el_b is not None
    cold = clear._replace(rounds=(Round(1, clear.rounds[0].e, 0, {"A": Frozen(el_a, 0.5), "B": Frozen(el_b, 1.0)}),),
                          noise=QUIET._replace(p0=1.0, eff={"A": Efficiency(2.0, 0.0), "B": Efficiency(2.0, 0.0)}), drift={"A": 3.0, "B": 3.0})
    left = {c.coach: c.mean_final for c in title_odds(cold, 1, CHUNK).coaches}
    still = {m: sum(clear.rounds[0].e[k] for k in el) for m, el in (("A", el_a), ("B", el_b))}
    assert abs(left["A"] - (100.0 + still["A"] + 1.0)) < 1e-9 and abs(left["B"] - (100.0 + still["B"] + 2.0)) < 1e-9 and left["C"] == 100.0, \
        "frozen_round_counts_what_is_left: the e still to play of the lock eleven and the share of the lineup effect; no drift, no lapse; others lose the round"

    played = Round(1, {}, 0, {"A": Frozen(el_a, 0.0), "B": Frozen(el_b, 0.0)})
    shocked = clear._replace(rounds=(played,), noise=QUIET._replace(nu=2.0, tau=0.5, rho=0.3, a=3.0, b=0.05, kappa=1.0, eff={"A": Efficiency(0.0, 4.0)}))
    for c in title_odds(shocked, 1, CHUNK).coaches[:2]:
        assert c.sd_final == 0.0 and c.mean_final == c.points, "a frozen round with nothing left to play adds no variance: the round shock moves only players with e above 0"
    half = Round(1, {k: 5.0 for k in list(el_a)[:1]}, 0, {"A": Frozen(el_a, 1.0)})
    one = title_odds(clear._replace(rounds=(half,), noise=QUIET._replace(nu=2.0), points={"A": 0.0, "B": 0.0, "C": 0.0}), 1, CHUNK).coaches[0]
    assert abs(one.sd_final - 2.0 * NOISE_SCALE) < 0.05, "a round shock moves the one player with e above 0 once, not the ten with none"

    wide = title_odds(base, 3, 2 * CHUNK)
    mean = {c.coach: c.mean_final for c in wide.coaches}
    for g in wide.gaps:
        rest = {m: v for m, v in mean.items() if m != g.coach}
        assert g.rival == max(rest, key=lambda m: (rest[m], m)) and list(g.quantiles) == list(GAP_QUANTILES) and list(g.quantiles.values()) == sorted(g.quantiles.values()), \
            "gap_is_against_the_strongest_rival"
        assert abs(g.quantiles[0.5] - (mean[g.coach] - mean[g.rival])) < 25.0
    soon = _league(noise=QUIET, strength={"A": 1.0, "B": 1.2, "C": 1.0}, points={"A": 100.0, "B": 60.0, "C": 80.0}, check=2)
    early = title_odds(soon, 1, CHUNK)
    ahead = early.ahead
    assert early.check == 2 and set(ahead) == {Pair(a, b) for a in "ABC" for b in "ABC" if a != b} and all(abs(ahead[Pair(a, b)] + ahead[Pair(b, a)] - 1.0) < 1e-12 for a, b in ahead)
    run_by = {m: 100.0 for m in "ABC"}
    for m, pts in {"A": 100.0, "B": 60.0, "C": 80.0}.items():
        run_by[m] = pts + _v(soon, m, 2)
    assert all(ahead[Pair(a, b)] == (1.0 if run_by[a] > run_by[b] else 0.0) for a, b in ahead), "ahead_is_pairwise_at_the_check: the running totals at the check"


TRUTH = Noise(3.0, 0.05, 0.8, 0.15, 0.2, 0.2, 0.0, {})


def _synthetic(seed: int, jornadas: int = 12, noise: Noise = TRUTH, lineup: float = -1.0) -> History:
    """A league played out under `noise` (so the fit has a truth): 5 coaches of 15 players who each upgrade one player a jornada, every player the same
    e each jornada, the forecast of each lock graded 4 jornadas on, a coach scoring his best eleven's draws plus `lineup`."""
    rng = np.random.default_rng(seed)
    coaches = ["c%d" % i for i in range(5)]
    n_pool = 3 * len(POS_PATTERN)
    pos = {"p%d_%d" % (c, i): POS_PATTERN[i] for c in range(5) for i in range(len(POS_PATTERN))}
    pos |= {"u%d" % i: POS_PATTERN[i % len(POS_PATTERN)] for i in range(n_pool)}
    skill = {k: 2.0 + 5.0 * rng.random() for k in pos}
    skill |= {k: v + 1.5 for k, v in skill.items() if k.startswith("u")}
    club = {k: "club%d" % rng.integers(0, 10) for k in pos}
    zeta = {k: rng.standard_normal() for k in pos}
    squads = {c: {"p%d_%d" % (i, j) for j in range(len(POS_PATTERN))} for i, c in enumerate(coaches)}
    locks: dict[int, Lock] = {}
    forecast: dict[At, dict[str, PlayerCell]] = {}
    scored: dict[str, dict[int, float]] = {}
    points = dict.fromkeys(coaches, 0.0)
    unused = [k for k in pos if k.startswith("u")]
    for j in range(1, jornadas + 2):
        locks[j] = Lock({c: frozenset(s) for c, s in squads.items()}, dict(points), {})
        if j > jornadas:
            break
        shock = rng.standard_normal() * noise.nu
        factor = {c: rng.standard_normal() for c in set(club.values())}
        x = {k: skill[k] + math.sqrt(noise.kappa * (noise.a * skill[k] + noise.b * skill[k] ** 2)) * (math.sqrt(noise.rho) * factor[club[k]]
                                                                                                         + math.sqrt(1 - noise.rho) * rng.standard_normal())
             + skill[k] * noise.tau * zeta[k] + shock for k in pos}
        for k in pos:
            scored.setdefault(k, {})[j] = x[k]
        for ahead in range(0, 5):
            if j + ahead <= jornadas:
                forecast[At(j, j + ahead)] = {k: PlayerCell(0.9, skill[k]) for k in pos}
        for c in coaches:
            el = eleven.build(frozenset(squads[c]), pos, skill)
            assert el is not None
            points[c] += sum(x[k] for k in el) + lineup + rng.standard_normal() * 3.0
        for c in coaches:
            weakest = min(squads[c], key=lambda k: (skill[k], k))
            better = [u for u in unused if pos[u] == pos[weakest] and skill[u] > skill[weakest]]
            if better:
                squads[c] = (squads[c] - {weakest}) | {better[0]}
                unused.remove(better[0])
    return History(locks, forecast, scored, pos, club)


def _selftest_fit() -> None:
    h = _synthetic(3)
    got = fit(h)
    assert got is not None and got.jornadas == 12
    n = got.noise
    spread = n.a * 5.0 + n.b * 25.0
    truth = TRUTH.kappa * (TRUTH.a * 5.0 + TRUTH.b * 25.0) + (TRUTH.tau * 5.0) ** 2 + TRUTH.nu ** 2
    assert 0.6 * truth < spread < 1.5 * truth, "fit_recovers_what_made_the_league: the variance of a player at e = 5 (%.1f against %.1f)" % (spread, truth)
    assert 0.05 < n.rho < 0.5 and 0.05 < n.tau < 0.45 and n.nu < 0.8 and 0.2 < n.kappa <= KAPPA_CAP and n.p0 < 0.05, n
    assert set(n.eff) == {"c%d" % i for i in range(5)} and all(-3.0 < e.mean < 1.0 and 0.5 < e.sd < 8.0 for e in n.eff.values()), "the lineup effect (-1 planted)"
    assert all(g > 0.5 for g in got.drift.values()) and set(got.drift) == set(n.eff), "every coach upgrades a player a jornada: his V gains"
    quiet = fit(_synthetic(3, noise=Noise(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, {}), lineup=0.0))
    assert quiet is not None and quiet.noise.tau == 0.0 and quiet.noise.a < 1e-6 and all(abs(e.mean) < 1.5 for e in quiet.noise.eff.values()), "no noise in, none out"
    thin = _synthetic(3, jornadas=MIN_JORNADAS - 1)
    assert fit(thin) is None and fit(h._replace(forecast={})) is None, "fit_needs_jornadas"
    assert len(graded_locks(h)) == 12 and graded_locks(h._replace(locks={})) == []
    assert jornada_points(h, "c0", 12) == h.locks[13].points["c0"] - h.locks[12].points["c0"] and jornada_points(h, "c0", 13) is None
    zero = h._replace(locks={**h.locks, 5: h.locks[5]._replace(points={**h.locks[5].points, "c1": h.locks[4].points["c1"]})})
    assert jornada_points(zero, "c1", 4) == 0.0
    lapsed = fit_lineups(zero)[1]
    assert lapsed > fit_lineups(h)[1], "a coach who scored 0 though his eleven did makes the lapse rate higher"


def _rows(cut: str, win: Mapping[str, float], settle: str | None = "2026-12-20T1959Z", check: int = 20, points: Mapping[str, float] | None = None,
          calls: Mapping[Pair, float] | None = None, lag: int = 4) -> list[TitleOddsRow]:
    names = sorted(win)
    pts = points or dict.fromkeys(names, 100.0)
    return [TitleOddsRow(cut, m, pts[m], win[m], 0.001, 2000.0 + 10 * i, 90.0, names[-1] if m != names[-1] else names[0], -3.0, -2.0, -1.0, 0.0, 1.0, check, lag, settle,
                         json.dumps({b: (calls or {}).get(Pair(m, b), 0.5) for b in names if b != m}), 1.5, DRIFT_CAP, NOISE_SCALE, 13, DRAWS, SEED) for i, m in enumerate(names)]


def _selftest_records() -> None:
    from ffcore import records as rec
    odds_ = title_odds(_league(), 3, CHUNK)
    rows = rows_of("2026-12-06T0904Z", odds_, "2026-12-20T1959Z", 13, 4)
    assert [r.coach for r in rows] == ["A", "B", "C"] and len(rows) == len(odds_.coaches), "one_record_per_coach"
    assert all(type(r) is TitleOddsRow and (r.cut, r.check_j, r.draws, r.seed, r.jornadas, r.settle) == ("2026-12-06T0904Z", odds_.check, odds_.draws, odds_.seed, 13,
                                                                                                          "2026-12-20T1959Z") for r in rows)
    for r in rows:
        back = rec.decode("title_odds", rec.parse_header(rec.header("title_odds").encode(), "title_odds"), rec.encode(r).encode())
        assert back == r and [type(a) for a in back] == [type(a) for a in r], "the record kind reads back what was written, types kept"
        assert {b: p for b, p in ahead_of(r).items()} == {b: odds_.ahead[Pair(r.coach, b)] for a, b in odds_.ahead if a == r.coach}
    assert (rows[0].gap_05, rows[0].gap_25, rows[0].gap_50, rows[0].gap_75, rows[0].gap_95) == tuple(next(g.quantiles for g in odds_.gaps if g.coach == "A").values())
    assert rec.KINDS["title_odds"].row is TitleOddsRow and rec.LATEST["title_odds"] == 1
    store_ = RunRecords(1, "x")
    store_.add("title_odds", [r._asdict() for r in rows])
    assert store_.rows("title_odds") == rows, "a run's records take the rows"
    one = title_odds(_league(coaches=("A",)), 3, CHUNK)
    alone = rows_of("c", one, None, 1, 1)
    assert len(alone) == 1 and alone[0].win == 1.0 and alone[0].gap_50 == 0.0 and alone[0].settle is None, "a league of one is a row with no gap"

    names = ["A", "B", "C"]
    cuts = ["2026-12-%02dT%02d00Z" % (d, h) for d in range(1, 29) for h in (1, 3, 7, 13, 19)]
    many = [r for i, c in enumerate(cuts) for r in _rows(c, {m: (i + k) / 200 for k, m in enumerate(names)})]
    hist = history_of(many)
    assert len(hist) == HISTORY_CUTS and [c for c, _w in hist] == sorted(c for c, _w in hist), "history_is_one_cut_a_slot: bounded, oldest first"
    assert len({slot_of(c) for c, _w in hist}) == len(hist) and all(set(w) == set(names) for _c, w in hist)
    day = [c for c, _w in history_of(r for r in many if r.cut.startswith("2026-12-01"))]
    assert day == ["2026-12-01T0300Z", "2026-12-01T0700Z", "2026-12-01T1300Z", "2026-12-01T1900Z"], "the newest cut of each 6 h slot"
    assert history_of([]) == [] and slotted([]) == []


def _selftest_health() -> None:
    at = "2026-12-20T2000Z"
    call = {Pair("A", "B"): 0.9, Pair("A", "C"): 0.8, Pair("B", "C"): 0.3}
    rows = _rows("2026-12-06T0900Z", {"A": 0.5, "B": 0.3, "C": 0.2}, points={"A": 120.0, "B": 100.0, "C": 110.0}, calls=call)
    end = {"2026-12-20T1959Z": {"A": 200.0, "B": 190.0, "C": 210.0}}
    got = score_calls(rows, end)
    assert got is not None and got.calls == 3 and got.jornadas == 1
    assert abs(got.brier - ((0.9 - 1) ** 2 + (0.8 - 0) ** 2 + (0.3 - 0) ** 2) / 3) < 1e-12, "health_scores_the_logged_calls: each pair once, against the points then"
    assert abs(got.points_so_far - (0.0 + 1.0 + 0.0) / 3) < 1e-12, "the points-so-far call: A ahead of B and of C on 120/100/110, B behind C"
    assert score_calls(rows, {}) is None and score_calls(rows, {"other": end["2026-12-20T1959Z"]}) is None and score_calls([], end) is None
    assert score_calls(_rows("2026-12-06T0900Z", {"A": 0.5, "B": 0.3, "C": 0.2}, settle=None), end) is None, "a call with no settle stamp is never scored"
    tie = score_calls(rows, {"2026-12-20T1959Z": {"A": 5.0, "B": 5.0, "C": 5.0}})
    assert tie is not None and abs(tie.brier - ((0.9 - 0.5) ** 2 + (0.8 - 0.5) ** 2 + (0.3 - 0.5) ** 2) / 3) < 1e-12, "a tie counts half"
    assert health_line([], None, at) == "title odds: none logged yet"
    fresh = health_line(rows, None, "2026-12-06T2000Z")
    assert "STALE" not in fresh and "latest cut 2026-12-06T0900Z" in fresh and "too few jornadas yet" in fresh and "no call has settled" in fresh
    assert "STALE" in health_line(rows, None, "2026-12-07T1001Z") and "STALE" not in health_line(rows, None, "2026-12-07T0859Z"), "stale past a day"
    thin = health_line(rows, got, at)
    assert "0.247" in thin and "3 calls on 1 jornada " in thin and "too few jornadas yet" in thin and "points so far 0.333" in thin and "coin 0.250" in thin
    two = [*_rows("2026-12-06T0900Z", {"A": 0.5, "B": 0.3, "C": 0.2}, points={"A": 120.0, "B": 100.0, "C": 110.0}, calls=call, check=20, lag=4),
           *[r for k in range(3) for r in _rows("2026-12-0%dT0900Z" % (7 + k), {"A": 0.5, "B": 0.3, "C": 0.2}, settle="2026-12-27T1959Z", check=21, lag=3,
                                                 points={"A": 120.0, "B": 100.0, "C": 110.0}, calls={Pair("A", "B"): 0.5, Pair("A", "C"): 0.5, Pair("B", "C"): 0.5})]]
    both = score_calls(two, {**end, "2026-12-27T1959Z": {"A": 200.0, "B": 190.0, "C": 210.0}})
    assert both is not None and both.calls == 12 and both.jornadas == 2 and set(both.by_lag) == {3, 4}
    assert abs(both.by_lag[4] - got.brier) < 1e-12 and abs(both.by_lag[3] - ((0.5 - 1) ** 2 + 0.25 + 0.25) / 3) < 1e-12 and abs(both.brier - (both.by_lag[3] + both.by_lag[4]) / 2) < 1e-12, \
        "a check jornada weighs the same however many cuts called it, and the Brier is told by lag"
    assert "by lag 3: " in health_line(two, both, at) and "by lag" not in thin
    full = health_line(rows, got._replace(jornadas=MIN_SCORED), at)
    assert "too few" not in full and "MIN" not in full and "on %d jornadas" % MIN_SCORED in full


def _selftest_stage() -> None:
    import io
    import os
    import tempfile
    from contextlib import redirect_stdout

    global REPORTS, DRAWS
    kept = (REPORTS, DRAWS, os.environ.get("FF_ROOT"))
    inp = _league()._replace(cash={"A": 10e6, "B": -4e6}, rate=0.02)
    got = Read(inp, "2026-12-20T1959Z", 13, 4)
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["FF_ROOT"] = str(Path(tmp) / "data")
        REPORTS, DRAWS = Path(tmp) / "reports", CHUNK
        try:
            out = io.StringIO()
            with redirect_stdout(out):
                records = RunRecords(1, "x")
                counts = publish(records, "2026-12-06T0904Z", "A", got, [])
                assert counts == {"made": 1.0, "rows": 3.0, "cuts": 1.0} and len(records.rows("title_odds")) == 3, "one_record_per_coach: a run adds a row a coach"
                assert {r.component for r in records.rows("params")} == {"odds"} and {r.term for r in records.rows("params")} >= {"a", "b", "kappa", "rho", "tau", "nu", "p0"}
                assert {r.term for r in records.rows("params") if r.kind == "measured"} >= {"lambda_win:A", "theta:A", "lambda_win:C", "theta:C"}, "the prices are logged"
                assert [r.value for r in records.rows("params") if (r.component, r.term) == ("odds", RATE_TERM)] == [inp.rate], "the rate is recorded with the cut"
                doc = json.loads((REPORTS / "odds.json").read_text())
                assert doc == document(records.rows("title_odds"), "A", cash_document(inp)) and doc["cut"] == "2026-12-06T0904Z" and doc["me"] == "A"
                assert [c["coach"] for c in doc["coaches"]] == ["A", "B", "C"] and abs(sum(c["win"] for c in doc["coaches"]) - 1.0) < 1e-9
                assert set(doc["coaches"][0]["gap"]) == {"q05", "q25", "q50", "q75", "q95"} and doc["mc_se_max"] > 0 and doc["backtest"]["pair_brier"] == BACKTEST.pair_brier
                assert doc["cash_counted"] == cash_document(inp) and doc["cash_counted"]["rate"] == inp.rate and set(doc["cash_counted"]["coaches"]) == {"A", "B", "C"} and abs(doc["cash_counted"]["coaches"]["B"]["points"] + 0.02 * 4.0 * len(inp.rounds)) < 1e-9, "odds.json says the rate and each coach's cash counted"
                assert doc["history"] == [{"cut": "2026-12-06T0904Z", "win": {c["coach"]: c["win"] for c in doc["coaches"]}}] and doc["drift"]["cap"] == DRIFT_CAP
                assert doc["check"] == {"jornada": inp.check, "lag": 4, "settle": "2026-12-20T1959Z"} and doc["draws"] == CHUNK
                again = publish(records, "2026-12-06T0904Z", "A", got, records.rows("title_odds"))
                assert again["made"] == 0.0 and len(records.rows("title_odds")) == 3, "a cut already logged is not made again"
                assert json.loads((REPORTS / "odds.json").read_text()) == doc, "odds.json is a function of the rows and the cash block of the cut; a held cut is not blanked"
                none = publish(RunRecords(2, "x"), "2026-12-07T0904Z", "A", None, [])
                assert none["made"] == 0.0 and json.loads((REPORTS / "odds.json").read_text())["cut"] == "", "nothing to make: no rows, an empty document"
                later = RunRecords(3, "x")
                later.add("title_odds", _rows("2026-12-06T0904Z", {"A": 0.5, "B": 0.3, "C": 0.2}))
                assert logged(later, "2026-12-05T0000Z", HISTORY_DAYS) == [] and len(logged(later, "2026-12-06T0904Z", HISTORY_DAYS)) == 3, \
                    "rows of a cut after the run's are not its past"
                assert sorted(p.name for p in REPORTS.iterdir()) == ["odds.json"], "odds.json is renamed into place: no temporary file is left"
        finally:
            REPORTS, DRAWS = kept[0], kept[1]
            if kept[2] is None:
                os.environ.pop("FF_ROOT")
            else:
                os.environ["FF_ROOT"] = kept[2]
    store.clear()


def _selftest_read() -> None:
    cells = grade_cell_array([rec_cell(2, 2, "a", 1.5, 0.9), rec_cell(2, 3, "a", 2.0, None), rec_cell(3, 3, "b", 1.0, 1.0)])
    locks = {2: Lock({}, {}, {Held("a", 2): 4.0, Held("z", 2): 3.0, Held("a", 9): 1.0}), 3: Lock({}, {}, {})}
    got = forecast_read(cells, locks)
    assert got[At(2, 2)] == {"a": PlayerCell(0.9, 5.5), "z": PlayerCell(0.0, 3.0)}, "the cells as the board read them at the lock: forecast plus known points, a player with only known points has one"
    assert got[At(2, 3)] == {"a": PlayerCell(0.0, 2.0)} and got[At(3, 3)] == {"b": PlayerCell(1.0, 1.0)}
    owners = [current.Owner("p1", "A"), current.Owner("p2", "A"), current.Owner("p3", "B"), current.Owner("p4", "Z")]
    assert squads_of(owners, ["A", "B", "C"]) == {"A": frozenset({"p1", "p2"}), "B": frozenset({"p3"}), "C": frozenset()}, "a coach with no player has an empty squad"
    stand = [current.Standing("u1", "A", 1, 10.0, 1.0, None, None, ""), current.Standing("u2", "B", 2, None, None, None, None, ""), current.Standing("u3", "", 3, 5.0, 1.0, None, None, "")]
    assert known_points_of(stand) == {"A": 10.0}
    rounds = (Round(15, {}, 0, {}), Round(16, {}, 1, {}), Round(40, {}, 25, {}))
    assert check_of(rounds, 15) == 15 + CHECK_AHEAD and check_of(rounds[:2], 15) == 16 and check_of((), 15) == 15
    cal = [season_facts.Calendar(j, "2026-12-%02dT2000Z" % j, None, None, None, "ahead") for j in (4, 11)] + [season_facts.Calendar(12, None, None, None, None, "ahead")]
    assert settle_of(cal, 3) == "2026-12-04T1959Z" and settle_of(cal, 11) is None and settle_of(cal, 10) == "2026-12-11T1959Z" and settle_of(cal, 4) is None, "a minute before the next lock; none known, none"
    assert lock_moment("2026-12-04T2000Z") == "2026-12-04T1959Z" and hours_between("2026-12-06T0904Z", "2026-12-07T0904Z") == 24.0


def rec_cell(from_j: int, jornada: int, player: str, predicted: float, plays: float | None) -> GradeCell:
    return GradeCell(0, from_j, jornada, player, predicted, plays, 0)


def _selftest_prices() -> None:
    z = np.random.default_rng(11).standard_normal(200_000)
    for mu, s in ((-130.0, 130.0), (0.0, 130.0), (100.0, 130.0), (-30.0, 40.0)):
        one = price_of("A", mu + s * z)
        assert one is not None and one.lam >= 0.0 and one.lam_se > 0.0 and one.theta_se > 0.0 and abs(one.mean - mu) < 2.0 + 0.01 * s
        w = one.sd ** 2 + one.bandwidth ** 2
        assert abs(one.lam - math.exp(-0.5 * one.mean ** 2 / w) / math.sqrt(2 * math.pi * w)) < 4 * one.lam_se, "a_gaussian_lead_has_its_closed_form_density"
        assert abs(one.theta + one.mean / (2 * w)) < 4 * one.theta_se, "a_gaussian_lead_has_theta_minus_mean_over_twice_variance"
        assert (one.theta > 0) == (mu < 0) or abs(one.theta) < 4 * one.theta_se, "theta_has_the_sign_of_minus_the_lead"
    wide, tight = price_of("A", 130.0 * z), price_of("A", 65.0 * z)
    assert wide is not None and tight is not None and abs(tight.lam / wide.lam - 2.0) < 1e-9, "halving_the_sd_doubles_the_density_at_0"
    assert abs(wide.theta) < 4 * wide.theta_se and abs(tight.theta) < 4 * tight.theta_se, "theta_is_nil_at_parity"
    assert price_of("A", np.zeros(10)) is None and price_of("A", z[:1]) is None, "a_lead_without_spread_has_no_price"
    assert price_of("A", 1e6 + z) is None and price_of("A", 5.0 * z - 40.0 * 5.0) is None, "a_lead_nowhere_near_0_has_no_price"

    behind = _league(coaches=("A", "B"), rounds=8, strength={"A": 1.0, "B": 1.0}, points={"A": 70.0, "B": 100.0})
    got = title_odds(behind, 5, 4 * CHUNK)
    again = title_odds(behind, 5, 4 * CHUNK)
    assert got.prices == again.prices and {p.coach for p in got.prices} == {"A", "B"}, "prices_are_the_seeds"
    flipped = behind._replace(points=dict(reversed(list(behind.points.items()))), squads=dict(reversed(list(behind.squads.items()))),
                              pos=dict(reversed(list(behind.pos.items()))), club=dict(reversed(list(behind.club.items()))))
    assert title_odds(flipped, 5, 4 * CHUNK).prices == got.prices, "prices_ignore_the_order_given"
    a, b = (next(p for p in got.prices if p.coach == c) for c in "AB")
    assert a.theta > 4 * a.theta_se and b.theta < -4 * b.theta_se and abs(a.mean + b.mean) < 1e-9 and abs(a.lam - b.lam) < 1e-9, \
        "behind_is_risk_seeking_ahead_is_risk_averse: in a pair the two leads mirror"
    for pts in (50.0, 90.0, 100.0, 130.0):
        league = behind._replace(points={"A": pts, "B": 100.0})
        p = next(p for p in title_odds(league, 5, 4 * CHUNK).prices if p.coach == "A")
        x = p.bandwidth
        win = [title_odds(league._replace(points={"A": pts + d, "B": 100.0}), 5, 4 * CHUNK).coaches[0].win for d in (-x, x)]
        assert abs((win[1] - win[0]) / (2 * x) - p.lam) < 3 * p.lam_se + 0.06 * p.lam, "lambda_win_is_the_finite_difference_of_the_title_chance_in_the_points"
    drawn = stir(behind._replace(points={"A": 80.0, "B": 100.0}), 4 * CHUNK, 5)
    final = drawn.total + np.array([80.0, 100.0])
    p = next(p for p in title_odds(behind._replace(points={"A": 80.0, "B": 100.0}), 5, 4 * CHUNK).prices if p.coach == "A")
    w0 = shares(final)[0]
    for frac in (0.3, 0.5):
        sx = frac * p.sd
        wide = final + np.array([sx, 0.0]) * np.random.default_rng(3).standard_normal((len(final), 1))
        gain = shares(wide)[0] - w0
        se = math.sqrt(2 * w0 * (1 - w0) / len(final))
        assert abs(gain - p.lam * p.theta * sx * sx) < 3 * se + 3 * p.lam * p.theta_se * sx * sx + 0.1 * abs(gain), \
            "theta_prices_variance: independent noise of sd sx at fixed mean adds lambda x theta x sx^2 to the title chance"
    three = _league()
    assert all(p.lam >= 0.0 for p in title_odds(three, 5, CHUNK).prices) and len(title_odds(three, 5, CHUNK).prices) == 3
    assert title_odds(_league(coaches=("A",)), 5, CHUNK).prices == (), "a_league_of_one_has_no_lead"
    rows = params_of(TRUTH, {}, got.prices, got.draws)
    measured = {r["term"]: r for r in rows if r["kind"] == "measured"}
    assert set(measured) == {"%s:%s" % (t, c) for c in "AB" for t in ("lambda_win", "lambda_win_se", "theta", "theta_se", "lead_mean", "lead_sd", "bandwidth")}
    assert measured["lambda_win:A"]["value"] == a.lam and measured["theta:B"]["value"] == b.theta and {r["n"] for r in measured.values()} == {got.draws}
    assert [r for r in rows if r["kind"] != "measured"] == params_of(TRUTH, {}), "the_fitted_terms_are_unchanged"


def _with_spare(inp: Inputs, coach: str, spare: str, e: float) -> Inputs:
    """The league with one more player on the squad of `coach` (a DEF of the same club as his first, worth e every round)."""
    rounds = tuple(r._replace(e={**r.e, spare: e}) for r in inp.rounds)
    return inp._replace(squads={**inp.squads, coach: inp.squads[coach] | {spare}}, pos={**inp.pos, spare: "DEF"}, club={**inp.club, spare: "club0"}, rounds=rounds)


def _final(inp: Inputs, coach: str, seed: int = 1, draws: int = CHUNK) -> float:
    return next(c.mean_final for c in title_odds(inp, seed, draws).coaches if c.coach == coach)


def _selftest_cash() -> None:
    clear = _league(noise=QUIET)
    n = len(clear.rounds)
    for rate in (0.0126, 0.026, 0.1):
        for m in "ABC":
            for c in (-80e6, -3e6, 0.0, 7e6, 44e6):
                held = clear._replace(cash={m: c}, rate=rate)
                assert abs(_final(held, m) - _final(clear, m) - rate * c / 1e6 * n) < 1e-9, "cash_is_worth_the_rate: rate x c / 1e6 for each round ahead, a debt linearly"
                assert all(_final(held, o) == _final(clear, o) for o in "ABC" if o != m), "a coach's cash moves no one else's expected final"

    for price_fraction in (0.0, 0.5, 1.0, 1.7):
        rate = 0.026
        sold = _with_spare(clear, "A", "X", 9.0)
        dv = _final(sold, "A") - _final(clear, "A")
        assert dv > 1.0, "the spare is worth something to A"
        kappa = rate * n
        worth = dv / kappa * 1e6
        price = price_fraction * worth
        after = clear._replace(cash={"A": price}, rate=rate)
        assert abs((_final(after, "A") - _final(sold, "A")) - kappa * (price - worth) / 1e6) < 1e-9, \
            "a_sale_moves_by_the_money_gap: kappa (p - W), not the player's whole season; at W the final is unchanged (fair_sale_is_neutral)"
        if price_fraction == 1.0:
            assert abs(_final(after, "A") - _final(sold, "A")) < 1e-9

    el_a = eleven.build(clear.squads["A"], clear.pos, clear.rounds[0].e)
    assert el_a is not None
    frozen = clear._replace(rounds=(clear.rounds[0]._replace(frozen={"A": Frozen(el_a, 1.0)}), *clear.rounds[1:]), cash={"A": 30e6, "B": 30e6}, rate=0.05)
    free = frozen._replace(cash={}, rate=0.0)
    assert abs(_final(frozen, "A") - _final(free, "A") - 0.05 * 30.0 * (n - 1)) < 1e-9 and abs(_final(frozen, "B") - _final(free, "B") - 0.05 * 30.0 * n) < 1e-9, \
        "a_locked_round_earns_nothing: only the rounds still to lock yield"
    assert abs(cash_points(frozen, "A") - 0.05 * 30.0 * (n - 1)) < 1e-9 and abs(cash_points(frozen, "B") - 0.05 * 30.0 * n) < 1e-9

    for p0 in (0.3, 1.0):
        lapsing = clear._replace(noise=QUIET._replace(p0=p0), cash={"A": 40e6, "B": -60e6}, rate=0.026, drift={"A": 1.5})
        none = lapsing._replace(cash={}, rate=0.0)
        for m, c in (("A", 40e6), ("B", -60e6), ("C", 0.0)):
            lapsed = _final(none, m) - none.points[m]
            assert abs(_final(lapsing, m) - none.points[m] - (lapsed + 0.026 * c / 1e6 * n)) < 1e-9, "cash_is_held_not_lapsed: a lost round loses the play and the drift, never the money or the debt"
    nolive = clear._replace(squads={**clear.squads, "C": frozenset()}, cash={"C": 10e6}, rate=0.026)
    assert abs(_final(nolive, "C") - 100.0 - 0.026 * 10.0 * n) < 1e-9, "a coach with no legal eleven still holds his cash"

    noisy = _league()
    base = title_odds(noisy, 7, CHUNK)
    assert title_odds(noisy._replace(cash={"A": 50e6, "B": -20e6}), 7, CHUNK) == base and title_odds(noisy._replace(rate=0.05), 7, CHUNK) == base, \
        "rate_0_or_no_cash_is_today's: bit-identical"
    assert title_odds(noisy._replace(cash={"A": 0.0, "B": 0.0, "C": 0.0}, rate=0.05), 7, CHUNK) == base

    wins = []
    for c in (-100e6, -20e6, 0.0, 20e6, 100e6, 400e6):
        got = title_odds(noisy._replace(cash={"A": c}, rate=0.026), 7, CHUNK)
        assert abs(sum(x.win for x in got.coaches) - 1.0) < 1e-9
        wins.append({x.coach: x.win for x in got.coaches})
    assert all(a["A"] <= b["A"] and a["B"] >= b["B"] and a["C"] >= c["C"] for a, b, c in zip(wins, wins[1:], wins[1:])), "odds_rise_with_cash (common random numbers)"
    assert wins[-1]["A"] > wins[0]["A"]
    flipped = noisy._replace(cash={"C": 5e6, "B": -9e6, "A": 31e6}, rate=0.026)
    ordered = noisy._replace(cash={"A": 31e6, "B": -9e6, "C": 5e6}, rate=0.026)
    assert title_odds(flipped._replace(points=dict(reversed(list(noisy.points.items())))), 7, CHUNK) == title_odds(ordered, 7, CHUNK), "cash odds ignore the order given"

    soon = _league(noise=QUIET, strength={"A": 1.0, "B": 1.0, "C": 1.0}, points={"A": 100.0, "B": 100.0, "C": 100.0}, check=2)
    rate, c = 0.026, 400e6
    gap = rate * c / 1e6
    pre = soon._replace(points={"A": 100.0 - gap * 3.5, "B": 100.0, "C": 90.0}, cash={"A": c}, rate=rate)
    at_check = {m: pre.points[m] + _v(pre, m, 2) + (gap * 2 if m == "A" else 0.0) for m in "ABC"}
    to_end = {m: pre.points[m] + _v(pre, m) + (gap * len(pre.rounds) if m == "A" else 0.0) for m in "ABC"}
    ahead = title_odds(pre, 1, CHUNK).ahead
    assert all(ahead[Pair(a, b)] == (1.0 if at_check[a] > at_check[b] else 0.0) for a, b in ahead), "the_check_takes_the_yield_to_the_check"
    assert (at_check["A"] > at_check["B"]) != (to_end["A"] > to_end["B"]), "the case separates the check from the end"


def _hurdle(rate: float) -> list[dict[str, object]]:
    return [{"component": "odds", "term": "lambda", "value": 9.0, "kind": "fitted", "n": None}, {"component": "hurdle", "term": "other", "value": 7.0, "kind": "fitted", "n": None},
            {"component": "hurdle", "term": "lambda", "value": rate, "kind": "fitted", "n": None}]


def _selftest_rate() -> None:
    import os
    import tempfile

    kept = os.environ.get("FF_ROOT")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["FF_ROOT"] = str(Path(tmp) / "data")
        try:
            mine = RunRecords(9, "x")
            assert rate_read(mine, "2026-12-17T0909Z") == 0.0, "no row anywhere: rate 0"
            for run, at, rate in ((1, "2026-12-01T0900Z", 0.02), (2, "2026-12-08T0900Z", 0.03), (3, "2026-12-12T0900Z", 0.04)):
                old = RunRecords(run, "x")
                old.add("params", _hurdle(rate))
                old.publish(Run(run, at, at, "service", "abc", "f", 1, 1.0))
            assert rate_read(mine, "2026-12-17T0909Z") == 0.04, "rate_is_the_boards: the newest published run's when this run has none, of component hurdle and term lambda"
            assert rate_read(mine, "2026-12-10T0900Z") == 0.03 and rate_read(mine, "2026-12-05T0900Z") == 0.02, "a replay reads the rate of its time, not the newest"
            assert rate_read(mine, "2026-11-30T0900Z") == 0.0
            mine.add("params", _hurdle(0.031))
            assert rate_read(mine, "2026-12-17T0909Z") == 0.031, "this run's row first, read not recomputed"
            late = RunRecords(4, "x")
            late.add("params", [*_hurdle(0.05), *params_of(QUIET, {}, rate=0.045)])
            late.publish(Run(4, "2026-12-14T0900Z", "2026-12-14T0900Z", "service", "abc", "f", 1, 1.0))
            assert rate_read(mine, "2026-12-14T0900Z") == 0.045, "a cut's own stored rate comes before the board's row"
            assert rate_read(mine, "2026-12-13T0900Z") == 0.031 and rate_read(RunRecords(9, "x"), "2026-12-13T0900Z") == 0.04
            assert [r["value"] for r in params_of(QUIET, {}, rate=0.045) if r["term"] == RATE_TERM] == [0.045] and not [r for r in params_of(QUIET, {}) if r["term"] == RATE_TERM]
        finally:
            store.clear()
            if kept is None:
                os.environ.pop("FF_ROOT")
            else:
                os.environ["FF_ROOT"] = kept
    rows = [ledger.Cash("A", 5.0), ledger.Cash("B", -2.0), ledger.Cash("Z", 9.0)]
    assert cash_of(rows, ["A", "B", "C"]) == {"A": 5.0, "B": -2.0}, "cash_is_the_ledgers: each coach's, none invented"


def _selftest_wiring() -> None:
    from types import SimpleNamespace

    league_ = _league(coaches=("A", "B"))
    calendar = [season_facts.Calendar(j, "2026-12-%02dT2000Z" % j, None, None, None, "ahead") for j in range(1, 7)]
    stands = [current.Standing("u1", "A", 1, 10.0, 1.0, None, None, ""), current.Standing("u2", "B", 2, 20.0, 1.0, None, None, "")]
    stubs: list[tuple[Any, str, Any]] = [
        (season_facts, "jornada_calendar", lambda w: calendar),
        (forecast_facts, "inputs", lambda w, i, k: SimpleNamespace(clubs=[])),
        (current, "owners", lambda w, i: [current.Owner(p, m) for m, sq in league_.squads.items() for p in sq]),
        (current, "standings", lambda w: stands),
        (decision, "cells_at", lambda w, i, fc: []),
        (ledger, "cash", lambda w, i, lg: (ledger.Cash("A", 12e6), ledger.Cash("B", -3e6), ledger.Cash("Z", 1e6))),
        (sys.modules[__name__], "fit", lambda h: Fit(QUIET, {}, 9)),
        (sys.modules[__name__], "history_read", lambda *a: SimpleNamespace(locks={})),
        (sys.modules[__name__], "frozen_read", lambda *a: {}),
        (sys.modules[__name__], "rate_read", lambda records, at: 0.026),
    ]
    saved = [(mod, name, getattr(mod, name)) for mod, name, _ in stubs]
    try:
        for mod, name, fn in stubs:
            setattr(mod, name, fn)
        got = read(cast(loader.Loaded, SimpleNamespace(identity=None, knobs=None, league=SimpleNamespace(me="A"))), cast(state.World, SimpleNamespace(cut="2026-12-17T0909Z")),
                   RunRecords(1, "x"))
    finally:
        for mod, name, old in saved:
            setattr(mod, name, old)
    assert got is not None and got.inputs.cash == {"A": 12e6, "B": -3e6} and got.inputs.rate == 0.026, \
        "read_counts_the_ledgers_cash_at_the_boards_rate: cash and rate reach the Inputs"


def _selftest() -> None:
    _selftest_model()
    _selftest_cash()
    _selftest_rate()
    _selftest_wiring()
    _selftest_prices()
    _selftest_fit()
    _selftest_records()
    _selftest_health()
    _selftest_read()
    _selftest_stage()


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
        print("odds selftest OK")
