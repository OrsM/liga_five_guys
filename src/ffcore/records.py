"""The record kinds a run leaves behind one NamedTuple each, and
their line format. A row on disk is one JSON object with the NamedTuple's field names; a file's first line is
its header {"format": kind, "v": N}. Writers write LATEST[kind]; a reader upgrades a row of version v through
READERS[(kind, v)] to the current NamedTuple, and an unknown version is an error. Floats round-trip exactly (JSON
repr), null is None. The big kind is stored as a typed array (GRADE_CELL_DTYPE: player is PLAYER_BYTES of UTF-8,
plays NaN for None), run_id being the directory's. latest(rows, key) is the last two measure_log rows per key by
(at, position in rows)."""
from __future__ import annotations

import json
import sys
from collections.abc import Callable, Hashable, Iterable, Iterator, Mapping, Sequence
from typing import Any, NamedTuple

import numpy as np
import numpy.typing as npt

__all__ = ["AuctionBrier", "AuctionCalibration", "CashLossRow", "Conduct", "DEC_OFFER_V1", "DecOffer", "DecOpportunity", "DecSwap", "GRADE_CELL_DTYPE", "GradeCell", "KINDS", "KindSpec",
           "LATEST", "Latest", "LockCheck", "MeasureLog", "PLAYER_BYTES", "Param", "PlaceDry", "PriceGrade", "READERS", "Run", "RunMeasure", "SaleScore", "StoreError",
           "TitleOddsRow", "change", "decode", "encode", "grade_cell_array", "grade_cell_rows", "header", "latest", "parse_header"]


class StoreError(ValueError):
    """A stored file that cannot be trusted: its message names the file and line."""


class Run(NamedTuple):
    run_id: int
    started: str
    as_of: str
    trigger: str
    commit_sha: str
    finished: str | None
    ok: int | None
    peak_mb: float | None


class RunMeasure(NamedTuple):
    run_id: int
    stage: str
    measure: str
    value: float


class MeasureLog(NamedTuple):
    at: str
    commit_sha: str
    measure: str
    key: str
    value: float


class Param(NamedTuple):
    """One named number a run was built with or measured (`kind`: constant, fitted or measured; only measured is meant to be read by a later
    layer, through ffcore.fitted). `se` its standard error and `rev` the version of its definition, None and 0 in a version 1 row, which
    stated neither."""
    run_id: int
    component: str
    term: str
    value: float
    kind: str
    n: int | None
    se: float | None = None
    rev: int = 0


class AuctionCalibration(NamedTuple):
    run_id: int
    scope: str
    bin: str
    n: int
    stated: float
    observed: float
    drift: int


class AuctionBrier(NamedTuple):
    run_id: int
    scope: str
    n: int
    model: float
    pooled: float


class GradeCell(NamedTuple):
    run_id: int
    from_j: int
    jornada: int
    player: str
    predicted: float
    plays: float | None
    flagged: int


class DecOpportunity(NamedTuple):
    """One opportunity of a run's cut as the board stated it (a decision.Prospect with its bid and win chance); `net` the funded net of the bid
    advised (None with no bid, and in a version 1 row, which did not record it)."""
    cut: str
    player: str
    pos: str
    status: str
    asking: float | None
    close_at: str | None
    from_j: int
    replaces: str | None
    gain: float
    per_million: float | None
    price_next: float | None
    price_lock: float | None
    bid: float | None
    win: float | None
    placed: float | None
    net: float | None = None


class Conduct(NamedTuple):
    """What the owner did about one move the board advised (a fact, no estimate). The move is (`kind` bid, raise or sell, `player`, `window_end`): the board
    advised it at `n_cuts` cuts from `first_cut` on, and this row is its state at `cut` (`advised` the amount: the bid, or the offer; `held` my bid at the cut
    for a raise; `net` the points the board gave it: the funded net of a bid, the season Delta of a sale, None when not stated). `window_end` is the stamp the
    move had until (a listing's close; for a sell the first lock after the cut). `outcome`: none; placed (a bid or raise seen in the window, though it may
    have been withdrawn since; a raise only above `held`; never for a sell); accepted (a listing won at a price above `held`, or the player sold inside the
    window); late (a sell after the window, within conduct.LATE_DAYS of it; never for a bid, which cannot follow the close). `lo` and `at` bound a placed bid's moment
    (after `lo`, the later of the cut and the previous look; seen at `at`); for accepted `at` is the close or the sale's minute, `amount` the price, `lo` None.
    `seen_until` the stamp the window was observed to and `covered` whether a none means not done (always for any other outcome). Written once the window is
    closed and observed, so a row never changes; a rate over rows counts a move once: rows with cut == first_cut, or each row weighted 1 / n_cuts."""
    cut: str
    kind: str
    player: str
    advised: float
    held: float | None
    net: float | None
    window_end: str
    first_cut: str
    n_cuts: int
    outcome: str
    lo: str | None
    at: str | None
    amount: float | None
    seen_until: str | None
    covered: bool


class DecOffer(NamedTuple):
    """One standing offer on one of my players at a run's cut, as the board stated it: delta_next4 and delta_season the Delta of
    selling him over the next four jornadas and the season (0 for a bench player), None when no legal eleven remains without him
    (a replacement must be bought first) or when the row is from before the Delta existed; fields whether the squad after the sale
    fields a legal eleven (None: not recorded); gap the jornadas the sale leaves without one joined by ';' (empty: none; None: not
    recorded); funds the names of the buys it funds tonight joined by ';' (empty: none); verdict the board's word on the offer (sell,
    wait, hold or needs_replacement, as the sells document states it after settle; None: not recorded) and reserve the least offer the
    sale rule takes for him (None: none stated, or not recorded)."""
    cut: str
    player: str
    offer_id: str
    created_at: str
    offer: float
    value: float
    ratio: float | None
    percentile: float | None
    offers_seen: int
    delta_next4: float | None
    delta_season: float | None
    fields: bool | None
    gap: str | None
    funds: str
    trend: float | None
    verdict: str | None = None
    reserve: float | None = None


DEC_OFFER_V1 = ("cut", "player", "offer_id", "created_at", "offer", "value", "ratio", "percentile", "offers_seen", "lost4", "lost8",
                "lost_season", "funds", "bench", "trend")


class PlaceDry(NamedTuple):
    """One line of a dry pass of the bid raiser (act.py raise): the buy of a board at `cut` (its generated_at), `at` the time of the
    pass (UTC), `look_date` the Madrid evening and `pass_no` 1 or 2 within it, the market item `market_id`, `amount` the bid the app held
    at the pass (what would be raised from), `to` the board's advised bid, `target` what the raiser would send (the least of `to`,
    the walk-away and the room, floored to the euro; None when no bid was read), `delta` target less amount, `would_raise` whether
    the line passed every check and `skip` why not (None when it did); `stale` whether the board was over 20 min old or made before
    the last look (a dry pass still weighs it: the gap to what the owner placed from that board is what is measured) and `age_min` its age
    in minutes (None: not recorded, version 1) and `would_have` what the limit gives on the same board as if it were fresh (whole euros; None when
    it gives none or no bid was read; version 3): the amount a stale board would have sent, never an actionable one. Nothing here was sent."""
    cut: str
    at: str
    look_date: str
    pass_no: int
    player: str
    market_id: str | None
    amount: float
    to: float
    target: float | None
    delta: float | None
    would_raise: bool
    skip: str | None
    stale: bool = False
    age_min: float | None = None
    would_have: float | None = None


class SaleScore(NamedTuple):
    run_id: int
    group: str
    case: str
    horizon: str
    n: int
    total_net: float
    per_million: float
    loo_min: float
    loo_max: float
    bootstrap_lo: float
    bootstrap_hi: float


class PriceGrade(NamedTuple):
    """One cell of the price forecast's overshoot table at a run: the pairs of a value band and a sign (fall or rise) at h nights taken
    as basis "pairs" (all) or "episodes" (one per player per h nights, fitted 10% or more), the ratio of what they realised to what was
    fitted, its player-cluster interval and the ratio of the early and the late half."""
    run_id: int
    band: str
    sign: str
    h: int
    basis: str
    n: int
    players: int
    ratio: float
    lo: float
    hi: float
    early: float | None
    late: float | None


class DecSwap(NamedTuple):
    """One swap the board could make at a run's cut, logged and advised to no one: my player `out` who is expected to fall (his hold is a fall: `fit_x`
    the fitted change over the hold, `credited_x` what hurdle.fall credits of it by `ratio_x`, his band's share) and a market player `into` of his position
    (None when none is listed: `out` is logged alone, so the falls are all there; every field about the buy is then None). `in_eleven` whether `out`
    plays; `value_x` and `value_y` the values, `ask_y` the asking price and `close_y` the close of the listing, `fit_y`, `credited_y` and `ratio_y`
    the same for `into`; `points` the pair's Delta over the season (valuation.read: sold `out`, bought `into` at his close); `n`, `rate` and `kappa`
    the points per euro (hurdle.in_points of 1 over n jornadas at rate); `bid` and `win` the buy's bid and chance (approach.bidding) and `net0` the
    funded net of the pair as the board funds it today (approach.replacement: `out` sold at his standing offer or, with none, at hurdle.draw of his value);
    `money_today` the pair's money term (kappa x (resale - bid) of the buy, `out` kept at his draw), `money_credit` what crediting the fall of `out` adds
    (kappa x hurdle.draw of his value x the fall) and `money_credit_y` what crediting that of `into` adds; `net1` is net0 plus both; `shadow_s` the cut's
    shadow price of cash (points per million)."""
    cut: str
    out: str
    into: str | None
    pos: str
    in_eleven: bool
    value_x: float
    fit_x: float
    ratio_x: float
    credited_x: float
    value_y: float | None
    ask_y: float | None
    close_y: str | None
    fit_y: float | None
    ratio_y: float | None
    credited_y: float | None
    points: float | None
    n: int
    rate: float
    kappa: float
    bid: float | None
    win: float | None
    money_today: float | None
    money_credit: float
    money_credit_y: float | None
    net0: float | None
    net1: float | None
    shadow_s: float | None


class TitleOddsRow(NamedTuple):
    """One coach's odds of the league title at a run's cut (odds.title_odds): `points` his known points, `win` his chance of the title and `win_se` its
    standard error over the draws, `mean_final` and `sd_final` of his final points, `gap_05`..`gap_95` the quantiles of his final points less those of `rival`
    (the other coach of the greatest expected final), `check_j` the jornada whose end `ahead` calls (`lag` jornadas past the last lock; `ahead` a JSON object, each other coach to the chance this one
    is ahead of him after `check_j`) and `settle` the stamp (a minute before the lock of the next jornada) at which the standings settle those calls (None: no jornada
    follows), `drift` his gain in V per jornada of lag, `drift_cap`, `scale` and `jornadas` (graded jornadas the noise was fitted on), `draws` and `seed`."""
    cut: str
    coach: str
    points: float
    win: float
    win_se: float
    mean_final: float
    sd_final: float
    rival: str
    gap_05: float
    gap_25: float
    gap_50: float
    gap_75: float
    gap_95: float
    check_j: int
    lag: int
    settle: str | None
    ahead: str
    drift: float
    drift_cap: int
    scale: float
    jornadas: int
    draws: int
    seed: int


class LockCheck(NamedTuple):
    """What a jornada's lock found (a fact, no estimate): `lock` the stamp of the app's lock, `cash` mine a minute before it by the ledger fold, `eleven`
    the players the app had fielded then and `worth` the points they scored in `jornada`, `points` what the team scored in it (its known points at the next
    lock less those at its own). `voided`: the team scored 0 though the eleven fielded scored. Written once, when the next lock has passed, so a row never changes."""
    lock: str
    jornada: int
    cash: float
    eleven: int
    worth: float
    points: float
    voided: bool


class CashLossRow(NamedTuple):
    """What a run's cut estimates of the cash a lock holds (cashloss.cash_loss, log-only: no decision reads it): `lock` the stamp of the lock, `cash` the cash
    planned for it before the bids that close ahead of it, `at` the points expected lost to a shortfall there (at that cash), `slope` the points the next euro
    there saves and `p_short` the chance the bids won leave it below 0, all of the club the board's cover leaves. `base_cash`, `base_at` and `base_slope` are the same
    three of the club before the cover (version 2; a version 1 row has the club's own: the cover was not told apart). One row a lock a run; `cut` the cut the run decided at."""
    cut: str
    lock: str
    cash: float
    at: float
    slope: float
    p_short: float
    base_cash: float
    base_at: float
    base_slope: float


class KindSpec(NamedTuple):
    """A kind's name, its row type and the file (inside a run directory) that holds it."""
    name: str
    row: type[Any]
    filename: str


KINDS: Mapping[str, KindSpec] = {s.name: s for s in (
    KindSpec("runs", Run, "run.json"),
    KindSpec("run_measures", RunMeasure, "measures.jsonl"),
    KindSpec("measure_log", MeasureLog, "measure_log.jsonl"),
    KindSpec("params", Param, "params.jsonl"),
    KindSpec("auction_calibration", AuctionCalibration, "calibration.jsonl"),
    KindSpec("auction_brier", AuctionBrier, "brier.jsonl"),
    KindSpec("grade_cell", GradeCell, "grade_cell.npy"),
    KindSpec("dec_opportunity", DecOpportunity, "opportunity.jsonl"),
    KindSpec("dec_offer", DecOffer, "offer.jsonl"),
    KindSpec("place_dry", PlaceDry, "place_dry.jsonl"),
    KindSpec("sale_score", SaleScore, "sale_score.jsonl"),
    KindSpec("price_grade", PriceGrade, "price_grade.jsonl"),
    KindSpec("dec_swap", DecSwap, "swap.jsonl"),
    KindSpec("title_odds", TitleOddsRow, "title_odds.jsonl"),
    KindSpec("conduct", Conduct, "conduct.jsonl"),
    KindSpec("lock_check", LockCheck, "lock_check.jsonl"),
    KindSpec("cash_loss", CashLossRow, "cash_loss.jsonl"))}

LATEST: Mapping[str, int] = {name: {"dec_offer": 3, "place_dry": 3, "dec_opportunity": 2, "params": 2, "cash_loss": 2}.get(name, 1) for name in KINDS}

PLAYER_BYTES = 24
GRADE_CELL_DTYPE = np.dtype([("from_j", "<i4"), ("jornada", "<i4"), ("player", f"S{PLAYER_BYTES}"),
                             ("predicted", "<f8"), ("plays", "<f8"), ("flagged", "<i4")])


def _read_v1(kind: str, absent: Sequence[str] = ()) -> Callable[[Mapping[str, Any]], Any]:
    row, fields = KINDS[kind].row, [f for f in KINDS[kind].row._fields if f not in absent]

    def read(obj: Mapping[str, Any]) -> Any:
        if set(obj) != set(fields):
            raise StoreError("%s row has fields %s, expected %s" % (kind, sorted(obj), sorted(fields)))
        return row(**obj)
    return read


def _dec_offer_v1(obj: Mapping[str, Any]) -> DecOffer:
    """A version 1 dec_offer row as a DecOffer: its lost4 and lost_season negated into delta_next4 and delta_season, fields and gap
    not recorded (None); lost8 and bench are dropped (bench is a Delta of 0)."""
    if set(obj) != set(DEC_OFFER_V1):
        raise StoreError("dec_offer row has fields %s, expected %s" % (sorted(obj), sorted(DEC_OFFER_V1)))
    def negated(x: float | None) -> float | None:
        return None if x is None else 0.0 - x
    return DecOffer(**{f: obj[f] for f in ("cut", "player", "offer_id", "created_at", "offer", "value", "ratio", "percentile",
                                           "offers_seen", "funds", "trend")},
                    delta_next4=negated(obj["lost4"]), delta_season=negated(obj["lost_season"]), fields=None, gap=None)


def _cash_loss_v1(obj: Mapping[str, Any]) -> CashLossRow:
    """A version 1 cash_loss row as a CashLossRow: the base is the club's own (cash, at and slope repeated)."""
    fields = CashLossRow._fields[:-3]
    if set(obj) != set(fields):
        raise StoreError("cash_loss row has fields %s, expected %s" % (sorted(obj), sorted(fields)))
    return CashLossRow(**obj, base_cash=obj["cash"], base_at=obj["at"], base_slope=obj["slope"])


READERS: Mapping[tuple[str, int], Callable[[Mapping[str, Any]], Any]] = {
    (name, v): _read_v1(name) for name, v in LATEST.items()} | {("dec_opportunity", 1): _read_v1("dec_opportunity", ("net",)), ("params", 1): _read_v1("params", ("se", "rev")), ("dec_offer", 1): _dec_offer_v1, ("dec_offer", 2): _read_v1("dec_offer", ("verdict", "reserve")),
    ("place_dry", 1): _read_v1("place_dry", ("stale", "age_min", "would_have")), ("place_dry", 2): _read_v1("place_dry", ("would_have",)),
    ("cash_loss", 1): _cash_loss_v1}


def header(kind: str) -> str:
    """The first line of a kind's file (newline-terminated)."""
    return json.dumps({"format": kind, "v": LATEST[kind]}) + "\n"


def parse_header(line: bytes, kind: str) -> int:
    """The version a file's first line declares; StoreError when it is not a header of that kind."""
    try:
        head = json.loads(line)
    except ValueError:
        head = None
    if not isinstance(head, dict) or head.get("format") != kind or not isinstance(head.get("v"), int):
        raise StoreError("not a %s file: first line is %r" % (kind, line[:60]))
    version: int = head["v"]
    if (kind, version) not in READERS:
        raise StoreError("%s file is version %d; this code reads %s" % (
            kind, version, sorted(v for k, v in READERS if k == kind)))
    return version


def encode(row: NamedTuple) -> str:
    """One row as a line of JSON (newline-terminated), keys the field names."""
    return json.dumps(row._asdict()) + "\n"


def decode(kind: str, version: int, line: bytes) -> Any:
    """A line of a kind's file at that version as the current NamedTuple; StoreError when it is torn or wrong."""
    if not line.endswith(b"\n"):
        raise StoreError("line is cut short (no newline): %r" % line[-40:])
    try:
        obj = json.loads(line)
    except ValueError as e:
        raise StoreError("line is not JSON (%s): %r" % (e, line[:60])) from None
    if not isinstance(obj, dict):
        raise StoreError("line is not an object: %r" % line[:60])
    return READERS[(kind, version)](obj)


def grade_cell_array(rows: Iterable[GradeCell]) -> npt.NDArray[Any]:
    """The rows (one run's) as a GRADE_CELL_DTYPE array; plays None becomes NaN. A player longer than PLAYER_BYTES
    in UTF-8 is a StoreError."""
    def cells() -> Iterator[tuple[int, int, bytes, float, float, int]]:
        for r in rows:
            name = r.player.encode()
            if len(name) > PLAYER_BYTES:
                raise StoreError("player %r is longer than %d bytes" % (r.player, PLAYER_BYTES))
            yield (r.from_j, r.jornada, name, r.predicted, float("nan") if r.plays is None else r.plays, r.flagged)
    return np.fromiter(cells(), dtype=GRADE_CELL_DTYPE)


def grade_cell_rows(cells: npt.NDArray[Any], run_id: int) -> Iterator[GradeCell]:
    """An array's rows as GradeCell tuples of that run, in order; NaN plays is None."""
    for c in cells:
        plays = float(c["plays"])
        yield GradeCell(run_id, int(c["from_j"]), int(c["jornada"]), bytes(c["player"]).decode(),
                        float(c["predicted"]), None if plays != plays else plays, int(c["flagged"]))


class Latest(NamedTuple):
    """A key's newest measure_log row and the one before it (None when there is only one)."""
    last: MeasureLog
    previous: MeasureLog | None


def latest(rows: Iterable[MeasureLog], key: Callable[[MeasureLog], Hashable]) -> dict[Hashable, Latest]:
    """Per key, the newest row by (at, position in rows) and the one before it."""
    kept: dict[Hashable, list[tuple[str, int, MeasureLog]]] = {}
    for position, r in enumerate(rows):
        pair = kept.setdefault(key(r), [])
        pair.append((r.at, position, r))
        pair.sort(key=lambda t: t[:2])
        del pair[:-2]
    return {k: Latest(v[-1][2], v[-2][2] if len(v) > 1 else None) for k, v in kept.items()}


def change(pair: Latest) -> float | None:
    """The newest value less the previous one; None when there is no previous."""
    return None if pair.previous is None else pair.last.value - pair.previous.value


def _selftest() -> None:
    sample: dict[str, Any] = {
        "runs": Run(7, "2026-11-01T10:00:00Z", "2026-11-01T10:00:00Z", "service", "abc1234", None, None, 12.5),
        "run_measures": RunMeasure(7, "board", "secs", 0.1 + 0.2),
        "measure_log": MeasureLog("2026-11-01T10:00:00Z", "abc1234", "accuracy", "rmse@5", 1 / 3),
        "params": Param(7, "auction", "", 5e-324, "fitted", None, 1 / 3, 2),
        "auction_calibration": AuctionCalibration(7, "all", "0.1-0.2", 12, 0.15, 1e300, 1),
        "auction_brier": AuctionBrier(7, "all", 30, float("inf"), -0.0),
        "grade_cell": GradeCell(7, 3, 4, "Pedri ñ", 2.5, None, 1),
        "dec_opportunity": DecOpportunity("2026-11-01T1000Z", "Pedri", "MED", "open", None, None, 4, None, 1.5,
                                          None, None, None, 4.2, 0.3, None),
        "dec_offer": DecOffer("2026-11-01T1000Z", "Pedri", "49892747", "2026-11-01T09:00:00Z", 6795815.0, 1 / 3, None, 0.1 + 0.2,
                              752, 0.0, -0.0, True, "14;15", "Gavi;Raphinha", None, "wait", 1.5e6),
        "place_dry": PlaceDry("2026-11-01T20:00Z", "2026-11-01T21:06:00Z", "2026-11-01", 1, "Pedri ñ", "m1", 1 / 3, 0.1 + 0.2, None, None, False, "x"),
        "sale_score": SaleScore(7, "m1", "eleven-proxy bound", "season", 12, -3.5, -0.25, -9.0, 2.0, -11.5, 4.5),
        "price_grade": PriceGrade(7, ">30M", "rise", 14, "episodes", 120, 40, 0.69, 0.55, 0.82, None, 1 / 3),
        "dec_swap": DecSwap("2026-11-01T1000Z", "Pedri", None, "MED", True, 2e7, -0.1, 0.7, -0.07, None, None, None, None, None, None, None, 26, 0.045, 1 / 3,
                            None, None, None, 0.1 + 0.2, None, None, None, None),
        "title_odds": TitleOddsRow("2026-11-01T1000Z", "Ana ñ", 700.0, 1 / 3, 0.0015, 2400.5, 100.0, "Bo", -300.0, -200.0, -100.0, 0.1 + 0.2, 90.0, 20, 4,
                                   "2026-12-01T1959Z", '{"Bo": 0.25}', 1.7, 6, 0.75, 13, 40000, 164),
        "conduct": Conduct("2026-11-01T1000Z", "raise", "Pedri ñ", 1 / 3, 0.1 + 0.2, None, "2026-11-01T2024Z", "2026-11-01T0900Z", 3, "placed", "2026-11-01T1100Z", "2026-11-01T1130Z", 1.5e7,
                        "2026-11-01T2019Z", True),
        "lock_check": LockCheck("2026-11-01T1700Z", 9, -1 / 3, 11, 0.1 + 0.2, 0.0, True),
        "cash_loss": CashLossRow("2026-11-01T1000Z", "2026-11-01T1700Z", -1 / 3, 0.1 + 0.2, 0.0, 1.0, -2e7, 1 / 3, 1e-7)}
    assert set(sample) == set(KINDS) == set(LATEST), "every kind has a sample, a spec and a version"
    for kind, row in sample.items():
        assert type(row) is KINDS[kind].row, kind
        if kind == "grade_cell":
            back = list(grade_cell_rows(grade_cell_array([row]), row.run_id))[0]
        else:
            back = decode(kind, parse_header(header(kind).encode(), kind), encode(row).encode())
        assert back == row, (kind, back, row)
        assert [type(a) for a in back] == [type(a) for a in row], "types, so None stays None and 1.0 stays a float"
    paired = DecSwap("2026-11-01T1000Z", "Pedri", "Gavi", "MED", False, 2e7, -0.1, 0.7, -0.07, 1.5e7, 1.4e7, "2026-11-02T2100Z", -0.02, 1.0, -0.02, 3.5, 26, 0.045,
                     1 / 3, 1.5e7, 0.6, -2.0, 1 / 3, 0.1, 4.0, 4.1, 0.8)
    p1 = b'{"run_id": 7, "component": "odds", "term": "a", "value": 0.5, "kind": "fitted", "n": 3}\n'
    assert decode("params", 1, p1) == Param(7, "odds", "a", 0.5, "fitted", 3, None, 0), "a version 1 params row reads as se None, rev 0"
    assert decode("params", 2, encode(Param(7, "odds", "a", 0.5, "fitted", 3)).encode()) == Param(7, "odds", "a", 0.5, "fitted", 3, None, 0)
    p2 = p1.replace(b'"n": 3}', b'"n": 3, "se": 1.0, "rev": 1}')
    assert decode("params", 2, p2) == Param(7, "odds", "a", 0.5, "fitted", 3, 1.0, 1)
    for version, line in ((2, p1), (1, p2)):
        try:
            decode("params", version, line)
        except StoreError:
            pass
        else:
            raise AssertionError("a params row with the fields of the other version is refused")
    assert decode("dec_swap", 1, encode(paired).encode()) == paired and [type(a) for a in decode("dec_swap", 1, encode(paired).encode())] == [type(a) for a in paired], \
        "a swap with its buy round-trips, types kept"
    v1 = {"cut": "2026-11-01T1000Z", "player": "Pedri", "offer_id": "9", "created_at": "c", "offer": 2.0, "value": 1.5, "ratio": None,
           "percentile": 0.5, "offers_seen": 4, "lost4": 1.5, "lost8": None, "lost_season": 0.0, "funds": "Gavi", "bench": True, "trend": 0.25}
    up = decode("dec_offer", parse_header(b'{"format": "dec_offer", "v": 1}', "dec_offer"), (json.dumps(v1) + "\n").encode())
    assert up == DecOffer("2026-11-01T1000Z", "Pedri", "9", "c", 2.0, 1.5, None, 0.5, 4, -1.5, 0.0, None, None, "Gavi", 0.25, None, None), \
        "an old row reads as a DecOffer: the loss negated into the Delta, fields and gap not recorded"
    v2 = {f: getattr(up, f) for f in DecOffer._fields[:-2]}
    assert decode("dec_offer", 2, (json.dumps(v2) + "\n").encode()) == up, "a version 2 row reads as a DecOffer with no verdict or reserve"
    assert LATEST["dec_offer"] == 3 and parse_header(header("dec_offer").encode(), "dec_offer") == 3
    try:
        decode("dec_offer", 2, (json.dumps(v2 | {"verdict": "hold"}) + "\n").encode())
    except StoreError:
        pass
    else:
        raise AssertionError("a version 2 row with a version 3 field is refused")
    try:
        decode("dec_offer", 1, (json.dumps(v1 | {"delta_next4": 1.0}) + "\n").encode())
    except StoreError:
        pass
    else:
        raise AssertionError("a version 1 row with a version 2 field is refused")
    c1 = {"cut": "c", "lock": "l", "cash": -1.5, "at": 0.25, "slope": 0.0, "p_short": 1.0}
    assert decode("cash_loss", 1, (json.dumps(c1) + "\n").encode()) == CashLossRow("c", "l", -1.5, 0.25, 0.0, 1.0, -1.5, 0.25, 0.0), "a version 1 cash_loss row reads with the base as the club"
    assert LATEST["cash_loss"] == 2 and parse_header(header("cash_loss").encode(), "cash_loss") == 2
    try:
        decode("cash_loss", 1, (json.dumps(c1 | {"base_at": 1.0}) + "\n").encode())
    except StoreError:
        pass
    else:
        raise AssertionError("a version 1 cash_loss row with a version 2 field is refused")
    for x in (0.1 + 0.2, float("nan"), -0.0, 1.7976931348623157e308):
        got = decode("run_measures", 1, encode(RunMeasure(1, "s", "m", x)).encode()).value
        assert np.float64(got).tobytes() == np.float64(x).tobytes(), "float bits survive the line format"

    for torn in (b'{"run_id": 1, "stage": "s", "measure": "m", "va', b'{"run_id": 1}\n', b"[1]\n", b'{"run_id": 1, "stage": "s", "measure": "m", "value": 1.0}'):
        try:
            decode("run_measures", 1, torn)
        except StoreError as e:
            assert str(e), "a readable message"
        else:
            raise AssertionError("accepted %r" % torn)
    for bad in (b'{"format": "params", "v": 1}', b'{"format": "run_measures", "v": 99}', b"nonsense"):
        try:
            parse_header(bad, "run_measures")
        except StoreError:
            pass
        else:
            raise AssertionError("accepted header %r" % bad)

    long_name = GradeCell(1, 1, 1, "x" * (PLAYER_BYTES + 1), 1.0, None, 0)
    try:
        grade_cell_array([long_name])
    except StoreError:
        pass
    else:
        raise AssertionError("a player that does not fit is refused, not cut")

    import random
    rng = random.Random(5)
    log = [MeasureLog("2026-11-%02dT00:00:00Z" % rng.randint(1, 4), "sha%d" % i, rng.choice(["accuracy", "sale_grade"]),
                      rng.choice("abc"), rng.random()) for i in range(300)]
    expected: dict[tuple[str, str], tuple[Any, ...]] = {}
    for measure, key in {(r.measure, r.key) for r in log}:
        rows_of_key = [r for r in log if (r.measure, r.key) == (measure, key)]
        order = sorted(range(len(rows_of_key)), key=lambda i: (rows_of_key[i].at, i))
        new, old = rows_of_key[order[-1]], (rows_of_key[order[-2]] if len(order) > 1 else None)
        expected[(measure, key)] = (new.value, new.at, new.commit_sha, old and old.value, old and old.at, old and old.commit_sha,
                                    None if old is None else new.value - old.value)
    got = {k: (p.last.value, p.last.at, p.last.commit_sha, p.previous.value if p.previous else None,
               p.previous.at if p.previous else None, p.previous.commit_sha if p.previous else None, change(p))
           for k, p in latest(log, lambda r: (r.measure, r.key)).items()}
    assert got == expected and len(got) == 6, "latest is each key's newest row and the one before it, ties by position"
    assert latest([], lambda r: r.key) == {}
    only = latest(log[:1], lambda r: r.key)[log[0].key]
    assert only.previous is None and change(only) is None


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        _selftest()
