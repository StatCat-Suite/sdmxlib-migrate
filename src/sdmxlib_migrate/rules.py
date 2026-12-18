"""The rules: sdmxlib's migration rules, named for the workbook, and the few that are ours.

Every SDMX judgement is `sl.migration.plan`'s, against the configured target
(`config.Target`: FMR at a release, with its recorded rules, or an SDMX-ML
version alone), with the test agencies left out as a caller rule
(`omit_agencies`). sdmxlib's catalogue (`sl.migration.rules`) gives each of its
rules a title and an explanation for the workbook. This module holds the
rules sdmxlib has no business with: what the pull and the reader could not
do, and, for a profile that asks (`profiles`), the annotations in use. What a
workbook holds back is left out by sdmxlib's `omit`, with what references it.
"""

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence

import sdmxlib as sl

from sdmxlib_migrate import config
from sdmxlib_migrate.assessment import Rule

ISSUE_MIGRATION = "https://github.com/StatCat-Suite/sdmxlib/issues/399"

#: Where each of sdmxlib's rule sources comes from, for the workbook's Rules sheet.
_SOURCES: Mapping[str, str] = {
    "im": "sdmxlib: the SDMX 3.0 information model",
    "format": "sdmxlib: what SDMX-ML 3.0 can carry",
    "registry": "sdmxlib: what the target registry was recorded doing",
    "caller": "this project, through sdmxlib's omit",
}

PULL_FAILED = Rule(
    "pull.failed",
    "Resource not pulled",
    "The source answered a resource with neither a document nor that it holds none, so what it holds is unknown.",
    "this project: the pull",
)
READ_REFUSED = Rule(
    "read.refused",
    "sdmxlib could not read it",
    "sdmxlib's reader declined to build the artefact, so nothing else can be said about it.",
    "sdmxlib: StructureMessage.refused",
)
ANNOTATION = Rule(
    "annotation.dotstat",
    ".Stat annotation",
    "An annotation type in use. .Stat acts on several (ORDER, NOT_DISPLAYED, LAYOUT_*, NonProductionDataflow …); "
    "each has to survive the move to FMR and still mean the same to .Stat.",
    "this project: annotations on sdmxlib's model",
)
OURS: tuple[Rule, ...] = (PULL_FAILED, READ_REFUSED, ANNOTATION)


def catalogue(planned: sl.migration.Plan) -> dict[str, sl.migration.RuleEntry]:
    """The rules sdmxlib's plan can produce for its target, by id, each with a title and explanation.

    Args:
        planned: A plan; its target names the rules it runs, ours (`omit`) among them.

    Returns:
        Each rule the plan can produce, by id.
    """
    return {entry.id: entry for entry in sl.migration.rules(planned.target)}


def rule(rule_id: str, entries: Mapping[str, sl.migration.RuleEntry]) -> Rule:
    """The rule an id names: ours, or sdmxlib's from its catalogue.

    Args:
        rule_id: A rule id from a finding.
        entries: sdmxlib's catalogue (`catalogue`).

    Returns:
        The rule. An id in neither is still reported, under its id.
    """
    for own in OURS:
        if own.id == rule_id:
            return own
    entry = entries.get(rule_id)
    if entry is None:
        return Rule(rule_id, rule_id, "A rule of sdmxlib's migration plan.", _SOURCES["im"])
    driven_by = _SOURCES[entry.source] + ("" if entry.evidence is None else f" ({entry.evidence})")
    return Rule(rule_id, entry.title, entry.explanation, driven_by)


def left_out(reasons: Mapping[str, str]) -> list[sl.migration.Rule]:
    """Rules leaving out the artefacts in `reasons`, with what references them.

    Args:
        reasons: Why each is left out, by URN.

    Returns:
        One `sl.migration.omit` rule per reason, for `target(left=...)`.
    """
    by_reason: dict[str, list[str]] = {}
    for urn, reason in reasons.items():
        by_reason.setdefault(reason, []).append(urn)
    return [sl.migration.omit(*urns, reason=reason) for reason, urns in by_reason.items()]


def target(
    configured: config.Target, agencies: Iterable[str] = (), *, left: Sequence[sl.migration.Rule] = ()
) -> sl.migration.Target:
    """The target a source migrates to, less the agencies left out.

    Args:
        configured: The sources file's target.
        agencies: The agencies whose artefacts are left out: the source's test
            and training agencies.
        left: Rules leaving more out, from the workbook (`left_out`).

    Returns:
        sdmxlib's target.
    """
    rules = [sl.migration.omit_agencies(*agencies), *left]
    match configured:
        case config.FmrTarget(release=release):
            return sl.migration.Target.fmr(release, rules=rules)
        case config.SdmxTarget(version=version):
            return sl.migration.Target(version, rules=rules)


def annotation_uses(message: sl.StructureMessage) -> Iterator[tuple[str, int, str]]:
    """Each annotation type in use, most used first.

    Args:
        message: A source's holdings.

    Yields:
        The type, how many times it is used, and the first artefact using it.
    """
    uses: Counter[str] = Counter()
    first: dict[str, str] = {}
    for artefact in message.all_artefacts():
        for annotation in _annotations(artefact):
            if annotation.type is not None:
                uses[annotation.type] += 1
                _ = first.setdefault(annotation.type, str(artefact.urn))
    for kind, count in uses.most_common():
        yield kind, count, first[kind]


def _annotations(artefact: sl.MaintainableArtefact) -> Iterator[sl.Annotation]:
    yield from artefact.annotations
    items: Iterable[sl.Code | sl.Concept | sl.Category] = ()
    if isinstance(artefact, sl.Codelist):
        items = artefact.codes
    elif isinstance(artefact, sl.ConceptScheme):
        items = artefact.concepts
    elif isinstance(artefact, sl.CategoryScheme):
        items = artefact.categories
    for item in items:
        yield from item.annotations
