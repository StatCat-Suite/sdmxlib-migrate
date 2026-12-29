import itertools
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

import attrs
import msgspec
import pytest
import sdmxlib as sl

from sdmxlib_migrate import cli, pull
from sdmxlib_migrate.apply import Migration, migrate, recommended
from sdmxlib_migrate.assess import Subject, assess
from sdmxlib_migrate.config import Fmr
from sdmxlib_migrate.deploy import DryRun, Since, Standing, dry_run, dry_run_lines
from sdmxlib_migrate.fmr import Connection, ProductInfo, connect
from sdmxlib_migrate.holdings import read_holdings
from sdmxlib_migrate.load import LoadReport, Verdict, load
from sdmxlib_migrate.pull import Pull
from tests.fake_fmr import AGENCIES, FMR, FakeFmr, pulled, shipped
from tests.fixture import CL_A_2, NAMES, SOURCE, pull_fixture
from tests.support import cell, fill
from tests.test_cli import _fixture_config, runner

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("password")]
SHARED = msgspec.structs.replace(FMR, url="https://fmr.example.ca")
NO_ANSWERS: Mapping[str, str] = {}
CL = "urn:sdmx:org.sdmx.infomodel.codelist.Codelist"
HELD_POLICY = "fixture:fmr.held-version:policy"
HELD_CL_A = f"fixture:fmr.held-version@{CL}=STC:CL_A(1.0)"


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


def _assessed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake: FakeFmr,
    *assess: str,
    answer: Mapping[str, str] = NO_ANSWERS,
) -> list[str]:
    # The fixture pulled, assessed (with `assess` as more arguments) and its workbook answered, against the fake
    # FMR: the `deploy` command for it, less where to. `answer` is a policy or a row's key, to its choice.
    config = _fixture_config(tmp_path)
    shared = (
        '[registries.shared]\nurl = "https://fmr.example.ca"\n'
        '[registries.other]\nurl = "https://other.example.ca"\n'
        '[registries.elsewhere-only]\nurl = "https://x.example"\nsources = []\n'
    )
    _ = config.write_text(config.read_text(encoding="utf-8") + shared, encoding="utf-8")
    pulls = tmp_path / "pulls"
    _ = pull_fixture(pulls)
    out = tmp_path / "out"

    def info(_: Fmr) -> ProductInfo:
        return ProductInfo(version="12.5.0")

    def connected(fmr: Fmr, *, version: str) -> Connection:
        return connect(fmr, version=version, transport=fake.transport())

    # Each pull of the registry is a second after the one before: no two share a timestamp.
    clock = itertools.count(1)

    def pull_registry(name: str, url: str, registry: sl.RestRegistry, root: Path) -> Pull:
        when = datetime(2026, 11, 25, 13, 0, next(clock), tzinfo=UTC)
        return pull.pull_registry(name, url, registry, root, now=lambda: when)

    monkeypatch.setattr(cli, "product_info", info)
    monkeypatch.setattr(cli, "connect", connected)
    monkeypatch.setattr(cli, "pull_registry", pull_registry)
    monkeypatch.setattr(cli, "DEFAULT_DEPLOYS", tmp_path / "deploy")
    assessed = runner.invoke(cli.app, ["assess", "-c", str(config), "--pulls", str(pulls), "--out", str(out), *assess])
    assert assessed.exit_code == 0, assessed.output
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
    for key, option in answer.items():
        fill(book, "Policies" if key.endswith(":policy") else "Decisions", key, Choice=option)
    return ["deploy", str(book), "-c", str(config), "--pulls", str(pulls)]


def _run(command: Sequence[str], *args: str, given: str = "") -> str:
    # A command's exit code, then its output.
    result = runner.invoke(cli.app, [*command, *args], input=given)
    return f"{result.exit_code}\n{result.output}"


def _deploy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: FakeFmr, *args: str, given: str = "") -> str:
    # `deploy` of the fixture's answered workbook, against the fake FMR: its exit code, then its output.
    return _run(_assessed(tmp_path, monkeypatch, fake), *args, given=given)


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
    # Two stable versions of one codelist: one at a time, sdmxlib sends the second under replace, which FMR
    # adds beside the first, so the load goes one artefact at a time and both are held.
    assert "sends it as one message" not in output
    assert "under replace" not in output
    assert "sdmxlib expects FMR to refuse" not in output
    assert fake.submissions == 11  # one POST for each of the 11 artefacts
    assert _replaced_in(fake) == {"SDMX:AGENCIES(1.0)", "STC:CL_B(2.0.0)"}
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
    before = fake.submissions
    # It holds STC:CL_B at 1.0.0 before the load, so under append it refuses 2.0.0, and in one message all
    # four with it.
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
    assert (
        "1 of those are versions of artefacts shared holds another version of by then, which FMR refuses under "
        "append: assessed with `--against shared`, each is asked about or sent under replace"
    ) in output
    assert fake.submissions == before + 4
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


def _holding_another_version() -> FakeFmr:
    # A shared FMR holding STC:CL_A at 2.0.0, as another source sent it; the fixture has it at 1.0.
    fake = shipped()
    fake.hold(CL_A_2)
    return fake


def _against(fake: FakeFmr, tmp_path: Path, *, sub: str = "held") -> tuple[Subject, Migration]:
    # The fixture assessed against the fake, as `shared`, and migrated at sdmxlib's recommendations:
    # `fmr.held-version` has none, and takes its first option, `replace`.
    subject = Subject(SOURCE, read_holdings(pull_fixture(tmp_path / sub)), NAMES, against=pulled(fake, tmp_path / sub))
    assessment = assess([subject], sdmxlib="0.93.0")
    return subject, migrate(subject, assessment, recommended(assessment, "fixture"), sdmxlib="0.93.0")


def _replaced_in(fake: FakeFmr) -> set[str]:
    # What was submitted under REPLACE. An append load sends the FMR's own SDMX:AGENCIES so, with the agencies
    # the migration adds: sdmxlib's way of adding agencies (`FmrRegistry.submit`).
    return {urn.split("=", 1)[1] for urn, action in fake.actions.items() if action == "REPLACE"}


def _since(subject: Subject, fake: FakeFmr, tmp_path: Path, *, hour: int = 14) -> Since:
    # What the fake held when the subject was assessed against it, and what it holds now, at `hour`.
    assert subject.against is not None
    now = pulled(fake, tmp_path / "now", when=datetime(2026, 11, 25, hour, 0, tzinfo=UTC))
    return Since(subject.against, now)


def _sent(migration: Migration, fake: FakeFmr, held: Since | None) -> tuple[DryRun, LoadReport]:
    # The dry run of a deploy to the fake as a shared FMR, and its load.
    with connect(SHARED, version="12.5.0", transport=fake.transport()) as connection:
        dry, sending = dry_run(migration, connection, to="shared", url=SHARED.url, held=held)
        started = cli.datetime.now(cli.UTC)
        return dry, load(migration, connection, sdmxlib="0.93.0", started=started, sending=sending)


def test_a_version_the_fmr_holds_another_of_is_sent_under_replace_when_answered_so(tmp_path: Path) -> None:
    fake = _holding_another_version()
    held = fake.held["STC", "CL_A", "2.0.0"]
    subject, migration = _against(fake, tmp_path)
    dry, report = _sent(migration, fake, _since(subject, fake, tmp_path))
    assert dry.taken == ()
    # STC:CL_A(1.0.0) as answered. sdmxlib sends STC:CL_B(2.0.0) under replace itself: the load adds 1.0.0
    # before it, which FMR holds by then.
    assert [urn.split("=", 1)[1] for urn in dry.replace] == ["STC:CL_A(1.0.0)"]
    assert dry.answered == 1
    assert dry.granularity == "artefact"
    assert _replaced_in(fake) == {"SDMX:AGENCIES(1.0)", "STC:CL_A(1.0.0)", "STC:CL_B(2.0.0)"}
    assert Counter(fake.actions.values()) == Counter({"APPEND": 9, "REPLACE": 3})
    assert {key[2] for key in fake.held if key[:2] == ("STC", "CL_A")} == {"1.0.0", "2.0.0"}
    assert {key[2] for key in fake.held if key[:2] == ("STC", "CL_B")} == {"1.0.0", "2.0.0"}
    # What the FMR held is as it was.
    assert fake.held["STC", "CL_A", "2.0.0"] == held
    sent = {a.urn.split("=", 1)[1]: a.verdict for a in report.artefacts}
    assert sent["STC:CL_A(1.0.0)"] is Verdict.ACCEPTED
    assert sent["STC:CL_B(2.0.0)"] is Verdict.ACCEPTED
    lines = "\n".join(dry_run_lines(dry))
    assert "sends 1 of the new under replace, where FMR adds a version beside the ones it holds:" in lines
    assert "1 as answered (fmr.held-version): versions of artefacts shared holds" in lines
    assert "an earlier deploy of this run added" not in lines
    assert "assess --against" not in lines


def test_a_run_not_assessed_against_the_fmr_sends_nothing_under_replace_and_names_assess_against(
    migrated: Migration,
) -> None:
    fake = _holding_another_version()
    dry, report = _sent(migrated, fake, None)
    assert (dry.replace, dry.answered, dry.against) == ((), 0, None)
    # sdmxlib sends STC:CL_B(2.0.0) under replace: the load itself adds 1.0.0 before it.
    assert _replaced_in(fake) == {"SDMX:AGENCIES(1.0)", "STC:CL_B(2.0.0)"}
    assert dry.held_versions == 0
    assert ("STC", "CL_B", "2.0.0") in fake.held
    # The dry run looked up only the URNs it sends, so it did not see STC:CL_A(2.0.0), and FMR refused 1.0.0.
    assert f"{CL}=STC:CL_A(1.0.0)" not in dry.refused
    (unforeseen,) = (a for a in report.artefacts if a.urn.endswith("STC:CL_A(1.0.0)"))
    assert unforeseen.verdict is Verdict.REFUSED
    assert ("STC", "CL_A", "1.0.0") not in fake.held
    assert "assess --against" not in "\n".join(dry_run_lines(dry))


def test_a_version_of_an_artefact_an_earlier_deploy_added_is_sent_under_replace(tmp_path: Path) -> None:
    fake = _holding_another_version()
    subject, migration = _against(fake, tmp_path)
    # An earlier deploy of this run got as far as STC:CL_B(1.0.0), so the FMR holds it before this load.
    (first,) = (a for a in migration.message.codelists if (a.id, a.version) == ("CL_B", "1.0.0"))
    fake.hold(first)
    dry, report = _sent(migration, fake, _since(subject, fake, tmp_path))
    assert dry.taken == ()
    assert [urn.split("=", 1)[1] for urn in dry.replace] == ["STC:CL_A(1.0.0)", "STC:CL_B(2.0.0)"]
    assert dry.answered == 1
    assert _replaced_in(fake) == {"SDMX:AGENCIES(1.0)", "STC:CL_A(1.0.0)", "STC:CL_B(2.0.0)"}
    assert ("STC", "CL_B", "2.0.0") in fake.held
    assert all(a.verdict is Verdict.ACCEPTED for a in report.artefacts)
    assert "1 of artefacts an earlier deploy of this run added" in "\n".join(dry_run_lines(dry))


def test_a_later_draft_of_an_artefact_the_load_adds_sends_the_load_as_one_message(tmp_path: Path) -> None:
    # One at a time, sdmxlib sends a later draft under append and FMR refuses it; one message takes both.
    holdings = read_holdings(pull_fixture(tmp_path / "pulls"))
    draft = sl.Codelist(
        "CL_A", "STC", version="1.1.0-draft", name={"en": "A"}, codes=[sl.Code(id="X", name={"en": "X"})]
    )
    # Less the metadata structure, which references a concept scheme the fixture lacks and refuses the message.
    kept = [artefact for artefact in holdings.artefacts if not isinstance(artefact, sl.MetadataStructure)]
    message = sl.StructureMessage.containing(*kept, draft)
    subject = Subject(SOURCE, attrs.evolve(holdings, message=message), NAMES)
    assessment = assess([subject], sdmxlib="0.93.0")
    migration = migrate(subject, assessment, recommended(assessment, "fixture"), sdmxlib="0.93.0")
    fake = shipped()
    dry, report = _sent(migration, fake, None)
    assert dry.granularity == "message"
    assert dry.refused == {}
    assert "sends it as one message" in "\n".join(dry_run_lines(dry))
    assert ("STC", "CL_A", "1.1.0-draft") in fake.held
    assert all(a.verdict is Verdict.ACCEPTED for a in report.artefacts)


def test_what_the_fmr_holds_is_never_sent_under_replace(tmp_path: Path) -> None:
    # Answered `replace` while the FMR did not hold STC:CL_A(1.0.0); it has since taken one with other content.
    fake = _holding_another_version()
    subject, migration = _against(fake, tmp_path)
    assert [urn.split("=", 1)[1] for urn in migration.applied.replaces] == ["STC:CL_A(1.0.0)"]
    fake.hold(attrs.evolve(CL_A_2, version="1.0.0"))
    with connect(SHARED, version="12.5.0", transport=fake.transport()) as connection:
        held = _since(subject, fake, tmp_path)
        dry, sending = dry_run(migration, connection, to="shared", url=SHARED.url, held=held)
    assert f"{CL}=STC:CL_A(1.0.0)" not in dry.replace
    assert f"{CL}=STC:CL_A(1.0.0)" not in sending.replace
    assert f"{CL}=STC:CL_A(1.0.0)" not in dry.sends
    assert [a.urn.split("=", 1)[1] for a in dry.conflicts] == ["STC:CL_A(1.0.0)"]


def test_a_local_fmr_is_replaced_in_whole_whatever_was_answered(tmp_path: Path) -> None:
    fake = _holding_another_version()
    subject, migration = _against(fake, tmp_path)
    fake.hold(attrs.evolve(CL_A_2, id="CL_LOW"))
    with connect(FMR, version="12.5.0", transport=fake.transport()) as connection:
        held = _since(subject, fake, tmp_path)
        dry, sending = dry_run(migration, connection, to="local", url=FMR.url, held=held)
    assert (dry.replace, sending.replace, sending.only, dry.taken) == ((), (), None, ())
    assert len(dry.sends) == len(dry.artefacts)


def test_deploy_assessed_against_the_fmr_sends_the_answered_versions_under_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _holding_another_version()
    command = _assessed(tmp_path, monkeypatch, fake, "--against", "shared", answer={HELD_CL_A: "replace"})
    assert "~against-shared@20261125T130001Z" in command[1]
    output = _run(command, "--to", "shared", "--confirm", "shared")
    assert output.startswith("0\n"), output
    # Pulled again for the deploy: the plan is made against what it holds now.
    assert sorted(p.name for p in (tmp_path / "pulls" / "registry.shared").iterdir()) == [
        "20261125T130001Z",
        "20261125T130002Z",
    ]
    assert "shared: holds 2 artefacts" in output
    assert "sends 1 of the new under replace" in output
    assert "sdmxlib expects FMR to refuse" not in output
    assert fake.actions[f"{CL}=STC:CL_A(1.0.0)"] == "REPLACE"
    assert {key[2] for key in fake.held if key[:2] == ("STC", "CL_A")} == {"1.0.0", "2.0.0"}
    report = _report(tmp_path)
    assert all(a.verdict is Verdict.ACCEPTED for a in report.artefacts)
    assert all(a.agrees for a in report.artefacts)
    (path,) = (tmp_path / "deploy").glob("*/fixture/shared/dry-run.json")
    dry = msgspec.json.Decoder(DryRun).decode(path.read_bytes())
    assert (dry.against, dry.answered, len(dry.replace), dry.taken) == ("20261125T130002Z", 1, 1, ())


def test_a_version_the_fmr_took_since_the_assessment_is_found(tmp_path: Path) -> None:
    fake = _holding_another_version()
    subject, migration = _against(fake, tmp_path)
    # Since the assessment: another source's STC:CL_LOW(2.0.0), and STC:CL_X, which this migration has none of.
    fake.hold(attrs.evolve(CL_A_2, id="CL_LOW"))
    fake.hold(attrs.evolve(CL_A_2, id="CL_X"))
    with connect(SHARED, version="12.5.0", transport=fake.transport()) as connection:
        held = _since(subject, fake, tmp_path)
        dry, _ = dry_run(migration, connection, to="shared", url=SHARED.url, held=held)
    assert dry.taken == (f"{CL}=STC:CL_LOW(2.0.0)",)
    assert "shared has taken 1 since the run was assessed against it" in "\n".join(dry_run_lines(dry))


def test_what_an_earlier_deploy_of_the_migration_sent_is_not_taken_and_the_rest_follows_under_replace(
    tmp_path: Path,
) -> None:
    # A deploy that stopped part way: the FMR holds STC:CL_B(1.0.0) of this migration, and not 2.0.0.
    fake = _holding_another_version()
    subject, migration = _against(fake, tmp_path)
    _ = _sent(migration, fake, _since(subject, fake, tmp_path))
    for key in (("STC", "CL_B", "2.0.0"), ("STC", "DSD_A", "1.0.0"), ("STC", "DF_A", "1.0.0")):
        del fake.held[key]
    fake.actions.clear()
    dry, report = _sent(migration, fake, _since(subject, fake, tmp_path, hour=15))
    assert dry.taken == ()
    assert [urn.split("=", 1)[1] for urn in dry.sends] == ["STC:CL_B(2.0.0)", "STC:DSD_A(1.0.0)", "STC:DF_A(1.0.0)"]
    assert ([urn.split("=", 1)[1] for urn in dry.replace], dry.answered) == (["STC:CL_B(2.0.0)"], 0)
    assert fake.actions == {
        f"{CL}=STC:CL_B(2.0.0)": "REPLACE",
        "urn:sdmx:org.sdmx.infomodel.datastructure.DataStructure=STC:DSD_A(1.0.0)": "APPEND",
        "urn:sdmx:org.sdmx.infomodel.datastructure.Dataflow=STC:DF_A(1.0.0)": "APPEND",
    }
    assert all(a.verdict is Verdict.ACCEPTED for a in report.artefacts)


def test_deploy_stops_when_the_fmr_has_taken_a_version_since_the_assessment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _holding_another_version()
    # Answered for the rule: still no answer was given knowing of what the FMR took afterwards.
    command = _assessed(tmp_path, monkeypatch, fake, "--against", "shared", answer={HELD_POLICY: "replace"})
    fake.hold(attrs.evolve(CL_A_2, id="CL_LOW"))
    sent = fake.submissions
    output = _run(command, "--to", "shared", "--confirm", "shared")
    assert output.startswith("1\n"), output
    assert "shared has taken 1 versions since fixture@" in output
    assert "assess again with --against shared and --from the answers' directory, then deploy that" in output
    assert "nothing was sent (STC:CL_LOW(2.0.0))" in output
    assert fake.submissions == sent


def test_deploy_again_of_a_run_assessed_against_the_fmr_sends_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _holding_another_version()
    command = _assessed(tmp_path, monkeypatch, fake, "--against", "shared", answer={HELD_CL_A: "replace"})
    assert _run(command, "--to", "shared", "--confirm", "shared").startswith("0\n")
    sent = fake.submissions
    output = _run(command, "--to", "shared", "--confirm", "shared")
    assert output.startswith("0\n"), output
    assert "Nothing to send: shared holds every artefact." in output
    assert fake.submissions == sent


def test_deploy_answered_omit_sends_neither_the_version_nor_a_replace_for_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _holding_another_version()
    command = _assessed(tmp_path, monkeypatch, fake, "--against", "shared", answer={HELD_CL_A: "omit"})
    output = _run(command, "--to", "shared", "--confirm", "shared")
    assert output.startswith("0\n"), output
    assert f"{CL}=STC:CL_A(1.0.0)" not in fake.actions
    assert {key[2] for key in fake.held if key[:2] == ("STC", "CL_A")} == {"2.0.0"}


def test_deploy_refuses_a_run_assessed_against_another_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _holding_another_version()
    command = _assessed(tmp_path, monkeypatch, fake, "--against", "shared", answer={HELD_CL_A: "replace"})
    output = _run(command, "--to", "other", "--confirm", "other")
    assert output.startswith("2\n"), output
    assert "was assessed against shared: deploy it there, or assess again with --against other" in output
    assert fake.submissions == 0


def test_a_run_assessed_against_a_registry_applies_offline_from_its_pull(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _holding_another_version()
    command = _assessed(tmp_path, monkeypatch, fake, "--against", "shared", answer={HELD_CL_A: "omit"})

    def unreachable(_: Fmr) -> ProductInfo:
        raise AssertionError

    monkeypatch.setattr(cli, "product_info", unreachable)
    output = _run(["apply", *command[1:], "--out", str(tmp_path / "apply")])
    assert output.startswith("0\n"), output
    assert "left out by fmr.held-version: 1" in output
    assert len(list((tmp_path / "pulls" / "registry.shared").iterdir())) == 1


def test_assess_against_a_registry_the_sources_file_does_not_name_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _fixture_config(tmp_path)
    _ = pull_fixture(tmp_path / "pulls")

    def info(_: Fmr) -> ProductInfo:
        return ProductInfo(version="12.5.0")

    monkeypatch.setattr(cli, "product_info", info)
    arguments = ["assess", "-c", str(config), "--pulls", str(tmp_path / "pulls"), "--out", str(tmp_path / "out")]
    result = runner.invoke(cli.app, [*arguments, "--against", "elsewhere"])
    assert result.exit_code == 2
    assert "no FMR named 'elsewhere'" in result.output
