"""Fusion Metadata Registry: what one is, whether it is up, and what may be sent to it.

Loading and reading back are sdmxlib's (`sl.FmrRegistry`). This module
covers FMR's product info, which is not SDMX, and the rule for writing:
loading replaces what an agency maintains, so only a container on this
machine is ever replaced in (`Write.REPLACE`). Any other FMR is only added to
(`Write.APPEND`): what it does not hold yet, and nothing it holds.
"""

import os
from enum import StrEnum
from typing import Literal, Self

import httpx2
import msgspec
import sdmxlib as sl
from attrs import frozen

from sdmxlib_migrate.config import Fmr

PRODUCT_INFO = "/ws/fusion/info/product"


class ProductInfo(msgspec.Struct, frozen=True, rename="pascal"):
    """FMR's answer to `/ws/fusion/info/product`; only what we read of it."""

    version: str
    """FMR's release, such as `12.5.0`."""


_PRODUCT_INFO = msgspec.json.Decoder(ProductInfo)


class FmrUnavailableError(Exception):
    """FMR could not be reached, or answered with something other than its product info."""


def product_info(fmr: Fmr, *, timeout: float = 10.0) -> ProductInfo:
    """Ask FMR what it is.

    Args:
        fmr: The instance to ask.
        timeout: Seconds to wait for the answer.

    Returns:
        FMR's product info.

    Raises:
        FmrUnavailableError: When FMR does not answer, answers with an error,
            or answers with something that is not product info.
    """
    try:
        response = httpx2.get(f"{fmr.url}{PRODUCT_INFO}", timeout=timeout).raise_for_status()
    except httpx2.HTTPError as err:
        msg = f"FMR at {fmr.url} did not answer: {err}"
        raise FmrUnavailableError(msg) from err
    try:
        return _PRODUCT_INFO.decode(response.content)
    except msgspec.DecodeError as err:
        msg = f"FMR at {fmr.url} answered {PRODUCT_INFO} with something unexpected: {err}"
        raise FmrUnavailableError(msg) from err


# ── Loading ──────────────────────────────────────────────────────────────────

#: Hosts an FMR may be replaced in: a container on this machine.
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class Write(StrEnum):
    """How an FMR may be written to."""

    REPLACE = "replace"
    """Send everything, replacing what it holds: a local FMR only."""
    APPEND = "append"
    """Send only what it does not hold: any other FMR."""

    @property
    def action(self) -> Literal["replace", "append"]:
        """The submission action for sdmxlib (`FmrRegistry.submit`).

        Returns:
            The action.
        """
        return "replace" if self is Write.REPLACE else "append"


def is_local(fmr: Fmr) -> bool:
    """Whether an FMR runs on this machine.

    Args:
        fmr: The instance.

    Returns:
        True for a local container.
    """
    return httpx2.URL(fmr.url).host in LOCAL_HOSTS


def write(fmr: Fmr) -> Write:
    """How an FMR may be written to: replaced in only when it is local.

    Args:
        fmr: The instance.

    Returns:
        How.
    """
    return Write.REPLACE if is_local(fmr) else Write.APPEND


#: FMR's SDMX REST 2.0 root, which serves SDMX-ML 3.0: what is read back.
#: Read back through 2.1, every artefact would differ from what was sent by
#: 2.1's isFinal, which is the reading's and not FMR's.
REST_V2 = "/sdmx/v2"
#: Where FMR takes submissions.
SUBMIT = "/ws/secure/sdmxapi/rest/"


class FmrError(Exception):
    """FMR is not one this may use, or cannot be used as asked."""


@frozen
class Connection:
    """An FMR, open: sdmxlib's client to load into it and read it back as SDMX 3.0."""

    registry: sl.FmrRegistry
    version: str
    """FMR's release, from its product info."""
    write: Write
    """How it may be written to (`write`)."""
    url: str = ""
    """FMR's root, as the sources file gives it, for reports."""

    def __enter__(self) -> Self:
        """Open the client.

        Returns:
            The connection.
        """
        _ = self.registry.__enter__()
        return self

    def __exit__(self, *_: object) -> None:
        """Close the client."""
        self.registry.close()


def connect(
    fmr: Fmr, *, version: str, transport: httpx2.BaseTransport | None = None, timeout: float = 300.0
) -> Connection:
    """Connect to an FMR, knowing how it may be written to (`write`).

    Args:
        fmr: The instance from the sources file.
        version: Its release (`product_info`), for the reports.
        transport: An httpx2 transport to use instead of the network (tests).
        timeout: Seconds to wait for each request.

    Returns:
        The connection, to use as a context manager.

    Raises:
        FmrError: When its password variable is not set.
    """
    password = os.environ.get(fmr.credential_env)
    if password is None:
        msg = f"${fmr.credential_env} is not set (the FMR container's default is 'password'; put it in .env)"
        raise FmrError(msg)
    registry = sl.FmrRegistry(
        f"{fmr.url}{REST_V2}",
        api="3.0",
        auth=(fmr.user, password),
        submit_url=f"{fmr.url}{SUBMIT}",
        timeout=timeout,
        transport=transport,
    )
    return Connection(registry, version, write(fmr), fmr.url)


def require_local(fmr: Fmr) -> None:
    """Refuse an FMR that is not on this machine, for what replaces freely (`verify`).

    Args:
        fmr: The instance.

    Raises:
        FmrError: When it is not local.
    """
    if not is_local(fmr):
        msg = f"{fmr.url}: verifying replaces what an agency maintains, so it is only done to a local FMR"
        raise FmrError(msg)
