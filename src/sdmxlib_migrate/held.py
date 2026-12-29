"""What a registry holds, copied once so a plan made against it can be made again.

`assess --against <registry>` plans each source with what that registry
holds (`sl.migration.plan(..., held=)`), so sdmxlib asks about a version the
registry holds another stable version of (`fmr.held-version`), and judges
versions and agencies against the registry's. The plan has to be the same
again at `apply` and `deploy`, so what the registry held is copied the way a
pull copies a source: sdmxlib's `download_all_structures`, every resource
and every version, in SDMX-ML 3.0 as FMR serves it, with `downloads.json`
recording each file's SHA-256.

- A copy is `<root>/<registry>/<started>/`, with `held.json` beside
  sdmxlib's files saying which registry it is and when it ran. The run's id
  names it (`assess.run_id`).
- `changed` compares a later copy with the one a run was planned against, by
  the artefacts the migration sends: a version the registry has gained or
  lost since could change what the plan asks.
"""

from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path

import msgspec
import sdmxlib as sl
from attrs import frozen

from sdmxlib_migrate.pull import Download, PullError, checked_downloads

HELD = "held.json"
_STAMP = "%Y%m%dT%H%M%SZ"

type Identity = tuple[str, str, str]
"""An artefact across its versions: class, agency and id, upper-cased as FMR holds an id."""


class HeldManifest(msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True):
    """Which registry a copy is of, and when it was made (`held.json`)."""

    registry: str
    url: str
    started: datetime
    finished: datetime


@frozen
class Held:
    """A copy of what a registry holds, every file checked against its recorded digest."""

    directory: Path
    manifest: HeldManifest
    downloads: tuple[Download, ...]
    artefacts: tuple[sl.MaintainableArtefact, ...]

    @property
    def id(self) -> str:
        """The copy's directory name: when it started, UTC."""
        return self.directory.name

    @property
    def registry(self) -> str:
        """The registry's name in the sources file, or `held` for the copy a deploy makes beside its reports."""
        return self.manifest.registry

    def failed(self) -> tuple[Download, ...]:
        """The resources the registry neither served nor said it holds none of.

        Returns:
            Each one.
        """
        return tuple(d for d in self.downloads if d.status == "refused")


class HeldError(Exception):
    """A copy of a registry that cannot be made or read."""


_MANIFEST = msgspec.json.Decoder(HeldManifest)


def copy_held(
    registry: sl.FmrRegistry,
    name: str,
    url: str,
    root: Path,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Held:
    """Copy everything a registry holds into a new directory under `root`.

    Args:
        registry: The registry, connected (`fmr.connect`).
        name: Its name in the sources file.
        url: Its root, for the record.
        root: Where copies are kept; this one goes in `<root>/<name>/<started>/`.
        now: The clock, for the timestamps.

    Returns:
        The copy, read.

    Raises:
        HeldError: When a copy with the same timestamp exists, the registry
            cannot be reached, or a resource it serves is refused: a plan
            made against part of what it holds would ask too little.
    """
    started = now()
    directory = root / name / started.strftime(_STAMP)
    try:
        directory.mkdir(parents=True)
    except FileExistsError as err:
        msg = f"{directory} already exists"
        raise HeldError(msg) from err
    try:
        _ = registry.download_all_structures(directory, fmt=sl.StructureFormat.SDMX_ML_3_0)
    except sl.RegistryUnavailable as err:
        msg = f"{name}: {err}"
        raise HeldError(msg) from err
    manifest = HeldManifest(registry=name, url=url, started=started, finished=now())
    _ = (directory / HELD).write_bytes(msgspec.json.format(msgspec.json.encode(manifest)))
    held = load_held(directory)
    if len(failed := held.failed()) > 0:
        named = ", ".join(f"{d.resource} ({d.detail})" for d in failed)
        msg = f"{name} did not serve everything it holds, so nothing can be planned against it: {named}"
        raise HeldError(msg)
    return held


def load_held(directory: Path) -> Held:
    """Open a copy of a registry, checking every file against its recorded digest.

    Args:
        directory: A copy's directory (`<root>/<registry>/<started>`).

    Returns:
        The copy, with every artefact it holds read.

    Raises:
        HeldError: When its records are missing or malformed, a file no
            longer matches its digest, or two files hold the same artefact.
    """
    try:
        manifest = _MANIFEST.decode((directory / HELD).read_bytes())
    except (OSError, msgspec.DecodeError) as err:
        msg = f"{directory}: not a copy of a registry ({HELD} readable): {err}"
        raise HeldError(msg) from err
    try:
        downloads = checked_downloads(directory)
        message = sl.read_all_structures(directory)
    except (PullError, ValueError) as err:
        msg = f"{directory}: {err}"
        raise HeldError(msg) from err
    return Held(directory, manifest, downloads, tuple(message.all_artefacts()))


def identity(urn: sl.SdmxUrn[object]) -> Identity:
    """An artefact across its versions, as FMR holds it.

    Args:
        urn: Any version's URN.

    Returns:
        Its class, agency and upper-cased id.
    """
    return (urn.artefact_class, urn.agency, urn.id.upper())


def versions(artefacts: Iterable[sl.MaintainableArtefact]) -> dict[Identity, frozenset[str]]:
    """Every version held of each artefact.

    Args:
        artefacts: What a registry holds.

    Returns:
        The versions, by artefact.
    """
    found: dict[Identity, set[str]] = {}
    for artefact in artefacts:
        urn = artefact.urn
        found.setdefault(identity(urn), set()).add(urn.version)
    return {key: frozenset(held) for key, held in found.items()}


def changed(
    planned: Mapping[Identity, frozenset[str]], now: Mapping[Identity, frozenset[str]], sent: Iterable[Identity]
) -> dict[Identity, tuple[frozenset[str], frozenset[str]]]:
    """The artefacts sent whose versions the registry holds differ from the ones planned against.

    Args:
        planned: Versions by artefact, as the run was planned against.
        now: Versions by artefact, as the registry holds them now.
        sent: The artefacts a migration sends.

    Returns:
        For each that differs, its versions then and now.
    """
    empty: frozenset[str] = frozenset()
    return {
        key: (planned.get(key, empty), now.get(key, empty))
        for key in sorted(set(sent))
        if planned.get(key, empty) != now.get(key, empty)
    }
