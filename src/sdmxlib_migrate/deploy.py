"""Deploy a migration to an FMR, after a dry run and a confirmation.

`deploy` takes an answered workbook to an FMR named in the sources file:
`local`, the container `verify` uses, or one of `[registries]`. First a dry
run, which only reads: each migrated artefact is looked up where the FMR
would hold it (as sent, or under the URN sdmxlib expects, `Expected.held`)
and found **new**, **identical** (no difference sdmxlib does not predict FMR
making, `load.unpredicted`), **changed**, **unread**, or, for an agency
scheme the FMR holds without every agency the migration declares, one that
**adds agencies**. Then, confirmed:

- a local FMR is replaced in, as `verify` does (`Write.REPLACE`);
- any other FMR is only added to (`Write.APPEND`): the new artefacts, and
  the agencies its agency schemes lack (`DryRun.sends`, through
  `FmrRegistry.submit(only=)`), and nothing it holds is replaced. sdmxlib
  adds the agencies and keeps every one the FMR declares. What it holds
  with other content (`DryRun.conflicts`: another source's version, or one
  changed there) stops the deploy before anything is sent: what references
  it would load against content it was not made for, and which is right is
  a person's call.

The dry run also says what sdmxlib expects FMR to refuse of what would be
sent (`Applied.expected_for`), from the artefacts the FMR was found to hold.
Added to, the load is predicted sent one POST per artefact and as one
message, and is sent the way sdmxlib expects more of it accepted (`Sending`):
FMR refuses a second stable version of an artefact sent after the first,
and takes both in one message, but refuses the whole of a message when any
of it is refused.

A run assessed against the FMR it is deployed to (`assess.Against`) is
deployed knowing everything that FMR holds: `dry_run` takes its pull from
the assessment and one made now (`Since`), so the predictions know every
version held. What the plan's `fmr.held-version` answers chose to send
(`Applied.replaces`) is sent under `replace`, where FMR adds a version it
does not hold of an artefact it holds; everything else is sent under
`append`. Only a URN the FMR does not hold is ever sent under `replace`, so
nothing it holds changes. A version the FMR has taken since the assessment,
of an artefact the deploy sends another version of, was never asked about
(`DryRun.taken`), and stops the deploy.
"""

from collections import Counter
from collections.abc import Collection, Iterator, Mapping, Sequence
from enum import StrEnum

import msgspec
import sdmxlib as sl
from attrs import frozen

from sdmxlib_migrate.apply import Migration
from sdmxlib_migrate.assess import Against
from sdmxlib_migrate.fmr import Connection, Write
from sdmxlib_migrate.load import Granularity, Prediction, Sending, sources_lines, unpredicted


class Standing(StrEnum):
    """Where one migrated artefact stands against what the FMR holds."""

    NEW = "new"
    """The FMR holds nothing under its URN, or the one sdmxlib expects."""
    IDENTICAL = "identical"
    """It holds it, differing only as sdmxlib predicts FMR to."""
    CHANGED = "changed"
    """It holds it, differing in what no rule predicts: deploying replaces it."""
    ADDS = "adds agencies"
    """An agency scheme it holds without every agency the migration declares: deploying adds those."""
    UNREAD = "unread"
    """It could not be read, so where it stands is unknown."""


class Looked(msgspec.Struct, frozen=True, kw_only=True):
    """One migrated artefact, looked up in the FMR."""

    urn: str
    standing: Standing
    held_urn: str | None = None
    """The URN it is held under, when that is not the one sent."""
    differences: dict[str, str] = msgspec.field(default_factory=dict)
    """What differs that no rule predicts (`sl.diff(..., ids=True)`), when changed."""
    reason: str = ""
    """Why it could not be read, when unread."""
    adds: tuple[str, ...] = ()
    """The agencies the migration declares that the held scheme does not, when it adds agencies."""
    sources: tuple[str, ...] = ()
    """The sources it came from, when several are deployed as one load (`apply.together`)."""


class DryRun(msgspec.Struct, frozen=True, kw_only=True):
    """What deploying a migration to an FMR would do; nothing was written."""

    run: str
    source: str
    to: str
    url: str
    fmr: str
    write: Write
    artefacts: tuple[Looked, ...]
    refused: dict[str, str] = msgspec.field(default_factory=dict)
    """What sdmxlib expects FMR to refuse of what deploying sends, each with why."""
    granularity: Granularity = "artefact"
    """How deploying sends it: as one message where sdmxlib expects more of it accepted that way."""
    against: str | None = None
    """The FMR's pull made for this dry run, when the run was assessed against this FMR."""
    replace: tuple[str, ...] = ()
    """What deploying sends under `replace`, of `sends`: versions the FMR does not hold of artefacts it holds,
    as answered (`fmr.held-version`), and versions of artefacts the load sends more than one of."""
    answered: int = 0
    """How many of `replace` the answers chose; the rest are versions of artefacts the load sends more than one of."""
    taken: tuple[str, ...] = ()
    """What an FMR that is only added to has taken since the run was assessed against it, of artefacts
    deploying sends another version of: no answer was given knowing of them, so a person assesses again."""
    held_versions: int = 0
    """How many of `refused` are versions of artefacts the FMR holds another version of by then, which it
    refuses under append: one it held before the load, or one the load sent first."""

    @property
    def conflicts(self) -> tuple[Looked, ...]:
        """What an FMR that is only added to holds with other content: a person settles each, nothing replaces it."""
        if self.write is Write.REPLACE:
            return ()
        return tuple(a for a in self.artefacts if a.standing is Standing.CHANGED)

    @property
    def sends(self) -> tuple[str, ...]:
        """What deploying sends: everything to a local FMR; to any other, what is new and what adds agencies."""
        if self.write is Write.REPLACE:
            return tuple(a.urn for a in self.artefacts)
        return tuple(a.urn for a in self.artefacts if a.standing in _ADDED)


@frozen
class Since:
    """What an FMR held when a run was assessed against it, and what it holds now."""

    assessed: Against
    now: Against


def _identity(urn: sl.SdmxUrn[object]) -> tuple[str, str, str]:
    # An artefact whatever its version, as FMR tells artefacts apart: it holds an id upper-cased.
    return urn.artefact_class, urn.agency, urn.id.upper()


def _held_urns(against: Against) -> dict[tuple[tuple[str, str, str], str], str]:
    # Each maintainable artefact a registry held, by identity and version, to its URN.
    parsed = (sl.SdmxUrn.parse(str(held if isinstance(held, str) else held.urn)) for held in against.held)
    return {(_identity(urn), urn.version): str(urn) for urn in parsed if urn.item_id is None}


def _taken(migration: Migration, sends: Collection[str], held: Since) -> tuple[str, ...]:
    # What the FMR has taken since the assessment, of artefacts the deploy sends another version of. Its
    # own artefacts are not that: an earlier deploy of this migration put them there.
    ours = {(_identity(a.urn), a.urn.version) for a in migration.message.all_artefacts()}
    sent = {_identity(sl.SdmxUrn.parse(urn)) for urn in sends}
    before = _held_urns(held.assessed)
    return tuple(
        urn for key, urn in _held_urns(held.now).items() if key[0] in sent and key not in before and key not in ours
    )


#: What an FMR that is only added to is sent.
_ADDED = frozenset({Standing.NEW, Standing.ADDS})
#: sdmxlib's rule for a version FMR refuses under append because it holds the artefact at a stable version.
_APPEND_HELD = "fmr.append-held"


def _lacks(sent: sl.MaintainableArtefact, held: sl.MaintainableArtefact) -> tuple[str, ...]:
    # The agencies an agency scheme declares that the held one does not.
    if not isinstance(sent, sl.AgencyScheme) or not isinstance(held, sl.AgencyScheme):
        return ()
    declared = {agency.id for agency in held.agencies}
    return tuple(agency.id for agency in sent.agencies if agency.id not in declared)


def _held(registry: sl.SupportsGet, urns: tuple[str, ...]) -> tuple[sl.MaintainableArtefact | None, str | None, str]:
    # The first of `urns` the FMR holds, its URN, or why it could not be read.
    for urn in urns:
        try:
            found = registry.get(sl.SdmxUrn.parse(urn))
        except sl.RegistryUnavailable as err:
            return None, None, str(err).splitlines()[0]
        if isinstance(found, sl.MaintainableArtefact):
            return found, urn, ""
    return None, None, ""


@frozen
class _Found:
    # One migrated artefact, and what the FMR holds of it.
    artefact: sl.MaintainableArtefact
    held: sl.MaintainableArtefact | None = None
    held_urn: str | None = None
    reason: str = ""


def _find(artefact: sl.MaintainableArtefact, migration: Migration, registry: sl.SupportsGet) -> _Found:
    # Look one migrated artefact up where the FMR would hold it.
    urn = str(artefact.urn)
    expected = migration.expected.get(urn)
    candidates = (urn,) if expected is None or expected.held is None else (urn, expected.held)
    held, held_urn, reason = _held(registry, candidates)
    return _Found(artefact, held, held_urn, reason)


def _stand(found: _Found, expected: sl.migration.Expected | None, written: sl.MaintainableArtefact | None) -> Looked:
    # Where one migrated artefact stands against what the FMR holds of it.
    urn = str(found.artefact.urn)
    if found.reason != "":
        return Looked(urn=urn, standing=Standing.UNREAD, reason=found.reason)
    if found.held is None:
        return Looked(urn=urn, standing=Standing.NEW)
    moved = None if found.held_urn == urn else found.held_urn
    if len(lacks := _lacks(found.artefact, found.held)) > 0:
        return Looked(urn=urn, standing=Standing.ADDS, held_urn=moved, adds=lacks)
    # Compared as the target's format carries it (`Applied.written`): what the FMR was, or would be, sent.
    sent = found.artefact if written is None else written
    differences = unpredicted(sl.diff(sent, found.held, ids=True), expected)
    standing = Standing.IDENTICAL if len(differences) == 0 else Standing.CHANGED
    return Looked(urn=urn, standing=standing, held_urn=moved, differences=differences)


def dry_run(
    migration: Migration, fmr: Connection, *, to: str, url: str, held: Since | None = None
) -> tuple[DryRun, Sending]:
    """Look up every migrated artefact in an FMR, writing nothing.

    What the FMR holds is compared with what sdmxlib expects it to hold
    under the action a load would use (`Applied.expected_for`): added to, an
    agency scheme keeps the agencies it held, and that is no change.

    Args:
        migration: What `migrate` made.
        fmr: The FMR (`fmr.connect`), open.
        to: Its name in the sources file.
        url: Its root, for the report.
        held: For a run assessed against this FMR, what it held then and
            what it holds now: the predictions then depend on everything it
            holds, the plan's `fmr.held-version` answers are the FMR's, and
            what it has taken since is found (`DryRun.taken`). None predicts
            from the artefacts found under the URNs sent, and sends nothing
            under `replace` to an FMR that is only added to.

    Returns:
        Where each artefact stands; and the load to make of it
        (`load.Sending`): what to send, what of it under `replace`, and what
        the FMR holds, which the load's predictions depend on: replaced
        in, FMR keeps the agencies its SDMX:AGENCIES declares.
    """
    action = fmr.write.action
    found = [_find(artefact, migration, fmr.registry) for artefact in migration.message.all_artefacts()]
    holds: tuple[sl.MaintainableArtefact | str, ...] = (
        tuple(one.held for one in found if one.held is not None) if held is None else held.now.held
    )
    whole = migration.applied.expected_for(action=action, held=holds)
    looked = [_stand(one, whole.get(urn := str(one.artefact.urn)), migration.applied.written(urn)) for one in found]
    if len(migration.origins) > 0:
        looked = [msgspec.structs.replace(a, sources=migration.origins.get(a.urn, ())) for a in looked]
    report = migration.report
    dry = DryRun(
        run=report.run,
        source=report.source,
        to=to,
        url=url,
        fmr=fmr.version,
        write=fmr.write,
        artefacts=tuple(looked),
        against=None if held is None else held.now.holdings.pull.id,
    )
    # Only what the FMR does not hold is sent under replace, so nothing it holds changes.
    new = {a.urn for a in looked if a.standing is Standing.NEW}
    answered = None if held is None else tuple(urn for urn in migration.applied.replaces if urn in new)
    way = _way(migration, dry, holds, answered)
    refused = {
        urn: "" if expected.reason is None else expected.reason
        for urn, expected in way.predictions.items()
        if expected.verdict == Prediction.REFUSED
    }
    dry = msgspec.structs.replace(
        dry,
        refused=refused,
        granularity=way.granularity,
        replace=way.replace,
        answered=len(() if answered is None else answered) if len(way.replace) > 0 else 0,
        held_versions=sum(1 for urn in refused if way.predictions[urn].rule == _APPEND_HELD),
        taken=() if held is None or fmr.write is Write.REPLACE else _taken(migration, new, held),
    )
    only = None if fmr.write is Write.REPLACE else dry.sends
    return dry, Sending(only, holds, way.granularity, way.replace)


@frozen
class _Way:
    # How a load is sent, and what sdmxlib predicts of it sent so.
    granularity: Granularity
    replace: tuple[str, ...]
    predictions: Mapping[str, sl.migration.Expected]

    @property
    def accepted(self) -> int:
        return sum(1 for expected in self.predictions.values() if expected.verdict == Prediction.ACCEPTED)


def _way(
    migration: Migration,
    dry: DryRun,
    held: Sequence[sl.MaintainableArtefact | str],
    answered: tuple[str, ...] | None,
) -> _Way:
    # How to send a load: the way sdmxlib expects the most of it accepted.
    #
    # Replaced in, one POST per artefact. Added to, one POST per artefact under append, or as one message
    # where more is accepted so: sdmxlib sends a later stable version of an artefact the load adds under
    # replace itself, and one message also takes a later draft. Assessed against this FMR (`answered` is not
    # None), what is answered `replace` goes under replace, and so does each version append would refuse
    # only because the FMR holds another version of its artefact, where more is accepted so. The plan asked
    # about every version of an artefact the FMR held, and a deploy stops on one it has taken since
    # (`DryRun.taken`), so those are versions of artefacts an earlier deploy of this migration added.
    # Any of it under replace sends one POST per artefact: the action is each POST's.
    action, only = dry.write.action, dry.sends

    def each(replace: tuple[str, ...]) -> _Way:
        predictions = migration.applied.expected_for(action=action, held=held, only=only, replace=replace)
        return _Way("artefact", replace, predictions)

    plain = each(() if answered is None or dry.write is Write.REPLACE else answered)
    if dry.write is Write.REPLACE:
        return plain
    ways = [plain]
    if len(plain.replace) == 0:
        whole = migration.applied.expected_for(action=action, held=held, only=only, granularity="message")
        ways.append(_Way("message", (), whole))
    if answered is not None:
        new = {a.urn for a in dry.artefacts if a.standing is Standing.NEW}
        later = tuple(
            urn
            for urn, expected in plain.predictions.items()
            if expected.verdict == Prediction.REFUSED and expected.rule == _APPEND_HELD and urn in new
        )
        if len(later) > 0:
            ways.append(each((*answered, *later)))
    # The first of the ways with the most accepted: under append alone before any other.
    return max(ways, key=lambda way: way.accepted)


def dry_run_lines(dry: DryRun) -> Iterator[str]:
    """A readable summary of a dry run.

    Args:
        dry: The dry run.

    Yields:
        One line each.
    """
    standings = Counter(a.standing for a in dry.artefacts)
    yield f"{dry.source} to {dry.to} (FMR {dry.fmr} at {dry.url}), dry run: " + ", ".join(
        f"{standings[s]} {s}" for s in Standing if standings[s] > 0
    )
    for a in dry.artefacts:
        if a.standing is Standing.CHANGED:
            path, example = next(iter(a.differences.items()))
            yield f"  changed {a.urn.split('=', 1)[1]}: {path}: {example[:100]}"
        elif a.standing is Standing.UNREAD:
            yield f"  unread {a.urn.split('=', 1)[1]}: {a.reason[:120]}"
        elif a.standing is Standing.ADDS:
            yield f"  adds agencies to {a.urn.split('=', 1)[1]}: {', '.join(a.adds)}"[:160]
    yield from sources_lines(a.sources for a in dry.artefacts)
    yield from _sending_lines(dry, standings)
    if len(dry.taken) > 0:
        yield (
            f"  {dry.to} has taken {len(dry.taken)} since the run was assessed against it, of artefacts this "
            "sends another version of:"
        )
        for urn in dry.taken[:5]:
            yield f"    {urn.split('=', 1)[1]}"
    if len(dry.refused) > 0:
        yield f"  sdmxlib expects FMR to refuse {len(dry.refused)} of what is sent:"
        for urn, reason in list(dry.refused.items())[:5]:
            yield f"    {urn.split('=', 1)[1]}: {reason[:140]}"
    if dry.held_versions > 0 and dry.against is None:
        yield (
            f"  {dry.held_versions} of those are versions of artefacts {dry.to} holds another version of by then, "
            f"which FMR refuses under append: assessed with `--against {dry.to}`, each is asked about or sent "
            "under replace"
        )


def _sending_lines(dry: DryRun, standings: Mapping[Standing, int]) -> Iterator[str]:
    # What deploying sends, and how.
    if dry.write is Write.REPLACE:
        yield f"  deploying replaces: sends all {len(dry.sends)}, as {dry.to} is on this machine"
        return
    new = standings[Standing.NEW]
    agencies = f", adds agencies to {standings[Standing.ADDS]}" if standings[Standing.ADDS] > 0 else ""
    yield f"  deploying adds: sends the {new} new{agencies}, and replaces nothing {dry.to} holds"
    if dry.granularity == "message":
        yield "  sends it as one message: sdmxlib expects more of it accepted so than one artefact at a time"
    if len(dry.replace) > 0:
        yield f"  sends {len(dry.replace)} of the new under replace, where FMR adds a version beside the ones it holds:"
        if dry.answered > 0:
            yield f"    {dry.answered} as answered (fmr.held-version): versions of artefacts {dry.to} holds"
        if len(dry.replace) > dry.answered:
            yield f"    {len(dry.replace) - dry.answered} of artefacts an earlier deploy of this run added"
        for urn in dry.replace[:5]:
            yield f"    {urn.split('=', 1)[1]}"
