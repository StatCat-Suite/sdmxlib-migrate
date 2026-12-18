from pathlib import Path

import openpyxl
import pytest
from openpyxl.cell.cell import Cell
from openpyxl.worksheet.worksheet import Worksheet

from sdmxlib_migrate.answers import open_questions
from sdmxlib_migrate.workbook import (
    META,
    WorkbookError,
    carry_over,
    read_answers,
    write_workbook,
    write_workbooks,
)
from tests.support import assessment, cell, dropdowns, fill, links, reverse_rows

pytestmark = pytest.mark.unit


@pytest.fixture
def book(tmp_path: Path) -> Path:
    path = tmp_path / "decisions.xlsx"
    write_workbook(assessment(), "demo", path)
    return path


def test_the_workbook_has_a_sheet_per_kind_and_hides_its_run(book: Path) -> None:
    opened = openpyxl.load_workbook(book)
    assert opened.sheetnames == ["README", "Policies", "Decisions", "Automatic", "Other", "Rules", META]
    meta = opened[META]
    assert isinstance(meta, Worksheet)
    assert meta.sheet_state == "veryHidden"


def test_choice_cells_carry_a_dropdown_of_the_options(book: Path) -> None:
    # Decisions is the third sheet.
    assert dropdowns(book, 3) == {"K2 K3": '"Follow policy,Draft,Final"', "K4": '"Final,Leave out"'}


def test_an_issue_is_a_link(book: Path) -> None:
    # Other is the fifth sheet; I is its Issue column.
    assert links(book, 5) == {"I2"}


def test_an_untouched_workbook_leaves_only_the_policyless_question_open(book: Path) -> None:
    sample = assessment()
    answers = read_answers(book, sample)
    assert [q.key for q in open_questions(sample, answers)] == [
        "q.non-final.DSD_A",
        "q.non-final.DF_A",
        "q.msd.MSD_A",
    ]
    assert answers.held_back == frozenset()


def test_a_policy_answer_reaches_every_question_that_follows_it(book: Path) -> None:
    fill(book, "Policies", "policy.non-final", Choice="Final", Decided_by="GG")
    fill(book, "Decisions", "q.msd.MSD_A", Choice="Leave out", Notes="not used")
    sample = assessment()
    answers = read_answers(book, sample)
    assert {q.key: answers.choice(q) for q in sample.source("demo").questions} == {
        "q.non-final.DSD_A": "final",
        "q.non-final.DF_A": "final",
        "q.msd.MSD_A": "skip",
    }
    assert answers.policies["policy.non-final"].decided_by == "GG"
    assert answers.questions["q.msd.MSD_A"].notes == "not used"
    assert open_questions(sample, answers) == ()


def test_an_artefact_answer_overrides_its_policy(book: Path) -> None:
    fill(book, "Policies", "policy.non-final", Choice="Final")
    fill(book, "Decisions", "q.non-final.DF_A", Choice="Draft")
    sample = assessment()
    answers = read_answers(book, sample)
    assert [answers.choice(q) for q in sample.questions[:2]] == ["final", "draft"]


def test_every_bad_cell_is_named_at_once(book: Path) -> None:
    fill(book, "Decisions", "q.msd.MSD_A", Choice="Maybe")
    fill(book, "Automatic", "change.semver.DSD_A", Apply="Perhaps")
    with pytest.raises(WorkbookError) as raised:
        _ = read_answers(book, assessment())
    assert raised.value.problems == (
        "Decisions!K4: 'Maybe' is not an option; choose one of 'Final', 'Leave out'",
        "Automatic!K2: 'Perhaps' is not Yes or No",
    )


def test_apply_no_holds_a_change_back(book: Path) -> None:
    fill(book, "Automatic", "change.semver.DSD_A", Apply="No")
    assert read_answers(book, assessment()).held_back == {"change.semver.DSD_A"}


def test_rows_are_matched_by_key_after_a_sort(book: Path) -> None:
    fill(book, "Decisions", "q.msd.MSD_A", Choice="Leave out")
    reverse_rows(book, "Decisions")
    sample = assessment()
    assert read_answers(book, sample).choice(sample.questions[2]) == "skip"


def test_an_edited_key_is_refused(book: Path) -> None:
    fill(book, "Decisions", "q.msd.MSD_A", Key="q.msd.TYPO")
    with pytest.raises(WorkbookError, match=r"Decisions!A4: 'q\.msd\.TYPO' is not in this run"):
        _ = read_answers(book, assessment())


def test_a_workbook_from_another_run_is_refused(book: Path) -> None:
    with pytest.raises(WorkbookError, match="answered against run 'run-1', not 'run-2'"):
        _ = read_answers(book, assessment("run-2"))


def test_a_file_this_tool_did_not_write_is_refused(tmp_path: Path) -> None:
    stray = tmp_path / "stray.xlsx"
    openpyxl.Workbook().save(stray)
    with pytest.raises(WorkbookError, match="not a workbook this tool wrote"):
        _ = carry_over(stray, assessment())


def test_answers_carry_over_into_the_next_runs_workbook(book: Path, tmp_path: Path) -> None:
    fill(book, "Decisions", "q.msd.MSD_A", Choice="Leave out", Decided_by="GG")
    fill(book, "Policies", "policy.non-final", Choice="Final")
    fill(book, "Automatic", "change.semver.DSD_A", Apply="No")
    rerun = assessment("run-2")
    previous = carry_over(book, rerun)
    nxt = tmp_path / "next.xlsx"
    write_workbook(rerun, "demo", nxt, previous=previous)
    assert cell(nxt, "Decisions", "q.msd.MSD_A", "Choice") == "Leave out"
    assert cell(nxt, "Decisions", "q.msd.MSD_A", "Decided by") == "GG"
    assert cell(nxt, "Policies", "policy.non-final", "Choice") == "Final"
    assert cell(nxt, "Automatic", "change.semver.DSD_A", "Apply") == "No"
    assert open_questions(rerun, read_answers(nxt, rerun)) == ()


def test_carry_over_drops_what_the_new_run_no_longer_asks(book: Path) -> None:
    fill(book, "Decisions", "q.msd.MSD_A", Key="q.gone", Choice="Final")
    fill(book, "Decisions", "q.non-final.DF_A", Choice="Not any more")
    fill(book, "Decisions", "q.non-final.DSD_A", Choice="Draft")
    previous = carry_over(book, assessment("run-2"))
    assert set(previous.questions) == {"q.non-final.DSD_A"}


def test_each_source_gets_its_own_workbook_answered_by_its_owners(tmp_path: Path) -> None:
    sample = assessment()
    fdi, census = write_workbooks(sample, tmp_path / "out")
    assert (fdi.name, census.name) == ("decisions-demo.xlsx", "decisions-census.xlsx")
    assert cell(census, "Decisions", "census.non-final.DF_C", "Choice") == "Follow policy"
    fill(census, "Policies", "census.non-final", Choice="Draft")
    answers = read_answers(census, sample)
    assert answers.source == "census"
    assert answers.choice(sample.questions[3]) == "draft"
    assert open_questions(sample, answers) == ()


def test_a_sources_workbook_holds_only_its_findings(tmp_path: Path) -> None:
    (_, census) = write_workbooks(assessment(), tmp_path)
    opened = openpyxl.load_workbook(census)
    sheets = {name: opened[name] for name in ("Decisions", "Automatic", "Other")}
    rows = {name: sheet.max_row - 1 for name, sheet in sheets.items() if isinstance(sheet, Worksheet)}
    assert rows == {"Decisions": 1, "Automatic": 0, "Other": 0}


def test_a_workbook_for_a_source_the_run_did_not_read_is_refused(book: Path) -> None:
    sample = assessment()
    narrowed = sample.source("census")
    with pytest.raises(WorkbookError, match="for source 'demo', which this run did not read"):
        _ = read_answers(book, narrowed)


def _set_meta(book: Path, renames: dict[str, str], values: dict[str, str]) -> None:
    # Rewrite `_meta`: a row's key renamed, or its value replaced.
    opened = openpyxl.load_workbook(book)
    meta = opened[META]
    assert isinstance(meta, Worksheet)
    for key, value in meta.iter_rows(max_col=2):
        assert isinstance(key, Cell)
        assert isinstance(value, Cell)
        name = str(key.value)
        if name in values:
            value.value = values[name]
        if name in renames:
            key.value = renames[name]
    opened.save(book)


def test_a_workbook_of_another_format_is_refused(book: Path) -> None:
    _set_meta(book, {}, {"format": "2"})
    with pytest.raises(WorkbookError, match="format '2'; this tool reads '3'"):
        _ = read_answers(book, assessment())
