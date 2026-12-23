"""The catalogue: every source read together, for what they share.

Each source is its own run, with its own workbook and answers. But sources
share artefacts (a design space and its release space, a shared space that
others reference), and an artefact answered differently in two sources
gets two identities in the target. This reports, across the sources:

- **shared questions**: a question asked in more than one source, with what
  each answers, and whether they disagree. The catalogue answers
  (`answers-catalogue.toml`, `answers.inherit`) answer one once for all;
- **conflicts**: one URN held by more than one source with different
  content (design and release drifting apart), with `sl.diff`'s paths. It
  is *blocking* where two of its sources are deployed to one registry,
  which can hold one of them; elsewhere it is drift. Nothing chooses
  between them: a blocking conflict is an error (`ConflictError`) until a
  person makes the sources agree;
- **stale** catalogue entries, which no source asks any more.

`catalogue_text` writes the catalogue answers back, with each shared
question not yet answered there commented out, showing each source's answer.
"""

from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime

import msgspec
import sdmxlib as sl
from attrs import frozen

from sdmxlib_migrate.answers import FOLLOW, FORMAT, Answer, Answers, Catalogue, tail
from sdmxlib_migrate.assessment import Assessment, Policy
from sdmxlib_migrate.config import Fmr
from sdmxlib_migrate.holdings import Holdings

#: How many of a conflict's differing paths the report shows.
_PATHS = 5
#: Asked in this many sources or more, a question is shared.
_SHARED = 2


class Shared(msgspec.Struct, frozen=True, kw_only=True):
    """A question asked in more than one source."""

    key: str
    """Its catalogue key (`answers.tail`)."""
    rule: str
    urn: str
    text: str
    options: tuple[str, ...]
    """The option ids every source asking it offers."""
    answers: dict[str, str | None]
    """Each source's answer (its own or inherited), None while open."""
    catalogue: str | None = None
    """The catalogue's answer, if it gives one."""

    @property
    def disagree(self) -> bool:
        """Whether two sources give different answers."""
        return len({a for a in self.answers.values() if a is not None}) > 1


class ConflictError(Exception):
    """Sources a registry receives hold one artefact differently, or the registry holds it otherwise.

    Which one is right is a person's call: nothing here chooses.
    """


class Conflict(msgspec.Struct, frozen=True, kw_only=True):
    """One URN that more than one source holds, with different content."""

    urn: str
    sources: tuple[str, ...]
    differ: dict[str, tuple[str, ...]]
    """Each source that differs from the first, with the paths (`sl.diff(..., ids=True)`), the first few."""
    registries: tuple[str, ...]
    """The registries receiving two of its sources that hold it differently: where it blocks."""


class CatalogueReport(msgspec.Struct, frozen=True, kw_only=True):
    """What the sources share."""

    created: datetime
    sources: tuple[str, ...]
    shared: tuple[Shared, ...]
    conflicts: tuple[Conflict, ...]
    stale: tuple[str, ...]
    """Catalogue keys no source asks any more."""


@frozen
class Member:
    """One source of the catalogue, read: its holdings, its run, and its answers (with what it inherits)."""

    holdings: Holdings
    assessment: Assessment
    answers: Answers

    @property
    def source(self) -> str:
        """Its id."""
        return self.holdings.source


def _shared(members: Sequence[Member], catalogue: Catalogue) -> list[Shared]:
    asked: dict[str, list[tuple[Member, str]]] = {}
    for member in members:
        for question in member.assessment.source(member.source).questions:
            asked.setdefault(tail(question.key, member.source), []).append((member, question.key))
    shared: list[Shared] = []
    for key, by_source in asked.items():
        if len(by_source) < _SHARED:
            continue
        questions = [next(q for q in m.assessment.questions if q.key == k) for m, k in by_source]
        first = questions[0]
        offered = [o.id for o in first.options if all(o.id in {p.id for p in q.options} for q in questions)]
        given = catalogue.questions.get(key)
        shared.append(
            Shared(
                key=key,
                rule=first.rule,
                urn=str(first.urn),
                text=first.text,
                options=tuple(offered),
                answers={m.source: m.answers.choice(q) for (m, _), q in zip(by_source, questions, strict=True)},
                catalogue=None if given is None else given.option,
            )
        )
    return shared


def _conflicts(members: Sequence[Member], registries: Mapping[str, Fmr]) -> list[Conflict]:
    held: dict[str, dict[str, sl.MaintainableArtefact]] = {}
    for member in members:
        for artefact in member.holdings.message.all_artefacts():
            held.setdefault(str(artefact.urn), {})[member.source] = artefact
    conflicts: list[Conflict] = []
    for urn, by_source in sorted(held.items()):
        if len(by_source) < _SHARED:
            continue
        (_, artefact), *rest = by_source.items()
        differ = {
            source: tuple(diff)[:_PATHS]
            for source, other in rest
            if len(diff := sl.diff(artefact, other, ids=True)) > 0
        }
        if len(differ) == 0:
            continue
        blocking = tuple(name for name, fmr in sorted(registries.items()) if _disagree_in(fmr, by_source))
        conflicts.append(Conflict(urn=urn, sources=tuple(by_source), differ=differ, registries=blocking))
    return conflicts


def _disagree_in(fmr: Fmr, by_source: Mapping[str, sl.MaintainableArtefact]) -> bool:
    # Whether the sources a registry receives hold this artefact differently: it can hold one of them.
    received = [artefact for source, artefact in by_source.items() if fmr.receives(source)]
    if len(received) < _SHARED:
        return False
    first, *rest = received
    return any(len(sl.diff(first, other)) > 0 for other in rest)


def _stale(members: Sequence[Member], catalogue: Catalogue) -> list[str]:
    asked = {
        tail(finding.key, member.source)
        for member in members
        for finding in (*member.assessment.source(member.source).policies, *member.assessment.questions)
    }
    keys = [*catalogue.policies, *catalogue.questions]
    return sorted(key for key in keys if key not in asked)


def catalogue_report(
    members: Sequence[Member], catalogue: Catalogue, registries: Mapping[str, Fmr], created: datetime
) -> CatalogueReport:
    """What the sources share: shared questions, conflicts, and stale catalogue entries.

    Args:
        members: Each source, read.
        catalogue: The catalogue answers.
        registries: The registries deployed to, by name, for where a conflict blocks.
        created: When.

    Returns:
        The report.
    """
    return CatalogueReport(
        created=created,
        sources=tuple(m.source for m in members),
        shared=tuple(_shared(members, catalogue)),
        conflicts=tuple(_conflicts(members, registries)),
        stale=tuple(_stale(members, catalogue)),
    )


def blocking(report: CatalogueReport) -> ConflictError | None:
    """The error to end with when a conflict blocks a registry, naming each.

    Args:
        report: The catalogue.

    Returns:
        The error, or None when no conflict blocks.
    """
    found = [c for c in report.conflicts if len(c.registries) > 0]
    if len(found) == 0:
        return None
    named = "; ".join(f"{c.urn.split('=', 1)[1]} ({', '.join(c.sources)} to {', '.join(c.registries)})" for c in found)
    msg = (
        f"{len(found)} artefacts are held differently by sources one registry receives, and nothing chooses "
        f"between them: make the sources agree, or stop sending both to one registry ({named[:2000]})"
    )
    return ConflictError(msg)


def report_lines(report: CatalogueReport) -> Iterator[str]:
    """A readable summary.

    Args:
        report: The report.

    Yields:
        One line each.
    """
    disagree = [s for s in report.shared if s.disagree]
    answered = sum(1 for s in report.shared if s.catalogue is not None)
    yield (
        f"{len(report.sources)} sources: {len(report.shared)} questions asked in more than one "
        f"({answered} answered in the catalogue, {len(disagree)} answered differently)"
    )
    for s in disagree[:_PATHS]:
        given = ", ".join(f"{source} {answer}" for source, answer in s.answers.items() if answer is not None)
        yield f"  differently: {s.key}: {given}"
    blocking = [c for c in report.conflicts if len(c.registries) > 0]
    yield f"{len(report.conflicts)} artefacts held differently by more than one source; {len(blocking)} where they meet"
    for c in blocking[:_PATHS]:
        yield f"  blocks {', '.join(c.registries)}: {c.urn.split('=', 1)[1]}: {', '.join(c.sources)}"
    if len(report.stale) > 0:
        yield f"{len(report.stale)} catalogue entries no source asks: {', '.join(report.stale[:_PATHS])}"


def _string(text: str) -> str:
    return msgspec.json.encode(text).decode()


def _row(table: str, key: str, answer: Answer | None) -> Iterator[str]:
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


def catalogue_text(report: CatalogueReport, members: Sequence[Member], catalogue: Catalogue) -> str:
    """The catalogue answers, with what they could answer commented out beside them.

    Every rule with a policy in some source, and every shared question, is
    written: answered as the catalogue answers it, else commented out with
    each source's answer.

    Args:
        report: The catalogue's report.
        members: Each source, read.
        catalogue: The catalogue answers now.

    Returns:
        The text of `answers-catalogue.toml`.
    """
    lines = [
        "# Answers given once for every source. A source inherits each entry it does not answer",
        "# itself. Keys are a source's, less the `<source>:` before them. An entry commented out is",
        "# unanswered: uncomment it and give its choice.",
        f"# Sources: {', '.join(report.sources)}.",
        f"format = {_string(FORMAT)}",
        "held_back = [",
        *(f"  {_string(key)}," for key in sorted(catalogue.held_back)),
        "]",
    ]
    policies: dict[str, list[tuple[str, Policy]]] = {}
    for member in members:
        for policy in member.assessment.source(member.source).policies:
            policies.setdefault(tail(policy.key, member.source), []).append((member.source, policy))
    for key, by_source in sorted(policies.items()):
        _, first = by_source[0]
        ids = sorted({o.id for _, p in by_source for o in p.options})
        lines.extend(["", f"# {first.rule}, in {', '.join(s for s, _ in by_source)}: one of {', '.join(ids)}"])
        lines.extend(_row("policies", key, catalogue.policies.get(key)))
    for shared in report.shared:
        given = "; ".join(f"{s}: {'open' if a is None else a}" for s, a in shared.answers.items())
        lines.extend([
            "",
            f"# {shared.rule}: {shared.urn}",
            f"# {' '.join(shared.text.split())}",
            f"# one of {', '.join(shared.options)}; now {given}",
        ])
        lines.extend(_row("questions", shared.key, catalogue.questions.get(shared.key)))
    return "\n".join(lines) + "\n"
