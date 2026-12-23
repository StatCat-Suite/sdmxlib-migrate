from datetime import UTC, datetime
from pathlib import Path

import msgspec
import pytest
import sdmxlib as sl

from sdmxlib_migrate.answers import Answer, Answers
from sdmxlib_migrate.apply import Migration, migrate, recommended
from sdmxlib_migrate.assess import Subject, assess
from sdmxlib_migrate.fmr import FmrError, Write, connect, require_local, write
from sdmxlib_migrate.holdings import read_holdings
from sdmxlib_migrate.load import LoadReport, Prediction, Sending, Verdict, load, report_lines, unpredicted
from tests.fake_fmr import FMR, FakeFmr
from tests.fixture import NAMES, SOURCE, pull_fixture

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("password")]

STARTED = datetime(2026, 11, 25, 14, 0, tzinfo=UTC)
ID_CASE = "fixture:fmr.id-case:policy"


@pytest.fixture
def password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FMR_PASSWORD", "password")


def migration(tmp_path: Path, *, keep: bool = False, accept_case: bool = False) -> Migration:
    subject = Subject(SOURCE, read_holdings(pull_fixture(tmp_path)), NAMES)
    assessment = assess([subject], sdmxlib="0.93.0")
    answers = recommended(assessment, "fixture", keep=keep)
    if accept_case:
        policies = {**answers.policies, ID_CASE: Answer("accept", decided_by="test")}
        answers = Answers(answers.run, answers.source, policies, answers.questions, answers.held_back)
    return migrate(subject, assessment, answers, sdmxlib="0.93.0")


def run(migrated: Migration, fake: FakeFmr) -> LoadReport:
    with connect(FMR, version="12.5.0", transport=fake.transport()) as fmr:
        return load(migrated, fmr, sdmxlib="0.93.0", started=STARTED)


def by_id(report: LoadReport) -> dict[str, tuple[Verdict | None, Prediction]]:
    return {a.urn.split("=", 1)[1]: (a.verdict, a.predicted) for a in report.artefacts}


def test_only_a_local_fmr_is_replaced_in(tmp_path: Path) -> None:
    shared = msgspec.structs.replace(FMR, url="https://fmr.example.ca")
    assert write(FMR) is Write.REPLACE
    assert write(shared) is Write.APPEND
    with pytest.raises(FmrError, match="only done to a local FMR"):
        require_local(shared)
    fake = FakeFmr()
    with (
        connect(shared, version="12.5.0", transport=fake.transport()) as fmr,
        pytest.raises(FmrError, match="only added to"),
    ):
        _ = load(migration(tmp_path), fmr, sdmxlib="0.93.0", started=STARTED)
    assert fake.submissions == 0


def test_a_shared_fmr_is_sent_only_what_is_named(tmp_path: Path) -> None:
    shared = msgspec.structs.replace(FMR, url="https://fmr.example.ca")
    migrated = migration(tmp_path)
    first = str(migrated.message.all_artefacts()[0].urn)
    fake = FakeFmr()
    with connect(shared, version="12.5.0", transport=fake.transport()) as fmr:
        report = load(migrated, fmr, sdmxlib="0.93.0", started=STARTED, sending=Sending((first,), ()))
    assert [a.urn for a in report.artefacts] == [first]
    assert fake.submissions == 1


def test_the_password_must_be_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FMR_PASSWORD")
    with pytest.raises(FmrError, match=r"\$FMR_PASSWORD is not set"):
        _ = connect(FMR, version="12.5.0")


def test_at_the_recommendations_fmr_accepts_everything_sent(tmp_path: Path) -> None:
    report = run(migration(tmp_path), FakeFmr())
    assert set(by_id(report).values()) == {(Verdict.ACCEPTED, Prediction.ACCEPTED)}
    assert len(report.artefacts) == 12
    assert all(a.agrees and a.held and a.differences == {} for a in report.artefacts)


def test_keep_sends_what_fmr_refuses_and_it_refuses_exactly_that(tmp_path: Path) -> None:
    report = run(migration(tmp_path, keep=True), FakeFmr())
    refused = {a.urn.split("=", 1)[1]: a.follows for a in report.artefacts if a.verdict is Verdict.REFUSED}
    cl_b = "urn:sdmx:org.sdmx.infomodel.codelist.Codelist=STC:CL_B(1.1.0)"
    # DSD_A references CL_B 1.1.0, DF_A DSD_A, and CR_A DF_A: FMR names the first problem only.
    dsd_a = "urn:sdmx:org.sdmx.infomodel.datastructure.DataStructure=STC:DSD_A(1.0.0)"
    df_a = "urn:sdmx:org.sdmx.infomodel.datastructure.Dataflow=STC:DF_A(1.0.0)"
    assert refused == {
        "STC:CR_A(1.0.0-draft)": df_a,
        "STC:CL_B(1.1.0)": None,
        "STC:DSD_A(1.0.0)": cl_b,
        "STC:DF_A(1.0.0)": dsd_a,
    }
    assert all(a.agrees for a in report.artefacts)


def test_an_id_left_to_fmr_is_held_upper_cased_as_predicted(tmp_path: Path) -> None:
    report = run(migration(tmp_path, accept_case=True), FakeFmr())
    (renamed,) = (a for a in report.artefacts if a.predicted is Prediction.HELD)
    assert renamed.held_urn == "urn:sdmx:org.sdmx.infomodel.codelist.Codelist=STC:CL_MIXED(1.0.0)"
    assert renamed.agrees
    assert renamed.unpredicted == {}


def test_a_difference_is_unpredicted_unless_a_read_back_change_covers_it() -> None:
    # The paths FMR 12.5.0 gave for CA1:DSD_12100157(1.0.0), each member named.
    dsd = "urn:sdmx:org.sdmx.infomodel.datastructure.DataStructure=CA1:DSD_12100157(1.0.0)"
    monolingual = sl.migration.Change(
        rule="fmr.monolingual",
        urn=dsd,
        path="measures[OBS_VALUE].representation.is_multilingual",
        before=None,
        after=None,
        reason="",
        edits=(),
    )
    expected = sl.migration.Expected(urn=dsd, verdict="accepted", read_back=(monolingual,))
    covered = "DataStructure.measures[OBS_VALUE].representation.is_multilingual"
    other = "DataStructure.attributes[VECTOR].representation (type)"
    differences = {covered: "False → True", other: "'Facet' → 'NoneType'"}
    assert unpredicted(differences, expected) == {other: "'Facet' → 'NoneType'"}
    assert unpredicted(differences, None) == differences


def test_loading_again_finds_everything_unchanged(tmp_path: Path) -> None:
    fake = FakeFmr()
    migrated = migration(tmp_path)
    _ = run(migrated, fake)
    again = run(migrated, fake)
    assert {a.verdict for a in again.artefacts} == {Verdict.UNCHANGED}
    assert all(a.agrees for a in again.artefacts)


def test_the_summary_scores_the_predictions(tmp_path: Path) -> None:
    lines = list(report_lines(run(migration(tmp_path, keep=True), FakeFmr())))
    assert lines[0] == "fixture into FMR 12.5.0: 13 artefacts; 9 accepted, 4 refused"
    assert "  sdmxlib's predictions: 13 of 13 right" in lines
    assert "    of which refused only because what they reference was refused: 3" in lines
    assert "  FMR changed what no rule predicted, on 0 paths:" in lines


def test_a_refusal_naming_an_item_of_a_refused_scheme_follows_it(tmp_path: Path) -> None:
    report = run(migration(tmp_path, keep=True), FakeFmr(items=True))
    (dsd_a,) = (a for a in report.artefacts if "DSD_A" in a.urn)
    assert "Code=STC:CL_B(1.1.0).X" in dsd_a.reason
    assert dsd_a.follows == "urn:sdmx:org.sdmx.infomodel.codelist.Codelist=STC:CL_B(1.1.0)"
    assert all(a.agrees for a in report.artefacts)


def test_an_artefact_fmr_cannot_serve_back_is_recorded_and_the_load_goes_on(tmp_path: Path) -> None:
    report = run(migration(tmp_path), FakeFmr(unreadable=frozenset({"CL_A"})))
    (cl_a,) = (a for a in report.artefacts if "CL_A(" in a.urn)
    assert cl_a.verdict is Verdict.ACCEPTED
    assert not cl_a.held
    assert "422" in cl_a.unread
    assert cl_a.agrees
    assert sum(1 for a in report.artefacts if a.held) == len(report.artefacts) - 1
    assert "  accepted but not read back: 1" in list(report_lines(report))
