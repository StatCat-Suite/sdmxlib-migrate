"""Deploy a migration to an FMR, after a dry run and a confirmation.

`deploy` takes an answered workbook to an FMR named in the sources file:
`local`, the container `verify` uses, or one of `[registries]`. First a dry
run, which only reads: each migrated artefact is looked up where the FMR
would hold it (as sent, or under the URN sdmxlib expects, `Expected.held`)
and found **new**, **identical** (no difference sdmxlib does not predict FMR
making, `load.unpredicted`), **changed**, or **unread**. Then, confirmed:

- a local FMR is replaced in, as `verify` does (`Write.REPLACE`);
- any other FMR is only added to (`Write.APPEND`): the new artefacts alone,
  and nothing it holds is replaced. Sending only those needs
  StatCat-Suite/sdmxlib#625, so until then the dry run is as far as it goes.
"""

from collections import Counter
from collections.abc import Iterator
from enum import StrEnum

import msgspec
import sdmxlib as sl

from sdmxlib_migrate.apply import Migration
from sdmxlib_migrate.fmr import Connection, Write
from sdmxlib_migrate.load import as_written, unpredicted


class Standing(StrEnum):
    """Where one migrated artefact stands against what the FMR holds."""

    NEW = "new"
    """The FMR holds nothing under its URN, or the one sdmxlib expects."""
    IDENTICAL = "identical"
    """It holds it, differing only as sdmxlib predicts FMR to."""
    CHANGED = "changed"
    """It holds it, differing in what no rule predicts: deploying replaces it."""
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


class DryRun(msgspec.Struct, frozen=True, kw_only=True):
    """What deploying a migration to an FMR would do; nothing was written."""

    run: str
    source: str
    to: str
    url: str
    fmr: str
    write: Write
    artefacts: tuple[Looked, ...]

    @property
    def sends(self) -> tuple[str, ...]:
        """What deploying sends: everything to a local FMR; only what is new to any other."""
        if self.write is Write.REPLACE:
            return tuple(a.urn for a in self.artefacts)
        return tuple(a.urn for a in self.artefacts if a.standing is Standing.NEW)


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
    for artefact in migration.message.all_artefacts():
        urn = str(artefact.urn)
        expected = migration.expected.get(urn)
        candidates = (urn,) if expected is None or expected.held is None else (urn, expected.held)
        held, held_urn, reason = _held(fmr.registry, candidates)
        moved = None if held_urn == urn else held_urn
        if reason != "":
            looked.append(Looked(urn=urn, standing=Standing.UNREAD, reason=reason))
        elif held is None:
            looked.append(Looked(urn=urn, standing=Standing.NEW))
        else:
            differences = unpredicted(sl.diff(as_written(artefact, migration.target), held, ids=True), expected)
            standing = Standing.IDENTICAL if len(differences) == 0 else Standing.CHANGED
            looked.append(Looked(urn=urn, standing=standing, held_urn=moved, differences=differences))
    report = migration.report
    return DryRun(
        run=report.run, source=report.source, to=to, url=url, fmr=fmr.version, write=fmr.write, artefacts=tuple(looked)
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
    if dry.write is Write.REPLACE:
        yield f"  deploying replaces: sends all {len(dry.sends)}, as {dry.to} is on this machine"
    else:
        yield f"  deploying adds: sends the {len(dry.sends)} new, and replaces nothing {dry.to} holds"
