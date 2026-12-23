"""The sources file (which SDMX sources to assess, what they migrate to, which FMR to load into), and agency names.

Parsed once, at the edge, into frozen `msgspec.Struct`s. Nothing past
`load_config` re-checks a URL or an id: holding a `Config` is the proof that
the file was well formed.
"""

from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal

import msgspec

#: An SDMX-style identifier, as the IM's `IDType` allows.
type SourceId = Annotated[str, msgspec.Meta(pattern=r"^[A-Za-z0-9_@$\-]+$", min_length=1)]
#: An http(s) URL with no trailing slash, so paths join without doubling one.
type HttpUrl = Annotated[str, msgspec.Meta(pattern=r"^https?://[^\s]+[^/\s]$")]
#: The name of an environment variable.
type EnvVar = Annotated[str, msgspec.Meta(pattern=r"^[A-Z_][A-Z0-9_]*$")]


class SdmxApi(StrEnum):
    """The SDMX REST API version an endpoint speaks."""

    V2_1 = "2.1"
    V3_0 = "3.0"


class Profile(StrEnum):
    """The conventions of the software serving a source, beyond SDMX's (`profiles`)."""

    DOTSTAT = "dotstat"
    """.Stat Suite's NSI web service and its annotations."""


class Source(msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True):
    """One SDMX source whose structures are assessed: a registry, or a .Stat data space."""

    id: SourceId
    """Short name for the source, used in paths and reports."""
    url: HttpUrl
    """The source's SDMX REST root (for .Stat, the NSI web service's `/rest`)."""
    api: SdmxApi = SdmxApi.V2_1
    """The REST API version to read it through."""
    token_env: EnvVar | None = None
    """Environment variable holding a bearer token, if the source needs one."""
    test_agencies: tuple[SourceId, ...] = ()
    """Agencies whose artefacts are tests or training; whether they migrate is a policy."""
    profile: Profile | None = None
    """The conventions of the software serving it; None for plain SDMX."""


#: A release as FMR numbers them, `12.5.0`.
type Release = Annotated[str, msgspec.Meta(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")]


class FmrTarget(msgspec.Struct, frozen=True, forbid_unknown_fields=True, tag="fmr", tag_field="kind"):
    """Migrate for loading into Fusion Metadata Registry, with its recorded rules (`Target.fmr`)."""

    release: Release = "12.5.0"
    """The FMR release whose rules sdmxlib applies."""

    @property
    def label(self) -> str:
        """The target in a run id and a report: `fmr-12.5.0`."""
        return f"fmr-{self.release}"


class SdmxTarget(msgspec.Struct, frozen=True, forbid_unknown_fields=True, tag="sdmx", tag_field="kind"):
    """Migrate to an SDMX-ML version alone, for no registry in particular."""

    version: Literal["3.0", "3.1"] = "3.0"
    """The SDMX-ML version the result must be writable as."""

    @property
    def label(self) -> str:
        """The target in a run id and a report: `sdmx-3.0`."""
        return f"sdmx-{self.version}"


type Target = FmrTarget | SdmxTarget


class Fmr(msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True):
    """An FMR instance: the local container (`[fmr]`), or a registry deployed to (`[registries.<name>]`)."""

    url: HttpUrl = "http://127.0.0.1:8180"
    """FMR's root, without `/sdmx` or `/ws`."""
    user: str = "root"
    """An account that may submit; the container image's default admin."""
    credential_env: EnvVar = "FMR_PASSWORD"
    """Environment variable holding the admin password."""
    sources: tuple[SourceId, ...] | None = None
    """The sources deployed to it; every one when left out."""
    omit_unnamed: bool = False
    """Whether a deploy to it leaves out what an agency with no name in agencies.toml maintains, rather than
    stopping: for an FMR people look over while a name is still being decided, not one meant to last."""

    def receives(self, source: str) -> bool:
        """Whether a source is deployed to it.

        Args:
            source: A source id.

        Returns:
            True when it lists the source, or lists none.
        """
        return self.sources is None or source in self.sources


#: An agency as a maintainer spells it (`CA1.QOL`), or an agency scheme (`CA1:AGENCIES`).
type AgencyKey = Annotated[str, msgspec.Meta(pattern=r"^[A-Za-z0-9_@$\-]+([.:][A-Za-z0-9_@$\-]+)*$")]
#: A name by language, `{"en": "...", "fr": "..."}`.
type Name = dict[Annotated[str, msgspec.Meta(pattern=r"^[a-z]{2,3}(-[A-Za-z0-9]+)*$")], str]


#: The name `deploy --to` gives the local FMR (`Config.fmr`).
LOCAL = "local"


class Config(msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True):
    """The whole sources file."""

    sources: tuple[Source, ...] = ()
    target: Target = msgspec.field(default_factory=FmrTarget)
    """What every source migrates to; FMR 12.5.0 by default."""
    fmr: Fmr = msgspec.field(default_factory=Fmr)
    """The local FMR: `verify`'s, and `deploy --to local`'s rehearsal."""
    registries: dict[SourceId, Fmr] = msgspec.field(default_factory=dict)
    """The FMRs `deploy --to <name>` may add to, by name; `local` is `fmr`."""

    def __post_init__(self) -> None:
        """Refuse two sources under one id, a registry named as the local FMR, and one receiving an unknown source.

        Raises:
            ValueError: When an id repeats, `[registries.local]` is given, or a
                registry lists a source not configured; msgspec reports it as a
                `msgspec.ValidationError`.
        """
        if LOCAL in self.registries:
            msg = f"[registries.{LOCAL}] is the local FMR's name; configure it as [fmr]"
            raise ValueError(msg)
        known = {source.id for source in self.sources}
        for name, registry in self.registries.items():
            unknown = sorted(set(() if registry.sources is None else registry.sources) - known)
            if len(unknown) > 0:
                msg = f"[registries.{name}] receives {', '.join(unknown)}, which [[sources]] does not name"
                raise ValueError(msg)
        seen: set[str] = set()
        for source in self.sources:
            if source.id in seen:
                msg = f"source id {source.id!r} appears more than once"
                raise ValueError(msg)
            seen.add(source.id)


class ConfigError(Exception):
    """The sources file is missing or malformed."""


def parse_config(text: bytes | str) -> Config:
    """Parse a sources file's TOML.

    Args:
        text: The file's contents.

    Returns:
        The parsed configuration.

    Raises:
        ConfigError: When the TOML is malformed or does not fit the schema.
    """
    try:
        return msgspec.toml.decode(text, type=Config)
    except msgspec.DecodeError as err:
        raise ConfigError(str(err)) from err


def load_config(path: Path) -> Config:
    """Read and parse a sources file.

    Args:
        path: The file to read.

    Returns:
        The parsed configuration.

    Raises:
        ConfigError: When the file cannot be read or does not parse.
    """
    try:
        text = path.read_bytes()
    except OSError as err:
        msg = f"cannot read {path}: {err.strerror}"
        raise ConfigError(msg) from err
    try:
        return parse_config(text)
    except ConfigError as err:
        msg = f"{path}: {err}"
        raise ConfigError(msg) from err


#: A name for each sub-agency a maintainer needs declared (`CA1.QOL`), and for
#: each agency scheme a source lacks (`CA1:AGENCIES`). The IM requires both,
#: .Stat does not always publish them, and sdmxlib invents none, so a missing
#: one leaves the agency blocked (`agency.unnamed`).
type AgencyNames = dict[AgencyKey, Name]


def parse_agency_names(text: bytes | str) -> AgencyNames:
    """Parse an agency names file's TOML: each agency or scheme, a name by language.

    Args:
        text: The file's contents.

    Returns:
        The names.

    Raises:
        ConfigError: When the TOML is malformed or a key or language is not one.
    """
    try:
        return msgspec.toml.decode(text, type=dict[AgencyKey, Name])
    except msgspec.DecodeError as err:
        raise ConfigError(str(err)) from err


def load_agency_names(path: Path) -> AgencyNames:
    """Read the agency names a project has decided on (`agencies.toml`).

    Args:
        path: The file; none there is no names, and every unnamed agency stays blocked.

    Returns:
        The names.

    Raises:
        ConfigError: When the file cannot be read or does not parse.
    """
    try:
        text = path.read_bytes()
    except FileNotFoundError:
        return {}
    except OSError as err:
        msg = f"cannot read {path}: {err.strerror}"
        raise ConfigError(msg) from err
    try:
        return parse_agency_names(text)
    except ConfigError as err:
        msg = f"{path}: {err}"
        raise ConfigError(msg) from err
