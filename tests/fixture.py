"""The fixture source: a mock .Stat NSI serving `tests/fixtures/dotstat/`, and its pull."""

from datetime import UTC, datetime
from pathlib import Path

import httpx2
import sdmxlib as sl

from sdmxlib_migrate.config import Profile, Source
from sdmxlib_migrate.pull import Pull, pull

FIXTURES = Path(__file__).parent / "fixtures" / "dotstat"
SOURCE = Source(id="fixture", url="https://nsi.example/rest", test_agencies=("TEST",), profile=Profile.DOTSTAT)
STARTED = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
#: Names for the sub-agency the fixture's CA1.QOL:CL_Q needs declared, and its new scheme.
NAMES = {"CA1.QOL": {"en": "Quality of life"}, "CA1:AGENCIES": {"en": "AGENCIES"}}
#: A stable version of the fixture's STC:CL_A that the fixture does not hold, as a registry loaded before might.
CL_A_2 = sl.Codelist("CL_A", "STC", version="2.0.0", name={"en": "A"}, codes=[sl.Code(id="X", name={"en": "X"})])


def nsi(failing: frozenset[str] = frozenset()) -> httpx2.MockTransport:
    """Serve each fixture file as its resource; 404 for the rest, as .Stat NSI does.

    Args:
        failing: Resources to answer with a 500 instead.

    Returns:
        A transport for `pull`.
    """

    def handle(request: httpx2.Request) -> httpx2.Response:
        resource = request.url.path.split("/")[2]
        if resource in failing:
            return httpx2.Response(500, text="Internal Server Error")
        path = FIXTURES / f"{resource}.xml"
        if not path.is_file():
            return httpx2.Response(404, text="NoResultsFound")
        headers = {"content-type": "application/vnd.sdmx.structure+xml; version=2.1"}
        return httpx2.Response(200, content=path.read_bytes(), headers=headers)

    return httpx2.MockTransport(handle)


def pull_fixture(root: Path, *, when: datetime = STARTED, failing: frozenset[str] = frozenset()) -> Pull:
    """Pull the fixture source into `root`.

    Args:
        root: The pulls directory.
        when: The clock's time for the pull.
        failing: Resources the mock answers with a 500.

    Returns:
        The pull.
    """
    return pull(SOURCE, root, transport=nsi(failing), now=lambda: when)
