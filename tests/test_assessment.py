import attrs
import pytest

from sdmxlib_migrate.answers import Answer, Answers
from sdmxlib_migrate.assessment import FOLLOW_POLICY, Option, Policy, Question, Rule
from tests.support import DRAFT, DSD, FINAL, assessment

pytestmark = pytest.mark.unit


def test_the_sample_builds() -> None:
    assert len(assessment().questions) == 4


def test_a_source_is_an_assessment_of_its_own() -> None:
    census = assessment().source("census")
    assert census.run.sources == ("census",)
    assert [q.key for q in census.questions] == ["census.non-final.DF_C"]
    assert [p.key for p in census.policies] == ["census.non-final"]
    assert census.changes == ()
    assert [rule.id for rule in census.rules] == ["version.non-final"]


def test_an_unread_source_is_refused() -> None:
    with pytest.raises(KeyError):
        _ = assessment().source("nowhere")


def test_a_question_cannot_follow_another_sources_policy() -> None:
    sample = assessment()
    crossed = attrs.evolve(sample.questions[3], policy="policy.non-final")
    with pytest.raises(ValueError, match="one of another source"):
        _ = attrs.evolve(sample, questions=(*sample.questions[:3], crossed))


def test_a_finding_in_a_source_the_run_did_not_read_is_refused() -> None:
    sample = assessment()
    stray = attrs.evolve(sample.questions[2], source="nowhere")
    with pytest.raises(ValueError, match="did not read"):
        _ = attrs.evolve(sample, questions=(*sample.questions[:2], stray, sample.questions[3]))


@pytest.mark.parametrize("label", ["", "a,b", FOLLOW_POLICY])
def test_an_option_label_the_dropdown_cannot_hold_is_refused(label: str) -> None:
    with pytest.raises(ValueError, match="label"):
        _ = Option("x", label, "y")


def test_a_recommendation_that_is_not_an_option_is_refused() -> None:
    with pytest.raises(ValueError, match="recommended"):
        _ = Question("q", "s", DSD, "r", "?", (DRAFT, FINAL), "skip")


def test_repeated_option_ids_are_refused() -> None:
    with pytest.raises(ValueError, match="option ids repeat"):
        _ = Policy("p", "s", "r", "?", (DRAFT, Option("draft", "Other", "y")), None, 1)


def test_a_repeated_key_across_sheets_is_refused() -> None:
    sample = assessment()
    clash = attrs.evolve(sample.questions[2], key=sample.changes[0].key)
    with pytest.raises(ValueError, match="finding keys repeat"):
        _ = attrs.evolve(sample, questions=(*sample.questions[:2], clash, sample.questions[3]))


def test_a_question_following_an_unknown_policy_is_refused() -> None:
    sample = assessment()
    stray = attrs.evolve(sample.questions[2], policy="policy.nope")
    with pytest.raises(ValueError, match="unknown policy"):
        _ = attrs.evolve(sample, questions=(*sample.questions[:2], stray, sample.questions[3]))


def test_an_unknown_rule_is_refused() -> None:
    sample = assessment()
    with pytest.raises(ValueError, match="unknown rule"):
        _ = attrs.evolve(sample, rules=(Rule("x", "", "", ""),))


def test_a_policys_choice_a_question_does_not_offer_leaves_it_open() -> None:
    # sdmxlib leaves out an option it cannot build for one artefact (structure.measure-dimension).
    sample = assessment()
    narrow = attrs.evolve(sample.questions[0], options=(FINAL,), recommended=None)
    narrowed = attrs.evolve(sample, questions=(narrow, *sample.questions[1:]))
    answers = Answers("run-1", "demo", {"policy.non-final": Answer("draft")}, {}, frozenset())
    assert answers.choice(narrowed.questions[0]) is None
    assert answers.choice(narrowed.questions[1]) == "draft"
