"""The decisions workbook: an `Assessment` for people to read and answer.

`write_workbook` lays the assessment out as one sheet per kind of finding,
with a dropdown wherever a person chooses. `read_answers` parses the answers
back, refusing anything that is not a choice the assessment offered, and
names the sheet and cell of every problem at once rather than stopping at the
first. `carry_over` reads an older run's workbook leniently, so a re-run
starts with the answers already given.

Only the answer columns are read back (Choice, Apply, Decided by, Notes);
every other cell is the assessment's, and editing it changes nothing. A row is
matched by its Key, never by position, so sorting and filtering are safe.
"""

from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Final

import openpyxl
from attrs import field, frozen
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.workbook.workbook import Workbook
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.table import Table, TableStyleInfo
from openpyxl.worksheet.worksheet import Worksheet
from sdmxlib import SdmxUrn

from sdmxlib_migrate.answers import Answer, Answers, Meta
from sdmxlib_migrate.assessment import FOLLOW_POLICY, Assessment, Kind, Option, Policy, Question

#: Bumped when a sheet's layout changes so that an old workbook would be misread.
FORMAT = "3"
META = "_meta"

YES: Final = "Yes"
NO: Final = "No"

_HEADER_FILL = PatternFill("solid", fgColor="1F3864")
_ANSWER_FILL = PatternFill("solid", fgColor="FFF2CC")
_HEADER_FONT = Font(bold=True, color="FFFFFF")
_WRAP = Alignment(wrap_text=True, vertical="top")
#: Excel refuses an inline list longer than this.
_INLINE_LIST_LIMIT = 255


class WorkbookError(Exception):
    """The workbook does not parse against the assessment; `problems` names each cell."""

    def __init__(self, path: Path, problems: Sequence[str]) -> None:
        """Hold every problem, not only the first.

        Args:
            path: The workbook read.
            problems: One line per problem, each naming its sheet and cell.
        """
        self.problems = tuple(problems)
        lines = "\n".join(f"  {problem}" for problem in self.problems)
        super().__init__(f"{path}: {len(self.problems)} problem(s):\n{lines}")


# ── Writing ──────────────────────────────────────────────────────────────────


@frozen
class _Column:
    header: str
    width: int
    answer: bool = False


def _urn_cells(urn: SdmxUrn[object] | None) -> list[str]:
    if urn is None:
        return ["", "", "", ""]
    return [urn.artefact_class, urn.agency, urn.id, urn.version]


_ARTEFACT = [_Column("Type", 18), _Column("Agency", 12), _Column("ID", 28), _Column("Version", 9)]
_ANSWERED = [_Column("Decided by", 16, answer=True), _Column("Notes", 40, answer=True)]

_POLICY_COLUMNS = [
    _Column("Key", 30),
    _Column("Rule", 26),
    _Column("Question", 60),
    _Column("Applies to", 11),
    _Column("Options", 70),
    _Column("Recommended", 18),
    _Column("Choice", 22, answer=True),
    _Column("Status", 10),
    *_ANSWERED,
]
_QUESTION_COLUMNS = [
    _Column("Key", 30),
    *_ARTEFACT,
    _Column("Rule", 26),
    _Column("Question", 60),
    _Column("Context", 40),
    _Column("Options", 60),
    _Column("Recommended", 18),
    _Column("Choice", 22, answer=True),
    _Column("Status", 10),
    *_ANSWERED,
]
_CHANGE_COLUMNS = [
    _Column("Key", 30),
    *_ARTEFACT,
    _Column("Rule", 26),
    _Column("Field", 20),
    _Column("Before", 20),
    _Column("After", 20),
    _Column("Why", 50),
    _Column("Apply", 8, answer=True),
    _Column("Notes", 40, answer=True),
]
_OTHER_COLUMNS = [
    _Column("Key", 30),
    *_ARTEFACT,
    _Column("Rule", 26),
    _Column("Status", 10),
    _Column("Detail", 70),
    _Column("Issue", 40),
    _Column("Notes", 40, answer=True),
]
_RULE_COLUMNS = [
    _Column("Rule", 26),
    _Column("Kinds", 18),
    _Column("Title", 40),
    _Column("Explanation", 80),
    _Column("Driven by", 30),
    _Column("Issue", 40),
]


def kinds(assessment: Assessment, rule: str) -> str:
    """The kinds of finding a rule produced, as the Rules sheet shows them.

    Args:
        assessment: One source's assessment.
        rule: A rule id.

    Returns:
        Such as `decision, other`.
    """
    found = (
        [Kind.DECISION for p in assessment.policies if p.rule == rule]
        + [Kind.DECISION for q in assessment.questions if q.rule == rule]
        + [Kind.AUTOMATIC for c in assessment.changes if c.rule == rule]
        + [Kind.OTHER for o in assessment.others if o.rule == rule]
    )
    return ", ".join(kind for kind in Kind if kind in found)


def _options_text(options: Sequence[Option]) -> str:
    return "\n".join(f"{option.label}: {option.consequence}" for option in options)


def _label(options: Sequence[Option], id: str | None) -> str:
    return next((option.label for option in options if option.id == id), "")


def _worksheet(sheet: object) -> Worksheet:
    # openpyxl types a new or looked-up sheet as `Any`, or as a union with
    # chart sheets; every sheet this module touches is a plain worksheet.
    if not isinstance(sheet, Worksheet):
        msg = f"expected a worksheet, got {type(sheet).__name__}"
        raise TypeError(msg)
    return sheet


def _new_sheet(book: Workbook, title: str) -> None:
    # `create_sheet` is typed `Any`; the sheet is looked up by title instead.
    if title in book.sheetnames:
        msg = f"sheet {title!r} already exists"
        raise ValueError(msg)
    book.create_sheet(title)


def _sheet(book: Workbook, title: str, columns: Sequence[_Column], rows: Sequence[Sequence[str | int]]) -> Worksheet:
    _new_sheet(book, title)
    sheet = _worksheet(book[title])
    sheet.append([column.header for column in columns])
    for row in rows:
        sheet.append(list(row))
    for index, column in enumerate(columns, start=1):
        letter = get_column_letter(index)
        sheet.column_dimensions[letter].width = column.width
        header = sheet.cell(row=1, column=index)
        header.fill = _HEADER_FILL
        header.font = _HEADER_FONT
        header.alignment = _WRAP
        for (cell,) in sheet.iter_rows(min_row=2, min_col=index, max_col=index):
            cell.alignment = _WRAP
            if column.answer:
                cell.fill = _ANSWER_FILL
    sheet.freeze_panes = "B2"
    last = f"{get_column_letter(len(columns))}{len(rows) + 1}"
    if len(rows) > 0:
        table = Table(displayName=title.replace(" ", ""), ref=f"A1:{last}")
        table.tableStyleInfo = TableStyleInfo(name="TableStyleLight9", showRowStripes=True)
        sheet.add_table(table)
    else:
        sheet.auto_filter.ref = f"A1:{last}"
    return sheet


def _column_letter(columns: Sequence[_Column], header: str) -> str:
    return get_column_letter(next(i for i, column in enumerate(columns, start=1) if column.header == header))


def _dropdowns(sheet: Worksheet, letter: str, choices: Sequence[Sequence[str]]) -> None:
    # One list validation per distinct set of choices, over the rows that offer it.
    groups: dict[tuple[str, ...], list[str]] = {}
    for row, labels in enumerate(choices, start=2):
        groups.setdefault(tuple(labels), []).append(f"{letter}{row}")
    for labels, cells in groups.items():
        formula = '"' + ",".join(labels) + '"'
        if len(formula) > _INLINE_LIST_LIMIT:
            # Too long for a dropdown: the reader still refuses anything else.
            continue
        sheet.add_data_validation(
            DataValidation(
                type="list",
                formula1=formula,
                allow_blank=True,
                showErrorMessage=True,
                errorTitle="Not an option",
                error="Choose one of the listed options.",
                sqref=" ".join(cells),
            )
        )


def _status(choice_letter: str, row: int) -> str:
    # Live in Excel: a Status filter of OPEN lists what is left to answer.
    return f'=IF({choice_letter}{row}="","OPEN","decided")'


def _previous_answer(previous: Mapping[str, Answer] | None, key: str) -> Answer | None:
    return None if previous is None else previous.get(key)


def _policy_rows(assessment: Assessment, previous: Answers | None) -> list[list[str | int]]:
    rows: list[list[str | int]] = []
    choice = _column_letter(_POLICY_COLUMNS, "Choice")
    for row, policy in enumerate(assessment.policies, start=2):
        before = _previous_answer(None if previous is None else previous.policies, policy.key)
        rows.append([
            policy.key,
            policy.rule,
            policy.text,
            policy.applies_to,
            _options_text(policy.options),
            _label(policy.options, policy.recommended),
            "" if before is None else _label(policy.options, before.option),
            _status(choice, row),
            "" if before is None else before.decided_by,
            "" if before is None else before.notes,
        ])
    return rows


def _question_rows(assessment: Assessment, previous: Answers | None) -> list[list[str | int]]:
    rows: list[list[str | int]] = []
    letter = _column_letter(_QUESTION_COLUMNS, "Choice")
    for row, question in enumerate(assessment.questions, start=2):
        before = _previous_answer(None if previous is None else previous.questions, question.key)
        if before is not None and before.option is not None:
            choice = _label(question.options, before.option)
        elif question.policy is not None:
            choice = FOLLOW_POLICY
        else:
            choice = ""
        rows.append([
            question.key,
            *_urn_cells(question.urn),
            question.rule,
            question.text,
            question.context,
            _options_text(question.options),
            _label(question.options, question.recommended),
            choice,
            _status(letter, row),
            "" if before is None else before.decided_by,
            "" if before is None else before.notes,
        ])
    return rows


def _question_choices(question: Question) -> list[str]:
    labels = [option.label for option in question.options]
    return [FOLLOW_POLICY, *labels] if question.policy is not None else labels


def _readme(book: Workbook, assessment: Assessment) -> None:
    sheet = _worksheet(book.active)
    sheet.title = "README"
    run = assessment.run
    lines: list[tuple[str, str]] = [
        (f"Migration decisions: {', '.join(run.sources)}", ""),
        ("", ""),
        ("Run", run.id),
        ("Created", run.created.isoformat(timespec="seconds")),
        ("Source", ", ".join(run.sources)),
        ("sdmxlib", run.sdmxlib),
        ("Target", run.target),
        ("", ""),
        ("Policies", f"{len(assessment.policies)}: answer once for a whole family of artefacts"),
        ("Decisions", f"{len(assessment.questions)}: one row per artefact needing a person"),
        ("Automatic", f"{len(assessment.changes)}: what sdmxlib does with no input; set Apply to No to hold one back"),
        ("Other", f"{len(assessment.others)}: blocked, refused by FMR, or reported only"),
        ("", ""),
        ("How to answer", "Fill the yellow columns only: Choice, Apply, Decided by, Notes."),
        ("", "Filter Status for OPEN to see what is left. 'Follow policy' takes the Policies sheet's answer."),
        ("", "Sort and filter freely: rows are matched by Key. Do not edit or delete Keys."),
        ("", "Then run: sdmxlib-migrate apply <this file>. It refuses a workbook with open or invalid answers"),
        ("", "and names every cell at fault."),
    ]
    for line in lines:
        sheet.append(list(line))
    sheet["A1"].font = Font(bold=True, size=14)
    sheet.column_dimensions["A"].width = 16
    sheet.column_dimensions["B"].width = 110
    if len(assessment.policies) + len(assessment.questions) == 0:
        sheet.append(["", "Nothing to decide in this run."])


def _meta(book: Workbook, assessment: Assessment) -> None:
    _new_sheet(book, META)
    sheet = _worksheet(book[META])
    (source,) = assessment.run.sources
    for row in (("format", FORMAT), ("run", assessment.run.id), ("source", source)):
        sheet.append(list(row))
    sheet.sheet_state = "veryHidden"


def workbook_name(source: str) -> str:
    """The file name a source's workbook is written under.

    Args:
        source: A source id.

    Returns:
        `decisions-<source>.xlsx`.
    """
    return f"decisions-{source}.xlsx"


def write_workbooks(
    assessment: Assessment, directory: Path, *, previous: Mapping[str, Answers] | None = None
) -> tuple[Path, ...]:
    """Write one workbook per source the run read, for that source's owners to answer.

    Args:
        assessment: The whole run.
        directory: Where to write them; created if missing.
        previous: Earlier answers by source (`carry_over`), pre-filled.

    Returns:
        The workbooks written, in the run's source order.
    """
    directory.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for source in assessment.run.sources:
        path = directory / workbook_name(source)
        write_workbook(assessment, source, path, previous=None if previous is None else previous.get(source))
        written.append(path)
    return tuple(written)


def write_workbook(assessment: Assessment, source: str, path: Path, *, previous: Answers | None = None) -> None:
    """Write one source's findings as a workbook for people to answer.

    Args:
        assessment: The whole run; only `source` is written.
        source: One of the run's sources.
        path: Where to write the `.xlsx`.
        previous: Answers from an earlier run (`carry_over`), pre-filled where
            the same key is asked again and the same option is still offered.
    """
    assessment = assessment.source(source)
    book = openpyxl.Workbook()
    _readme(book, assessment)

    policies = _sheet(book, "Policies", _POLICY_COLUMNS, _policy_rows(assessment, previous))
    choice = _column_letter(_POLICY_COLUMNS, "Choice")
    _dropdowns(policies, choice, [[o.label for o in p.options] for p in assessment.policies])

    questions = _sheet(book, "Decisions", _QUESTION_COLUMNS, _question_rows(assessment, previous))
    choice = _column_letter(_QUESTION_COLUMNS, "Choice")
    _dropdowns(questions, choice, [_question_choices(q) for q in assessment.questions])

    held = frozenset[str]() if previous is None else previous.held_back
    changes = _sheet(
        book,
        "Automatic",
        _CHANGE_COLUMNS,
        [
            [c.key, *_urn_cells(c.urn), c.rule, c.field, c.before, c.after, c.reason, NO if c.key in held else YES, ""]
            for c in assessment.changes
        ],
    )
    _dropdowns(changes, _column_letter(_CHANGE_COLUMNS, "Apply"), [[YES, NO]] * len(assessment.changes))

    others = _sheet(
        book,
        "Other",
        _OTHER_COLUMNS,
        [
            [o.key, *_urn_cells(o.urn), o.rule, o.status, o.detail, "" if o.issue is None else o.issue, ""]
            for o in assessment.others
        ],
    )
    issue = next(i for i, column in enumerate(_OTHER_COLUMNS, start=1) if column.header == "Issue")
    for (cell,) in others.iter_rows(min_row=2, min_col=issue, max_col=issue):
        if isinstance(cell.value, str) and cell.value.startswith("https://"):
            cell.hyperlink = cell.value
            cell.style = "Hyperlink"

    _ = _sheet(
        book,
        "Rules",
        _RULE_COLUMNS,
        [
            [r.id, kinds(assessment, r.id), r.title, r.explanation, r.driven_by, "" if r.issue is None else r.issue]
            for r in assessment.rules
        ],
    )
    _meta(book, assessment)
    book.save(path)


# ── Reading ──────────────────────────────────────────────────────────────────


def _text(value: object) -> str:
    if value is None:
        return ""
    return value.strip() if isinstance(value, str) else str(value)


def _rows(book: Workbook, title: str, problems: list[str]) -> Iterator[tuple[int, dict[str, str]]]:
    # Each data row of a sheet as header -> text, with its row number.
    if title not in book.sheetnames:
        problems.append(f"{title}: the sheet is missing")
        return
    rows = _worksheet(book[title]).iter_rows(values_only=True)
    headers = [_text(value) for value in next(rows, ())]
    if "Key" not in headers:
        problems.append(f"{title}!1: no Key column")
        return
    for number, values in enumerate(rows, start=2):
        row = {header: _text(value) for header, value in zip(headers, values, strict=False) if header != ""}
        if row.get("Key", "") != "":
            yield number, row


def _cell(sheet: str, headers: Sequence[_Column], header: str, row: int) -> str:
    return f"{sheet}!{_column_letter(headers, header)}{row}"


@frozen
class _Reader:
    path: Path
    assessment: Assessment
    lenient: bool
    problems: list[str] = field(factory=list)

    def refuse(self, problem: str) -> None:
        if self.lenient is False:
            self.problems.append(problem)

    def choose(
        self, where: str, options: Sequence[Option], text: str, *, follows_policy: bool
    ) -> tuple[bool, str | None]:
        # A Choice cell: (answered, option id or None for follow-policy).
        if text == "":
            return False, None
        if follows_policy and text == FOLLOW_POLICY:
            return True, None
        for option in options:
            if text == option.label:
                return True, option.id
        offered = ", ".join(f"'{o.label}'" for o in options)
        self.refuse(f"{where}: '{text}' is not an option; choose one of {offered}")
        return False, None

    def scope(self, book: Workbook) -> Assessment | None:
        # The part of the run this workbook answers: its source, from `_meta`.
        if META not in book.sheetnames:
            self.problems.append(f"{META}: the sheet is missing; this is not a workbook this tool wrote")
            return None
        meta = {_text(key): _text(value) for key, value, *_ in _worksheet(book[META]).iter_rows(values_only=True)}
        source = _source_of(meta)
        if source is None:
            self.problems.append(f"{META}: workbook format {meta.get('format')!r}; this tool reads {FORMAT!r}")
            return None
        if source not in self.assessment.run.sources:
            self.problems.append(f"{META}: the workbook is for source {source!r}, which this run did not read")
            return None
        if meta.get("run") != self.assessment.run.id:
            self.refuse(
                f"{META}: answered against run {meta.get('run')!r}, not {self.assessment.run.id!r}; "
                "write a new workbook with --from this one to carry the answers over"
            )
        return self.assessment.source(source)

    def answers[F: (Policy, Question)](
        self, book: Workbook, sheet: str, columns: Sequence[_Column], findings: Sequence[F]
    ) -> dict[str, Answer]:
        by_key = {finding.key: finding for finding in findings}
        found: dict[str, Answer] = {}
        for row, cells in _rows(book, sheet, self.problems):
            key = cells["Key"]
            finding = by_key.get(key)
            if finding is None:
                self.refuse(f"{_cell(sheet, columns, 'Key', row)}: '{key}' is not in this run")
                continue
            if key in found:
                self.refuse(f"{_cell(sheet, columns, 'Key', row)}: '{key}' appears twice")
                continue
            follows = isinstance(finding, Question) and finding.policy is not None
            answered, option = self.choose(
                _cell(sheet, columns, "Choice", row), finding.options, cells.get("Choice", ""), follows_policy=follows
            )
            answer = Answer(option, cells.get("Decided by", ""), cells.get("Notes", ""))
            # A bare "Follow policy" is what the workbook is written with: no answer of its own.
            if answered and answer != Answer(None):
                found[key] = answer
        return found

    def held_back(self, book: Workbook, scoped: Assessment) -> frozenset[str]:
        known = {change.key for change in scoped.changes}
        held: set[str] = set()
        for row, cells in _rows(book, "Automatic", self.problems):
            where = _cell("Automatic", _CHANGE_COLUMNS, "Apply", row)
            if cells["Key"] not in known:
                self.refuse(f"{_cell('Automatic', _CHANGE_COLUMNS, 'Key', row)}: '{cells['Key']}' is not in this run")
                continue
            match cells.get("Apply", ""):
                case "Yes" | "":
                    pass
                case "No":
                    held.add(cells["Key"])
                case other:
                    self.refuse(f"{where}: '{other}' is not Yes or No")
        return frozenset(held)

    def read(self) -> Answers | None:
        # None when the workbook cannot be read at all; `problems` says why.
        try:
            book = openpyxl.load_workbook(self.path, data_only=True)
        except (OSError, KeyError, ValueError) as err:
            self.problems.append(f"cannot open: {err}")
            return None
        try:
            scoped = self.scope(book)
            if scoped is None:
                return None
            policies = self.answers(book, "Policies", _POLICY_COLUMNS, scoped.policies)
            questions = self.answers(book, "Decisions", _QUESTION_COLUMNS, scoped.questions)
            held = self.held_back(book, scoped)
        finally:
            book.close()
        (source,) = scoped.run.sources
        return Answers(self.assessment.run.id, source, policies, questions, held)


def workbook_meta(path: Path) -> Meta:
    """The run and source a workbook was written for, read before anything else.

    Args:
        path: A workbook this tool wrote.

    Returns:
        Its run and source.

    Raises:
        WorkbookError: When the file cannot be opened or is not one this tool wrote.
    """
    try:
        book = openpyxl.load_workbook(path, data_only=True)
    except (OSError, KeyError, ValueError) as err:
        raise WorkbookError(path, [f"cannot open: {err}"]) from err
    try:
        if META not in book.sheetnames:
            raise WorkbookError(path, [f"{META}: the sheet is missing; this is not a workbook this tool wrote"])
        rows = _worksheet(book[META]).iter_rows(values_only=True)
        meta = {_text(key): _text(value) for key, value, *_ in rows}
    finally:
        book.close()
    source = _source_of(meta)
    if source is None or source == "" or meta.get("run", "") == "":
        raise WorkbookError(path, [f"{META}: not a format {FORMAT!r} workbook with a run and a source"])
    return Meta(meta["run"], source)


def _source_of(meta: Mapping[str, str]) -> str | None:
    # The source a workbook's `_meta` names, or None for a format this tool does not read.
    return meta.get("source", "") if meta.get("format") == FORMAT else None


def _parse(path: Path, assessment: Assessment, *, lenient: bool) -> Answers | list[str]:
    # The answers, or every problem found reading them.
    reader = _Reader(path, assessment, lenient=lenient)
    answers = reader.read()
    if answers is None or len(reader.problems) > 0:
        return reader.problems
    return answers


def read_answers(path: Path, assessment: Assessment) -> Answers:
    """Parse a workbook's answers against the assessment it was written from.

    Args:
        path: The answered workbook.
        assessment: The run it was written from; the workbook says which source.

    Returns:
        The answers. Questions left blank are absent; `open_questions` lists them.

    Raises:
        WorkbookError: When the workbook belongs to another run or to a source
            the run did not read, or a cell holds something the assessment did
            not offer, naming every such cell.
    """
    parsed = _parse(path, assessment, lenient=False)
    if isinstance(parsed, list):
        raise WorkbookError(path, parsed)
    return parsed


def carry_over(path: Path, assessment: Assessment) -> Answers:
    """Read an earlier run's workbook for the answers that still apply.

    Rows whose key this run no longer asks, and choices it no longer offers,
    are dropped rather than refused.

    Args:
        path: A workbook from an earlier run.
        assessment: The new run's assessment.

    Returns:
        The answers that still fit, attributed to the new run.

    Raises:
        WorkbookError: When the file is not a workbook this tool wrote, or is
            for a source the new run did not read.
    """
    parsed = _parse(path, assessment, lenient=True)
    if isinstance(parsed, list):
        raise WorkbookError(path, parsed)
    return parsed
