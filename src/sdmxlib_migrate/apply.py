"""Turn an answered workbook into a source's structures for its target, with sdmxlib.

The workbook's answers become sdmxlib's: each answered policy is the plan's
`policy` for its rule, and each row answered on its own is an answer to that
question. `sl.migration.plan` is made again with them, and `Plan.apply` makes
every change, moving each artefact's identity with every reference following
(`sl.rewrite`), and checks the result writable for the target. It reports
each artefact's fate (migrated under its new URN, left out, or added) and
what a target registry is expected to do with each migrated one
(`Applied.fates`, `Applied.expected`).

What is ours:

- **What the workbook leaves out.** An automatic change held back (Apply =
  No) and an artefact sdmxlib blocks are left out with what references them,
  by sdmxlib's `omit`.
- **Agency names.** An agency sdmxlib cannot declare without a name
  (`agency.unnamed`) stops the apply, naming what to add to agencies.toml. A
  test load leaves out what it maintains instead (`unnamed="omit"`).
- **Each fate's reasons**, in the workbook's terms: the rule and reason of
  each change, and each answer with how it was given and by whom.
- **The archive.** Everything left out is kept as SDMX-ML 2.1, as pulled.
"""

import re
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from enum import StrEnum
from pathlib import Path
from typing import Literal

import msgspec
import sdmxlib as sl
from attrs import field, frozen

from sdmxlib_migrate.answers import Answer, Answers
from sdmxlib_migrate.assess import Subject, plan
from sdmxlib_migrate.assessment import Assessment, Question, Status
from sdmxlib_migrate.catalogue import ConflictError
from sdmxlib_migrate.holdings import Holdings
from sdmxlib_migrate.rules import READ_REFUSED, left_out

_KEEP = "keep"
_UNNAMED = "agency.unnamed"


class Action(StrEnum):
    """An artefact's fate."""

    MIGRATED = "migrated"
    LEFT_OUT = "left out"


class Applied(msgspec.Struct, frozen=True, kw_only=True):
    """One artefact's fate."""

    source: str
    """Its URN in the pull."""
    action: Action
    urn: str | None = None
    """Its URN as migrated, when migrated."""
    held: str | None = None
    """The URN the target registry is expected to hold it under, when not `urn`: FMR upper-cases an id."""
    because: tuple[str, ...] = ()


class ApplyReport(msgspec.Struct, frozen=True, kw_only=True):
    """What applying one source's answers did."""

    run: str
    source: str
    sdmxlib: str
    target: str
    """What it migrated to, as `config.Target.label` gives it."""
    applied: tuple[Applied, ...]
    added: tuple[str, ...]
    """What sdmxlib added that the source did not hold: agency schemes, hierarchy associations."""


@frozen
class Migration:
    """A source's migrated structures, what became of each artefact, and what the load should expect.

    Or several sources' as one load (`together`): then `report` names them all, and `origins` says which
    sources each artefact came from.
    """

    report: ApplyReport
    message: sl.StructureMessage
    """The migrated structures."""
    left_out: tuple[sl.MaintainableArtefact, ...]
    """What was left out, as pulled."""
    applied: sl.migration.Applied | sl.migration.Combined
    """sdmxlib's result, which predicts a load: `expected`, and `expected_for` an action and what a registry holds."""
    target: sl.migration.Target
    """sdmxlib's target the plan was made for: the format to write, and the deviations it allows."""
    origins: Mapping[str, tuple[str, ...]] = field(factory=dict)
    """For a load of several sources, the sources each artefact of `message` came from, by its URN; empty for one."""

    @property
    def expected(self) -> Mapping[str, sl.migration.Expected]:
        """What the target registry is expected to do with each migrated artefact when it replaces what it holds.

        Returns:
            Each prediction, by the artefact's migrated URN (sdmxlib's).
        """
        return self.applied.expected


class ApplyError(Exception):
    """The answers cannot be applied: `problems` names each."""

    def __init__(self, problems: Sequence[str]) -> None:
        """Hold every problem, not only the first.

        Args:
            problems: One line each.
        """
        self.problems = tuple(problems)
        super().__init__("; ".join(self.problems))


def _unanswered(scoped: Assessment, answers: Answers) -> list[str]:
    policies = {policy.key: policy for policy in scoped.policies}
    problems: dict[str, str] = {}
    for question in scoped.questions:
        if answers.choice(question) is not None:
            continue
        followed = None if question.policy is None else answers.policies.get(question.policy)
        if question.policy is not None and (followed is None or followed.option is None):
            count = policies[question.policy].applies_to
            problems[question.policy] = f"Policies: {question.policy} is not answered ({count} questions follow it)"
        else:
            problems[question.key] = f"Decisions: {question.key} is not answered"
    return list(problems.values())


def _left_out(scoped: Assessment, answers: Answers) -> dict[str, str]:
    reasons: dict[str, str] = {}
    for change in scoped.changes:
        if change.key in answers.held_back:
            reasons[str(change.urn)] = f"{change.rule} held back in the workbook"
    for other in scoped.others:
        # An unnamed agency's finding is on the scheme, which stays; `unnamed` leaves out what it maintains.
        if other.status is Status.BLOCKED and other.urn is not None and other.rule not in {READ_REFUSED.id, _UNNAMED}:
            reasons[str(other.urn)] = f"blocked by {other.rule}: {other.detail}"
    return reasons


def _sdmxlib_key(question: Question) -> str:
    return question.key.split(":", 1)[1]


def _chosen(scoped: Assessment, answers: Answers) -> tuple[dict[str, str], dict[str, str]]:
    # The policy per rule, and the rows answered on their own.
    policy = {
        p.rule: chosen.option
        for p in scoped.policies
        if (chosen := answers.policies.get(p.key)) is not None and chosen.option is not None
    }
    own = {
        _sdmxlib_key(q): chosen.option
        for q in scoped.questions
        if (chosen := answers.questions.get(q.key)) is not None and chosen.option is not None
    }
    return policy, own


def _who(answer: Answer | None) -> str:
    if answer is None:
        return ""
    where = ", in the catalogue" if answer.catalogue else ""
    return where if answer.decided_by == "" else f"{where}, {answer.decided_by}"


def _planned(
    subject: Subject, scoped: Assessment, answers: Answers, *, unnamed: Literal["block", "omit"]
) -> tuple[sl.migration.Plan, dict[str, str]]:
    # The plan made again with the answers, and the rows answered on their own that it still asks.
    problems = _unanswered(scoped, answers)
    if unnamed == "block":
        problems.extend(
            f"Other: {o.key}: name it in agencies.toml: {o.detail}" for o in scoped.others if o.rule == _UNNAMED
        )
    if len(problems) > 0:
        raise ApplyError(problems)
    reasons = _left_out(scoped, answers)
    policy, own = _chosen(scoped, answers)
    planned = plan(subject, policy=policy, left=left_out(reasons), unnamed=unnamed)
    asked = {question.key for question in planned.questions}
    return planned, {key: option for key, option in own.items() if key in asked}


def _because(
    fate: sl.migration.Fate,
    planned: sl.migration.Plan,
    choices: Mapping[str, str],
    scoped: Assessment,
    answers: Answers,
) -> tuple[str, ...]:
    # Each reason for a fate, in the workbook's terms: the rule that left it out or added it,
    # each change's rule and reason, and each answer with how it was given and by whom.
    reasons = {f"{c.rule}@{c.urn}": f"{c.rule}: {c.reason}" for c in planned.changes}
    questions = {q.key: q for q in planned.questions}
    rows = {_sdmxlib_key(q): q for q in scoped.questions}
    because: dict[str, None] = {}
    if fate.rule is not None and fate.reason is not None:
        because[f"{fate.rule}: {fate.reason}"] = None
    for key in fate.changes:
        because[reasons.get(key, key)] = None
    for key, option in fate.answers.items():
        row = rows.get(key)
        how = "answered" if key in choices else "by policy"
        # Who gave it: the row's own answer, or the policy's it followed.
        followed = None if row is None or row.policy is None else answers.policies.get(row.policy)
        given = None if row is None else answers.questions.get(row.key) if key in choices else followed
        rule_id = questions[key].rule if key in questions else key
        because[f"{rule_id}: {option} ({how}{_who(given)})"] = None
    return tuple(because)


def _applied(
    holdings: Holdings,
    result: sl.migration.Applied,
    because: Mapping[str, tuple[str, ...]],
) -> tuple[list[Applied], list[sl.MaintainableArtefact], list[str]]:
    # Each source artefact's fate as the report records it, what was left out, and what sdmxlib added.
    applied: list[Applied] = []
    left: list[sl.MaintainableArtefact] = []
    for artefact in holdings.artefacts:
        urn = str(artefact.urn)
        fate = result.fates[urn]
        if fate.kind == "omitted":
            applied.append(Applied(source=urn, action=Action.LEFT_OUT, because=because[urn]))
            left.append(artefact)
        else:
            expected = None if fate.new_urn is None else result.expected.get(fate.new_urn)
            held = None if expected is None or expected.held == fate.new_urn else expected.held
            applied.append(
                Applied(source=urn, action=Action.MIGRATED, urn=fate.new_urn, held=held, because=because[urn])
            )
    added = [fate.urn for fate in result.fates.values() if fate.kind == "added"]
    return applied, left, added


def migrate(
    subject: Subject,
    assessment: Assessment,
    answers: Answers,
    *,
    sdmxlib: str,
    omit_unnamed: bool = False,
) -> Migration:
    """Apply one source's answers with sdmxlib.

    Args:
        subject: The source, the holdings the assessment was made from, and the agency names.
        assessment: The run the answers were given against.
        answers: The source's answers.
        sdmxlib: sdmxlib's version, for the report.
        omit_unnamed: Leave out what an agency with no name maintains, as a
            test load does; otherwise an unnamed agency stops the apply.

    Returns:
        The migration.

    Raises:
        ApplyError: Naming every question left open and every agency to name,
            or why sdmxlib refused the result.
    """
    scoped = assessment.source(answers.source)
    planned, choices = _planned(subject, scoped, answers, unnamed="omit" if omit_unnamed else "block")
    try:
        result = planned.apply(choices)
    except (ValueError, sl.ValidationError) as err:
        raise ApplyError([f"sdmxlib refused the result: {err}"]) from err
    because = {urn: _because(fate, planned, choices, scoped, answers) for urn, fate in result.fates.items()}
    applied, left, added = _applied(subject.holdings, result, because)
    report = ApplyReport(
        run=answers.run,
        source=answers.source,
        sdmxlib=sdmxlib,
        target=subject.target.label,
        applied=tuple(applied),
        added=tuple(added),
    )
    return Migration(report=report, message=result.message, left_out=tuple(left), applied=result, target=planned.target)


#: How `together` joins the sources of a combined load, in its report.
JOINED = "+"


def together(migrations: Sequence[Migration]) -> Migration:
    """Several sources' migrations as one load (`sl.migration.combine`), for one registry.

    FMR refuses a stable version lower than the highest it holds in the
    same major, so sources holding one artefact at different versions can
    each block the other's lower version, deployed one after the other. One
    load sends the versions of an artefact in ascending order, whichever
    source holds them. Each source keeps its own answers; only the load is
    shared.

    Args:
        migrations: One per source, each from `migrate`; one is returned as it is.

    Returns:
        The load: its report names every source (`JOINED`), and `origins` the sources of each artefact.

    Raises:
        ConflictError: If two sources hold one URN with different content: nothing chooses between them.
        ValueError: If one of *migrations* is already a load of several.
    """
    if len(migrations) == 1:
        return migrations[0]
    applied = [migration.applied for migration in migrations if isinstance(migration.applied, sl.migration.Applied)]
    if len(applied) < len(migrations):
        msg = "together takes each source's own migration, not a load already made of several"
        raise ValueError(msg)
    names = tuple(migration.report.source for migration in migrations)
    try:
        combined = sl.migration.combine(*applied)
    except ValueError as err:
        # sdmxlib numbers the sources in the order given; a person reads them by name.
        named = re.sub(r"sources (\d+) and (\d+)", lambda m: f"{names[int(m[1])]} and {names[int(m[2])]}", str(err))
        raise ConflictError(named) from err
    first = migrations[0].report
    report = ApplyReport(
        run=JOINED.join(migration.report.run for migration in migrations),
        source=JOINED.join(names),
        sdmxlib=first.sdmxlib,
        target=first.target,
        applied=tuple(a for migration in migrations for a in migration.report.applied),
        added=tuple(dict.fromkeys(urn for migration in migrations for urn in migration.report.added)),
    )
    return Migration(
        report=report,
        message=combined.message,
        left_out=tuple(a for migration in migrations for a in migration.left_out),
        applied=combined,
        target=combined.target,
        origins={urn: tuple(names[i] for i in indexes) for urn, indexes in combined.origins.items()},
    )


def recommended(assessment: Assessment, source: str, *, keep: bool = False) -> Answers:
    """Answers at sdmxlib's recommendations, for loading a source without a workbook.

    Each policy takes its rule's common recommendation; a question with none
    of its own takes `keep` where offered (so FMR's refusal is tested), else
    its first option.

    Args:
        assessment: The run.
        source: One of its sources.
        keep: Answer `keep` to every FMR rule that offers it, to test that FMR
            refuses what sdmxlib says it will.

    Returns:
        The answers.
    """
    scoped = assessment.source(source)
    policies: dict[str, Answer] = {}
    for policy in scoped.policies:
        ids = [option.id for option in policy.options]
        if keep and policy.rule.startswith("fmr.") and _KEEP in ids:
            policies[policy.key] = Answer(_KEEP, decided_by="--keep")
        elif policy.recommended is not None:
            policies[policy.key] = Answer(policy.recommended, decided_by="sdmxlib")
    questions: dict[str, Answer] = {}
    for question in scoped.questions:
        followed = None if question.policy is None else policies.get(question.policy)
        ids = [option.id for option in question.options]
        if followed is not None and followed.option in ids:
            continue
        fallback = _KEEP if _KEEP in ids else ids[0]
        option = fallback if question.recommended is None else question.recommended
        questions[question.key] = Answer(option, decided_by="sdmxlib")
    return Answers(assessment.run.id, source, policies, questions, frozenset())


def _file(urn: sl.SdmxUrn[object]) -> str:
    return f"{urn.artefact_class}/{urn.agency}~{urn.id}~{urn.version}.xml"


def write_migration(migration: Migration, directory: Path) -> None:
    """Write a migration: one SDMX-ML file per artefact, the archive, and `apply.json`.

    Each artefact is written alone, in the target's SDMX-ML version, as
    `Plan.apply` checked them together: with the target's deviations allowed.

    Args:
        migration: What `migrate` made.
        directory: Where to write it; created if missing.
    """
    target = migration.target
    for artefact in migration.message.all_artefacts():
        path = directory / "structures" / _file(artefact.urn)
        path.parent.mkdir(parents=True, exist_ok=True)
        message = sl.StructureMessage.containing(artefact)
        _ = path.write_bytes(sl.to_xml(message, version=target.version, validate=False, allow=target.allow))
    for artefact in migration.left_out:
        path = directory / "archive" / _file(artefact.urn)
        path.parent.mkdir(parents=True, exist_ok=True)
        message = sl.StructureMessage.containing(artefact)
        _ = path.write_bytes(sl.to_xml(message, version="2.1", validate=False))
    directory.mkdir(parents=True, exist_ok=True)
    _ = (directory / "apply.json").write_bytes(msgspec.json.format(msgspec.json.encode(migration.report)))


def report_lines(report: ApplyReport) -> Iterator[str]:
    """A readable summary of an apply.

    Args:
        report: What applying did.

    Yields:
        One line each.
    """
    actions = Counter(a.action for a in report.applied)
    yield f"{report.source} for {report.target}: " + ", ".join(f"{actions[a]} {a}" for a in Action if actions[a] > 0)
    if len(report.added) > 0:
        yield f"  added by sdmxlib: {len(report.added)}"
    left = Counter(why.split(":", 1)[0] for a in report.applied if a.action is Action.LEFT_OUT for why in a.because[:1])
    for rule_id, count in left.most_common():
        yield f"  left out by {rule_id}: {count}"
