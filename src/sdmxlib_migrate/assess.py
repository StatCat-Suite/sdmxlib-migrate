"""Plan each source's latest pull with sdmxlib, laid out as one `Assessment`.

`sl.migration.plan` makes every judgement. Its changes are the workbook's
automatic sheet, its questions the decisions (with one policy per rule that
asks), and what it blocks goes on the other sheet with what this project
adds there: failed pulls, read refusals, and, where the source's profile
asks (`profiles`), the annotations in use.

The run's id names exactly what it was computed from (each source's pull,
sdmxlib's version, the target, and the pull of the registry it was assessed
against, when there is one), so assessing the same pulls with the same
sdmxlib for the same target gives the same run, and a workbook answered
against it stays valid. Anything new is a new run, and answers come across
with `--from`.

Assessed against a registry (`Against`), the plan is given what that
registry holds (`sl.migration.plan(held=)`), so sdmxlib's version rules
judge against it: `fmr.held-version` asks whether to send a version the
registry does not hold of an artefact it holds at a stable version.
"""

import importlib.metadata
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from typing import Literal

import msgspec
import sdmxlib as sl
from attrs import frozen

from sdmxlib_migrate.assessment import Assessment, Change, Kind, Option, Other, Policy, Question, Run, Status
from sdmxlib_migrate.config import FmrTarget, Source, Target
from sdmxlib_migrate.holdings import Holdings
from sdmxlib_migrate.profiles import conventions
from sdmxlib_migrate.rules import (
    ANNOTATION,
    ISSUE_MIGRATION,
    PULL_FAILED,
    READ_REFUSED,
    annotation_uses,
    catalogue,
    rule,
    target,
)

type Finding = Policy | Change | Question | Other


def sdmxlib_version() -> str:
    """The installed sdmxlib's version, which is part of every run's id.

    Returns:
        The version string.
    """
    return importlib.metadata.version("sdmxlib")


#: What a source migrates to when the sources file names no target.
DEFAULT_TARGET: Target = FmrTarget()


@frozen
class Against:
    """The registry a run is assessed against, and what it held when pulled (`pull.pull_registry`)."""

    name: str
    """Its name in the sources file, or `local`."""
    holdings: Holdings
    """Everything it held, read through sdmxlib."""

    @property
    def held(self) -> tuple[sl.MaintainableArtefact | str, ...]:
        """What it held, as `sl.migration.plan(held=)` takes it.

        Returns:
            Each artefact as the registry served it, and the URN of each one
            sdmxlib's reader refused: held all the same.
        """
        message = self.holdings.message
        return (*message.all_artefacts(), *(refusal.urn for refusal in message.refused))


_AGAINST = "against-"


def run_id(holdings: Sequence[Holdings], sdmxlib: str, target: Target, against: Against | None = None) -> str:
    """The id of a run over these pulls with this sdmxlib, for this target.

    Args:
        holdings: Each source's holdings.
        sdmxlib: sdmxlib's version.
        target: What the run migrates to.
        against: The registry it is assessed against, when there is one.

    Returns:
        `source@pull+source@pull~sdmxlib-X.Y.Z~fmr-12.5.0`, with
        `~against-<registry>@<pull>` after it when assessed against one.
    """
    pulls = "+".join(f"{h.source}@{h.pull.id}" for h in holdings)
    held = "" if against is None else f"~{_AGAINST}{against.name}@{against.holdings.pull.id}"
    return f"{pulls}~sdmxlib-{sdmxlib}~{target.label}{held}"


class RunIdError(ValueError):
    """A run id that `run_id` did not write."""


@frozen
class RunKey:
    """What a run id names (`parse_run_id`)."""

    pulls: tuple[tuple[str, str], ...]
    """Each `(source, pull)`, in the run's order."""
    sdmxlib: str
    """sdmxlib's version."""
    target: str
    """The target's label (`config.FmrTarget.label`)."""
    against: tuple[str, str] | None = None
    """The `(registry, pull)` it was assessed against, when there is one."""


def parse_run_id(run: str) -> RunKey:
    """The pulls, sdmxlib version, target and registry pull a run was computed from.

    Args:
        run: A run id, `source@pull+source@pull~sdmxlib-X.Y.Z~fmr-12.5.0`,
            with `~against-<registry>@<pull>` after it when assessed against one.

    Returns:
        What it names.

    Raises:
        RunIdError: When the id is not one `run_id` writes.
    """
    pulls, _, rest = run.partition("~sdmxlib-")
    version, _, rest = rest.partition("~")
    target, tilde, held = rest.partition("~")
    pairs = [_pair(part) for part in pulls.split("+")]
    against = None if tilde == "" else _pair(held.removeprefix(_AGAINST)) if held.startswith(_AGAINST) else ("", "")
    if version == "" or target == "" or ("", "") in {*pairs, against}:
        msg = f"{run!r} is not a run id"
        raise RunIdError(msg)
    return RunKey(tuple(pairs), version, target, against)


def _pair(part: str) -> tuple[str, str]:
    # `name@pull` as its two parts; two empty ones when it is not that.
    name, at, pull = part.partition("@")
    return ("", "") if at == "" or name == "" or pull == "" else (name, pull)


@frozen
class Subject:
    """What one source's plan is made from."""

    source: Source
    holdings: Holdings
    agency_names: Mapping[str, Mapping[str, str]]
    """Names for the sub-agencies and schemes the plan declares (agencies.toml)."""
    target: Target = DEFAULT_TARGET
    """What it migrates to (sources.toml)."""
    against: Against | None = None
    """The registry it is assessed against, and what that held; None plans against a registry holding nothing."""


def plan(
    subject: Subject,
    *,
    policy: Mapping[str, str] | None = None,
    left: Sequence[sl.migration.Rule] = (),
    unnamed: Literal["block", "omit"] = "block",
) -> sl.migration.Plan:
    """The plan sdmxlib makes for moving one source to its target.

    Args:
        subject: The source, its holdings, the agency names and the target.
        policy: Rule to option id, answering every question of that rule.
        left: Rules leaving more out, from the workbook.
        unnamed: `"omit"` leaves out what an agency with no name maintains, as
            a test load does; `"block"` blocks it until agencies.toml names it.

    Returns:
        The plan.
    """
    return sl.migration.plan(
        subject.holdings.message,
        target=target(subject.target, subject.source.test_agencies, left=left),
        policy=policy,
        annotation_refs=conventions(subject.source.profile).annotation_refs,
        agency_names=subject.agency_names,
        unnamed=unnamed,
        held=() if subject.against is None else subject.against.held,
    )


def _urn(text: str) -> sl.SdmxUrn[object] | None:
    try:
        return sl.SdmxUrn.parse(text)
    except ValueError:
        return None


class _Keys:
    """Keys for one source's findings: sdmxlib's own where it has one, unique either way."""

    def __init__(self, source: str) -> None:
        self.source = source
        self.seen: Counter[str] = Counter()

    def __call__(self, tail: str) -> str:
        key = f"{self.source}:{tail}"
        self.seen[key] += 1
        count = self.seen[key]
        return key if count == 1 else f"{key}#{count}"


def _policies(
    source: str, questions: Sequence[sl.migration.Question], entries: Mapping[str, sl.migration.RuleEntry]
) -> Iterator[Policy]:
    by_rule: dict[str, list[sl.migration.Question]] = {}
    for question in questions:
        by_rule.setdefault(question.rule, []).append(question)
    for rule_id, asked in by_rule.items():
        options: dict[str, Option] = {}
        for question in asked:
            for option in question.options:
                _ = options.setdefault(option.id, Option(option.id, option.id, option.consequence))
        recommended = {question.recommended for question in asked}
        (common,) = recommended if len(recommended) == 1 else (None,)
        yield Policy(
            key=f"{source}:{rule_id}:policy",
            source=source,
            rule=rule_id,
            text=f"{rule(rule_id, entries).title}: the answer for every artefact below, unless a row answers it.",
            options=tuple(options.values()),
            recommended=common,
            applies_to=len(asked),
        )


def _ours(subject: Subject, key: _Keys) -> Iterator[Other]:
    seen = conventions(subject.source.profile)
    holdings = subject.holdings
    for download in holdings.pull.failed(seen):
        yield Other(
            key(f"{PULL_FAILED.id}@{download.resource}"),
            subject.source.id,
            None,
            PULL_FAILED.id,
            Status.BLOCKED,
            f"{download.resource}: {download.detail}",
        )
    for refusal in holdings.message.refused:
        yield Other(
            key(f"{READ_REFUSED.id}@{refusal.urn}"),
            subject.source.id,
            _urn(refusal.urn),
            READ_REFUSED.id,
            Status.BLOCKED,
            f"{refusal.artefact_class}: {refusal.reason}",
        )
    if not seen.annotation_census:
        return
    for kind, count, first in annotation_uses(holdings.message):
        yield Other(
            key(f"{ANNOTATION.id}@{kind}"),
            subject.source.id,
            None,
            ANNOTATION.id,
            Status.INFO,
            f"{kind}: {count} uses, first on {first.split('=', 1)[-1]}",
        )


def findings(subject: Subject, planned: sl.migration.Plan) -> list[Finding]:
    """One source's plan as the workbook's findings, with ours added.

    Args:
        subject: The source.
        planned: sdmxlib's plan for it.

    Returns:
        The policies, changes, questions and other items.
    """
    source = subject.source.id
    key = _Keys(source)
    found: list[Finding] = list(_policies(source, planned.questions, catalogue(planned)))
    found.extend(
        Change(
            key(f"{change.rule}@{change.urn}" + ("" if change.path == "" else f"#{change.path}")),
            source,
            sl.SdmxUrn.parse(change.urn),
            change.rule,
            change.path,
            "" if change.before is None else change.before,
            "" if change.after is None else change.after,
            change.reason,
        )
        for change in planned.changes
    )
    found.extend(
        Question(
            key(question.key),
            source,
            sl.SdmxUrn.parse(question.urn),
            question.rule,
            question.question,
            tuple(Option(o.id, o.id, o.consequence) for o in question.options),
            question.recommended,
            policy=f"{source}:{question.rule}:policy",
        )
        for question in planned.questions
    )
    found.extend(
        Other(key(f"{b.rule}@{b.urn}"), source, _urn(b.urn), b.rule, Status.BLOCKED, b.reason, ISSUE_MIGRATION)
        for b in planned.blocked
    )
    found.extend(_ours(subject, key))
    return found


def assess(
    subjects: Sequence[Subject],
    *,
    sdmxlib: str | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Assessment:
    """Plan every source with sdmxlib, and lay the plans out as one assessment.

    Args:
        subjects: Each source, in the order the report lists them.
        sdmxlib: sdmxlib's version for the run id; the installed one by default.
        now: The clock, for the run's creation time.

    Returns:
        The assessment.

    Raises:
        ValueError: When the sources migrate to different targets, or are
            assessed against different registry pulls: a run has one of each.
    """
    targets = {subject.target for subject in subjects}
    if len(targets) > 1:
        msg = f"one run has one target; these sources have {len(targets)}"
        raise ValueError(msg)
    (migrates_to,) = targets if len(targets) == 1 else {DEFAULT_TARGET}
    registries = {
        None if subject.against is None else (subject.against.name, subject.against.holdings.pull.id)
        for subject in subjects
    }
    if len(registries) > 1:
        msg = f"one run is assessed against one registry pull; these sources have {len(registries)}"
        raise ValueError(msg)
    against = None if len(subjects) == 0 else subjects[0].against
    version = sdmxlib_version() if sdmxlib is None else sdmxlib
    found: list[Finding] = []
    entries: dict[str, sl.migration.RuleEntry] = {}
    for subject in subjects:
        planned = plan(subject)
        entries.update(catalogue(planned))
        found.extend(findings(subject, planned))
    run = Run(
        id=run_id([subject.holdings for subject in subjects], version, migrates_to, against),
        created=now(),
        sdmxlib=version,
        target=migrates_to.label,
        sources=tuple(subject.source.id for subject in subjects),
    )
    used = dict.fromkeys(f.rule for f in found)
    return Assessment(
        run=run,
        rules=tuple(rule(rule_id, entries) for rule_id in used),
        policies=tuple(f for f in found if isinstance(f, Policy)),
        changes=tuple(f for f in found if isinstance(f, Change)),
        questions=tuple(f for f in found if isinstance(f, Question)),
        others=tuple(f for f in found if isinstance(f, Other)),
    )


class SourceSummary(msgspec.Struct, frozen=True, kw_only=True):
    """One source's counts: per kind of finding, and per rule."""

    source: str
    pull: str
    artefacts: int
    kinds: dict[str, int]
    rules: dict[str, int]


class Summary(msgspec.Struct, frozen=True, kw_only=True):
    """What a run found, in counts; written next to the workbooks as `summary.json`."""

    run: str
    sdmxlib: str
    sources: tuple[SourceSummary, ...]


def summarise(assessment: Assessment, holdings: Sequence[Holdings]) -> Summary:
    """Count what each source's findings are.

    Args:
        assessment: The run.
        holdings: The holdings it was computed from, for artefact counts and pull ids.

    Returns:
        The counts.
    """
    by_source = {h.source: h for h in holdings}
    sources: list[SourceSummary] = []
    for source in assessment.run.sources:
        scoped = assessment.source(source)
        kinds = {
            Kind.DECISION: len(scoped.policies) + len(scoped.questions),
            Kind.AUTOMATIC: len(scoped.changes),
            Kind.OTHER: len(scoped.others),
        }
        rules = Counter(f.rule for f in (*scoped.policies, *scoped.questions, *scoped.changes, *scoped.others))
        sources.append(
            SourceSummary(
                source=source,
                pull=by_source[source].pull.id,
                artefacts=len(by_source[source].artefacts),
                kinds={str(kind): count for kind, count in kinds.items()},
                rules=dict(sorted(rules.items())),
            )
        )
    return Summary(run=assessment.run.id, sdmxlib=assessment.run.sdmxlib, sources=tuple(sources))
