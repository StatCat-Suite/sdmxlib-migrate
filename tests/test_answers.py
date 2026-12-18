from pathlib import Path

import pytest

from sdmxlib_migrate.answers import (
    CATALOGUE,
    Answer,
    Answers,
    AnswersError,
    Catalogue,
    answers_meta,
    answers_text,
    carry_answers_file,
    inherit,
    load_catalogue,
    open_questions,
    own_only,
    read_answers_file,
    write_answers_file,
)
from tests.support import assessment

pytestmark = pytest.mark.unit

ANSWERED = Answers(
    "run-1",
    "demo",
    {"policy.non-final": Answer("final", "GG", 'checked with "the owners"\nin November')},
    {"q.non-final.DF_A": Answer("draft"), "q.msd.MSD_A": Answer("skip", notes="not used")},
    frozenset({"change.semver.DSD_A"}),
)


def written(tmp_path: Path, answers: Answers = ANSWERED) -> Path:
    path = tmp_path / "answers-demo.toml"
    write_answers_file(answers, assessment(), path)
    return path


def test_answers_written_read_back_the_same(tmp_path: Path) -> None:
    path = written(tmp_path)
    assert read_answers_file(path, assessment()) == ANSWERED
    assert answers_meta(path).source == "demo"


def test_follow_policy_reads_back_as_following_it(tmp_path: Path) -> None:
    follows = Answers("run-1", "demo", {}, {"q.non-final.DSD_A": Answer(None, "GG")}, frozenset())
    text = written(tmp_path, follows).read_text(encoding="utf-8")
    assert 'choice = "follow-policy"' in text
    assert read_answers_file(written(tmp_path, follows), assessment()) == follows


def test_each_entry_says_what_was_asked_and_open_ones_are_commented_out() -> None:
    empty = Answers("run-1", "demo", {}, {}, frozenset())
    text = answers_text(empty, assessment())
    assert '# [policies."policy.non-final"]' in text
    assert "# draft (recommended): " in text
    assert '# [questions."q.msd.MSD_A"]' in text
    # Answering the policy resolves the questions that follow it, so they are left out.
    resolved = Answers("run-1", "demo", {"policy.non-final": Answer("final")}, {}, frozenset())
    assert '"q.non-final.DF_A"' not in answers_text(resolved, assessment())


def test_an_untouched_file_answers_nothing_and_uncommenting_answers(tmp_path: Path) -> None:
    sample = assessment()
    path = written(tmp_path, Answers("run-1", "demo", {}, {}, frozenset()))
    untouched = read_answers_file(path, sample)
    assert len(open_questions(sample, untouched)) == 3
    text = path.read_text(encoding="utf-8").replace(
        '# [questions."q.msd.MSD_A"]\n# choice = ""', '[questions."q.msd.MSD_A"]\nchoice = "final"'
    )
    _ = path.write_text(text, encoding="utf-8")
    assert read_answers_file(path, sample).questions == {"q.msd.MSD_A": Answer("final")}


def test_what_the_run_did_not_ask_or_offer_is_refused_naming_each(tmp_path: Path) -> None:
    path = tmp_path / "answers-demo.toml"
    _ = path.write_text(
        'format = "1"\nrun = "run-0"\nsource = "demo"\nheld_back = ["change.gone"]\n'
        '[policies."policy.non-final"]\nchoice = "Final"\n'
        '[questions."q.msd.MSD_A"]\nchoice = "follow-policy"\n'
        '[questions."q.gone"]\nchoice = "final"\n',
        encoding="utf-8",
    )
    with pytest.raises(AnswersError) as refused:
        _ = read_answers_file(path, assessment())
    assert refused.value.problems == (
        (
            "run: answered against 'run-0', not 'run-1'; "
            "re-assess with --from this file's directory to carry the answers over"
        ),
        "policies.\"policy.non-final\".choice: 'Final' is not an option; choose one of 'draft', 'final'",
        "questions.\"q.msd.MSD_A\".choice: 'follow-policy' is not an option; choose one of 'final', 'skip'",
        'questions."q.gone": not in this run',
        'held_back: "change.gone" is not an automatic change of this run',
    )
    assert carry_answers_file(path, assessment()) == Answers("run-1", "demo", {}, {}, frozenset())


def test_a_file_for_a_source_the_run_did_not_read_is_refused(tmp_path: Path) -> None:
    path = written(tmp_path)
    _ = path.write_text(path.read_text(encoding="utf-8").replace('"demo"', '"elsewhere"'), encoding="utf-8")
    with pytest.raises(AnswersError, match="'elsewhere' is not a source this run read"):
        _ = carry_answers_file(path, assessment())


def test_a_file_that_is_not_an_answers_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "answers-demo.toml"
    _ = path.write_text('format = "0"\n', encoding="utf-8")
    with pytest.raises(AnswersError, match="not a format '1' answers file"):
        _ = answers_meta(path)


def catalogue(tmp_path: Path, text: str) -> Catalogue:
    path = tmp_path / CATALOGUE
    _ = path.write_text('format = "1"\n' + text, encoding="utf-8")
    return load_catalogue(path)


NONE = Answers("run-1", "demo", {}, {}, frozenset())


def test_a_source_inherits_what_it_does_not_answer_its_own_answers_first(tmp_path: Path) -> None:
    given = catalogue(
        tmp_path,
        '[policies."policy.non-final"]\nchoice = "draft"\ndecided_by = "catalogue board"\n'
        '[questions."q.non-final.DF_A"]\nchoice = "final"\n',
    )
    sample = assessment()
    questions = sample.source("demo").questions
    inherited = inherit(NONE, given, sample)
    assert [inherited.choice(q) for q in questions[:2]] == ["draft", "final"]
    assert inherited.policies["policy.non-final"] == Answer("draft", "catalogue board", catalogue=True)
    # The source's policy beats the catalogue's; the catalogue's question beats the source's policy.
    own_policy = Answers("run-1", "demo", {"policy.non-final": Answer("final")}, {}, frozenset())
    assert [inherit(own_policy, given, sample).choice(q) for q in questions[:2]] == ["final", "final"]
    # The source's own question beats everything.
    own_question = Answers("run-1", "demo", {}, {"q.non-final.DF_A": Answer("draft")}, frozenset())
    assert [inherit(own_question, given, sample).choice(q) for q in questions[:2]] == ["draft", "draft"]


def test_what_is_inherited_is_never_written_as_the_sources_own(tmp_path: Path) -> None:
    given = catalogue(tmp_path, 'held_back = ["change.semver.DSD_A"]\n[questions."q.msd.MSD_A"]\nchoice = "skip"\n')
    sample = assessment()
    inherited = inherit(NONE, given, sample)
    assert inherited.held_back == {"change.semver.DSD_A"}
    assert own_only(inherited, given) == NONE
    # A workbook pre-filled from the catalogue reads back the same answer, not marked: still the catalogue's.
    assert own_only(Answers("run-1", "demo", {}, {"q.msd.MSD_A": Answer("skip")}, frozenset()), given) == NONE
    text = answers_text(inherited, sample, given)
    assert "# answered in the catalogue: skip" in text
    assert '\n[questions."q.msd.MSD_A"]' not in text
    assert "change.semver.DSD_A" not in text


def test_a_catalogue_answer_a_source_does_not_offer_is_refused_there(tmp_path: Path) -> None:
    given = catalogue(tmp_path, '[questions."q.msd.MSD_A"]\nchoice = "draft"\n')
    with pytest.raises(AnswersError, match=r"'draft' is not an option in demo; one of 'final', 'skip'"):
        _ = inherit(NONE, given, assessment())


def test_no_catalogue_file_is_no_catalogue_answers_and_a_bad_one_is_refused(tmp_path: Path) -> None:
    assert load_catalogue(tmp_path / CATALOGUE).questions == {}
    _ = (tmp_path / CATALOGUE).write_text('format = "1"\nrun = "run-1"\n', encoding="utf-8")
    with pytest.raises(AnswersError, match="not a format '1' catalogue answers file"):
        _ = load_catalogue(tmp_path / CATALOGUE)
