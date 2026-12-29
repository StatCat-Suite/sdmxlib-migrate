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

Under append FMR refuses every version of an artefact it holds at a stable
version. A run planned against the registry (`assess --against`) asks about
each such version (`fmr.held-version`); one answered `replace` is sent under
`replace` (`Applied.replaces`, `DryRun.replaced`), which adds it beside the
versions the FMR holds and changes none of them. Nothing the FMR holds is
sent under `replace`: what is held is identical, adds agencies, or stops the
deploy.

The dry run also says what sdmxlib expects FMR to refuse of what would be
sent (`Applied.expected_for`), from the artefacts the FMR was found to hold
and, for a run planned against it, everything it holds now.
Added to, the load is predicted sent one POST per artefact and as one
message, and is sent the way sdmxlib expects more of it accepted (`Sending`):
FMR refuses a second stable version of an artefact sent after the first,
and takes both in one message, but refuses the whole of a message when any
of it is refused.
"""

from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from enum import StrEnum

import msgspec
import sdmxlib as sl
from attrs import frozen

from sdmxlib_migrate.apply import Migration
from sdmxlib_migrate.fmr import Connection, Write
from sdmxlib_migrate.load import Granularity, Prediction, Sending, unpredicted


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
    replaced: tuple[str, ...] = ()
    """What deploying sends under replace to an FMR only added to: each new version answered so
    (`fmr.held-version`)."""
    forgone: int = 0
    """How many more artefacts sdmxlib expects accepted sent as one message, without replace: replace sends one
    artefact at a time, and so refuses the second stable version of an artefact the load adds."""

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


#: What an FMR that is only added to is sent.
_ADDED = frozenset({Standing.NEW, Standing.ADDS})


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
    migration: Migration,
    fmr: Connection,
    *,
    to: str,
    held: Sequence[sl.MaintainableArtefact] = (),
) -> tuple[DryRun, Sending]:
    """Look up every migrated artefact in an FMR, writing nothing.

    What the FMR holds is compared with what sdmxlib expects it to hold
    under the action a load would use (`Applied.expected_for`): added to, an
    agency scheme keeps the agencies it held, and that is no change.

    Args:
        migration: What `migrate` made.
        fmr: The FMR (`fmr.connect`), open.
        to: Its name in the sources file.
        held: Everything the FMR holds, as copied just now (`held.copy_held`),
            for a run planned against it; the predictions take it with what
            is found.

    Returns:
        Where each artefact stands; and the load to make of it
        (`load.Sending`): what to send, what of it goes under replace, and
        the artefacts the FMR holds, as it serves them, which the load's
        predictions depend on: replaced in, FMR keeps the agencies its
        SDMX:AGENCIES declares.
    """
    action = fmr.write.action
    found = [_find(artefact, migration, fmr.registry) for artefact in migration.message.all_artefacts()]
    holds = _holds([one.held for one in found if one.held is not None], held)
    whole = migration.applied.expected_for(action=action, held=holds)
    looked = [_stand(one, whole.get(urn := str(one.artefact.urn)), migration.applied.written(urn)) for one in found]
    report = migration.report
    dry = DryRun(
        run=report.run,
        source=report.source,
        to=to,
        url=fmr.url,
        fmr=fmr.version,
        write=fmr.write,
        artefacts=tuple(looked),
    )
    sends = set(dry.sends)
    replace = () if fmr.write is Write.REPLACE else tuple(u for u in migration.applied.replaces if u in sends)
    granularity, predictions, forgone = _granularity(
        migration, held=holds, only=dry.sends, write=fmr.write, replace=replace
    )
    refused = {
        urn: "" if expected.reason is None else expected.reason
        for urn, expected in predictions.items()
        if expected.verdict == Prediction.REFUSED
    }
    only = None if fmr.write is Write.REPLACE else dry.sends
    dry = msgspec.structs.replace(dry, refused=refused, granularity=granularity, replaced=replace, forgone=forgone)
    return dry, Sending(only, tuple(holds), granularity, replace)


def _holds(
    found: Sequence[sl.MaintainableArtefact], held: Sequence[sl.MaintainableArtefact]
) -> list[sl.MaintainableArtefact]:
    # What the FMR holds, for the predictions: each artefact found, and every other one the copy holds.
    seen = {str(artefact.urn) for artefact in found}
    return [*found, *(artefact for artefact in held if str(artefact.urn) not in seen)]


def _granularity(
    migration: Migration,
    *,
    held: Sequence[sl.MaintainableArtefact],
    only: tuple[str, ...],
    write: Write,
    replace: tuple[str, ...],
) -> tuple[Granularity, dict[str, sl.migration.Expected], int]:
    # How to send a load, its predictions sent so, and how many more one message without replace would take.
    # Replaced in, one POST per artefact; added to, as one message only where sdmxlib expects more of it
    # accepted that way. What goes under replace goes one at a time, each under its own action, as answered.
    action = write.action
    each = migration.applied.expected_for(action=action, held=held, only=only, replace=replace)
    if write is Write.REPLACE:
        return "artefact", each, 0
    whole = migration.applied.expected_for(action=action, held=held, only=only, granularity="message")
    if len(replace) > 0:
        return "artefact", each, max(0, _accepted(whole) - _accepted(each))
    if _accepted(whole) > _accepted(each):
        return "message", whole, 0
    return "artefact", each, 0


def _accepted(predictions: Mapping[str, sl.migration.Expected]) -> int:
    return sum(1 for expected in predictions.values() if expected.verdict == Prediction.ACCEPTED)


def _replaced_lines(dry: DryRun) -> Iterator[str]:
    # What goes under replace, and what sending it so costs.
    if len(dry.replaced) == 0:
        return
    named = ", ".join(urn.split("=", 1)[1] for urn in dry.replaced)
    yield (
        f"  sends {len(dry.replaced)} new versions under replace, as answered (fmr.held-version), "
        f"beside the versions {dry.to} holds: {named}"
    )[:400]
    if dry.forgone > 0:
        yield (
            f"  replace sends one artefact at a time: sent as one message without it, sdmxlib expects "
            f"{dry.forgone} more accepted (the second stable version of what this load adds, and what "
            "references it); answering those versions omit sends it so"
        )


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
    if dry.write is Write.REPLACE:
        yield f"  deploying replaces: sends all {len(dry.sends)}, as {dry.to} is on this machine"
    else:
        new = standings[Standing.NEW]
        agencies = f", adds agencies to {standings[Standing.ADDS]}" if standings[Standing.ADDS] > 0 else ""
        yield f"  deploying adds: sends the {new} new{agencies}, and replaces nothing {dry.to} holds"
        if dry.granularity == "message":
            yield "  sends it as one message: sdmxlib expects more of it accepted so than one artefact at a time"
        yield from _replaced_lines(dry)
    if len(dry.refused) > 0:
        yield f"  sdmxlib expects FMR to refuse {len(dry.refused)} of what is sent:"
        for urn, reason in list(dry.refused.items())[:5]:
            yield f"    {urn.split('=', 1)[1]}: {reason[:140]}"
