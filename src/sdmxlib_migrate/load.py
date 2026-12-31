"""Load a migration into the local FMR, read it back, and check sdmxlib's predictions.

The load is the strong test of the plan, not its source. `sl.FmrRegistry.submit`
sends each artefact alone, in an order each can load in, and reports FMR's
verdict on each. Every artefact sent is then read back with sdmxlib and
compared with what was sent (`sl.diff`), since a 200 is not proof. An
artefact FMR accepted that cannot be read back is recorded as such
(`unread`), and the load goes on.

Each artefact is scored against what sdmxlib expects FMR to do with it under
the action it is sent with (`Applied.expected_for`): accept it; refuse it; or
hold it under another URN, such as its id upper-cased. Added to an FMR that
holds something already, more is refused than when replacing: what it holds
changed, another version of what it holds at a stable version, and what an
agency it does not declare maintains. A refusal FMR gives because it refused something the
artefact references *follows* that one (`SubmissionResult.follows`), and is
scored by it. A difference on reading back that no rule predicted is a
candidate rule for sdmxlib's FMR target.
"""

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from datetime import datetime
from enum import StrEnum
from typing import Literal

import httpx2
import msgspec
import sdmxlib as sl
from attrs import frozen

from sdmxlib_migrate.apply import Migration
from sdmxlib_migrate.fmr import Connection, FmrError, Write

_ID = ".id"


class Prediction(StrEnum):
    """What sdmxlib expects FMR to do with one artefact (`sl.migration.Expected.verdict`)."""

    ACCEPTED = "accepted"
    REFUSED = "refused"
    HELD = "held"
    """Accepted under another URN, such as its id upper-cased."""
    UNCHANGED = "unchanged"
    """Held already as it is sent."""


class Verdict(StrEnum):
    """What FMR made of one artefact (`sl.SubmissionResult.status`)."""

    ACCEPTED = "accepted"
    UNCHANGED = "unchanged"
    """FMR already held it as sent."""
    REFUSED = "refused"


class Loaded(msgspec.Struct, frozen=True, kw_only=True):
    """One artefact's load."""

    urn: str
    predicted: Prediction
    verdict: Verdict | None
    """None when not sent: SDMX 3.0 has no place for its class."""
    reason: str = ""
    held: bool = False
    held_urn: str | None = None
    """The URN FMR holds it under, when that is not the one sent."""
    expected_urn: str | None = None
    """The URN sdmxlib expects FMR to hold it under, when that is not the one sent."""
    differences: dict[str, str] = msgspec.field(default_factory=dict)
    """`sl.diff`'s paths, each member named (`ids=True`), sent against held."""
    unpredicted: dict[str, str] = msgspec.field(default_factory=dict)
    """The differences no rule predicted (`unpredicted`)."""
    read_back: dict[str, str] = msgspec.field(default_factory=dict)
    """The paths sdmxlib expects FMR to change, seen on reading back, each with its rule."""
    follows: str | None = None
    """The artefact refused in the same load whose refusal FMR names as this one's reason."""
    unread: str = ""
    """Why it could not be read back, when FMR accepted it and the read failed."""
    sources: tuple[str, ...] = ()
    """The sources it came from, when several are loaded as one (`apply.together`)."""

    @property
    def agrees(self) -> bool:
        """Whether FMR did what the migration predicted.

        A refusal that only follows another one (FMR could not resolve a
        reference to an artefact it refused) agrees: the prediction to check is
        that one's.
        """
        if self.follows is not None:
            return True
        match self.predicted:
            case Prediction.REFUSED:
                return self.verdict is Verdict.REFUSED
            case Prediction.HELD:
                return self.held and self.held_urn == self.expected_urn
            case Prediction.UNCHANGED:
                return self.verdict is Verdict.UNCHANGED
            case Prediction.ACCEPTED:
                # An artefact accepted but not read back agrees on FMR's verdict; `unread` says the rest.
                read = self.held or self.unread != ""
                return self.verdict is None or (self.verdict is not Verdict.REFUSED and read and self.held_urn is None)


def unpredicted(differences: Mapping[str, str], expected: sl.migration.Expected | None) -> dict[str, str]:
    """The differences on reading back that no rule predicted.

    Args:
        differences: `sl.diff(sent, held, ids=True)` for one artefact.
        expected: What sdmxlib expects FMR to do with it, if anything.

    Returns:
        Each difference no `read_back` change covers (`Expected.covers`), but a
        held artefact's changed id, which its verdict predicts.
    """
    if expected is None:
        return dict(differences)
    held = expected.verdict == Prediction.HELD
    return {
        path: example
        for path, example in differences.items()
        if not expected.covers(path) and not (held and path.endswith(_ID))
    }


class LoadReport(msgspec.Struct, frozen=True, kw_only=True):
    """What loading one migration into FMR came to."""

    source: str
    run: str
    sdmxlib: str
    fmr: str
    started: datetime
    artefacts: tuple[Loaded, ...]


def _read_back(registry: sl.SupportsGet, urn: str) -> tuple[sl.MaintainableArtefact | None, str]:
    # What FMR holds under `urn`, or why it could not be read.
    try:
        found = registry.get(sl.SdmxUrn.parse(urn))
    except (httpx2.HTTPError, sl.RegistryUnavailable) as err:
        return None, str(err).splitlines()[0]
    return (found, "") if isinstance(found, sl.MaintainableArtefact) else (None, "")


type Granularity = Literal["artefact", "message"]
"""How a load is sent (`FmrRegistry.submit(granularity=)`): one POST per artefact, or all in one message."""


@frozen
class Sending:
    """A deploy's load (`deploy.dry_run`): what is sent, and what the FMR held before it."""

    only: tuple[str, ...] | None
    """The URNs to send, of what the migration holds: for an FMR only added to, what it does not hold; None
    sends everything, replacing what it holds."""
    held: tuple[sl.MaintainableArtefact | str, ...]
    """What the FMR holds, each artefact as it serves it, or its URN: what the predictions depend on."""
    granularity: Granularity = "artefact"
    """How it is sent: under append, FMR 12.5.0 refuses a second stable version of an artefact sent after the
    first, and accepts both in one message (sdmxlib#673, #677)."""
    replace: tuple[str, ...] = ()
    """The URNs of `only` sent under `replace` in a load that adds: versions the FMR does not hold of artefacts
    it holds, each answered `replace` (`fmr.held-version`). FMR refuses any version of a held artefact under
    append, and under replace adds one it does not hold (sdmxlib#714)."""


def _loaded(
    artefact: sl.MaintainableArtefact,
    expected: sl.migration.Expected | None,
    result: sl.SubmissionResult | None,
    migration: Migration,
    registry: sl.SupportsGet,
) -> Loaded:
    # One artefact's load: FMR's verdict, what it holds, and the prediction to score.
    urn = str(artefact.urn)
    predicted = Prediction.ACCEPTED if expected is None else Prediction(expected.verdict)
    if result is None:
        return Loaded(urn=urn, predicted=predicted, verdict=None, reason="not sent: SDMX 3.0 has no place")
    verdict = Verdict(result.status)
    asked = urn if result.held is None else result.held
    held, unread = (None, "") if verdict is Verdict.REFUSED else _read_back(registry, asked)
    # As the target's format carries it, so a difference is FMR's, not what the writer leaves out.
    written = migration.applied.written(urn)
    differences = {} if held is None or written is None else sl.diff(written, held, ids=True)
    return Loaded(
        urn=urn,
        predicted=predicted,
        verdict=verdict,
        reason="" if result.reason is None else result.reason,
        held=held is not None,
        held_urn=result.held,
        expected_urn=None if expected is None else expected.held,
        differences=differences,
        unpredicted=unpredicted(differences, expected),
        read_back={} if expected is None else {change.path: change.rule for change in expected.read_back},
        follows=result.follows,
        unread=unread,
    )


def load(
    migration: Migration, fmr: Connection, *, sdmxlib: str, started: datetime, sending: Sending | None = None
) -> LoadReport:
    """Send a migration to an FMR and read every artefact sent back.

    A local FMR is sent everything, replacing what it holds. Any other is
    sent only what it does not hold (`FmrRegistry.submit(only=)`), and the
    report is of those. An agency scheme sent to it adds its agencies to the
    one the FMR holds, and every agency that one declares stays. What
    `Sending.replace` names of it is sent under `replace`, the rest under
    `append`.

    Args:
        migration: What `migrate` made.
        fmr: The FMR (`fmr.connect`), open.
        sdmxlib: sdmxlib's version, for the report.
        started: When the load began.
        sending: What to send, and what the FMR holds, which the
            predictions depend on; None sends everything, predicted against
            an FMR that holds nothing.

    Returns:
        The report.

    Raises:
        FmrError: When the FMR is only added to (`Write.APPEND`) and *sending*
            does not say what it does not hold.
    """
    if fmr.write is Write.APPEND and (sending is None or sending.only is None):
        msg = (
            "an FMR that is not on this machine is only added to, so a load into it names what it does not hold; "
            "deploy's dry run says what that is"
        )
        raise FmrError(msg)
    only = None if sending is None else sending.only
    granularity: Granularity = "artefact" if sending is None else sending.granularity
    replace = () if sending is None else sending.replace
    action = fmr.write.action
    predictions = migration.applied.expected_for(
        action=action,
        held=() if sending is None else sending.held,
        only=only,
        granularity=granularity,
        replace=replace,
    )
    submitted = fmr.registry.submit(
        migration.message, target=migration.target, action=action, only=only, granularity=granularity, replace=replace
    )
    results = {result.urn: result for result in submitted.results}
    sent = {str(artefact.urn): artefact for artefact in migration.message.all_artefacts()}
    loaded = tuple(
        _loaded(artefact, predictions.get(urn), results.get(urn), migration, fmr.registry)
        for urn, artefact in sent.items()
        if only is None or urn in only
    )
    if len(migration.origins) > 0:
        loaded = tuple(msgspec.structs.replace(a, sources=migration.origins.get(a.urn, ())) for a in loaded)
    return LoadReport(
        source=migration.report.source,
        run=migration.report.run,
        sdmxlib=sdmxlib,
        fmr=fmr.version,
        started=started,
        artefacts=loaded,
    )


def sources_lines(sources: Iterable[tuple[str, ...]]) -> Iterator[str]:
    """For a load of several sources, how many of its artefacts each brought, and how many several did.

    Args:
        sources: The sources of each artefact of a dry run or a load (`Loaded.sources`).

    Yields:
        One line, or none for one source's load.
    """
    each = list(sources)
    brought: Counter[str] = Counter(source for one in each for source in one)
    if len(brought) == 0:
        return
    shared = sum(1 for one in each if len(one) > 1)
    counts = ", ".join(f"{source} {count}" for source, count in brought.items())
    yield f"  one load of {len(brought)} sources: {counts}; {shared} of them from more than one, sent once"


def report_lines(report: LoadReport) -> Iterator[str]:
    """A readable summary of a load.

    Args:
        report: The load.

    Yields:
        One line each.
    """
    artefacts = report.artefacts
    verdicts = Counter("not sent" if a.verdict is None else str(a.verdict) for a in artefacts)
    order = [*(str(v) for v in Verdict), "not sent"]
    yield f"{report.source} into FMR {report.fmr}: {len(artefacts)} artefacts; " + ", ".join(
        f"{verdicts[name]} {name}" for name in order if verdicts[name] > 0
    )
    yield from sources_lines(a.sources for a in artefacts)
    held = sum(1 for a in artefacts if a.held)
    identical = sum(1 for a in artefacts if a.held and len(a.differences) == 0)
    yield f"  held {held}; identical to what was sent {identical}"
    unread = [a for a in artefacts if a.unread != ""]
    if len(unread) > 0:
        yield f"  accepted but not read back: {len(unread)}"
        for a in unread[:5]:
            yield f"    {a.urn.split('=', 1)[1]}: {a.unread[:160]}"
    wrong = [a for a in artefacts if not a.agrees]
    yield f"  sdmxlib's predictions: {len(artefacts) - len(wrong)} of {len(artefacts)} right"
    following = sum(1 for a in artefacts if a.follows is not None)
    if following > 0:
        yield f"    of which refused only because what they reference was refused: {following}"
    for a in wrong[:10]:
        got = "not sent" if a.verdict is None else a.verdict
        yield f"    predicted {a.predicted}, got {got}: {a.urn.split('=', 1)[1]} {a.reason[:120]}"
    paths: Counter[str] = Counter()
    examples: dict[str, str] = {}
    for a in artefacts:
        for path, example in a.unpredicted.items():
            paths[path] += 1
            _ = examples.setdefault(path, f"{a.urn.split('=', 1)[1]}: {example}")
    yield f"  FMR changed what no rule predicted, on {len(paths)} paths:"
    for path, count in paths.most_common():
        yield f"    {count:4}  {path}"
        yield f"          e.g. {examples[path][:160]}"
