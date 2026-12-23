import re
from collections import Counter
from pathlib import Path

import msgspec
import pytest
import sdmxlib as sl

from sdmxlib_migrate import cli
from sdmxlib_migrate.apply import Migration, migrate, recommended
from sdmxlib_migrate.assess import Subject, assess
from sdmxlib_migrate.config import Fmr
from sdmxlib_migrate.deploy import DryRun, Standing, dry_run, dry_run_lines
from sdmxlib_migrate.fmr import Connection, ProductInfo, connect
from sdmxlib_migrate.holdings import read_holdings
from sdmxlib_migrate.load import LoadReport, Verdict, load
from tests.fake_fmr import AGENCIES, FMR, FakeFmr, shipped
from tests.fixture import NAMES, SOURCE, pull_fixture
from tests.support import cell, fill
from tests.test_cli import _fixture_config, runner

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("password")]
SHARED = msgspec.structs.replace(FMR, url="https://fmr.example.ca")


@pytest.fixture
def password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FMR_PASSWORD", "password")


@pytest.fixture
def migrated(tmp_path: Path) -> Migration:
    subject = Subject(SOURCE, read_holdings(pull_fixture(tmp_path / "pulls")), NAMES)
    assessment = assess([subject], sdmxlib="0.93.0")
    return migrate(subject, assessment, recommended(assessment, "fixture"), sdmxlib="0.93.0")


def looked(migration: Migration, fake: FakeFmr, *, fmr: Fmr = FMR) -> DryRun:
    with connect(fmr, version="12.5.0", transport=fake.transport()) as connection:
        return dry_run(migration, connection, to="test", url=fmr.url)[0]


def loaded(migration: Migration) -> FakeFmr:
    fake = FakeFmr()
    with connect(FMR, version="12.5.0", transport=fake.transport()) as connection:
        _ = load(migration, connection, sdmxlib="0.93.0", started=cli.datetime.now(cli.UTC))
    return fake


def test_against_an_empty_fmr_everything_is_new_and_nothing_is_written(migrated: Migration) -> None:
    fake = FakeFmr()
    dry = looked(migrated, fake)
    assert {a.standing for a in dry.artefacts} == {Standing.NEW}
    assert fake.submissions == 0
    assert len(dry.sends) == len(dry.artefacts)


def test_what_fmr_holds_as_sent_is_identical(migrated: Migration) -> None:
    fake = loaded(migrated)
    sent = fake.submissions
    standings = Counter(a.standing for a in looked(migrated, fake).artefacts)
    assert set(standings) <= {Standing.IDENTICAL, Standing.NEW}
    assert standings[Standing.IDENTICAL] > 0
    assert fake.submissions == sent


def test_what_fmr_holds_otherwise_is_changed_naming_the_difference(migrated: Migration) -> None:
    fake = loaded(migrated)
    key = next(k for k in sorted(fake.held) if b"<com:Name" in fake.held[k][1])
    original, body = fake.held[key]
    fake.held[key] = (original, re.sub(rb"(<com:Name[^>]*>)[^<]*", rb"\g<1>Renamed on the registry", body, count=1))
    changed = [a for a in looked(migrated, fake).artefacts if a.standing is Standing.CHANGED]
    assert [a.urn.split("=", 1)[1].split("(")[0].upper() for a in changed] == [f"{key[0]}:{key[1]}"]
    assert any("name" in path for path in changed[0].differences)


def test_a_shared_fmr_would_be_sent_only_what_it_does_not_hold(migrated: Migration) -> None:
    fake = loaded(migrated)
    del fake.held[min(fake.held)]
    dry = looked(migrated, fake, fmr=SHARED)
    assert dry.sends == tuple(a.urn for a in dry.artefacts if a.standing is Standing.NEW)
    assert len(dry.sends) >= 1
    assert "replaces nothing" in "\n".join(dry_run_lines(dry))


def _deploy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: FakeFmr, *args: str, given: str = "", unnamed: bool = False
) -> str:
    # `deploy` of the fixture's answered workbook, against the fake FMR: its exit code, then its output.
    # `unnamed` leaves TEST, which maintains TEST:CL_T, with no name.
    config = _fixture_config(tmp_path)
    if unnamed:
        toml = config.read_text(encoding="utf-8").replace('test_agencies = ["TEST"]\n', "")
        _ = config.write_text(toml, encoding="utf-8")
    shared = (
        '[registries.shared]\nurl = "https://fmr.example.ca"\n'
        '[registries.elsewhere-only]\nurl = "https://x.example"\nsources = []\n'
        '[registries.review]\nurl = "https://review.example.ca"\nomit_unnamed = true\n'
    )
    _ = config.write_text(config.read_text(encoding="utf-8") + shared, encoding="utf-8")
    pulls = tmp_path / "pulls"
    _ = pull_fixture(pulls)
    out = tmp_path / "out"
    assert (
        runner.invoke(cli.app, ["assess", "-c", str(config), "--pulls", str(pulls), "--out", str(out)]).exit_code == 0
    )
    (book,) = out.glob("*/decisions-fixture.xlsx")
    for policy in (
        "version.non-final",
        "fmr.actual-constraint",
        "fmr.version-increment",
        "fmr.id-case",
        "fmr.legacy-reference",
    ):
        key = f"fixture:{policy}:policy"
        fill(book, "Policies", key, Choice=str(cell(book, "Policies", key, "Recommended")))
    fill(book, "Policies", "fixture:version.external:policy", Choice="leave")

    def info(_: Fmr) -> ProductInfo:
        return ProductInfo(version="12.5.0")

    def connected(fmr: Fmr, *, version: str) -> Connection:
        return connect(fmr, version=version, transport=fake.transport())

    monkeypatch.setattr(cli, "product_info", info)
    monkeypatch.setattr(cli, "connect", connected)
    monkeypatch.setattr(cli, "DEFAULT_DEPLOYS", tmp_path / "deploy")
    command = ["deploy", str(book), "-c", str(config), "--pulls", str(pulls), *args]
    result = runner.invoke(cli.app, command, input=given)
    return f"{result.exit_code}\n{result.output}"


def test_deploy_names_a_registry_the_sources_file_has(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    output = _deploy(tmp_path, monkeypatch, FakeFmr(), "--to", "elsewhere")
    assert output.startswith("2\n")
    assert "no FMR named 'elsewhere'" in output
    assert "local, shared" in output


def test_deploy_sends_nothing_unless_the_name_is_typed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeFmr()
    output = _deploy(tmp_path, monkeypatch, fake, "--to", "local", given="yes\n")
    assert output.startswith("0\n")
    assert "dry run: 11 new" in output
    assert "Stopped; nothing was sent." in output
    assert fake.submissions == 0
    assert len(list((tmp_path / "deploy").glob("*/fixture/local/dry-run.json"))) == 1


def test_deploy_to_local_typed_loads_and_reads_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeFmr()
    output = _deploy(tmp_path, monkeypatch, fake, "--to", "local", given="local\n")
    assert output.startswith("0\n"), output
    assert fake.submissions == 11
    assert len(list((tmp_path / "deploy").glob("*/fixture/local/load~fmr-12.5.0.json"))) == 1


def test_deploy_to_local_expects_the_agencies_it_ships_with_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Replaced in, FMR keeps the agencies its SDMX:AGENCIES declares: those it ships with (IMF), and one a load
    # before added (CA2), which only what it holds says (GH-5, sdmxlib#688).
    fake = shipped("IMF", "CA2")
    output = _deploy(tmp_path, monkeypatch, fake, "--to", "local", "--confirm", "local")
    assert output.startswith("0\n"), output
    assert {"SDMX", "METATECH", "IMF", "CA2", "STC", "CA1"} <= set(_agencies(fake))
    (path,) = (tmp_path / "deploy").glob("*/fixture/local/load~fmr-12.5.0.json")
    report = msgspec.json.Decoder(LoadReport).decode(path.read_bytes())
    assert [a.urn for a in report.artefacts if len(a.unpredicted) > 0] == [], output


def test_deploy_stops_on_an_agency_with_no_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeFmr()
    output = _deploy(tmp_path, monkeypatch, fake, "--to", "shared", "--confirm", "shared", unnamed=True)
    assert output.startswith("2\n"), output
    assert "name it in agencies.toml" in output
    assert fake.submissions == 0


def test_a_registry_can_leave_out_what_an_agency_with_no_name_maintains(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A registry that says so leaves TEST:CL_T out; named, it is sent.
    fake = shipped()
    output = _deploy(tmp_path, monkeypatch, fake, "--to", "review", "--confirm", "review", unnamed=True)
    assert output.startswith("0\n"), output
    assert "left out for want of a name in agencies.toml: TEST in SDMX:AGENCIES" in output
    assert all(agency != "TEST" for agency, _, _ in fake.held)
    (path,) = (tmp_path / "deploy").glob("*/fixture/review/dry-run.json")
    dry = msgspec.json.Decoder(DryRun).decode(path.read_bytes())
    assert dry.unnamed == ("TEST in SDMX:AGENCIES",)


def test_confirm_must_name_the_same_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    output = _deploy(tmp_path, monkeypatch, FakeFmr(), "--to", "local", "--confirm", "shared")
    assert output.startswith("2\n")
    assert "--confirm 'shared' is not --to 'local'" in output


def _report(directory: Path) -> LoadReport:
    (path,) = (directory / "deploy").glob("*/fixture/shared/load~fmr-12.5.0.json")
    return msgspec.json.Decoder(LoadReport).decode(path.read_bytes())


def _agencies(fake: FakeFmr) -> list[str]:
    message = sl.read(fake.held[AGENCIES][1])
    assert isinstance(message, sl.StructureMessage)
    return [agency.id for agency in message.agency_schemes[0].agencies]


def test_deploy_to_a_shared_fmr_sends_what_it_does_not_hold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = shipped()
    output = _deploy(tmp_path, monkeypatch, fake, "--to", "shared", "--confirm", "shared")
    assert output.startswith("0\n"), output
    assert "dry run: 10 new, 1 adds agencies" in output
    assert "adds agencies to SDMX:AGENCIES(1.0): STC, CA1" in output
    assert "deploying adds: sends the 10 new, adds agencies to 1, and replaces nothing shared holds" in output
    # Two stable versions of one codelist: one at a time, FMR takes the second as replacing the first, so
    # deploy sends them in one message, and both are held.
    assert "sends it as one message" in output
    assert "sdmxlib expects FMR to refuse" not in output
    assert fake.submissions == 3  # each agency scheme on its own, as sdmxlib sends them, then one message
    assert _agencies(fake) == ["SDMX", "METATECH", "STC", "CA1"]
    report = _report(tmp_path)
    assert all(a.verdict is Verdict.ACCEPTED for a in report.artefacts)
    assert all(a.agrees for a in report.artefacts)
    assert ("STC", "CL_B", "1.0.0") in fake.held
    assert ("STC", "CL_B", "2.0.0") in fake.held
    # Read back on the load's own connection: the scheme as FMR holds it now, not as the dry run read it.
    (scheme,) = (a for a in report.artefacts if a.urn.endswith("SDMX:AGENCIES(1.0)"))
    assert list(scheme.differences) == ["AgencyScheme.agencies[METATECH] (only right)"]


def test_deploy_to_a_shared_fmr_holding_a_stable_version_sends_one_artefact_at_a_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = shipped()
    first, again = tmp_path / "first", tmp_path / "again"
    first.mkdir()
    again.mkdir()
    _ = _deploy(first, monkeypatch, fake, "--to", "shared", "--confirm", "shared")
    # It holds STC:CL_B at 1.0.0, so under append it refuses 2.0.0, and in one message all four with it.
    for key in (
        ("STC", "CL_A", "1.0.0"),
        ("STC", "CL_B", "2.0.0"),
        ("STC", "DSD_A", "1.0.0"),
        ("STC", "DF_A", "1.0.0"),
    ):
        del fake.held[key]
    held = dict(fake.held)
    output = _deploy(again, monkeypatch, fake, "--to", "shared", "--confirm", "shared")
    assert output.startswith("0\n"), output
    assert "deploying adds: sends the 4 new, and replaces nothing shared holds" in output
    assert "sends it as one message" not in output
    assert "STC:CL_B(2.0.0): FMR holds it at the stable version 1.0.0" in output
    assert fake.submissions == 3 + 4
    assert fake.held == {**held, ("STC", "CL_A", "1.0.0"): fake.held["STC", "CL_A", "1.0.0"]}
    report = _report(again)
    assert {a.urn.split("=", 1)[1]: a.verdict for a in report.artefacts} == {
        "STC:CL_A(1.0.0)": Verdict.ACCEPTED,
        "STC:CL_B(2.0.0)": Verdict.REFUSED,
        "STC:DSD_A(1.0.0)": Verdict.REFUSED,
        "STC:DF_A(1.0.0)": Verdict.REFUSED,
    }
    assert all(a.agrees for a in report.artefacts)


def test_deploy_to_a_shared_fmr_holding_everything_sends_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = shipped()
    local, shared = tmp_path / "local", tmp_path / "shared"
    local.mkdir()
    shared.mkdir()
    assert _deploy(local, monkeypatch, fake, "--to", "local", "--confirm", "local").startswith("0\n")
    sent = fake.submissions
    output = _deploy(shared, monkeypatch, fake, "--to", "shared", "--confirm", "shared")
    assert output.startswith("0\n"), output
    assert "Nothing to send: shared holds every artefact." in output
    assert fake.submissions == sent


def test_deploy_to_a_shared_fmr_sends_nothing_unless_the_name_is_typed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeFmr()
    output = _deploy(tmp_path, monkeypatch, fake, "--to", "shared", given="\n")
    assert output.startswith("0\n"), output
    assert "Stopped; nothing was sent." in output
    assert fake.submissions == 0


def test_deploy_to_a_shared_fmr_holding_an_artefact_otherwise_sends_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = shipped()
    first, again = tmp_path / "first", tmp_path / "again"
    first.mkdir()
    again.mkdir()
    _ = _deploy(first, monkeypatch, fake, "--to", "shared", "--confirm", "shared")
    # Another source's version of STC:CL_A, or one changed on the registry: which is right is a person's call.
    original, body = fake.held["STC", "CL_A", "1.0.0"]
    renamed = re.sub(rb"(<com:Name[^>]*>)[^<]*", rb"\g<1>Held otherwise", body, count=1)
    fake.held["STC", "CL_A", "1.0.0"] = (original, renamed)
    del fake.held["STC", "CL_B", "1.0.0"]
    sent = fake.submissions
    output = _deploy(again, monkeypatch, fake, "--to", "shared", "--confirm", "shared")
    assert output.startswith("1\n"), output
    assert "changed STC:CL_A(1.0.0)" in output
    assert "shared holds 1 of these artefacts with other content, and nothing chooses between them" in output
    assert "nothing was sent (STC:CL_A(1.0.0))" in output
    assert fake.submissions == sent
    assert ("STC", "CL_B", "1.0.0") not in fake.held


def test_deploy_to_local_replaces_what_it_holds_otherwise(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeFmr()
    first, again = tmp_path / "first", tmp_path / "again"
    first.mkdir()
    again.mkdir()
    _ = _deploy(first, monkeypatch, fake, "--to", "local", "--confirm", "local")
    key = next(k for k in sorted(fake.held) if b"<com:Name" in fake.held[k][1])
    original, body = fake.held[key]
    fake.held[key] = (original, re.sub(rb"(<com:Name[^>]*>)[^<]*", rb"\g<1>Held otherwise", body, count=1))
    output = _deploy(again, monkeypatch, fake, "--to", "local", "--confirm", "local")
    assert output.startswith("0\n"), output
    assert "nothing chooses" not in output


def test_deploy_refuses_a_source_the_registry_does_not_receive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    output = _deploy(tmp_path, monkeypatch, FakeFmr(), "--to", "elsewhere-only")
    assert output.startswith("2\n")
    assert "elsewhere-only does not receive fixture: its sources are []" in output
