from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

import attrs
import msgspec
import pytest
import sdmxlib as sl

from sdmxlib_migrate.answers import Answer, Answers
from sdmxlib_migrate.apply import Action, ApplyError, Migration, migrate, recommended, write_migration
from sdmxlib_migrate.assess import Subject, assess
from sdmxlib_migrate.assessment import Assessment
from sdmxlib_migrate.fmr import connect
from sdmxlib_migrate.holdings import read_holdings
from sdmxlib_migrate.load import Verdict, load
from tests.fake_fmr import FMR, FakeFmr, pulled, shipped
from tests.fixture import CL_A_2, NAMES, SOURCE, pull_fixture

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 25, 15, 0, tzinfo=UTC)
NONE: Mapping[str, str | None] = {}


@pytest.fixture
def subject(tmp_path: Path) -> Subject:
    return Subject(SOURCE, read_holdings(pull_fixture(tmp_path / "pulls")), NAMES)


@pytest.fixture
def assessed(subject: Subject) -> Assessment:
    return assess([subject], sdmxlib="0.93.0", now=lambda: NOW)


def answers(
    assessment: Assessment, overrides: Mapping[str, str | None] = NONE, held_back: frozenset[str] = frozenset()
) -> Answers:
    # sdmxlib's recommendations, then the overrides: key -> option id, or None to leave it unanswered.
    base = recommended(assessment, "fixture")
    policies = dict(base.policies)
    questions = dict(base.questions)
    for key, option in overrides.items():
        table = policies if key.endswith(":policy") else questions
        if option is None:
            _ = table.pop(key, None)
        else:
            table[key] = Answer(option, decided_by="test")
    return Answers(assessment.run.id, "fixture", policies, questions, held_back)


def migrated(
    subject: Subject,
    assessment: Assessment,
    *,
    overrides: Mapping[str, str | None] = NONE,
    held_back: frozenset[str] = frozenset(),
) -> Migration:
    return migrate(subject, assessment, answers(assessment, overrides, held_back), sdmxlib="0.93.0")


def fates(migration: Migration) -> dict[str, tuple[Action, str | None]]:
    return {
        a.source.split("=", 1)[1]: (a.action, None if a.urn is None else a.urn.split("=", 1)[1])
        for a in migration.report.applied
    }


def body(migration: Migration, id: str) -> str:
    (artefact,) = (a for a in migration.message.all_artefacts() if a.id == id)
    return sl.to_xml(sl.StructureMessage.containing(artefact), version="3.0", validate=False).decode()


def test_every_artefact_gets_one_fate_from_the_recommended_answers(subject: Subject, assessed: Assessment) -> None:
    assert fates(migrated(subject, assessed)) == {
        "SDMX:AGENCIES(1.0)": (Action.MIGRATED, "SDMX:AGENCIES(1.0)"),
        "STC:CL_A(1.0)": (Action.MIGRATED, "STC:CL_A(1.0.0)"),
        "CA1.QOL:CL_Q(1.0)": (Action.MIGRATED, "CA1.QOL:CL_Q(1.0.0-draft)"),
        "TEST:CL_T(1.0)": (Action.LEFT_OUT, None),
        "STC:CL_mixed(1.0)": (Action.MIGRATED, "STC:CL_MIXED(1.0.0)"),
        "STC:CL_low(1.0)": (Action.LEFT_OUT, None),
        "STC:CL_LOW(1.0)": (Action.MIGRATED, "STC:CL_LOW(1.0.0)"),
        "STC:CL_B(1.0)": (Action.MIGRATED, "STC:CL_B(1.0.0)"),
        "STC:CL_B(1.1)": (Action.MIGRATED, "STC:CL_B(2.0.0)"),
        "STC:CS_A(1.0)": (Action.MIGRATED, "STC:CS_A(1.0.0)"),
        "STC:DSD_A(1.0)": (Action.MIGRATED, "STC:DSD_A(1.0.0)"),
        "STC:DSD_B(1.0)": (Action.LEFT_OUT, None),
        "STC:DF_A(1.0)": (Action.MIGRATED, "STC:DF_A(1.0.0)"),
        "STC:MSD_A(1.0)": (Action.MIGRATED, "STC:MSD_A(1.0.0-draft)"),
        "STC:CR_A(1.0)": (Action.LEFT_OUT, None),
    }


def test_sdmxlib_adds_the_missing_sub_agency_scheme(subject: Subject, assessed: Assessment) -> None:
    migration = migrated(subject, assessed)
    assert [urn.split("=", 1)[1] for urn in migration.report.added] == ["CA1:AGENCIES(1.0)"]


def test_every_reference_follows_what_it_references(subject: Subject, assessed: Assessment) -> None:
    migration = migrated(subject, assessed)
    dsd = body(migration, "DSD_A")
    assert "Codelist=STC:CL_B(2.0.0)" in dsd
    assert "Concept=STC:CS_A(1.0.0).DIM" in dsd
    assert "MetadataStructure=STC:MSD_A(1.0.0-draft)" in dsd  # .Stat's METADATA annotation follows too
    assert "DataStructure=STC:DSD_A(1.0.0)" in body(migration, "DF_A")


def test_every_reason_names_its_rule_its_choice_and_who(subject: Subject, assessed: Assessment) -> None:
    key = "fixture:fmr.id-case@urn:sdmx:org.sdmx.infomodel.codelist.Codelist=STC:CL_mixed(1.0)"
    applied = {
        a.source.split("=", 1)[1]: a for a in migrated(subject, assessed, overrides={key: "accept"}).report.applied
    }
    assert "fmr.id-case: accept (answered, test)" in applied["STC:CL_mixed(1.0)"].because
    assert applied["STC:CL_mixed(1.0)"].urn == "urn:sdmx:org.sdmx.infomodel.codelist.Codelist=STC:CL_mixed(1.0.0)"


def test_an_unanswered_policy_is_refused_with_the_rest(subject: Subject, assessed: Assessment) -> None:
    with pytest.raises(ApplyError) as raised:
        _ = migrated(subject, assessed, overrides={"fixture:version.non-final:policy": None})
    assert raised.value.problems == (
        "Policies: fixture:version.non-final:policy is not answered (3 questions follow it)",
    )


def test_a_sub_agency_without_a_name_stops_the_apply(subject: Subject) -> None:
    unnamed = Subject(subject.source, subject.holdings, {})
    assessment = assess([unnamed], sdmxlib="0.93.0", now=lambda: NOW)
    with pytest.raises(ApplyError, match=r"name it in agencies\.toml"):
        _ = migrate(unnamed, assessment, answers(assessment), sdmxlib="0.93.0")


def test_a_test_load_leaves_an_unnamed_sub_agency_out_instead(subject: Subject) -> None:
    unnamed = Subject(subject.source, subject.holdings, {})
    assessment = assess([unnamed], sdmxlib="0.93.0", now=lambda: NOW)
    migration = migrate(unnamed, assessment, answers(assessment), sdmxlib="0.93.0", omit_unnamed=True)
    assert fates(migration)["CA1.QOL:CL_Q(1.0)"] == (Action.LEFT_OUT, None)


def test_a_semver_break_can_drop_the_earlier_version_instead(subject: Subject, assessed: Assessment) -> None:
    migration = migrated(subject, assessed, overrides={"fixture:fmr.version-increment:policy": "omit-earlier"})
    result = fates(migration)
    assert result["STC:CL_B(1.0)"] == (Action.LEFT_OUT, None)
    assert result["STC:CL_B(1.1)"] == (Action.MIGRATED, "STC:CL_B(1.1.0)")
    assert "Codelist=STC:CL_B(1.1.0)" in body(migration, "DSD_A")


def test_a_held_back_change_leaves_its_artefact_out(subject: Subject, assessed: Assessment) -> None:
    held = frozenset({"fixture:version.semantic@urn:sdmx:org.sdmx.infomodel.codelist.Codelist=STC:CL_A(1.0)#version"})
    migration = migrated(subject, assessed, held_back=held)
    applied = {a.source.split("=", 1)[1]: a for a in migration.report.applied}
    assert applied["STC:CL_A(1.0)"].action is Action.LEFT_OUT
    assert applied["STC:CL_A(1.0)"].because[0].startswith("artefact.omitted: version.semantic held back")


def test_keep_predicts_what_fmr_refuses(subject: Subject, assessed: Assessment) -> None:
    migration = migrate(subject, assessed, recommended(assessed, "fixture", keep=True), sdmxlib="0.93.0")
    refused = {urn.split("=", 1)[1]: e.follows for urn, e in migration.expected.items() if e.verdict == "refused"}
    # CL_B and CR_A are kept and refused; what references CL_B follows it, and what references DSD_A follows that.
    cl_b = "urn:sdmx:org.sdmx.infomodel.codelist.Codelist=STC:CL_B(1.1.0)"
    assert refused["STC:CL_B(1.1.0)"] is None
    assert refused["STC:CR_A(1.0.0-draft)"] is None or "DF_A" in refused["STC:CR_A(1.0.0-draft)"]
    assert refused["STC:DSD_A(1.0.0)"] == cl_b


def test_the_migration_is_written_one_file_per_artefact_with_the_rest_archived(
    subject: Subject, assessed: Assessment, tmp_path: Path
) -> None:
    migration = migrated(subject, assessed)
    write_migration(migration, tmp_path)
    files = sorted(str(p.relative_to(tmp_path / "structures")) for p in (tmp_path / "structures").rglob("*.xml"))
    assert len(files) == len(migration.message.all_artefacts()) == 12
    assert "Codelist/STC~CL_B~2.0.0.xml" in files
    archived = sorted(p.name for p in (tmp_path / "archive").rglob("*.xml"))
    assert archived == ["STC~CL_low~1.0.xml", "STC~CR_A~1.0.xml", "STC~DSD_B~1.0.xml", "TEST~CL_T~1.0.xml"]
    assert (tmp_path / "apply.json").is_file()
    for path in (tmp_path / "structures").rglob("*.xml"):
        assert isinstance(sl.read(path.read_bytes()), sl.StructureMessage)


def test_fmr_accepts_the_migration_as_predicted(
    subject: Subject, assessed: Assessment, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FMR_PASSWORD", "password")
    migration = migrated(subject, assessed)
    with connect(FMR, version="12.5.0", transport=FakeFmr().transport()) as fmr:
        report = load(migration, fmr, sdmxlib="0.93.0", started=NOW)
    assert {a.verdict for a in report.artefacts} == {Verdict.ACCEPTED}
    assert all(a.agrees and a.differences == {} for a in report.artefacts)


def test_what_references_a_held_back_artefact_is_left_out_with_it(subject: Subject, assessed: Assessment) -> None:
    cs_a = "urn:sdmx:org.sdmx.infomodel.conceptscheme.ConceptScheme=STC:CS_A(1.0)"
    migration = migrated(subject, assessed, held_back=frozenset({f"fixture:version.semantic@{cs_a}#version"}))
    left = {a.source.split("=", 1)[1]: a.because for a in migration.report.applied if a.action is Action.LEFT_OUT}
    assert left["STC:CS_A(1.0)"] == ("artefact.omitted: version.semantic held back in the workbook",)
    assert left["STC:DSD_A(1.0)"] == (f"artefact.omitted: it references {cs_a}, which is left out",)
    assert {"STC:DF_A(1.0)", "STC:CR_A(1.0)"} <= left.keys()
    assert all(not a.id.startswith(("CS_A", "DSD_A", "DF_A")) for a in migration.message.all_artefacts())


def test_a_test_load_leaves_out_what_an_unnamed_top_level_agency_maintains(subject: Subject) -> None:
    # TEST maintains artefacts but SDMX:AGENCIES does not declare it, and nothing names it.
    untested = Subject(msgspec.structs.replace(subject.source, test_agencies=()), subject.holdings, NAMES)
    assessment = assess([untested], sdmxlib="0.93.0", now=lambda: NOW)
    (unnamed,) = (o for o in assessment.others if o.rule == "agency.unnamed")
    assert unnamed.detail.startswith("SDMX:AGENCIES must declare TEST")
    result = fates(migrate(untested, assessment, answers(assessment), sdmxlib="0.93.0", omit_unnamed=True))
    assert result["TEST:CL_T(1.0)"] == (Action.LEFT_OUT, None)
    assert result["SDMX:AGENCIES(1.0)"] == (Action.MIGRATED, "SDMX:AGENCIES(1.0)")


CL_A = "urn:sdmx:org.sdmx.infomodel.codelist.Codelist=STC:CL_A(1.0.0)"
HELD_VERSION = "fixture:fmr.held-version@urn:sdmx:org.sdmx.infomodel.codelist.Codelist=STC:CL_A(1.0)"


def _against(subject: Subject, tmp_path: Path) -> Subject:
    # The fixture, against a registry holding STC:CL_A at 2.0.0, which the fixture has at 1.0.
    fake = shipped()
    fake.hold(CL_A_2)
    return attrs.evolve(subject, against=pulled(fake, tmp_path / "held"))


def test_a_held_version_answered_replace_is_migrated_and_named_for_the_load(subject: Subject, tmp_path: Path) -> None:
    held = _against(subject, tmp_path)
    assessment = assess([held], sdmxlib="0.93.0", now=lambda: NOW)
    migration = migrated(held, assessment, overrides={HELD_VERSION: "replace"})
    assert migration.applied.replaces == (CL_A,)
    assert CL_A in {str(a.urn) for a in migration.message.all_artefacts()}


def test_a_held_version_answered_omit_is_left_out(subject: Subject, tmp_path: Path) -> None:
    held = _against(subject, tmp_path)
    assessment = assess([held], sdmxlib="0.93.0", now=lambda: NOW)
    migration = migrated(held, assessment, overrides={HELD_VERSION: "omit"})
    assert migration.applied.replaces == ()
    assert CL_A not in {str(a.urn) for a in migration.message.all_artefacts()}
    (fate,) = (a for a in migration.report.applied if a.source.endswith("=STC:CL_A(1.0)"))
    assert fate.action is Action.LEFT_OUT
    assert fate.because[0] == "fmr.held-version: left out of the result, with what references it"
    assert "fmr.held-version: omit (answered, test)" in fate.because
