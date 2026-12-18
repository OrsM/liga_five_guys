"""The one module that reads storage for the sweep (ingest): the observations and the identity from the parse cache
(parsed.py: parsed.jsonl and snapindex.json under ingest.TIDY), the league, the model's knobs, and the opportunity
records of earlier live runs (the store), read once into a Loaded, from which every cut's decision is
a pure function of the World (decision.decision_at). A change of storage changes this file only.
Contract: load(cfg, cut, paths, previous) reads the files once and gives the same Loaded for the same files and cut;
loaded(obs, cfg, cut, previous) is the same from Observations already built; replay_cuts(obs, since) are the cuts a
replay runs at, by rule replay_cuts_are_app_snapshots.
Named rules, each tested:
  newest_snapshot_at_the_cut: with a cut, the tables of SNAPSHOT_FOLDED hold each source's newest snapshot at or
    before the cut and nothing older (their only readers keep just that); every other table is read whole.
  identity_from_the_observations: the identity is identity.identity_of of the kept identities and the app links of all
    the observations (before the fold), the crosswalk read at the cut (the end of time when none): nothing is stored.
  identity_reads_each_handle_once: a line-ups row whose handle (slug, name, team) an earlier row has adds nothing to the
    identity, so identity_in of handles_once(obs) is identity_in(obs).
  registry_computed_once: the registry with its app ids is identity.registered(obs), kept on obs: every loaded, identity_in
    and crosswalk of one Observations reads the one computation, whatever the cut.
  replay_cuts_are_app_snapshots: the distinct observed_at stamps of the api_teams snapshots, from since on, in order.
  opportunity_latest_by_cut_and_player: of the opportunity records of every published run, a cut's player has the row of
    the latest run that kept him; the rows come by cut then player.
  snapshots_are_of_the_whole: Loaded.snapshots are source_health.snapshots_of the whole observations up to the cut, before the
    fold of SNAPSHOT_FOLDED cuts three of the sources down to their newest snapshot.
  fitted_is_read_at_the_cut: with a stamp cut, Loaded.fitted is fitted.fitted_before over the measured params rows of the
    store's runs whose as_of is in [cut - the longest max_age_days of PRIORS, cut) and nothing older, equal to the read of
    all rows of those runs; a store grown after
    the cut gives the same Loaded.fitted, and a run's own rows are never read by it. daily_opportunities keeps its own string comparison of as_of.
  newest_evidence_ends_the_walk: the runs of that window are read newest first (as_of, then run_id) and only their lines
    holding a measured row are decoded; the walk ends at the first run after which every name has evidence, so the runs
    opened are those from the newest back to that one (the whole window when some name has none).
  replay_reads_priors: with no cut, a cut that is no stamp, or from loaded(), Loaded.fitted reads every name's prior and the
    store is not read; only load() with a stamp cut reads it.
  health_at_judges_what_was_seen: health_at(loaded, cut) is source_health.parser_health of the snapshots not after the cut."""
from __future__ import annotations

import contextlib
from collections.abc import Iterable, Iterator, Mapping
from datetime import timedelta
from types import MappingProxyType
from pathlib import Path
from typing import Any, NamedTuple

import ingest
from ffcore.source_health import Health, Snapshot, parser_health, snapshots_of
from ffcore import fitted, forecast_facts, identity, league, ledger, parsed, rules, store
from ffcore import observations as ob
from ffcore.current import Identity
from ffcore.fitted import Read
from ffcore.parse import snapshot_stamp
from ffcore.records import DecOpportunity, Param, Run
from ffcore.rules import PRIORS, Name, Prior

__all__ = ["SNAPSHOT_FOLDED", "Loaded", "identity_in", "handles_once", "folded", "previous_opportunities", "daily_opportunities", "snapshots_in", "health_at", "load",
           "loaded", "replay_cuts", "fitted_at", "fitted_over", "runs_before", "estimate", "PRIOR_READS"]

SNAPSHOT_FOLDED = ("lineups", "api_lineup", "api_standings")

MEASURED = b'"measured"'
PRIOR_READS: Mapping[Name, Read] = MappingProxyType(fitted.fitted_before((), (), "2000-01-01T0000Z"))


class Loaded(NamedTuple):
    """Everything a decision reads that is not the World's fold of the observations."""
    obs: ob.Observations
    identity: Identity
    league: ledger.League
    knobs: forecast_facts.Knobs
    previous: tuple[DecOpportunity, ...]
    snapshots: tuple[Snapshot, ...] = ()
    fitted: Mapping[Name, Read] = PRIOR_READS


def runs_before(cut: str, days: float) -> list[Run]:
    """The store's runs whose as_of (a stamp) is at or after cut - days and strictly before cut, by run_id; none for a cut
    that is no stamp."""
    end = snapshot_stamp(cut)
    if end is None:
        return []
    start = end - timedelta(days=days)
    return [r for r in store.runs() if (at := snapshot_stamp(r.as_of)) is not None and start <= at < end]


def fitted_at(cut: str | None, table: Mapping[Name, Prior] = PRIORS) -> Mapping[Name, Read]:
    """What each store name of table reads at the cut (rule fitted_is_read_at_the_cut); its prior with no cut or a cut that is
    no stamp (rule replay_reads_priors), the store unread. Walks the window newest first (rule newest_evidence_ends_the_walk)."""
    if cut is None or snapshot_stamp(cut) is None:
        return PRIOR_READS
    window = runs_before(cut, max((p.max_age_days for p in table.values() if p.source == "store"), default=0.0))
    rows: list[Param] = []
    walked: list[Run] = []
    for r in sorted(window, key=lambda r: (snapshot_stamp(r.as_of), r.run_id), reverse=True):
        walked.append(r)
        seen = [p for p in store.run_records(r.run_id, "params", MEASURED) if p.kind == "measured"]
        if seen:
            rows += seen
            if all(read.run_id is not None for read in fitted.fitted_before(rows, walked, cut, table=table).values()):
                break
    return fitted.fitted_before(rows, walked, cut, table=table)


def fitted_over(cuts: Iterable[str | None], table: Mapping[Name, Prior] = PRIORS) -> dict[str | None, Mapping[Name, Read]]:
    """For every cut, exactly fitted_at(cut, table), the store walked once: store.runs() once and the measured rows of each run
    inside the union of the cuts' windows decoded once. A cut reads only runs strictly before it, so a run or row at or after a
    cut never influences it; a cut that is no stamp reads PRIOR_READS."""
    cuts = list(cuts)
    longest = max((p.max_age_days for p in table.values() if p.source == "store"), default=0.0)
    stamped = {c: at for c in cuts if c is not None and (at := snapshot_stamp(c)) is not None}
    if not stamped:
        return {c: PRIOR_READS for c in cuts}
    low, high = min(stamped.values()) - timedelta(days=longest), max(stamped.values())
    window = sorted(((at, r) for r in store.runs() if (at := snapshot_stamp(r.as_of)) is not None and low <= at < high),
                    key=lambda t: (t[0], t[1].run_id))
    rows = {r.run_id: [p for p in store.run_records(r.run_id, "params", MEASURED) if p.kind == "measured"] for _, r in window}
    out: dict[str | None, Mapping[Name, Read]] = {}
    for c in cuts:
        if c not in stamped:
            out[c] = PRIOR_READS
            continue
        end = stamped[c]
        seen = [r for at, r in window if end - timedelta(days=longest) <= at < end]
        out[c] = fitted.fitted_before([p for r in seen for p in rows[r.run_id]], seen, c, table=table)
    return out


def estimate(loaded: Loaded, name: Name) -> float:
    """The value the decision reads for name: loaded.fitted[name].value (KeyError for a name with no Read)."""
    return loaded.fitted[name].value


def previous_opportunities() -> tuple[DecOpportunity, ...]:
    """The opportunity records live runs kept of the newest cut (rule opportunity_latest_by_cut_and_player: a later run's
    row of a player replaces an earlier one's), by player; none with no record."""
    newest = ""
    kept: dict[str, DecOpportunity] = {}
    for o in store.records("dec_opportunity"):
        if o.cut > newest:
            newest, kept = o.cut, {}
        if o.cut == newest:
            kept[o.player] = o
    return tuple(kept[p] for p in sorted(kept))


def daily_opportunities(since: str, until: str) -> tuple[DecOpportunity, ...]:
    """The opportunity records of the newest run of each day (the date of its as_of) among the runs with since <= as_of <
    until that kept some, by day; none with no record."""
    kept: dict[str, tuple[DecOpportunity, ...]] = {}
    for r in sorted((r for r in store.runs() if since <= r.as_of < until), key=lambda r: r.as_of, reverse=True):
        if r.as_of[:10] not in kept:
            rows = tuple(store.records("dec_opportunity", r.run_id))
            if rows:
                kept[r.as_of[:10]] = rows
    return tuple(o for day in sorted(kept) for o in kept[day])


def identity_in(obs: ob.Observations, cut: str | None = None) -> Identity:
    """Who each player is, from all of obs (rule identity_from_the_observations)."""
    thin = handles_once(obs)
    people = identity.slugged(identity.registered(obs), thin, identity.END_OF_TIME if cut is None else cut)
    return identity.identity_of(identity.ff_identity_now(thin, people), identity.app_player(people))


def handles_once(obs: ob.Observations) -> ob.Observations:
    """obs with only the first line-ups row of each handle in rows_of order (rule identity_reads_each_handle_once)."""
    first: dict[identity.Handle, Any] = {}
    for r in ob.rows_of(obs, "lineups"):
        first.setdefault(identity.handle_of(r), r)
    return ob.Observations({**obs.tables, **ob.of({"lineups": first.values()}).tables})


def folded(obs: ob.Observations, cut: str | None) -> ob.Observations:
    """obs with the tables of SNAPSHOT_FOLDED cut down by rule newest_snapshot_at_the_cut (obs itself without a cut)."""
    if cut is None:
        return obs
    newest = {name: ob.newest_rows(ob.as_of(obs, name, cut)) for name in SNAPSHOT_FOLDED}
    return ob.Observations({**obs.tables, **ob.of(newest).tables})


def snapshots_in(obs: ob.Observations, cut: str | None) -> tuple[Snapshot, ...]:
    """source_health.snapshots_of obs up to the cut (all of them without one)."""
    return snapshots_of(obs, identity.END_OF_TIME if cut is None else cut)


def health_at(loaded: Loaded, cut: str) -> tuple[Health, ...]:
    """The status of each source at the cut (rule health_at_judges_what_was_seen)."""
    return parser_health((s for s in loaded.snapshots if s.at <= cut), cut)


def assembled(obs: ob.Observations, who: Identity, cfg: league.Config, previous: tuple[DecOpportunity, ...],
              snapshots: tuple[Snapshot, ...] = (), reads: Mapping[Name, Read] = PRIOR_READS) -> Loaded:
    return Loaded(obs, who, ledger.League(cfg.me, cfg.budget), forecast_facts.knobs(), previous, snapshots, reads)


def loaded(obs: ob.Observations, cfg: league.Config, cut: str | None = None,
           previous: tuple[DecOpportunity, ...] = (), reads: Mapping[Name, Read] = PRIOR_READS) -> Loaded:
    """The Loaded of obs at the cut: the folded observations, their identity, the league cfg names, the model's knobs and
    the opportunity records previous, the snapshots of the whole obs (rule snapshots_are_of_the_whole) and the reads (the
    priors by default: the store is not read here)."""
    return assembled(folded(obs, cut), identity_in(obs, cut), cfg, previous, snapshots_in(obs, cut), reads)


def load(cfg: league.Config, cut: str | None = None, paths: parsed.Paths | None = None,
         previous: tuple[DecOpportunity, ...] = (), obs: ob.Observations | None = None) -> Loaded:
    """loaded of obs, or of the files at paths (parsed.paths_in() when None) read once when obs is None: the same Loaded
    whichever, if obs is what parsed.read gives of those files, with fitted = fitted_at(cut); previous are the opportunity records
    (previous_opportunities of the store) a board needs, none for a replay."""
    return loaded(parsed.read(paths or parsed.paths_in()) if obs is None else obs, cfg, cut, previous, fitted_at(cut))


def replay_cuts(obs: ob.Observations, since: str) -> list[str]:
    """The cuts a replay runs at: the distinct observed_at of the api_teams snapshots in obs that are not before since
    (a stamp of the tables, "" for all), in order."""
    return sorted({at for at in ob.stamps_of(obs, "api_teams") if at >= since})


def _selftest() -> None:
    market = [ob.Market(at, "ff", 5.0, "p1", "DEL", "RMA", "Ana Lopez") for at in ("2026-08-17T1800Z", "2026-08-18T1800Z")]
    teams = [ob.ApiTeams("2026-08-18T1800Z", "laliga", 5.0, 0.0, 0.0, "a1", "", "ann", "Ana Lopez", "", "", "t1")]
    spotted = [ob.Lineups("2026-08-18T1800Z", "a", 50.0, slug, name, team, "", "")
               for slug, name, team in (("s1", "Ana Lopez", "c1"), ("s2", "Nobody Known", "c2"))]
    obs = ob.of({"market": market, "api_teams": teams, "lineups": spotted})
    assert identity_in(obs) == Identity({("s1", "Ana Lopez", "c1"): "p1"}, {"a1": "p1"}), "identity_from_the_observations"
    held = (DecOpportunity("2026-08-19T0000Z", "b", "MED", "market", 1.0, None, 1, "x", 2.0, None, None, None, None, None, None),)
    got = loaded(obs, league.Config("ann", 5.0), None, held)
    assert got.league == ledger.League("ann", 5.0) and got.knobs == forecast_facts.knobs() and got.previous == held
    assert got.obs == obs and got.identity == identity_in(obs)
    more = [ob.Lineups(at, "a", 50.0, slug, name, team, "", "") for at in ("2026-08-18T1900Z", "2026-08-19T1800Z")
            for slug, name, team in (("s1", "Ana Lopez", "c1"), ("", "Ana Lopez", "c1"), ("s2", "Nobody Known", "c2"))]
    repeated = ob.of({"market": market, "api_teams": teams, "lineups": [*spotted, *more]})
    thin = handles_once(repeated)
    assert len(ob.rows_of(thin, "lineups")) == 3 and ob.rows_of(thin, "market") == ob.rows_of(repeated, "market"), \
        "identity_reads_each_handle_once"
    for cut in (None, "2026-08-17T0000Z", "2026-08-18T1800Z", "2026-08-19T0000Z"):
        assert identity_in(thin, cut) == identity_in(repeated, cut), ("identity_reads_each_handle_once", cut)
        assert identity.crosswalk(thin, cut or "9") == identity.crosswalk(repeated, cut or "9"), cut
    snaps = ob.of({"api_teams": [ob.ApiTeams(at, "laliga", 0.0, 0.0, 0.0, "a1", "", "ann", "", "", "", "t1")
                                 for at in ("2026-08-19T0000Z", "2026-08-18T0000Z", "2026-08-19T0000Z",
                                            "2026-08-17T0000Z")]})
    assert replay_cuts(snaps, "2026-08-18") == ["2026-08-18T0000Z", "2026-08-19T0000Z"], "replay_cuts_are_app_snapshots"
    _selftest_files()
    _selftest_newest_snapshot()
    _selftest_previous()
    _selftest_fitted()
    _selftest_walk()
    _selftest_over()
    print("ffcore.loader self-test OK")


@contextlib.contextmanager
def _scratch_store() -> Iterator[str]:
    """A temporary directory under ~/.cache whose data/ is the FF_ROOT (so an empty store) for the block."""
    import os
    import tempfile
    with tempfile.TemporaryDirectory(dir=Path.home() / ".cache") as tmp:
        kept = os.environ.get("FF_ROOT")
        os.environ["FF_ROOT"] = str(Path(tmp) / "data")
        try:
            yield tmp
        finally:
            store.clear()
            if kept is None:
                os.environ.pop("FF_ROOT")
            else:
                os.environ["FF_ROOT"] = kept


def _selftest_files() -> None:
    """load over a parse cache and a snapshot index gives loaded over the rows parsed.read makes of them."""
    import json

    from sources import source
    row = {"source": "ff", "ff_id": "p1", "value": "5", "position": "DEL", "club": "RMA", "name": "Ana Lopez"}
    with _scratch_store() as tmp:
        paths = parsed.paths_in(Path(tmp))
        paths.cache.write_text(json.dumps({"k": "c1:%s" % ingest.fingerprint(source("market").parse), "r": [row]}) + "\n",
                               encoding="utf-8")
        paths.snaps.write_text(json.dumps({"snaps": {"2026-08-18T1800Z": {"size": 0, "pages": {"market": ["c1", "x"]}}}}),
                               encoding="utf-8")
        cfg = league.Config("ann", 5.0)
        got = load(cfg, None, paths)
        whole = parsed.read(paths)
        assert [r.ff_id for r in ob.rows_of(got.obs, "market")] == ["p1"] and got == loaded(whole, cfg)
        assert all(load(cfg, cut, paths) == load(cfg, cut, obs=whole) for cut in (None, "2026-08-18T1800Z", "2026-08-01T0000Z")), \
            "load_of_obs_is_load_of_the_files"
        assert all(ob.rows_of(parsed.read(paths, [t]), t) == ob.rows_of(whole, t) for t in ob.TABLES), \
            "a table read alone has the rows it has in the read of all"


def _selftest_newest_snapshot() -> None:
    """Rule newest_snapshot_at_the_cut on the scratch league with older, newer and later snapshots of the folded
    tables: at each of two cuts they hold each source's newest snapshot at or before it and decision_at over that
    equals decision_at over the full load."""
    from ffcore import state
    from decision import decision_at
    from ffcore.decision_facts import _APP, _CUTS, _ST, _LATER, _scratch, _standing, _tables

    def lineup(at: str, source: str) -> ob.ApiLineup:
        return ob.ApiLineup(at, source, 1.0, 0.0, "a1", "d1", "4-4-2", "", "")

    def spotted(at: str, source: str) -> ob.Lineups:
        return ob.Lineups(at, source, 50.0, "s1", "N1", "c1", "", "")
    tables = _tables()
    older = "2026-08-18T1700Z"
    tables["api_standings"] += [_standing("t-ann", "u1", "ann", 7.0, older), _standing("t-ann", "u1", "ann", 55.0, _CUTS[2]),
                                _standing("t-ann", "u1", "ann", 99.0, _LATER)]
    tables["api_lineup"] = [lineup(at, source) for at in (older, _ST, _CUTS[2], _LATER) for source in ("laliga", "other")]
    tables["lineups"] = [spotted(at, source) for at in (older, _ST, _CUTS[2], _LATER) for source in ("a", "b")]
    whole = ob.of(tables)
    ident = Identity({}, _APP)
    lg = ledger.League(_scratch()[2].me, _scratch()[2].budget)
    full = Loaded(whole, ident, lg, forecast_facts.knobs(), ())
    assert all(len(ob.rows_of(folded(whole, None), name)) == len(tables[name]) for name in ob.TABLES), "no cut loads every row"
    for cut in _CUTS[1:]:
        cut_loaded = Loaded(folded(whole, cut), ident, lg, forecast_facts.knobs(), ())
        for name in SNAPSHOT_FOLDED:
            newest = {src: max(r.observed_at for r in tables[name] if r.source == src and r.observed_at <= cut)
                      for src in {r.source for r in tables[name]}}
            assert sorted(map(tuple, ob.rows_of(cut_loaded.obs, name))) == sorted(
                tuple(r) for r in tables[name] if r.observed_at == newest[r.source]), (name, cut)
        for name in set(ob.TABLES) - set(SNAPSHOT_FOLDED):
            assert ob.rows_of(cut_loaded.obs, name) == ob.rows_of(full.obs, name), name
        assert decision_at(cut_loaded, state.world_at(cut_loaded.obs, cut)) == decision_at(
            full, state.world_at(full.obs, cut)), cut
    kept = loaded(whole, league.Config(), _CUTS[2])
    assert {older, _ST, _CUTS[2]} <= {s.at for s in kept.snapshots if s.src == "lineups"} and \
        len(set(ob.stamps_of(kept.obs, "lineups"))) == 1 and kept.snapshots == snapshots_in(whole, _CUTS[2]), \
        "snapshots_are_of_the_whole: the folded table holds one snapshot, the snapshots all up to the cut"
    early = loaded(whole, league.Config())
    assert health_at(early, older) == parser_health(snapshots_in(whole, older), older) and \
        health_at(early, _CUTS[2]) == parser_health(snapshots_in(whole, _CUTS[2]), _CUTS[2]), \
        "health_at_judges_what_was_seen: a cut sees none of the snapshots after it"


def _selftest_previous() -> None:
    """Rule opportunity_latest_by_cut_and_player: over published runs the later one's row of a cut's player replaces
    the earlier one's, and only the newest cut's rows are kept (the newest cut, not the newest run's), by player; no
    store is no records."""
    import os
    import tempfile

    from ffcore.records import DecOpportunity, Run

    def record(cut: str, player: str, gain: float) -> DecOpportunity:
        return DecOpportunity(cut, player, "MED", "market", 1.0, None, 1, None, gain, None, None, None, None, None, None)

    def run(i: int) -> Run:
        return Run(i, "t", "a", "service", "c", "f", 1, 1.0)
    with tempfile.TemporaryDirectory() as tmp:
        kept = os.environ.get("FF_ROOT")
        os.environ["FF_ROOT"] = str(Path(tmp) / "data")
        try:
            assert previous_opportunities() == ()
            store.publish(run(1), dec_opportunity=[record("2026-08-02T0000Z", "b", 1.0), record("2026-08-01T0000Z", "a", 2.0)])
            store.publish(run(2), dec_opportunity=[record("2026-08-02T0000Z", "b", 3.0), record("2026-08-02T0000Z", "c", 4.0)])
            assert [(o.cut[:10], o.player, o.gain) for o in previous_opportunities()] == [
                ("2026-08-02", "b", 3.0), ("2026-08-02", "c", 4.0)]
            store.publish(run(3), dec_opportunity=[record("2026-08-01T0000Z", "z", 5.0)])
            assert [(o.cut[:10], o.player) for o in previous_opportunities()] == [("2026-08-02", "b"), ("2026-08-02", "c")], \
                "the newest cut, not the newest run's"
            store.publish(Run(4, "t", "2026-08-03T0900Z", "service", "c", "f", 1, 1.0), dec_opportunity=[record("2026-08-03T0900Z", "d", 1.0)])
            store.publish(Run(5, "t", "2026-08-03T2100Z", "service", "c", "f", 1, 1.0), dec_opportunity=[record("2026-08-03T2100Z", "e", 1.0)])
            store.publish(Run(6, "t", "2026-08-03T2200Z", "service", "c", "f", 1, 1.0))
            store.publish(Run(7, "t", "2026-08-04T0900Z", "service", "c", "f", 1, 1.0), dec_opportunity=[record("2026-08-04T0900Z", "f", 1.0)])
            assert [o.player for o in daily_opportunities("2026-08-03T0000Z", "2026-08-05T0000Z")] == ["e", "f"], \
                "a day is its newest run that kept rows"
            assert [o.player for o in daily_opportunities("2026-08-03T0000Z", "2026-08-04T0900Z")] == ["e"], "until is excluded"
        finally:
            store.clear()
            if kept is None:
                os.environ.pop("FF_ROOT")
            else:
                os.environ["FF_ROOT"] = kept


def _selftest_fitted() -> None:
    """Rules fitted_is_read_at_the_cut and replay_reads_priors: the Loaded.fitted of a store of runs, a store grown after the
    cut, the rows handed to fitted_before, and the priors-only reads of a replay."""
    import json
    from unittest import mock

    exists = rules.EXISTS
    cut = "2026-12-06T0904Z"
    longest = max(p.max_age_days for p in PRIORS.values() if p.source == "store")

    def run(i: int, at: str) -> Run:
        return Run(i, at, at, "service", "c", None, 1, 1.0)

    def row(i: int, value: float, kind: str = "measured") -> Param:
        return Param(i, "offer", "exists", value, kind, 100, 0.01, PRIORS[exists].rev)
    priors_only = {n: p.value for n, p in PRIORS.items() if p.source == "store"}
    with _scratch_store() as tmp:
        cfg, obs = league.Config("ann", 5.0), ob.of({})
        assert {n: r.value for n, r in fitted_at(cut).items()} == priors_only == {n: r.value for n, r in PRIOR_READS.items()}, "empty store"
        assert all(r.state == "prior-absent" for r in fitted_at(cut).values())
        recent, old = "2026-12-01T0900Z", "2026-01-01T0900Z"
        store.publish(run(1, old), params=[row(1, 0.1)])
        store.publish(run(2, recent), params=[row(2, 0.5), row(2, 0.6, "fitted"), row(2, 0.7, "constant")])
        handed: list[list[Param]] = []
        real = fitted.fitted_before

        def spy(rows: Iterable[Param], runs: Iterable[Run], at: str, **kw: Any) -> dict[Name, Read]:
            handed.append(list(rows))
            return real(handed[-1], runs, at, **kw)
        with mock.patch.object(fitted, "fitted_before", spy):
            got = fitted_at(cut)
        assert handed[-1] == [row(2, 0.5)], "only measured rows of runs inside the window are handed down"
        assert got[exists].measured == 0.5 and got[exists].run_id == 2 and got[exists].value == PRIORS[exists].value
        assert [r.run_id for r in runs_before(cut, longest)] == [2] and runs_before("nonsense", longest) == []
        assert [r.run_id for r in runs_before(cut, 400)] == [1, 2] and runs_before(recent, longest) == [], "strictly before the cut"
        store.publish(run(3, "2026-12-07T0900Z"), params=[row(3, 0.9)])
        store.publish(run(4, "2026-12-02T0900Z"), params=[row(4, 0.95)])
        assert fitted_at(cut)[exists].run_id == 4, "a backfilled earlier run is evidence for the cut"
        store.publish(Run(6, "2026-12-03T0900Z", "2026-12-03T0900Z", "service", "c", None, 0, 1.0), params=[row(6, 0.42)])
        assert fitted_at(cut)[exists].run_id == 6 and fitted_at(cut)[exists].measured == 0.42, "a run with ok 0 is evidence"
        store.publish(run(5, "2026-12-08T0900Z"), params=[row(5, 0.2)])
        assert fitted_at(cut) == fitted_at(cut) and fitted_at(cut)[exists].measured == 0.42, "a store grown after the cut reads the same"
        assert fitted_at("2026-12-07T0000Z")[exists].run_id == 6 and fitted_at("2026-12-09T0000Z")[exists].run_id == 5
        worldly = {n: p._replace(source="world") for n, p in PRIORS.items()}
        assert fitted_at(cut, {}) == {} == fitted_at(cut, worldly), "a table with no store name reads nothing and does not raise"
        assert fitted_at(None) is PRIOR_READS and fitted_at("nonsense") is PRIOR_READS, "replay_reads_priors"
        assert loaded(obs, cfg, cut).fitted is PRIOR_READS, "loaded never reads the store"
        assert Loaded(obs, Identity({}, {}), ledger.League("ann", 5.0), forecast_facts.knobs(), ()).fitted is PRIOR_READS
        paths = parsed.paths_in(Path(tmp))
        paths.cache.write_text("", encoding="utf-8")
        paths.snaps.write_text(json.dumps({"snaps": {}}), encoding="utf-8")
        assert load(cfg, None, paths).fitted is PRIOR_READS and load(cfg, cut, paths).fitted == fitted_at(cut)
        assert estimate(load(cfg, cut, paths), exists) == PRIORS[exists].value, "every name is shadow: the value is the prior"
        shown = load(cfg, cut, paths)
        assert all(estimate(shown, n) == p.value for n, p in PRIORS.items() if p.source == "store")
        store.publish(run(7, "2026-12-04T0900Z"), params=[row(7, 1.0)])
        capped = {exists: PRIORS[exists]._replace(live=True)}
        read = fitted_at(cut, capped)[exists]
        assert read.measured == 1.0 and read.state == "fitted" and PRIORS[exists].value <= read.value <= PRIORS[exists].hi, "a loader read of offer.exists is held to the Prior's hi however high the measurement"


def _selftest_walk() -> None:
    """Rule newest_evidence_ends_the_walk: over random histories (as_of and run_id in different orders, rows of every kind and
    rev, some names unmeasured) the walk reads what all rows of the window read, opens no run older than the one that
    completed the evidence, and with no evidence anywhere reads every run of the window."""
    import random
    from unittest import mock

    rng = random.Random(3)
    names = [("a", "x"), ("b", "y"), ("c", "z")]
    table = rules.priors([(n, Prior(0.5, 0.1, 0.0, 1.0, 5, 60.0, 1, False, "w")) for n in names])
    cut = "2026-12-06T0904Z"
    for trial in range(60):
        with _scratch_store():
            runs_ = rng.sample(range(1, 40), rng.randrange(1, 25))
            for i in runs_:
                at = "2026-%02d-%02dT%02d00Z" % (rng.choice((10, 11, 12)), rng.randrange(1, 28), rng.randrange(24))
                rows = [Param(i, *rng.choice(names), rng.random(), rng.choice(("measured", "measured", "fitted", "constant")),
                              rng.choice((1, 50)), rng.choice((None, 0.01, 0.2)), rng.choice((1, 1, 2))) for _ in range(rng.randrange(0, 6))]
                store.publish(Run(i, at, at, "service", "c", None, 1, 1.0), params=rows)
            window = runs_before(cut, 60.0)
            full = fitted.fitted_before([p for r in window for p in store.records("params", r.run_id)], window, cut, table=table)
            opened: list[int] = []
            real = store.run_records

            def counting(run_id: int, kind: str, containing: bytes = b"") -> Iterator[Any]:
                opened.append(run_id)
                return real(run_id, kind, containing)
            with mock.patch.object(store, "run_records", counting):
                got = fitted_at(cut, table)
            assert got == full, ("the early-stop read is the full-window read", trial)
            order = [r.run_id for r in sorted(window, key=lambda r: (snapshot_stamp(r.as_of), r.run_id), reverse=True)]
            assert opened == order[:len(opened)], "newest first"
            if len(opened) < len(order):
                assert all(r.run_id is not None for r in got.values()), "a run is left unopened only after every name has evidence"
            if len(opened) > 1:
                byid = {r.run_id: r for r in window}
                short = [byid[i] for i in opened[:-1]]
                before = fitted.fitted_before([p for r in short for p in store.records("params", r.run_id)], short, cut, table=table)
                assert any(r.run_id is None for r in before.values()), "the walk stops at the first run that completes the evidence"
            if any(r.run_id is None for r in full.values()):
                assert opened == order, "a name with no evidence: the whole window is read"


def _selftest_over() -> None:
    """fitted_over(cuts) is fitted_at(cut) for every cut of random stores (empty, stale, thin, rows after the cut, several rows
    per name, cuts that are no stamp), reads store.runs once and each run once, and a run at or after a cut never influences
    that cut."""
    import random
    from unittest import mock

    rng = random.Random(11)
    names = [("a", "x"), ("b", "y"), ("c", "z")]
    table = rules.priors([(n, Prior(0.5, 0.1, 0.0, 1.0, 5, 20.0 + 10 * i, 1, i != 1, "w")) for i, n in enumerate(names)])
    stamp = "2026-%02d-%02dT%02d00Z"
    for trial in range(40):
        cuts = [stamp % (12, rng.randrange(1, 28), rng.randrange(24)) for _ in range(rng.randrange(0, 8))] + ["nonsense", None]
        with _scratch_store():
            for i in rng.sample(range(1, 40), rng.randrange(0, 25)):
                at = stamp % (rng.choice((10, 11, 12)), rng.randrange(1, 28), rng.randrange(24))
                edge = [s for c in cuts if (s := snapshot_stamp(c)) is not None]
                if edge and rng.random() < 0.5:
                    at = (rng.choice(edge) - timedelta(days=rng.choice((0, 20, 30, 40)), hours=rng.choice((-1, 0, 0, 1)))).strftime("%Y-%m-%dT%H00Z")
                rows = [Param(i, *rng.choice(names), rng.random(), rng.choice(("measured", "measured", "fitted")),
                              rng.choice((1, 50)), rng.choice((None, 0.01, 0.2)), 1) for _ in range(rng.randrange(0, 5))]
                store.publish(Run(i, at, at, "service", "c", None, 1, 1.0), params=rows)
            want = {c: fitted_at(c, table) for c in cuts}
            opened: list[int] = []
            listed: list[int] = []
            real_rr, real_runs = store.run_records, store.runs

            def counting(run_id: int, kind: str, containing: bytes = b"") -> Iterator[Any]:
                opened.append(run_id)
                return real_rr(run_id, kind, containing)

            def once() -> list[Run]:
                listed.append(1)
                return real_runs()
            with mock.patch.object(store, "run_records", counting), mock.patch.object(store, "runs", once):
                got = fitted_over(cuts, table)
            assert got == want and set(got) == set(cuts), ("equal to the per-cut read", trial)
            assert len(listed) <= 1 and len(opened) == len(set(opened)), "one listing, one decode per run"
            latest = max((c for c in cuts if c and snapshot_stamp(c)), default=None)
            last_at = snapshot_stamp(latest) if latest else None
            assert all(last_at is not None and (ran := snapshot_stamp(r.as_of)) is not None and ran < last_at for r in real_runs() if r.run_id in opened), \
                "no run at or after the last cut is decoded"
            if latest is not None:
                rows = [Param(900 + k, *n, 0.123, "measured", 50, 0.01, 1) for k, n in enumerate(names)]
                for k, at in enumerate((latest, "2026-12-31T2300Z")):
                    store.publish(Run(900 + k, at, at, "service", "c", None, 1, 1.0), params=[r._replace(run_id=900 + k) for r in rows])
                assert fitted_over(cuts, table) == want, "runs at or after every cut do not influence it"
    with _scratch_store():
        assert fitted_over([], table) == {} and fitted_over(["nonsense"]) == {"nonsense": PRIOR_READS}


if __name__ == "__main__":
    _selftest()
