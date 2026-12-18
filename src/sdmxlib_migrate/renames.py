"""The rename map: each source artefact with the identity it has after the migration.

When a .Stat data space moves to FMR its data database stays, and it holds
structures by identity: every artefact the migration re-identifies has to be
re-linked on the data side and re-pointed for every consumer (API clients,
Data Explorer links, anything holding a URN or a `flowRef`). This is the map
to do it with, as `apply` writes it beside the structures:

- `renames.csv`, one row per source artefact, for a data platform to load;
- `renames.json`, the same with a summary by agency and class.

An artefact's new identity is the one the registry holds it under: what
sdmxlib migrated it to, then what the registry does to that (FMR
upper-cases an id; `Applied.held`). Left out, it has none, and says why.
"""

import csv
import io
from collections import Counter
from collections.abc import Iterator, Sequence
from enum import StrEnum
from pathlib import Path

import msgspec
import sdmxlib as sl

from sdmxlib_migrate.apply import Action, ApplyReport


class Part(StrEnum):
    """A part of an artefact's identity."""

    AGENCY = "agency"
    ID = "id"
    VERSION = "version"


class Rename(msgspec.Struct, frozen=True, kw_only=True):
    """One source artefact, and the identity it has after the migration."""

    source: str
    """Its URN as pulled."""
    action: Action
    target: str | None
    """Its URN in the target registry; None when left out."""
    changed: tuple[Part, ...]
    """What of its identity changed; empty when it kept it."""
    reason: str = ""
    """Why it was left out."""


class Count(msgspec.Struct, kw_only=True):
    """How many artefacts of one agency and class kept their identity, changed it, or were left out."""

    kept: int = 0
    renamed: int = 0
    left_out: int = 0


class Renames(msgspec.Struct, frozen=True, kw_only=True):
    """The rename map of one source's migration (`renames.json`)."""

    run: str
    source: str
    target: str
    renames: tuple[Rename, ...]
    summary: dict[str, dict[str, Count]]
    """By agency, then class, as pulled."""


def _changed(source: sl.SdmxUrn[object], target: sl.SdmxUrn[object]) -> tuple[Part, ...]:
    pairs = (
        (Part.AGENCY, source.agency, target.agency),
        (Part.ID, source.id, target.id),
        (Part.VERSION, source.version, target.version),
    )
    return tuple(part for part, before, after in pairs if before != after)


def _rename(source: str, action: Action, target: str | None, because: Sequence[str]) -> Rename:
    if target is None:
        return Rename(source=source, action=action, target=None, changed=(), reason="; ".join(because[:1]))
    return Rename(
        source=source,
        action=action,
        target=target,
        changed=_changed(sl.SdmxUrn.parse(source), sl.SdmxUrn.parse(target)),
    )


def renames(report: ApplyReport) -> Renames:
    """The rename map of an apply.

    Args:
        report: What applying did.

    Returns:
        Every source artefact with its identity in the target, and the summary.
    """
    rows = tuple(
        _rename(a.source, a.action, a.held if a.held is not None else a.urn, a.because) for a in report.applied
    )
    summary: dict[str, dict[str, Count]] = {}
    for row in rows:
        urn = sl.SdmxUrn.parse(row.source)
        count = summary.setdefault(urn.agency, {}).setdefault(urn.artefact_class, Count())
        if row.target is None:
            count.left_out += 1
        elif len(row.changed) > 0:
            count.renamed += 1
        else:
            count.kept += 1
    return Renames(run=report.run, source=report.source, target=report.target, renames=rows, summary=summary)


#: `renames.csv`'s columns.
COLUMNS = ("source_urn", "action", "target_urn", "changed", "reason")


def renames_csv(mapped: Renames) -> str:
    """The rename map as CSV, one row per source artefact.

    Args:
        mapped: The rename map.

    Returns:
        The CSV text, with a header row; `changed` is its parts joined by `;`.
    """
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(COLUMNS)
    for row in mapped.renames:
        writer.writerow([
            row.source,
            row.action,
            "" if row.target is None else row.target,
            ";".join(row.changed),
            row.reason,
        ])
    return out.getvalue()


def write_renames(mapped: Renames, directory: Path) -> None:
    """Write `renames.csv` and `renames.json`.

    Args:
        mapped: The rename map.
        directory: Where; created if missing.
    """
    directory.mkdir(parents=True, exist_ok=True)
    _ = (directory / "renames.csv").write_text(renames_csv(mapped), encoding="utf-8")
    _ = (directory / "renames.json").write_bytes(msgspec.json.format(msgspec.json.encode(mapped)))


def rename_lines(mapped: Renames) -> Iterator[str]:
    """What changed identity, for owners and users.

    Args:
        mapped: The rename map.

    Yields:
        One line overall, what changed, then one per agency with a change.
    """
    renamed = [row for row in mapped.renames if len(row.changed) > 0]
    kept = sum(1 for row in mapped.renames if row.target is not None and len(row.changed) == 0)
    parts = Counter(part for row in renamed for part in row.changed)
    what = ", ".join(f"{parts[p]} {p}" for p in Part if parts[p] > 0)
    yield f"  identity: {kept} kept, {len(renamed)} changed" + ("" if what == "" else f" ({what})")
    for agency, classes in sorted(mapped.summary.items()):
        changed = {name: count.renamed for name, count in sorted(classes.items()) if count.renamed > 0}
        if len(changed) > 0:
            yield f"    {agency}: " + ", ".join(f"{count} {name}" for name, count in changed.items())
