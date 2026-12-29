"""A byte-faithful copy of every structure a source holds.

Every later phase reads the pull, never the source, so an assessment can be
re-run offline and reproduced from the same bytes. The copy is sdmxlib's
`RestRegistry.download_all_structures`: every structure resource SDMX REST
2.1 names, every version, written unparsed, with `downloads.json` recording
each resource's answer and each file's SHA-256.

What is ours is where a pull lives and how its answers are read:

- A pull is `<root>/<source>/<started>/`, with `pull.json` beside sdmxlib's
  files saying which source it is and when it ran.
- sdmxlib records a 404 as *none held* and anything else unwritten as
  *refused*. Where the source's profile says so (`dotstat`), a 501 is read
  as *unsupported*: the source holds none, and that is not a failed pull.
- `load_pull` refuses a file that no longer matches its recorded digest.
- A registry deployed to is pulled the same way (`pull_registry`), through
  SDMX REST 2.0 as SDMX-ML 3.0, into `<root>/registry.<name>/<started>/`:
  what it holds when a run is assessed against it.
"""

import hashlib
import os
from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal

import httpx2
import msgspec
import sdmxlib as sl
from attrs import frozen

from sdmxlib_migrate.config import SdmxApi, Source
from sdmxlib_migrate.profiles import Conventions

PULL = "pull.json"
DOWNLOADS = "downloads.json"
_STAMP = "%Y%m%dT%H%M%SZ"
_DETAIL_LIMIT = 300


class Outcome(StrEnum):
    """What asking for one resource came to."""

    WRITTEN = "written"
    NONE_HELD = "none-held"
    UNSUPPORTED = "unsupported"
    """501, from a source whose profile reads it as holding none (`Conventions.not_implemented_holds_none`)."""
    FAILED = "failed"


class Download(msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True):
    """One record of sdmxlib's `downloads.json` (`sl.StructureDownload`)."""

    resource: str
    url: str
    status: Literal["written", "none-held", "refused"]
    path: str | None = None
    size: int | None = None
    sha256: str | None = None
    http_status: int | None = None
    reason: str | None = None

    def outcome(self, conventions: Conventions) -> Outcome:
        """What the answer means for the pull.

        Args:
            conventions: The source's (`profiles.conventions`).

        Returns:
            The outcome: a 501 holds none, as a 404 does, where the conventions say so.
        """
        if self.status == "written":
            return Outcome.WRITTEN
        if self.status == "none-held":
            return Outcome.NONE_HELD
        if conventions.not_implemented_holds_none and self.http_status == httpx2.codes.NOT_IMPLEMENTED:
            return Outcome.UNSUPPORTED
        return Outcome.FAILED

    @property
    def detail(self) -> str:
        """Why it was not written, as the registry or sdmxlib said."""
        if self.status != "refused":
            return ""
        status = "" if self.http_status is None else f"{self.http_status}: "
        reason = "" if self.reason is None else self.reason
        return f"{status}{reason}"[:_DETAIL_LIMIT]


class Manifest(msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True):
    """Which source a pull copied, and when (`pull.json`)."""

    source: str
    url: str
    api: SdmxApi
    started: datetime
    finished: datetime


@frozen
class Pull:
    """A pull on disk, every file checked against the digest sdmxlib recorded."""

    directory: Path
    manifest: Manifest
    downloads: tuple[Download, ...]

    @property
    def id(self) -> str:
        """The pull's directory name: when it started, UTC."""
        return self.directory.name

    def failed(self, conventions: Conventions) -> tuple[Download, ...]:
        """The resources that came back with neither a document nor an answer that none is held.

        Args:
            conventions: The source's (`profiles.conventions`).

        Returns:
            Each failed download.
        """
        return tuple(d for d in self.downloads if d.outcome(conventions) is Outcome.FAILED)


class PullError(Exception):
    """A pull could not start, or one on disk does not match its records."""


def _headers(source: Source) -> dict[str, str]:
    if source.token_env is None:
        return {}
    token = os.environ.get(source.token_env)
    if token is None:
        msg = f"{source.id}: ${source.token_env} is not set"
        raise PullError(msg)
    return {"Authorization": f"Bearer {token}"}


_PULL = msgspec.json.Decoder(Manifest)
_DOWNLOADS = msgspec.json.Decoder(tuple[Download, ...])


def pull(
    source: Source,
    root: Path,
    *,
    transport: httpx2.BaseTransport | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    timeout: float = 300.0,
) -> Pull:
    """Copy every structure a source holds into a new pull under `root`.

    Args:
        source: The source to read.
        root: The pulls directory; the pull goes in `<root>/<source>/<started>/`.
        transport: An httpx2 transport to use instead of the network (tests).
        now: The clock, for the pull's timestamps.
        timeout: Seconds to wait for each resource.

    Returns:
        The pull. A resource that failed is in `failed`; the pull is still
        written, so what did arrive is kept.

    Raises:
        PullError: When the source is not one this can pull, its token is not
            set, a pull with the same timestamp already exists, or the source
            cannot be reached.
    """
    if source.api is not SdmxApi.V2_1:
        msg = (
            f"{source.id}: pulls read SDMX REST 2.1, which every 2.1 registry serves; "
            "sdmxlib converts to 3.0, and .Stat NSI's /rest/v2 bulk output leaves artefacts out"
        )
        raise PullError(msg)
    started = now()
    directory = root / source.id / started.strftime(_STAMP)
    try:
        directory.mkdir(parents=True)
    except FileExistsError as err:
        msg = f"{directory} already exists"
        raise PullError(msg) from err
    registry = sl.RestRegistry(source.url, api="2.1", timeout=timeout, headers=_headers(source), transport=transport)
    try:
        with registry:
            _ = registry.download_all_structures(directory, fmt=sl.StructureFormat.SDMX_ML_2_1)
    except sl.RegistryUnavailable as err:
        msg = f"{source.id}: {err}"
        raise PullError(msg) from err
    manifest = Manifest(source=source.id, url=source.url, api=source.api, started=started, finished=now())
    _ = (directory / PULL).write_bytes(msgspec.json.format(msgspec.json.encode(manifest)))
    return load_pull(directory)


def registry_key(name: str) -> str:
    """Where a registry's pulls live under the pulls directory.

    Args:
        name: The registry's name in the sources file, or `local`.

    Returns:
        `registry.<name>`. A source id holds no `.`, so no source's pulls are there.
    """
    return f"registry.{name}"


def pull_registry(
    name: str,
    url: str,
    registry: sl.RestRegistry,
    root: Path,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Pull:
    """Copy every structure a registry deployed to holds into a new pull under `root`.

    Args:
        name: The registry's name in the sources file, or `local`.
        url: Its root, for the pull's record.
        registry: sdmxlib's client to it, open, reading SDMX REST 2.0 (`fmr.Connection.registry`).
        root: The pulls directory; the pull goes in `<root>/registry.<name>/<started>/`.
        now: The clock, for the pull's timestamps.

    Returns:
        The pull.

    Raises:
        PullError: When a pull with the same timestamp already exists, the
            registry cannot be reached, or a resource came back with neither
            a document nor an answer that none is held: what it holds is
            then not known whole.
    """
    started = now()
    directory = root / registry_key(name) / started.strftime(_STAMP)
    try:
        directory.mkdir(parents=True)
    except FileExistsError as err:
        msg = f"{directory} already exists"
        raise PullError(msg) from err
    try:
        records = registry.download_all_structures(directory, fmt=sl.StructureFormat.SDMX_ML_3_0)
    except sl.RegistryUnavailable as err:
        msg = f"{name}: {err}"
        raise PullError(msg) from err
    refused = [record.resource for record in records if record.status == "refused"]
    if len(refused) > 0:
        msg = f"{name}: what it holds could not be read whole; it refused {', '.join(refused)}"
        raise PullError(msg)
    manifest = Manifest(source=name, url=url, api=SdmxApi.V3_0, started=started, finished=now())
    _ = (directory / PULL).write_bytes(msgspec.json.format(msgspec.json.encode(manifest)))
    return load_pull(directory)


def load_pull(directory: Path) -> Pull:
    """Open a pull, checking every file against the digest sdmxlib recorded.

    Args:
        directory: A pull directory (`<root>/<source>/<started>`).

    Returns:
        The pull.

    Raises:
        PullError: When its records are missing or malformed, or a file is
            missing or no longer matches its digest.
    """
    try:
        manifest = _PULL.decode((directory / PULL).read_bytes())
        downloads = _DOWNLOADS.decode((directory / DOWNLOADS).read_bytes())
    except (OSError, msgspec.DecodeError) as err:
        msg = f"{directory}: not a pull ({PULL} and {DOWNLOADS} readable): {err}"
        raise PullError(msg) from err
    for download in downloads:
        if download.path is None:
            continue
        path = directory / download.path
        try:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError as err:
            msg = f"{path}: {err.strerror}"
            raise PullError(msg) from err
        if digest != download.sha256:
            msg = f"{path}: does not match the digest the pull recorded"
            raise PullError(msg)
    return Pull(directory, manifest, downloads)


def latest_pull(root: Path, source: str) -> Pull:
    """The most recent pull of a source.

    Args:
        root: The pulls directory.
        source: A source id.

    Returns:
        Its newest pull, checked.

    Raises:
        PullError: When the source has never been pulled.
    """
    pulls = sorted(path for path in (root / source).glob("*") if (path / PULL).is_file())
    if len(pulls) == 0:
        msg = f"{source} has no pull under {root}; run `sdmxlib-migrate pull {source}`"
        raise PullError(msg)
    return load_pull(pulls[-1])
