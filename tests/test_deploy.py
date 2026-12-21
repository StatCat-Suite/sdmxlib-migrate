import re
from collections import Counter
from pathlib import Path

import msgspec
import pytest

from sdmxlib_migrate import cli
from sdmxlib_migrate.apply import Migration, migrate, recommended
from sdmxlib_migrate.assess import Subject, assess
from sdmxlib_migrate.config import Fmr
from sdmxlib_migrate.deploy import DryRun, Standing, dry_run, dry_run_lines
from sdmxlib_migrate.fmr import Connection, ProductInfo, connect
from sdmxlib_migrate.holdings import read_holdings
from sdmxlib_migrate.load import LoadReport, load
from tests.fake_fmr import FMR, FakeFmr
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
        return dry_run(migration, connection, to="test", url=fmr.url)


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


def _deploy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: FakeFmr, *args: str, given: str = "") -> str:
    # `deploy` of the fixture's answered workbook, against the fake FMR: its exit code, then its output.
    config = _fixture_config(tmp_path)
    shared = (
        '[registries.shared]\nurl = "https://fmr.example.ca"\n'
        '[registries.elsewhere-only]\nurl = "https://x.example"\nsources = []\n'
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
        "fmr.next-major",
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


def test_confirm_must_name_the_same_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    output = _deploy(tmp_path, monkeypatch, FakeFmr(), "--to", "local", "--confirm", "shared")
    assert output.startswith("2\n")
    assert "--confirm 'shared' is not --to 'local'" in output


def test_deploy_to_a_shared_fmr_sends_what_it_does_not_hold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeFmr()
    first, again, last = tmp_path / "first", tmp_path / "again", tmp_path / "last"
    for directory in (first, again, last):
        directory.mkdir()
    output = _deploy(first, monkeypatch, fake, "--to", "shared", "--confirm", "shared")
    assert output.startswith("0\n"), output
    assert "deploying adds: sends the 11 new, and replaces nothing shared holds" in output
    assert fake.submissions == 11
    held = dict(fake.held)
    assert len(held) == 11
    del fake.held[min(held)]
    output = _deploy(again, monkeypatch, fake, "--to", "shared", "--confirm", "shared")
    assert output.startswith("0\n"), output
    assert "deploying adds: sends the 1 new, and replaces nothing shared holds" in output
    assert fake.submissions == 12
    assert fake.held == held
    (path,) = (again / "deploy").glob("*/fixture/shared/load~fmr-12.5.0.json")
    report = msgspec.json.Decoder(LoadReport).decode(path.read_bytes())
    assert [a.agrees for a in report.artefacts] == [True]
    output = _deploy(last, monkeypatch, fake, "--to", "shared", "--confirm", "shared")
    assert output.startswith("0\n"), output
    assert "Nothing to send: shared holds every artefact." in output
    assert fake.submissions == 12


def test_deploy_to_a_shared_fmr_sends_nothing_unless_the_name_is_typed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeFmr()
    output = _deploy(tmp_path, monkeypatch, fake, "--to", "shared", given="\n")
    assert output.startswith("0\n"), output
    assert "Stopped; nothing was sent." in output
    assert fake.submissions == 0


def test_deploy_refuses_a_source_the_registry_does_not_receive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    output = _deploy(tmp_path, monkeypatch, FakeFmr(), "--to", "elsewhere-only")
    assert output.startswith("2\n")
    assert "elsewhere-only does not receive fixture: its sources are []" in output
