"""A source's answers, and the TOML file that holds them for review.

The workbook (`workbook.py`) is where data owners answer; this file is where
the answers are kept: reviewed in a pull request, committed beside the
deployment, and applied with no one opening Excel. Both are parsed into the
same `Answers`, against the assessment they answer, refusing a key the run
did not ask and an option it did not offer.

The file is keyed as the workbook is: policies and questions by key, each
with `choice` (an option id, or `follow-policy` for a question that has a
policy), `decided_by` and `notes`; and `held_back`, the keys of the automatic
changes not to apply. `write_answers_file` comments each with what was asked
and what it offers, and leaves each open one commented out, to be answered
by uncommenting it.

Beside the sources file, `answers-catalogue.toml` answers once for every
source: keyed as a source's file is, less the `<source>:` that begins each
key (`fmr.id-case@urn:…`, `version.non-final:policy`). A source inherits
each entry it does not answer itself (`inherit`); what it inherits is marked
(`Answer.catalogue`), so it is never written back as the source's own.
"""

from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Literal

import msgspec
from attrs import frozen

from sdmxlib_migrate.assessment import Assessment, Option, Policy, Question
from sdmxlib_migrate.config import SourceId

#: Bumped when the file's layout changes so that an old one would be misread.
FORMAT = "1"
#: A question's `choice` that follows its policy.
FOLLOW = "follow-policy"


@frozen
class Answer:
    """What a person answered for one policy or question."""

    option: str | None
    """The chosen option's id; None is "follow the policy"."""
    decided_by: str = ""
    notes: str = ""
    catalogue: bool = False
    """Inherited from the catalogue answers, not the source's own."""

    def same(self, other: Answer) -> bool:
        """Whether two answers say the same, wherever each was given.

        Args:
            other: The other answer.

        Returns:
            True when option, decider and notes agree.
        """
        return (self.option, self.decided_by, self.notes) == (other.option, other.decided_by, other.notes)


@frozen
class Answers:
    """Every answer given for one source, parsed against its assessment."""

    run: str
    source: str
    policies: Mapping[str, Answer]
    questions: Mapping[str, Answer]
    held_back: frozenset[str]
    """Keys of the automatic changes a person chose not to apply."""

    def choice(self, question: Question) -> str | None:
        """The option a question resolves to: its own answer, else its policy's.

        Args:
            question: A question of the assessment these answers belong to.

        Returns:
            The option id, or None while neither is answered.
        """
        own = self.questions.get(question.key)
        if own is not None and own.option is not None:
            return own.option
        if question.policy is None:
            return None
        followed = self.policies.get(question.policy)
        if followed is None or followed.option not in {option.id for option in question.options}:
            # sdmxlib leaves out an option it cannot build for one artefact,
            # so a policy's choice can be one this question does not offer.
            return None
        return followed.option


def open_questions(assessment: Assessment, answers: Answers) -> tuple[Question, ...]:
    """The questions of the answered source that no answer resolves yet.

    Args:
        assessment: The run answered.
        answers: One source's answers.

    Returns:
        The unresolved questions, in the assessment's order.
    """
    asked = assessment.source(answers.source).questions
    return tuple(question for question in asked if answers.choice(question) is None)


@frozen
class Meta:
    """Which run and source a set of answers is for."""

    run: str
    source: str


def answers_name(source: str) -> str:
    """The answers file's name for a source.

    Args:
        source: The source id.

    Returns:
        `answers-<source>.toml`.
    """
    return f"answers-{source}.toml"


class AnswersError(Exception):
    """The answers file does not parse against the assessment; `problems` names each entry."""

    def __init__(self, path: Path, problems: Sequence[str]) -> None:
        """Hold every problem, not only the first.

        Args:
            path: The file read.
            problems: One line per problem, each naming its entry.
        """
        self.problems = tuple(problems)
        lines = "\n".join(f"  {problem}" for problem in self.problems)
        super().__init__(f"{path}: {len(self.problems)} problem(s):\n{lines}")


# ── The file ─────────────────────────────────────────────────────────────────


class _Row(msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True):
    choice: str
    """An option id, or `follow-policy`; empty is unanswered."""
    decided_by: str = ""
    notes: str = ""


class _File(msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True):
    format: Literal["1"]
    run: str
    source: SourceId
    held_back: tuple[str, ...] = ()
    policies: dict[str, _Row] = msgspec.field(default_factory=dict)
    questions: dict[str, _Row] = msgspec.field(default_factory=dict)


class _CatalogueFile(msgspec.Struct, frozen=True, forbid_unknown_fields=True, kw_only=True):
    format: Literal["1"]
    held_back: tuple[str, ...] = ()
    policies: dict[str, _Row] = msgspec.field(default_factory=dict)
    questions: dict[str, _Row] = msgspec.field(default_factory=dict)


#: The catalogue answers' file name, beside the sources file.
CATALOGUE = "answers-catalogue.toml"


@frozen
class Catalogue:
    """Answers given once for every source, keyed by `tail`."""

    path: Path
    policies: Mapping[str, Answer]
    questions: Mapping[str, Answer]
    held_back: frozenset[str]


def tail(key: str, source: str) -> str:
    """A finding's key as the catalogue keys it: without the `<source>:` that begins it.

    Args:
        key: A source's finding key.
        source: The source.

    Returns:
        The key every source shares.
    """
    return key.removeprefix(f"{source}:")


def _rows(rows: Mapping[str, _Row]) -> dict[str, Answer]:
    # The catalogue's answered rows; `follow-policy` there is no answer.
    return {
        key: Answer(row.choice, row.decided_by, row.notes, catalogue=True)
        for key, row in rows.items()
        if row.choice not in {"", FOLLOW}
    }


def load_catalogue(path: Path) -> Catalogue:
    """The catalogue answers, or none when the file is not there.

    Args:
        path: `answers-catalogue.toml`.

    Returns:
        The answers, to check against each source's assessment as it inherits them.

    Raises:
        AnswersError: When the file is not a catalogue answers file.
    """
    if not path.is_file():
        return Catalogue(path, {}, {}, frozenset())
    try:
        recorded = msgspec.toml.decode(path.read_bytes(), type=_CatalogueFile)
    except (OSError, msgspec.DecodeError) as err:
        raise AnswersError(path, [f"not a format {FORMAT!r} catalogue answers file: {err}"]) from err
    return Catalogue(path, _rows(recorded.policies), _rows(recorded.questions), frozenset(recorded.held_back))


def inherit(own: Answers, catalogue: Catalogue, assessment: Assessment) -> Answers:
    """A source's answers, with what it does not answer itself taken from the catalogue.

    A source's own answer to a question beats the catalogue's; the
    catalogue's answer to a question beats the source's policy; the source's
    policy beats the catalogue's. A held-back change is held back by either.

    Args:
        own: The source's own answers.
        catalogue: The catalogue answers.
        assessment: The run they answer.

    Returns:
        The answers to apply.

    Raises:
        AnswersError: When the catalogue answers a key of this source with an
            option it does not offer, naming each.
    """
    scoped = assessment.source(own.source)
    problems: list[str] = []
    policies = dict(own.policies)
    questions = dict(own.questions)
    for finding in (*scoped.policies, *scoped.questions):
        key = tail(finding.key, own.source)
        given = (catalogue.policies if isinstance(finding, Policy) else catalogue.questions).get(key)
        taken = policies if isinstance(finding, Policy) else questions
        if given is None or finding.key in taken:
            continue
        offered = [option.id for option in finding.options]
        if given.option not in offered:
            table = "policies" if isinstance(finding, Policy) else "questions"
            choices = ", ".join(repr(o) for o in offered)
            problems.append(
                f'{table}."{key}".choice: {given.option!r} is not an option in {own.source}; one of {choices}'
            )
            continue
        taken[finding.key] = given
    if len(problems) > 0:
        raise AnswersError(catalogue.path, problems)
    held = own.held_back | {c.key for c in scoped.changes if tail(c.key, own.source) in catalogue.held_back}
    return Answers(own.run, own.source, policies, questions, frozenset(held))


def own_only(answers: Answers, catalogue: Catalogue) -> Answers:
    """A source's answers less what the catalogue gives: what is its own to write.

    An answer that says what the catalogue says, as a workbook pre-filled
    from it reads back, is the catalogue's.

    Args:
        answers: The source's answers, as read or inherited.
        catalogue: The catalogue answers.

    Returns:
        Its own answers.
    """
    source = answers.source

    def own(table: Mapping[str, Answer], given: Mapping[str, Answer]) -> dict[str, Answer]:
        return {
            key: answer
            for key, answer in table.items()
            if not answer.catalogue and not ((g := given.get(tail(key, source))) is not None and g.same(answer))
        }

    held = frozenset(key for key in answers.held_back if tail(key, source) not in catalogue.held_back)
    return Answers(
        answers.run,
        source,
        own(answers.policies, catalogue.policies),
        own(answers.questions, catalogue.questions),
        held,
    )


def _decode(path: Path) -> _File:
    try:
        return msgspec.toml.decode(path.read_bytes(), type=_File)
    except (OSError, msgspec.DecodeError) as err:
        raise AnswersError(path, [f"not a format {FORMAT!r} answers file: {err}"]) from err


def answers_meta(path: Path) -> Meta:
    """The run and source an answers file is for, read before anything else (`AnswersError` if it cannot be).

    Args:
        path: An answers file.

    Returns:
        Its run and source.
    """
    recorded = _decode(path)
    return Meta(recorded.run, recorded.source)


def _answered[F: (Policy, Question)](
    table: str, rows: Mapping[str, _Row], findings: Sequence[F], refuse: Callable[[str], None]
) -> dict[str, Answer]:
    by_key = {finding.key: finding for finding in findings}
    found: dict[str, Answer] = {}
    for key, row in rows.items():
        where = f'{table}."{key}"'
        finding = by_key.get(key)
        if finding is None:
            refuse(f"{where}: not in this run")
            continue
        if row.choice == "":
            continue
        follows = isinstance(finding, Question) and finding.policy is not None
        offered = [option.id for option in finding.options]
        if follows and row.choice == FOLLOW:
            # Following the policy with no one named and nothing noted is no answer of its own.
            if row.decided_by != "" or row.notes != "":
                found[key] = Answer(None, row.decided_by, row.notes)
        elif row.choice in offered:
            found[key] = Answer(row.choice, row.decided_by, row.notes)
        else:
            choices = ", ".join(repr(o) for o in [*offered, *([FOLLOW] if follows else [])])
            refuse(f"{where}.choice: {row.choice!r} is not an option; choose one of {choices}")
    return found


def _parse(recorded: _File, assessment: Assessment, *, lenient: bool) -> Answers | list[str]:
    problems: list[str] = []

    def refuse(problem: str) -> None:
        if not lenient:
            problems.append(problem)

    if recorded.source not in assessment.run.sources:
        return [f"source: {recorded.source!r} is not a source this run read"]
    if recorded.run != assessment.run.id:
        refuse(
            f"run: answered against {recorded.run!r}, not {assessment.run.id!r}; "
            "re-assess with --from this file's directory to carry the answers over"
        )
    scoped = assessment.source(recorded.source)
    policies = _answered("policies", recorded.policies, scoped.policies, refuse)
    questions = _answered("questions", recorded.questions, scoped.questions, refuse)
    known = {change.key for change in scoped.changes}
    for key in recorded.held_back:
        if key not in known:
            refuse(f'held_back: "{key}" is not an automatic change of this run')
    held = frozenset(key for key in recorded.held_back if key in known)
    if len(problems) > 0:
        return problems
    return Answers(assessment.run.id, recorded.source, policies, questions, held)


def read_answers_file(path: Path, assessment: Assessment) -> Answers:
    """Parse an answers file against the assessment it answers.

    Args:
        path: The file.
        assessment: The run it answers; the file says which source.

    Returns:
        The answers. Questions left unanswered are absent; `open_questions` lists them.

    Raises:
        AnswersError: When the file answers another run, or a source the run
            did not read, or names a key or option the run did not offer,
            naming every such entry.
    """
    parsed = _parse(_decode(path), assessment, lenient=False)
    if isinstance(parsed, list):
        raise AnswersError(path, parsed)
    return parsed


def carry_answers_file(path: Path, assessment: Assessment) -> Answers:
    """Read an earlier run's answers file for the answers that still apply.

    Entries whose key this run no longer asks, and choices it no longer
    offers, are dropped rather than refused.

    Args:
        path: An answers file from an earlier run.
        assessment: The new run's assessment.

    Returns:
        The answers that still fit, attributed to the new run.

    Raises:
        AnswersError: When the file is not an answers file, or is for a source
            the new run did not read.
    """
    parsed = _parse(_decode(path), assessment, lenient=True)
    if isinstance(parsed, list):
        raise AnswersError(path, parsed)
    return parsed


def _string(text: str) -> str:
    # A TOML basic string: JSON's escapes are TOML's.
    return msgspec.json.encode(text).decode()


def _comment(text: str) -> str:
    return " ".join(text.split())


def _options(options: Sequence[Option], recommended: str | None, *, follows: bool) -> str:
    listed = [
        o.id + (" (recommended)" if o.id == recommended else "") + ("" if o.label == o.id else f": {_comment(o.label)}")
        for o in options
    ]
    return "; ".join([*listed, *([f"{FOLLOW}: as its policy is answered"] if follows else [])])


def _entry(table: str, key: str, answer: Answer | None, about: Sequence[str]) -> Iterator[str]:
    yield ""
    for line in about:
        yield f"# {line}"
    if answer is not None and answer.catalogue:
        yield f"# answered in the catalogue: {FOLLOW if answer.option is None else answer.option}{_by(answer)}"
        answer = None
    prefix = "" if answer is not None else "# "
    yield f"{prefix}[{table}.{_string(key)}]"
    if answer is None:
        yield '# choice = ""'
        return
    yield f"choice = {_string(FOLLOW if answer.option is None else answer.option)}"
    if answer.decided_by != "":
        yield f"decided_by = {_string(answer.decided_by)}"
    if answer.notes != "":
        yield f"notes = {_string(answer.notes)}"


def _by(answer: Answer) -> str:
    return "" if answer.decided_by == "" else f", by {answer.decided_by}"


def answers_text(answers: Answers, assessment: Assessment, catalogue: Catalogue | None = None) -> str:
    """The answers as an answers file, each entry commented with what was asked.

    Every policy is written, answered or not; of the questions, those
    answered and those still open. A question its policy resolves is left
    out: answering the policy answered it. What the catalogue answers is
    noted, commented out: it is not the source's own.

    Args:
        answers: One source's answers, with what it inherits (`inherit`).
        assessment: The run they answer.
        catalogue: The catalogue answers it inherits from, if any.

    Returns:
        The file's text.
    """
    scoped = assessment.source(answers.source)
    held_back = answers.held_back if catalogue is None else own_only(answers, catalogue).held_back
    lines = [
        f"# Answers for {answers.source}: `sdmxlib-migrate apply` and `deploy` take this file,",
        "# and `assess --from` its directory. An entry commented out is unanswered: uncomment it",
        '# and give its choice. `choice = ""` is also unanswered.',
        f"format = {_string(FORMAT)}",
        f"run = {_string(answers.run)}",
        f"source = {_string(answers.source)}",
        "# The automatic changes not to apply, by key.",
        "held_back = [",
        *(f"  {_string(key)}," for key in sorted(held_back)),
        "]",
    ]
    for policy in scoped.policies:
        about = [
            f"{policy.rule}, for {policy.applies_to} artefact(s): {_comment(policy.text)}",
            _options(policy.options, policy.recommended, follows=False),
        ]
        lines.extend(_entry("policies", policy.key, answers.policies.get(policy.key), about))
    for question in scoped.questions:
        answer = answers.questions.get(question.key)
        if answer is None and answers.choice(question) is not None:
            continue
        about = [
            f"{question.rule}: {question.urn}",
            _comment(question.text),
            _options(question.options, question.recommended, follows=question.policy is not None),
        ]
        lines.extend(_entry("questions", question.key, answer, about))
    return "\n".join(lines) + "\n"


def write_answers_file(
    answers: Answers, assessment: Assessment, path: Path, catalogue: Catalogue | None = None
) -> None:
    """Write the answers as an answers file (`answers_text`).

    Args:
        answers: One source's answers, with what it inherits.
        assessment: The run they answer.
        path: Where.
        catalogue: The catalogue answers it inherits from, if any.
    """
    _ = path.write_text(answers_text(answers, assessment, catalogue), encoding="utf-8")
