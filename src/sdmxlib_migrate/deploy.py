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
  adds the agencies and keeps every one the FMR declares.

The dry run also says what sdmxlib expects FMR to refuse of what would be
sent (`Applied.expected_for`), from what the FMR was found to hold.
"""

from collections import Counter
from collections.abc import Iterator
from enum import StrEnum

import msgspec
import sdmxlib as sl

from sdmxlib_migrate.apply import Migration
from sdmxlib_migrate.fmr import Connection, Write
from sdmxlib_migrate.load import Adding, Prediction, as_written, unpredicted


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
    held: tuple[str, ...] = ()
    """The URNs the FMR holds of what was looked up, and each agency its agency schemes declare."""
    refused: dict[str, str] = msgspec.field(default_factory=dict)
    """What sdmxlib expects FMR to refuse of what deploying sends, each with why."""

    @property
    def sends(self) -> tuple[str, ...]:
        """What deploying sends: everything to a local FMR; to any other, what is new and what adds agencies."""
        if self.write is Write.REPLACE:
            return tuple(a.urn for a in self.artefacts)
        return tuple(a.urn for a in self.artefacts if a.standing in _ADDED)

    @property
    def adding(self) -> Adding | None:
        """The load of an FMR that is only added to (`load.Adding`); None when it is replaced in."""
        return None if self.write is Write.REPLACE else Adding(self.sends, self.held)


#: What an FMR that is only added to is sent.
_ADDED = frozenset({Standing.NEW, Standing.ADDS})


def _lacks(sent: sl.MaintainableArtefact, held: sl.MaintainableArtefact) -> tuple[str, ...]:
    # The agencies an agency scheme declares that the held one does not.
    if not isinstance(sent, sl.AgencyScheme) or not isinstance(held, sl.AgencyScheme):
        return ()
    declared = {agency.id for agency in held.agencies}
    return tuple(agency.id for agency in sent.agencies if agency.id not in declared)


def _declared(held: sl.MaintainableArtefact, urn: str) -> Iterator[str]:
    # Each agency a held agency scheme declares, by its own URN.
    if isinstance(held, sl.AgencyScheme):
        scheme = urn.split("=", 1)[1]
        for agency in held.agencies:
            yield f"urn:sdmx:org.sdmx.infomodel.base.Agency={scheme}.{agency.id}"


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


def dry_run(migration: Migration, fmr: Connection, *, to: str, url: str) -> DryRun:
    """Look up every migrated artefact in an FMR, writing nothing.

    Args:
        migration: What `migrate` made.
        fmr: The FMR (`fmr.connect`), open.
        to: Its name in the sources file.
        url: Its root, for the report.

    Returns:
        Where each artefact stands.
    """
    looked: list[Looked] = []
    holds: list[str] = []
    for artefact in migration.message.all_artefacts():
        urn = str(artefact.urn)
        expected = migration.expected.get(urn)
        candidates = (urn,) if expected is None or expected.held is None else (urn, expected.held)
        held, held_urn, reason = _held(fmr.registry, candidates)
        moved = None if held_urn == urn else held_urn
        if reason != "":
            looked.append(Looked(urn=urn, standing=Standing.UNREAD, reason=reason))
        elif held is None or held_urn is None:
            looked.append(Looked(urn=urn, standing=Standing.NEW))
        elif len(lacks := _lacks(artefact, held)) > 0:
            holds.extend((held_urn, *_declared(held, held_urn)))
            looked.append(Looked(urn=urn, standing=Standing.ADDS, held_urn=moved, adds=lacks))
        else:
            holds.extend((held_urn, *_declared(held, held_urn)))
            differences = unpredicted(sl.diff(as_written(artefact, migration.target), held, ids=True), expected)
            standing = Standing.IDENTICAL if len(differences) == 0 else Standing.CHANGED
            looked.append(Looked(urn=urn, standing=standing, held_urn=moved, differences=differences))
    report = migration.report
    dry = DryRun(
        run=report.run,
        source=report.source,
        to=to,
        url=url,
        fmr=fmr.version,
        write=fmr.write,
        artefacts=tuple(looked),
        held=tuple(holds),
    )
    predictions = migration.applied.expected_for(action=fmr.write.action, held=dry.held, only=dry.sends)
    refused = {
        urn: "" if expected.reason is None else expected.reason
        for urn, expected in predictions.items()
        if expected.verdict == Prediction.REFUSED
    }
    return msgspec.structs.replace(dry, refused=refused)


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
    if len(dry.refused) > 0:
        yield f"  sdmxlib expects FMR to refuse {len(dry.refused)} of what is sent:"
        for urn, reason in list(dry.refused.items())[:5]:
            yield f"    {urn.split('=', 1)[1]}: {reason[:140]}"
