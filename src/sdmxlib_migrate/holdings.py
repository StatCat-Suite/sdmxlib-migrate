"""A pull, read through sdmxlib as one message (`sl.read_all_structures`).

The reader is not strict: an artefact it refuses is recorded on the message
(`StructureMessage.refused`), with its reason, and the rest is read.
"""

import sdmxlib as sl
from attrs import frozen

from sdmxlib_migrate.pull import Pull


class HoldingsError(Exception):
    """A pull's files do not read as one structure message."""


@frozen
class Holdings:
    """Everything one pull of a source holds, read through sdmxlib."""

    source: str
    pull: Pull
    message: sl.StructureMessage

    @property
    def artefacts(self) -> list[sl.MaintainableArtefact]:
        """Every artefact the source holds."""
        return self.message.all_artefacts()


def read_holdings(pull: Pull) -> Holdings:
    """Read a pull with sdmxlib.

    Args:
        pull: A checked pull (`load_pull`).

    Returns:
        The source's holdings.

    Raises:
        HoldingsError: When two files hold the same artefact.
    """
    try:
        message = sl.read_all_structures(pull.directory)
    except ValueError as err:
        msg = f"{pull.directory}: {err}"
        raise HoldingsError(msg) from err
    return Holdings(pull.manifest.source, pull, message)
