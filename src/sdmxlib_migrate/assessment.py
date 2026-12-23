"""The assessment: what moving to SDMX 3.0 and FMR does to each artefact.

Every finding is one of three kinds, which is what the workbook is organised by:

- **automatic** — a `Change` sdmxlib makes with no input (a version becomes
  `X.Y.0`). A person may hold one back, and nothing else.
- **decision** — a `Question` a person answers, per artefact, or once for a
  family of them through a `Policy`.
- **other** — an `Other` item: what cannot move, or what we only report (an
  FMR refusal, an sdmxlib gap with its issue).

The shapes are `sl.migration`'s (`Change`, `Question`, `Blocked`), keyed per
source for the workbook, with the policies a workbook answers per rule.

Every class is frozen and checks itself as it is built: an `Assessment` that
exists has unique keys, known rules and answerable questions. Code past this
module does not re-check.
"""

from collections import Counter
from collections.abc import Iterable
from datetime import datetime
from enum import StrEnum

from attrs import Attribute, evolve, field, frozen
from sdmxlib import SdmxUrn

#: The label a question shows for "use the policy's answer".
FOLLOW_POLICY = "Follow policy"


class Kind(StrEnum):
    """Which sheet a rule's findings land on."""

    AUTOMATIC = "automatic"
    DECISION = "decision"
    OTHER = "other"


class Status(StrEnum):
    """Why an `Other` item is not a change or a question."""

    BLOCKED = "blocked"
    """Cannot move until something outside us changes."""
    REFUSED = "refused"
    """FMR refused it on load."""
    INFO = "info"
    """Reported only; nothing to do."""


def _distinct(name: str, keys: Iterable[str]) -> None:
    repeated = sorted(key for key, count in Counter(keys).items() if count > 1)
    if len(repeated) > 0:
        msg = f"{name} repeat: {', '.join(repeated)}"
        raise ValueError(msg)


def _plain_label(_instance: object, attribute: Attribute[str], value: str) -> None:
    # Excel's inline dropdown list is comma-separated, with no escape.
    if value == "" or "," in value or value == FOLLOW_POLICY:
        msg = f"{attribute.name} {value!r} must be non-empty, without a comma, and not {FOLLOW_POLICY!r}"
        raise ValueError(msg)


@frozen
class Rule:
    """One thing the assessment checks, and what drives it.

    A rule's findings can be of more than one kind: sdmxlib's `fmr.version-increment`
    asks a question, or blocks when no answer would do.
    """

    id: str
    title: str
    explanation: str
    driven_by: str
    """Where the rule lives: an sdmxlib API (`sl.unrepresentable`), or this project."""
    issue: str | None = None
    """The issue tracking it, when sdmxlib or FMR has to change."""


@frozen
class Option:
    """One answer a question can take."""

    id: str
    label: str = field(validator=_plain_label)
    """What the dropdown shows; unique within its question."""
    consequence: str
    """What choosing it does."""


def _options(_instance: object, _attribute: Attribute[tuple[Option, ...]], value: tuple[Option, ...]) -> None:
    if len(value) == 0:
        msg = "a question needs at least one option"
        raise ValueError(msg)
    _distinct("option ids", (option.id for option in value))
    _distinct("option labels", (option.label for option in value))


def _recommended_is_an_option[Q: (Question, Policy)](instance: Q) -> None:
    if instance.recommended is not None and instance.recommended not in {option.id for option in instance.options}:
        msg = f"{instance.key}: recommended {instance.recommended!r} is not one of its options"
        raise ValueError(msg)


@frozen
class Policy:
    """A question answered once for every artefact its rule finds in one source."""

    key: str
    source: str
    rule: str
    text: str
    options: tuple[Option, ...] = field(validator=_options)
    recommended: str | None
    applies_to: int
    """How many artefacts follow it unless answered one by one."""

    def __attrs_post_init__(self) -> None:
        """Refuse a recommendation that is not an option."""
        _recommended_is_an_option(self)


@frozen
class Change:
    """A change sdmxlib makes with no input."""

    key: str
    source: str
    urn: SdmxUrn[object]
    rule: str
    field: str
    before: str
    after: str
    reason: str = ""
    """Why, as sdmxlib says it."""


@frozen
class Question:
    """A choice a person makes about one artefact."""

    key: str
    source: str
    urn: SdmxUrn[object]
    rule: str
    text: str
    options: tuple[Option, ...] = field(validator=_options)
    recommended: str | None
    context: str = ""
    """What a person needs to see to answer (counts, the values involved)."""
    policy: str | None = None
    """The policy it follows unless answered itself."""

    def __attrs_post_init__(self) -> None:
        """Refuse a recommendation that is not an option."""
        _recommended_is_an_option(self)


@frozen
class Other:
    """What is neither a change nor a question."""

    key: str
    source: str
    urn: SdmxUrn[object] | None
    rule: str
    status: Status
    detail: str
    issue: str | None = None


@frozen
class Run:
    """Which run produced an assessment, so a workbook is answered against the right one."""

    id: str
    created: datetime
    sdmxlib: str
    target: str
    """What it migrates to, as `config.Target.label` gives it: `fmr-12.5.0`."""
    sources: tuple[str, ...]


@frozen
class Assessment:
    """Everything one run found."""

    run: Run
    rules: tuple[Rule, ...]
    policies: tuple[Policy, ...] = ()
    changes: tuple[Change, ...] = ()
    questions: tuple[Question, ...] = ()
    others: tuple[Other, ...] = ()

    def __attrs_post_init__(self) -> None:
        """Refuse repeated keys, unknown rules and policies, and findings of another source.

        Raises:
            ValueError: Naming every inconsistency of the first kind found.
        """
        _distinct("rule ids", (rule.id for rule in self.rules))
        findings = (*self.policies, *self.changes, *self.questions, *self.others)
        _distinct("finding keys", (finding.key for finding in findings))
        known = {rule.id for rule in self.rules}
        wrong = [f"{finding.key} ({finding.rule})" for finding in findings if finding.rule not in known]
        if len(wrong) > 0:
            msg = f"findings with an unknown rule: {', '.join(wrong)}"
            raise ValueError(msg)
        sources = set(self.run.sources)
        strays = [finding.key for finding in findings if finding.source not in sources]
        if len(strays) > 0:
            msg = f"findings in a source the run did not read: {', '.join(strays)}"
            raise ValueError(msg)
        policies = {(policy.source, policy.key) for policy in self.policies}
        orphans = [q.key for q in self.questions if q.policy is not None and (q.source, q.policy) not in policies]
        if len(orphans) > 0:
            msg = f"questions following an unknown policy, or one of another source: {', '.join(orphans)}"
            raise ValueError(msg)

    def source(self, source: str) -> Assessment:
        """What the run found in one source, as an assessment of its own.

        Each source's workbook is written from this, and answered by the
        people who own that source.

        Args:
            source: One of `run.sources`.

        Returns:
            The source's findings, under the same run, and only the rules they use.

        Raises:
            KeyError: When the run did not read that source.
        """
        if source not in self.run.sources:
            raise KeyError(source)
        policies = tuple(p for p in self.policies if p.source == source)
        changes = tuple(c for c in self.changes if c.source == source)
        questions = tuple(q for q in self.questions if q.source == source)
        others = tuple(o for o in self.others if o.source == source)
        used = {finding.rule for finding in (*policies, *changes, *questions, *others)}
        return Assessment(
            run=evolve(self.run, sources=(source,)),
            rules=tuple(rule for rule in self.rules if rule.id in used),
            policies=policies,
            changes=changes,
            questions=questions,
            others=others,
        )
