import hashlib
from datetime import UTC, datetime
from pathlib import Path

import httpx2
import msgspec
import pytest
from sdmxlib.api.resources import RESOURCES_21

from sdmxlib_migrate.config import SdmxApi
from sdmxlib_migrate.fmr import connect
from sdmxlib_migrate.holdings import read_holdings
from sdmxlib_migrate.profiles import DOTSTAT, PLAIN
from sdmxlib_migrate.pull import PULL, Outcome, PullError, latest_pull, load_pull, pull, pull_registry
from tests.fake_fmr import FMR, shipped
from tests.fixture import CL_A_2, FIXTURES, SOURCE, STARTED, nsi, pull_fixture

pytestmark = pytest.mark.unit


def test_every_resource_is_asked_for_and_each_answer_recorded(tmp_path: Path) -> None:
    pulled = pull_fixture(tmp_path)
    outcomes = {download.resource: download.outcome(DOTSTAT) for download in pulled.downloads}
    assert tuple(outcomes) == RESOURCES_21
    held = {
        "agencyscheme",
        "codelist",
        "conceptscheme",
        "contentconstraint",
        "dataflow",
        "datastructure",
        "metadatastructure",
    }
    assert {resource for resource, outcome in outcomes.items() if outcome is Outcome.WRITTEN} == held
    assert all(outcome is Outcome.NONE_HELD for resource, outcome in outcomes.items() if resource not in held)
    assert pulled.directory == tmp_path / "fixture" / "20261125T120000Z"


def test_the_bodies_are_kept_byte_for_byte(tmp_path: Path) -> None:
    pulled = pull_fixture(tmp_path)
    written = [d for d in pulled.downloads if d.outcome(DOTSTAT) is Outcome.WRITTEN]
    assert len(written) == 7
    for download in written:
        original = (FIXTURES / f"{download.resource}.xml").read_bytes()
        assert (pulled.directory / f"{download.resource}.xml").read_bytes() == original
        assert download.sha256 == hashlib.sha256(original).hexdigest()


def test_a_failing_resource_is_recorded_and_the_rest_kept(tmp_path: Path) -> None:
    pulled = pull_fixture(tmp_path, failing=frozenset({"codelist"}))
    (failed,) = pulled.failed(DOTSTAT)
    assert (failed.resource, failed.http_status) == ("codelist", 500)
    assert failed.detail.startswith("500")
    assert (pulled.directory / "agencyscheme.xml").is_file()


def test_a_pull_reopens_with_its_manifest(tmp_path: Path) -> None:
    pulled = pull_fixture(tmp_path)
    assert load_pull(pulled.directory) == pulled


def test_a_changed_file_is_refused(tmp_path: Path) -> None:
    pulled = pull_fixture(tmp_path)
    _ = (pulled.directory / "codelist.xml").write_bytes(b"<edited/>")
    with pytest.raises(PullError, match="does not match the digest"):
        _ = load_pull(pulled.directory)


def test_a_directory_without_its_records_is_refused(tmp_path: Path) -> None:
    with pytest.raises(PullError, match=PULL):
        _ = load_pull(tmp_path)


def test_the_latest_pull_is_the_newest(tmp_path: Path) -> None:
    _ = pull_fixture(tmp_path)
    newer = pull_fixture(tmp_path, when=datetime(2026, 11, 26, tzinfo=UTC))
    assert latest_pull(tmp_path, "fixture").directory == newer.directory


def test_a_source_never_pulled_says_how_to_pull_it(tmp_path: Path) -> None:
    with pytest.raises(PullError, match="sdmxlib-migrate pull fixture"):
        _ = latest_pull(tmp_path, "fixture")


def test_two_pulls_in_one_second_are_refused(tmp_path: Path) -> None:
    _ = pull_fixture(tmp_path)
    with pytest.raises(PullError, match="already exists"):
        _ = pull_fixture(tmp_path)


def test_a_3_0_source_is_refused(tmp_path: Path) -> None:
    with pytest.raises(PullError, match=r"SDMX REST 2\.1"):
        _ = pull(msgspec.structs.replace(SOURCE, api=SdmxApi.V3_0), tmp_path, transport=nsi())


def test_a_token_that_is_not_set_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    variable = "FIXTURE_TOKEN"
    monkeypatch.delenv(variable, raising=False)
    with pytest.raises(PullError, match=r"\$FIXTURE_TOKEN is not set"):
        _ = pull(msgspec.structs.replace(SOURCE, token_env=variable), tmp_path, transport=nsi())


def test_a_token_is_sent_as_a_bearer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    variable = "FIXTURE_TOKEN"
    monkeypatch.setenv(variable, "abc")
    seen: list[str | None] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.headers.get("authorization"))
        return httpx2.Response(404)

    _ = pull(msgspec.structs.replace(SOURCE, token_env=variable), tmp_path, transport=httpx2.MockTransport(handle))
    assert set(seen) == {"Bearer abc"}


def test_a_response_that_is_not_xml_is_a_failure(tmp_path: Path) -> None:
    transport = httpx2.MockTransport(lambda _: httpx2.Response(200, text="<html>login</html>"))
    pulled = pull(SOURCE, tmp_path, transport=transport)
    assert len(pulled.failed(DOTSTAT)) == len(RESOURCES_21)


def test_a_resource_the_nsi_does_not_implement_is_unsupported_not_failed(tmp_path: Path) -> None:
    transport = httpx2.MockTransport(lambda _: httpx2.Response(501, text="The method or operation is not implemented."))
    pulled = pull(SOURCE, tmp_path, transport=transport)
    assert pulled.failed(DOTSTAT) == ()
    assert {d.outcome(DOTSTAT) for d in pulled.downloads} == {Outcome.UNSUPPORTED}


def test_a_501_from_a_plain_sdmx_source_is_a_failure(tmp_path: Path) -> None:
    transport = httpx2.MockTransport(lambda _: httpx2.Response(501, text="The method or operation is not implemented."))
    pulled = pull(SOURCE, tmp_path, transport=transport)
    assert len(pulled.failed(PLAIN)) == len(RESOURCES_21)


def test_an_unreachable_source_is_a_pull_error(tmp_path: Path) -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        refused = "connection refused"
        raise httpx2.ConnectError(refused, request=request)

    with pytest.raises(PullError, match="fixture"):
        _ = pull(SOURCE, tmp_path, transport=httpx2.MockTransport(refuse))


def _pull_registry(root: Path, monkeypatch: pytest.MonkeyPatch, failing: frozenset[str] = frozenset()) -> Path:
    # A pull of a fake FMR holding SDMX:AGENCIES and STC:CL_A(2.0.0), as `shared`.
    monkeypatch.setenv("FMR_PASSWORD", "password")
    fake = shipped()
    fake.hold(CL_A_2)
    fake.failing = failing
    with connect(FMR, version="12.5.0", transport=fake.transport()) as connection:
        return pull_registry("shared", FMR.url, connection.registry, root, now=lambda: STARTED).directory


def test_a_registry_is_pulled_whole_as_sdmx_ml_3_0_beside_the_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = _pull_registry(tmp_path, monkeypatch)
    # No source id holds a ".", so a registry's pulls are never a source's.
    assert directory == tmp_path / "registry.shared" / "20261125T120000Z"
    pulled = load_pull(directory)
    assert (pulled.manifest.source, pulled.manifest.api) == ("shared", SdmxApi.V3_0)
    assert {d.resource for d in pulled.downloads if d.status == "written"} == {"agencyscheme", "codelist"}
    held = read_holdings(pulled).artefacts
    assert sorted(str(a.urn).split("=", 1)[1] for a in held) == ["SDMX:AGENCIES(1.0)", "STC:CL_A(2.0.0)"]


def test_a_registry_that_refuses_a_resource_is_not_pulled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # What it holds is then not known whole, and a plan against part of it would ask too little.
    with pytest.raises(PullError, match="shared: what it holds could not be read whole; it refused dataflow"):
        _ = _pull_registry(tmp_path, monkeypatch, failing=frozenset({"dataflow"}))
