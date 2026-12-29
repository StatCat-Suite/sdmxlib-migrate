from datetime import UTC, datetime
from pathlib import Path

import msgspec
import pytest

from sdmxlib_migrate.answers import open_questions
from sdmxlib_migrate.assess import RunIdError, RunKey, Subject, assess, parse_run_id, run_id, summarise
from sdmxlib_migrate.assessment import Assessment, Status
from sdmxlib_migrate.config import FmrTarget, SdmxTarget
from sdmxlib_migrate.holdings import Holdings, read_holdings
from sdmxlib_migrate.workbook import read_answers, write_workbooks
from tests.fake_fmr import pulled, shipped
from tests.fixture import CL_A_2, NAMES, SOURCE, pull_fixture
from tests.support import fill

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 25, 13, 0, tzinfo=UTC)
CL = "urn:sdmx:org.sdmx.infomodel.codelist.Codelist"


@pytest.fixture
def holdings(tmp_path: Path) -> Holdings:
    return read_holdings(pull_fixture(tmp_path / "pulls"))


@pytest.fixture
def assessed(holdings: Holdings) -> Assessment:
    return assess([Subject(SOURCE, holdings, NAMES)], sdmxlib="0.93.0", now=lambda: NOW)


def keys(assessment: Assessment, rule: str) -> list[str]:
    findings = (*assessment.policies, *assessment.questions, *assessment.changes, *assessment.others)
    return sorted(f.key for f in findings if f.rule == rule)


def test_sdmxlib_reads_the_pull_as_one_message_and_records_what_it_refuses(holdings: Holdings) -> None:
    assert len(holdings.artefacts) == 15
    (refusal,) = holdings.message.refused
    assert "CL_NONAME" in refusal.urn


def test_the_run_names_its_pulls_and_sdmxlib(assessed: Assessment, holdings: Holdings) -> None:
    assert assessed.run.id == "fixture@20261125T120000Z~sdmxlib-0.93.0~fmr-12.5.0"
    assert assessed.run.id == run_id([holdings], "0.93.0", FmrTarget())
    assert assessed.run.target == "fmr-12.5.0"


def test_sdmxlibs_plan_is_every_finding_but_ours(assessed: Assessment) -> None:
    assert keys(assessed, "version.semantic")[:2] == [
        f"fixture:version.semantic@{CL}=STC:CL_A(1.0)#version",
        f"fixture:version.semantic@{CL}=STC:CL_B(1.0)#version",
    ]
    assert keys(assessed, "fmr.version-increment") == [
        "fixture:fmr.version-increment:policy",
        f"fixture:fmr.version-increment@{CL}=STC:CL_B(1.1)",
    ]
    assert keys(assessed, "agency.omitted") == [
        f"fixture:agency.omitted@{CL}=TEST:CL_T(1.0)",
        "fixture:agency.omitted@urn:sdmx:org.sdmx.infomodel.datastructure.DataStructure=STC:DSD_B(1.0)",
    ]
    assert keys(assessed, "fmr.id-case") == [
        "fixture:fmr.id-case:policy",
        f"fixture:fmr.id-case@{CL}=STC:CL_mixed(1.0)",
    ]
    assert keys(assessed, "agency.scheme") == [
        "fixture:agency.scheme@urn:sdmx:org.sdmx.infomodel.base.AgencyScheme=CA1:AGENCIES(1.0)#agencies"
    ]
    assert keys(assessed, "read.refused") == [f"fixture:read.refused@{CL}=STC:CL_NONAME(1.0)"]
    assert keys(assessed, "pull.failed") == []


def test_what_sdmxlib_blocks_is_other(assessed: Assessment) -> None:
    (clash,) = (o for o in assessed.others if o.rule == "fmr.id-case-clash")
    assert clash.status is Status.BLOCKED
    assert clash.urn is not None
    assert clash.urn.id == "CL_low"


def test_each_rule_that_asks_has_one_policy_with_its_common_recommendation(assessed: Assessment) -> None:
    policies = {p.rule: (p.recommended, p.applies_to, [o.id for o in p.options]) for p in assessed.policies}
    assert policies == {
        "version.non-final": ("draft", 3, ["draft", "final", "omit"]),
        "version.external": (None, 1, ["final", "draft", "leave"]),
        "fmr.actual-constraint": ("omit", 1, ["omit", "keep"]),
        "fmr.version-increment": ("renumber", 1, ["renumber", "omit-earlier", "keep"]),
        "fmr.id-case": ("rename", 1, ["rename", "accept"]),
        "fmr.legacy-reference": ("omit", 1, ["omit", "keep"]),
    }
    assert all(q.policy == f"fixture:{q.rule}:policy" for q in assessed.questions)


def test_an_unnamed_sub_agency_is_blocked_until_sources_names_it(holdings: Holdings) -> None:
    assessed = assess([Subject(SOURCE, holdings, {})], sdmxlib="0.93.0", now=lambda: NOW)
    # One block for the agency, and one for the scheme that must declare it, which has no name either.
    unnamed = {str(o.urn).split("=", 1)[1]: o.detail for o in assessed.others if o.rule == "agency.unnamed"}
    assert unnamed.keys() == {"CA1:AGENCIES(1.0).QOL", "CA1:AGENCIES(1.0)"}
    assert all("CA1.QOL" in detail for detail in unnamed.values())
    assert keys(assessed, "agency.scheme") == []


def test_the_annotation_census_counts_artefacts_and_items(assessed: Assessment) -> None:
    census = {o.key: o.detail for o in assessed.others if o.rule == "annotation.dotstat"}
    assert census == {
        "fixture:annotation.dotstat@NOT_DISPLAYED": "NOT_DISPLAYED: 1 uses, first on STC:CL_A(1.0)",
        "fixture:annotation.dotstat@ORDER": "ORDER: 1 uses, first on STC:CL_A(1.0)",
        "fixture:annotation.dotstat@METADATA": "METADATA: 1 uses, first on STC:DSD_A(1.0)",
    }


def test_every_rule_has_a_title(assessed: Assessment) -> None:
    assert all(rule.title != rule.id for rule in assessed.rules)


def test_the_summary_counts_each_kind(assessed: Assessment, holdings: Holdings) -> None:
    (source,) = summarise(assessed, [holdings]).sources
    assert source.artefacts == 15
    # 6 policies, 8 questions; 23 changes (one fmr.min-occurs); a clash, a read refusal, 3 annotation types.
    assert source.kinds == {"decision": 14, "automatic": 23, "other": 5}


def test_the_assessment_answers_through_its_workbook(assessed: Assessment, tmp_path: Path) -> None:
    (book,) = write_workbooks(assessed, tmp_path / "out")
    for policy in assessed.policies:
        choice = policy.options[0].id if policy.recommended is None else policy.recommended
        fill(book, "Policies", policy.key, Choice=choice)
    answers = read_answers(book, assessed)
    assert open_questions(assessed, answers) == ()


def test_a_resource_not_pulled_is_blocked_in_the_report(tmp_path: Path) -> None:
    pulled = pull_fixture(tmp_path, failing=frozenset({"dataflow"}))
    assessed = assess([Subject(SOURCE, read_holdings(pulled), NAMES)], sdmxlib="0.93.0", now=lambda: NOW)
    (failed,) = (o for o in assessed.others if o.rule == "pull.failed")
    assert failed.status is Status.BLOCKED
    assert failed.detail.startswith("dataflow: 500")


def test_a_plain_sdmx_source_has_no_dotstat_census(holdings: Holdings) -> None:
    plain = msgspec.structs.replace(SOURCE, profile=None)
    assessment = assess([Subject(plain, holdings, NAMES)], sdmxlib="0.93.0", now=lambda: NOW)
    assert keys(assessment, "annotation.dotstat") == []


def test_an_sdmx_target_has_no_registry_rules(holdings: Holdings) -> None:
    subject = Subject(SOURCE, holdings, NAMES, SdmxTarget())
    assessment = assess([subject], sdmxlib="0.93.0", now=lambda: NOW)
    assert assessment.run.id.endswith("~sdmxlib-0.93.0~sdmx-3.0")
    assert assessment.run.target == "sdmx-3.0"
    assert [r.id for r in assessment.rules if r.id.startswith("fmr.")] == []


def test_one_run_has_one_target(holdings: Holdings) -> None:
    subjects = [Subject(SOURCE, holdings, NAMES), Subject(SOURCE, holdings, NAMES, SdmxTarget())]
    with pytest.raises(ValueError, match="one target"):
        _ = assess(subjects, sdmxlib="0.93.0", now=lambda: NOW)


HELD = "fixture@20261125T120000Z~sdmxlib-0.93.0~fmr-12.5.0~against-shared@20261125T123000Z"


@pytest.fixture
def against(holdings: Holdings, tmp_path: Path) -> Assessment:
    # The fixture, assessed against a registry holding STC:CL_A at 2.0.0, which the fixture has at 1.0.
    fake = shipped()
    fake.hold(CL_A_2)
    subject = Subject(SOURCE, holdings, NAMES, against=pulled(fake, tmp_path / "pulls"))
    return assess([subject], sdmxlib="0.93.0", now=lambda: NOW)


def test_a_run_assessed_against_a_registry_names_its_pull(against: Assessment) -> None:
    assert against.run.id == HELD


def test_a_run_id_parses_to_what_it_names(assessed: Assessment) -> None:
    pulls = (("fixture", "20261125T120000Z"),)
    assert parse_run_id(assessed.run.id) == RunKey(pulls, "0.93.0", "fmr-12.5.0")
    assert parse_run_id(HELD) == RunKey(pulls, "0.93.0", "fmr-12.5.0", ("shared", "20261125T123000Z"))
    two = "a@1+b@2~sdmxlib-0.93.0~sdmx-3.0"
    assert parse_run_id(two) == RunKey((("a", "1"), ("b", "2")), "0.93.0", "sdmx-3.0")


@pytest.mark.parametrize(
    "run",
    [
        "fixture",
        "fixture@1~sdmxlib-0.93.0",
        "fixture~sdmxlib-0.93.0~fmr-12.5.0",
        "fixture@1~sdmxlib-0.93.0~fmr-12.5.0~shared@2",
        "fixture@1~sdmxlib-0.93.0~fmr-12.5.0~against-shared",
        "fixture@1~sdmxlib-0.93.0~fmr-12.5.0~against-@2",
    ],
)
def test_a_run_id_that_is_not_one_is_refused(run: str) -> None:
    with pytest.raises(RunIdError, match="is not a run id"):
        _ = parse_run_id(run)


def test_against_a_registry_the_plan_asks_about_a_version_it_does_not_hold_of_what_it_holds(
    assessed: Assessment, against: Assessment
) -> None:
    assert keys(assessed, "fmr.held-version") == []
    assert keys(against, "fmr.held-version") == [
        "fixture:fmr.held-version:policy",
        f"fixture:fmr.held-version@{CL}=STC:CL_A(1.0)",
    ]
    (question,) = (q for q in against.questions if q.rule == "fmr.held-version")
    assert [option.id for option in question.options] == ["replace", "omit"]
    # Whether another source's version belongs beside this one is a person's call.
    assert question.recommended is None
    # Every other finding is the plan's without the registry.
    rest = [f for f in (*against.questions, *against.changes, *against.others) if f.rule != "fmr.held-version"]
    assert [f.key for f in rest] == [f.key for f in (*assessed.questions, *assessed.changes, *assessed.others)]


def test_one_run_is_assessed_against_one_registry_pull(holdings: Holdings, tmp_path: Path) -> None:
    held = pulled(shipped(), tmp_path / "pulls")
    subjects = [Subject(SOURCE, holdings, NAMES, against=held), Subject(SOURCE, holdings, NAMES)]
    with pytest.raises(ValueError, match="one run is assessed against one registry pull"):
        _ = assess(subjects, sdmxlib="0.93.0", now=lambda: NOW)
