"""Several sources deployed as one load (GH-20): versions spread across sources go in ascending order."""

import itertools
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

import msgspec
import pytest
import sdmxlib as sl

from sdmxlib_migrate import cli, pull
from sdmxlib_migrate.apply import ApplyReport, Migration, together
from sdmxlib_migrate.catalogue import ConflictError
from sdmxlib_migrate.config import Fmr, Profile, Source
from sdmxlib_migrate.deploy import dry_run, dry_run_lines
from sdmxlib_migrate.fmr import Connection, ProductInfo, connect
from sdmxlib_migrate.load import LoadReport, Verdict, load
from sdmxlib_migrate.pull import Pull
from tests.fake_fmr import FMR, FakeFmr
from tests.fixture import NAMES, SOURCE, STARTED, nsi, pull_fixture
from tests.support import cell, fill
from tests.test_cli import runner

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("password")]
SHARED = msgspec.structs.replace(FMR, url="https://fmr.example.ca")
TARGET = sl.migration.Target.fmr("12.5.0")
#: A second source serving the fixture's structures, so every artefact of the two is the same.
TWIN = Source(id="twin", url="https://twin.example/rest", test_agencies=("TEST",), profile=Profile.DOTSTAT)


@pytest.fixture
def password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FMR_PASSWORD", "password")


def _codelist(id: str, version: str, codes: int) -> sl.Codelist:
    return sl.Codelist(
        id, "SDMX", version=version, name={"en": id}, codes=[sl.Code(str(n), name={"en": str(n)}) for n in range(codes)]
    )


def _migration(source: str, *codelists: sl.Codelist) -> Migration:
    # A source's migration of codelists already in SDMX 3.0's versions: nothing to answer.
    applied = sl.migration.plan(sl.StructureMessage.containing(*codelists), target=TARGET).apply({})
    report = ApplyReport(
        run=f"{source}@run", source=source, sdmxlib="0.109.0", target="fmr-12.5.0", applied=(), added=()
    )
    return Migration(report=report, message=applied.message, left_out=(), applied=applied, target=TARGET)


#: A holds X at 1.0.0 and 1.1.0 and Y at 1.7.0; B holds X at 1.1.0 and Y at 1.6.0: each a version below the other's.
A = _migration("a", _codelist("CL_X", "1.0.0", 9), _codelist("CL_X", "1.1.0", 31), _codelist("CL_Y", "1.7.0", 5))
B = _migration("b", _codelist("CL_X", "1.1.0", 31), _codelist("CL_Y", "1.6.0", 4))


def _loaded(fake: FakeFmr, migration: Migration, fmr: Fmr = FMR) -> LoadReport:
    with connect(fmr, version="12.5.0", transport=fake.transport()) as connection:
        _, sending = dry_run(migration, connection, to="test", url=fmr.url)
        return load(migration, connection, sdmxlib="0.109.0", started=datetime.now(UTC), sending=sending)


def _refused(report: LoadReport) -> dict[str, str]:
    return {a.urn.split("=", 1)[1]: a.reason for a in report.artefacts if a.verdict is Verdict.REFUSED}


@pytest.mark.parametrize(("first", "second", "blocked"), [(A, B, "SDMX:CL_Y(1.6.0)"), (B, A, "SDMX:CL_X(1.0.0)")])
def test_one_source_after_the_other_blocks_a_lower_version_either_way(
    first: Migration, second: Migration, blocked: str
) -> None:
    fake = FakeFmr()
    assert _refused(_loaded(fake, first)) == {}
    refused = _refused(_loaded(fake, second))
    assert list(refused) == [blocked]
    assert "is lower then the latest version" in refused[blocked]


@pytest.mark.parametrize("fmr", [FMR, SHARED], ids=["replaced-in", "added-to"])
def test_together_every_version_of_both_is_accepted_as_predicted(fmr: Fmr) -> None:
    fake = FakeFmr()
    report = _loaded(fake, together([A, B]), fmr)
    assert sorted(a.urn.split("=", 1)[1] for a in report.artefacts) == [
        "SDMX:CL_X(1.0.0)",
        "SDMX:CL_X(1.1.0)",
        "SDMX:CL_Y(1.6.0)",
        "SDMX:CL_Y(1.7.0)",
    ]
    assert _refused(report) == {}
    assert all(a.agrees for a in report.artefacts)
    # The version both hold is sent once, from both.
    assert {a.urn.split("=", 1)[1]: a.sources for a in report.artefacts}["SDMX:CL_X(1.1.0)"] == ("a", "b")


def test_a_load_of_several_says_what_each_source_brought() -> None:
    with connect(SHARED, version="12.5.0", transport=FakeFmr().transport()) as connection:
        dry, _ = dry_run(together([A, B]), connection, to="shared", url=SHARED.url)
    lines = "\n".join(dry_run_lines(dry))
    assert dry.source == "a+b"
    assert "one load of 2 sources: a 3, b 2; 1 of them from more than one, sent once" in lines
    assert dry.refused == {}


def test_together_stops_where_two_sources_differ_and_chooses_neither() -> None:
    other = _migration("c", _codelist("CL_X", "1.1.0", 30))
    with pytest.raises(ConflictError, match=r"SDMX:CL_X\(1\.1\.0\): a and c differ at"):
        _ = together([A, other])


def test_one_source_is_its_own_load() -> None:
    assert together([A]) is A


# The command: two sources' answered workbooks deployed as one load.


def _sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: FakeFmr) -> tuple[Path, Path]:
    # The fixture and its twin pulled, a config naming both and a shared FMR, and the CLI on the fake FMR.
    config = tmp_path / "sources.toml"
    sources = "".join(
        f'[[sources]]\nid = "{s.id}"\nurl = "{s.url}"\ntest_agencies = ["TEST"]\nprofile = "dotstat"\n'
        for s in (SOURCE, TWIN)
    )
    _ = config.write_text(sources + '[registries.shared]\nurl = "https://fmr.example.ca"\n', encoding="utf-8")
    names = "".join(f'"{agency}" = {{ en = "{name["en"]}" }}\n' for agency, name in NAMES.items())
    _ = (tmp_path / "agencies.toml").write_text(names, encoding="utf-8")
    pulls = tmp_path / "pulls"
    _ = pull_fixture(pulls)
    _ = pull.pull(TWIN, pulls, transport=nsi(), now=lambda: STARTED)
    clock = itertools.count(1)

    def info(_: Fmr) -> ProductInfo:
        return ProductInfo(version="12.5.0")

    def connected(fmr: Fmr, *, version: str) -> Connection:
        return connect(fmr, version=version, transport=fake.transport())

    def pull_registry(name: str, url: str, registry: sl.RestRegistry, root: Path) -> Pull:
        when = datetime(2026, 11, 25, 13, 0, next(clock), tzinfo=UTC)
        return pull.pull_registry(name, url, registry, root, now=lambda: when)

    monkeypatch.setattr(cli, "product_info", info)
    monkeypatch.setattr(cli, "connect", connected)
    monkeypatch.setattr(cli, "pull_registry", pull_registry)
    monkeypatch.setattr(cli, "DEFAULT_DEPLOYS", tmp_path / "deploy")
    return config, pulls


def _answered(tmp_path: Path, config: Path, pulls: Path, source: str, *assess: str) -> Path:
    # One source assessed (with `assess` as more arguments) into its own run, its policies at sdmxlib's recommendations.
    out = tmp_path / "out" / source
    command = ["assess", source, "-c", str(config), "--pulls", str(pulls), "--out", str(out), *assess]
    assessed = runner.invoke(cli.app, command)
    assert assessed.exit_code == 0, assessed.output
    (book,) = out.glob(f"*/decisions-{source}.xlsx")
    for policy in ("version.non-final", "fmr.actual-constraint", "fmr.version-increment", "fmr.id-case"):
        key = f"{source}:{policy}:policy"
        fill(book, "Policies", key, Choice=str(cell(book, "Policies", key, "Recommended")))
    for policy, choice in _CHOSEN.items():
        fill(book, "Policies", f"{source}:{policy}:policy", Choice=choice)
    return book


#: Policies with no recommendation, answered as the deploy tests answer them.
_CHOSEN: Mapping[str, str] = {"version.external": "leave", "fmr.legacy-reference": "keep"}


def _deploy(config: Path, pulls: Path, *books: Path) -> str:
    command = ["deploy", *map(str, books), "-c", str(config), "--pulls", str(pulls), "--to", "shared"]
    result = runner.invoke(cli.app, [*command, "--confirm", "shared"])
    return f"{result.exit_code}\n{result.output}"


def test_deploy_of_two_sources_sends_what_both_hold_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeFmr()
    config, pulls = _sources(tmp_path, monkeypatch, fake)
    books = [_answered(tmp_path, config, pulls, source) for source in ("fixture", "twin")]
    output = _deploy(config, pulls, *books)
    assert output.startswith("0\n"), output
    assert "fixture+twin to shared" in output
    assert "one load of 2 sources: fixture 12, twin 12; 12 of them from more than one, sent once" in output
    assert fake.submissions == 12
    (directory,) = (tmp_path / "deploy" / cli.TOGETHER).glob("*/shared")
    runs = msgspec.json.Decoder(dict[str, str]).decode((directory / "runs.json").read_bytes())
    assert sorted(runs) == ["decisions-fixture.xlsx", "decisions-twin.xlsx"]
    report = msgspec.json.Decoder(LoadReport).decode((directory / "load~fmr-12.5.0.json").read_bytes())
    assert {a.sources for a in report.artefacts} == {("fixture", "twin")}


def test_sources_assessed_against_different_copies_are_not_deployed_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeFmr()
    config, pulls = _sources(tmp_path, monkeypatch, fake)
    books = [
        _answered(tmp_path, config, pulls, "fixture", "--against", "shared"),
        _answered(tmp_path, config, pulls, "twin"),
    ]
    output = _deploy(config, pulls, *books)
    assert output.startswith("2\n"), output
    assert "assessed against the same copy of shared, or none" in output
    assert fake.submissions == 0


def test_a_source_is_deployed_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config, pulls = _sources(tmp_path, monkeypatch, FakeFmr())
    book = _answered(tmp_path, config, pulls, "fixture")
    output = _deploy(config, pulls, book, book)
    assert output.startswith("2\n"), output
    assert "each source is deployed once" in output
