"""The `sdmxlib-migrate` command line."""

import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Never

import msgspec
import typer

from sdmxlib_migrate.answers import (
    CATALOGUE,
    Answers,
    AnswersError,
    Catalogue,
    Meta,
    answers_meta,
    answers_name,
    carry_answers_file,
    inherit,
    load_catalogue,
    own_only,
    read_answers_file,
    write_answers_file,
)
from sdmxlib_migrate.apply import ApplyError, Migration, migrate, recommended, together, write_migration
from sdmxlib_migrate.apply import report_lines as apply_lines
from sdmxlib_migrate.assess import Against, RunIdError, Subject, parse_run_id, sdmxlib_version, summarise
from sdmxlib_migrate.assess import assess as assess_subjects
from sdmxlib_migrate.assessment import Assessment
from sdmxlib_migrate.catalogue import ConflictError, Member, blocking, catalogue_report, catalogue_text
from sdmxlib_migrate.catalogue import report_lines as catalogue_lines
from sdmxlib_migrate.config import (
    LOCAL,
    AgencyNames,
    Config,
    ConfigError,
    Fmr,
    FmrTarget,
    Source,
    load_agency_names,
    load_config,
)
from sdmxlib_migrate.deploy import DryRun, Since, dry_run, dry_run_lines
from sdmxlib_migrate.fmr import Connection, FmrError, FmrUnavailableError, connect, product_info, require_local
from sdmxlib_migrate.holdings import Holdings, HoldingsError, read_holdings
from sdmxlib_migrate.load import LoadReport, load, report_lines
from sdmxlib_migrate.profiles import conventions
from sdmxlib_migrate.pull import Outcome, Pull, PullError, latest_pull, load_pull, pull_registry, registry_key
from sdmxlib_migrate.pull import pull as pull_source
from sdmxlib_migrate.renames import rename_lines, renames, write_renames
from sdmxlib_migrate.workbook import (
    WorkbookError,
    carry_over,
    read_answers,
    workbook_meta,
    workbook_name,
    write_workbooks,
)

app = typer.Typer(no_args_is_help=True, help="Assess SDMX sources for SDMX 3.0 and FMR, apply the answers, and deploy.")
fmr_app = typer.Typer(no_args_is_help=True, help="The local FMR: verify's, and deploy --to local's.")
app.add_typer(fmr_app, name="fmr")

# Parameters are declared inline, `Annotated[Path, typer.Option(...)]`, in
# every signature: typer does not look through a PEP 695 `type` alias (it
# silently treats the parameter as an undeclared option), and `typer.Option`
# is typed `Any`, so a shared module-level instance would be untyped.
DEFAULT_CONFIG = Path("sources.toml")
AGENCIES = "agencies.toml"
DEFAULT_PULLS = Path("data/raw")
DEFAULT_DEPLOYS = Path("data/deploy")
#: Where a deploy of several sources as one load goes, under `DEFAULT_DEPLOYS`.
TOGETHER = "together"

#: sdmxlib's rule for an agency it cannot declare without a name.
_UNNAMED = "agency.unnamed"

#: Exit codes: 1 is an operation that failed, 2 is input that was wrong.
EXIT_FAILED = 1
EXIT_BAD_INPUT = 2


def _fail(err: Exception, code: int) -> Never:
    """Report an error on stderr and end the command.

    Commands end through here rather than raising `typer.Exit` themselves, so
    a command's docstring stays its help text.

    Args:
        err: What went wrong; its message is what the user sees.
        code: The exit code.

    Raises:
        Exit: Always, with `code`.
    """
    typer.echo(f"error: {err}", err=True)
    raise typer.Exit(code=code) from err


def _config(path: Path) -> Config:
    try:
        return load_config(path)
    except ConfigError as err:
        _fail(err, EXIT_BAD_INPUT)


def _catalogue(config: Path) -> Catalogue:
    # The answers given once for every source: answers-catalogue.toml, beside the sources file.
    try:
        return load_catalogue(config.parent / CATALOGUE)
    except AnswersError as err:
        _fail(err, EXIT_BAD_INPUT)


def _inherit(own: Answers, catalogue: Catalogue, assessment: Assessment) -> Answers:
    try:
        return inherit(own_only(own, catalogue), catalogue, assessment)
    except AnswersError as err:
        _fail(err, EXIT_BAD_INPUT)


def _names(config: Path) -> AgencyNames:
    # The agency names decided on: agencies.toml, beside the sources file.
    try:
        return load_agency_names(config.parent / AGENCIES)
    except ConfigError as err:
        _fail(err, EXIT_BAD_INPUT)


def _selected(config: Config, ids: list[str] | None) -> tuple[Source, ...]:
    if ids is None or len(ids) == 0:
        return config.sources
    known = {source.id: source for source in config.sources}
    unknown = [source for source in ids if source not in known]
    if len(unknown) > 0:
        _fail(ConfigError(f"not in the sources file: {', '.join(unknown)}"), EXIT_BAD_INPUT)
    return tuple(known[source] for source in ids)


@app.command()
def sources(
    config: Annotated[
        Path, typer.Option("--config", "-c", envvar="SDMXLIB_MIGRATE_CONFIG", help="The sources file.")
    ] = DEFAULT_CONFIG,
) -> None:
    """List the sources the sources file names."""
    parsed = _config(config)
    if len(parsed.sources) == 0:
        typer.echo(f"{config} names no sources.")
        return
    for source in parsed.sources:
        typer.echo(f"{source.id}\t{source.api}\t{source.url}")


@fmr_app.command("info")
def fmr_info(
    config: Annotated[
        Path, typer.Option("--config", "-c", envvar="SDMXLIB_MIGRATE_CONFIG", help="The sources file.")
    ] = DEFAULT_CONFIG,
) -> None:
    """Show which FMR the sources file points at, and its version."""
    fmr = _config(config).fmr
    try:
        info = product_info(fmr)
    except FmrUnavailableError as err:
        _fail(err, EXIT_FAILED)
    typer.echo(f"FMR {info.version} at {fmr.url}")


@app.command("pull")
def pull_command(
    sources: Annotated[list[str] | None, typer.Argument(help="Source ids; every source by default.")] = None,
    config: Annotated[
        Path, typer.Option("--config", "-c", envvar="SDMXLIB_MIGRATE_CONFIG", help="The sources file.")
    ] = DEFAULT_CONFIG,
    pulls: Annotated[Path, typer.Option("--pulls", help="Where pulls are kept.")] = DEFAULT_PULLS,
) -> None:
    """Copy every structure each source holds, byte for byte, into a new pull."""
    failed: list[str] = []
    for source in _selected(_config(config), sources):
        try:
            pulled = pull_source(source, pulls)
        except PullError as err:
            _fail(err, EXIT_FAILED)
        typer.echo(f"{source.id}: {pulled.directory}")
        seen = conventions(source.profile)
        for download in pulled.downloads:
            outcome = download.outcome(seen)
            written = outcome is Outcome.WRITTEN
            size = f"{download.size if download.size is not None else 0:>12,} bytes" if written else ""
            typer.echo(f"  {download.resource:24} {outcome:11} {size}{download.detail}")
        failed.extend(f"{source.id}/{download.resource}" for download in pulled.failed(seen))
    if len(failed) > 0:
        _fail(PullError(f"not pulled: {', '.join(failed)}"), EXIT_FAILED)


def _previous_answers(directory: Path, source: str) -> tuple[Path, ...]:
    # The source's workbook and answers file in `directory`, or in the latest of
    # its runs under a directory of runs (run directories start `source@pull`,
    # so they sort by when they were pulled) that holds either.
    names = (workbook_name(source), answers_name(source))
    here = tuple(directory / name for name in names if (directory / name).is_file())
    if len(here) > 0:
        return here
    runs = sorted({path.parent for name in names for path in directory.glob(f"{source}@*/{name}")})
    return () if len(runs) == 0 else tuple(runs[-1] / name for name in names if (runs[-1] / name).is_file())


def _is_answers_file(path: Path) -> bool:
    # An answers file (TOML) rather than a workbook.
    return path.suffix == ".toml"


def _answered_meta(path: Path) -> Meta:
    try:
        return answers_meta(path) if _is_answers_file(path) else workbook_meta(path)
    except (AnswersError, WorkbookError) as err:
        _fail(err, EXIT_BAD_INPUT)


def _carried(paths: Sequence[Path], assessment: Assessment, catalogue: Catalogue) -> Answers:
    # The source's own answers to carry from a workbook or an answers file, or from both when they agree.
    try:
        read = [carry_answers_file(p, assessment) if _is_answers_file(p) else carry_over(p, assessment) for p in paths]
    except (AnswersError, WorkbookError) as err:
        _fail(err, EXIT_BAD_INPUT)
    carried = [own_only(answers, catalogue) for answers in read]
    first, *rest = carried
    if any(other != first for other in rest):
        problem = (
            f"{' and '.join(map(str, paths))} answer differently; keep the one meant, or export the workbook again"
        )
        _fail(AnswersError(paths[0].parent, [problem]), EXIT_BAD_INPUT)
    return first


def _holdings(pull: Pull) -> Holdings:
    try:
        return read_holdings(pull)
    except HoldingsError as err:
        _fail(err, EXIT_BAD_INPUT)


def _latest(source: Source, parsed: Config, names: AgencyNames, pulls: Path, against: Against | None = None) -> Subject:
    try:
        pulled = latest_pull(pulls, source.id)
    except PullError as err:
        _fail(err, EXIT_BAD_INPUT)
    return Subject(source, _holdings(pulled), names, parsed.target, against)


def _pull_registry(name: str, fmr: Fmr, connection: Connection, pulls: Path) -> Against:
    # What a registry holds now, pulled and read.
    try:
        pulled = pull_registry(name, fmr.url, connection.registry, pulls)
    except PullError as err:
        _fail(err, EXIT_FAILED)
    held = Against(name, _holdings(pulled))
    typer.echo(f"{name}: holds {len(held.holdings.artefacts)} artefacts ({pulled.directory})")
    return held


def _answers_for(
    assessment: Assessment, source: str, previous: Path | None, catalogue: Catalogue
) -> tuple[Answers, tuple[Path, ...]]:
    # A source's answers for a new run: its own, carried from `previous`, with what it inherits; and where from.
    answered = () if previous is None else _previous_answers(previous, source)
    own = (
        Answers(assessment.run.id, source, {}, {}, frozenset())
        if len(answered) == 0
        else _carried(answered, assessment, catalogue)
    )
    return _inherit(own, catalogue, assessment), answered


def _assess_one(subject: Subject, out: Path, previous: Path | None, catalogue: Catalogue) -> None:
    # Each source is its own run, so re-pulling one source leaves the others' answers valid.
    assessment = assess_subjects([subject])
    source = subject.source
    answers, answered = _answers_for(assessment, source.id, previous, catalogue)
    carried = {source.id: answers}
    directory = out / assessment.run.id
    (path,) = write_workbooks(assessment, directory, previous=carried)
    report = summarise(assessment, [subject.holdings])
    (summary,) = report.sources
    _ = (directory / "summary.json").write_bytes(msgspec.json.format(msgspec.json.encode(report)))
    kinds = ", ".join(f"{count} {kind}" for kind, count in summary.kinds.items())
    carried_note = "" if len(answered) == 0 else f"; answers carried from {' and '.join(map(str, answered))}"
    typer.echo(f"{summary.source}: {summary.artefacts} artefacts; {kinds}{carried_note}")
    typer.echo(f"  {path}")


# Each option of a typer command is a parameter of its function, and `assess` has six: approved in GH-13.
@app.command("assess")
def assess_command(  # ruff: ignore[too-many-arguments, too-many-positional-arguments]
    sources: Annotated[list[str] | None, typer.Argument(help="Source ids; every source by default.")] = None,
    config: Annotated[
        Path, typer.Option("--config", "-c", envvar="SDMXLIB_MIGRATE_CONFIG", help="The sources file.")
    ] = DEFAULT_CONFIG,
    pulls: Annotated[Path, typer.Option("--pulls", help="Where pulls are kept.")] = DEFAULT_PULLS,
    out: Annotated[Path, typer.Option("--out", help="Where each run's workbooks go.")] = Path("data/assess"),
    previous: Annotated[
        Path | None,
        typer.Option(
            "--from",
            help="A directory holding a workbook or answers file, or a directory of runs, to carry answers from.",
        ),
    ] = None,
    against: Annotated[
        str | None,
        typer.Option(
            "--against",
            help="An FMR the sources are deployed to (local, or a name under [registries]): pull what it holds "
            "and plan against it, asking about each version it does not hold of an artefact it holds.",
        ),
    ] = None,
) -> None:
    """Plan each source's latest pull with sdmxlib, as its own run, into one decisions workbook per source."""
    parsed = _config(config)
    names = _names(config)
    catalogue = _catalogue(config)
    held = None
    if against is not None:
        fmr = _registry(parsed, against)
        with _connect(fmr, _fmr_release(parsed)) as connection:
            held = _pull_registry(against, fmr, connection, pulls)
    for source in _selected(parsed, sources):
        _assess_one(_latest(source, parsed, names, pulls, held), out, previous, catalogue)


@app.command("catalogue")
def catalogue_command(
    config: Annotated[
        Path, typer.Option("--config", "-c", envvar="SDMXLIB_MIGRATE_CONFIG", help="The sources file.")
    ] = DEFAULT_CONFIG,
    pulls: Annotated[Path, typer.Option("--pulls", help="Where pulls are kept.")] = DEFAULT_PULLS,
    out: Annotated[Path, typer.Option("--out", help="Where catalogue reports go.")] = Path("data/catalogue"),
    previous: Annotated[
        Path | None,
        typer.Option("--from", help="A directory of runs (as for assess) holding each source's answers."),
    ] = None,
) -> None:
    """Read every source together: questions asked in more than one, artefacts held differently, catalogue answers.

    Writes the report, and answers-catalogue.toml with each shared question
    it does not answer yet commented out, to copy beside the sources file.
    """
    parsed = _config(config)
    names = _names(config)
    catalogue = _catalogue(config)
    members: list[Member] = []
    for source in parsed.sources:
        subject = _latest(source, parsed, names, pulls)
        assessment = assess_subjects([subject])
        answers, _ = _answers_for(assessment, source.id, previous, catalogue)
        members.append(Member(subject.holdings, assessment, answers))
    created = datetime.now(UTC)
    report = catalogue_report(members, catalogue, parsed.registries, created)
    directory = out / created.strftime("%Y%m%dT%H%M%SZ")
    directory.mkdir(parents=True, exist_ok=True)
    _ = (directory / "catalogue.json").write_bytes(msgspec.json.format(msgspec.json.encode(report)))
    _ = (directory / CATALOGUE).write_text(catalogue_text(report, members, catalogue), encoding="utf-8")
    for line in catalogue_lines(report):
        typer.echo(line)
    typer.echo(f"  {directory}")
    if (err := blocking(report)) is not None:
        _fail(err, EXIT_FAILED)


@app.command("verify")
def verify_command(
    sources: Annotated[list[str] | None, typer.Argument(help="Source ids; every source by default.")] = None,
    *,
    config: Annotated[
        Path, typer.Option("--config", "-c", envvar="SDMXLIB_MIGRATE_CONFIG", help="The sources file.")
    ] = DEFAULT_CONFIG,
    pulls: Annotated[Path, typer.Option("--pulls", help="Where pulls are kept.")] = DEFAULT_PULLS,
    out: Annotated[Path, typer.Option("--out", help="Where verify reports go.")] = Path("data/verify"),
    keep: Annotated[
        bool, typer.Option("--keep", help="Send what FMR is predicted to refuse, to test that it does.")
    ] = False,
) -> None:
    """Check sdmxlib against the local FMR: migrate each source at its recommendations, load, read back, and score.

    This tests sdmxlib's FMR rules, not a migration: the answers are sdmxlib's,
    and what FMR holds is replaced, so it is only done to a local FMR.
    """
    parsed = _config(config)
    release = _fmr_release(parsed)
    try:
        require_local(parsed.fmr)
    except FmrError as err:
        _fail(err, EXIT_BAD_INPUT)
    names = _names(config)
    out.mkdir(parents=True, exist_ok=True)
    for source in _selected(parsed, sources):
        subject = _latest(source, parsed, names, pulls)
        assessment = assess_subjects([subject])
        unnamed = sorted(_unnamed(assessment, source.id))
        if len(unnamed) > 0:
            typer.echo(f"{source.id}: left out for want of a name in agencies.toml: {', '.join(unnamed)}")
        try:
            answers = recommended(assessment, source.id, keep=keep)
            migration = migrate(subject, assessment, answers, sdmxlib=sdmxlib_version(), omit_unnamed=True)
        except ApplyError as err:
            _fail(err, EXIT_BAD_INPUT)
        suffix = "-keep" if keep else ""
        with _connect(parsed.fmr, release) as connection:
            report = load(migration, connection, sdmxlib=sdmxlib_version(), started=datetime.now(UTC))
        _write_load(report, out / f"{source.id}@{subject.holdings.pull.id}{suffix}")


def _unnamed(assessment: Assessment, source: str) -> set[str]:
    # Each agency sdmxlib blocks for want of a name: an agency in the scheme that must declare it, or the scheme.
    named: set[str] = set()
    for other in assessment.source(source).others:
        if other.rule != _UNNAMED or other.urn is None:
            continue
        urn = other.urn
        scheme = f"{urn.agency}:{urn.id}"
        named.add(scheme if urn.item_id is None else f"{urn.item_id} in {scheme}")
    return named


def _answered(path: Path, config: Path, pulls: Path) -> tuple[Meta, Subject, Assessment, Answers]:
    # The answers name their run, the run its pulls and sdmxlib; all must still be there.
    # What the source does not answer itself, it inherits from the catalogue.
    parsed = _config(config)
    names = _names(config)
    meta = _answered_meta(path)
    try:
        run = parse_run_id(meta.run)
    except RunIdError as err:
        _fail(err, EXIT_BAD_INPUT)
    if run.sdmxlib != sdmxlib_version():
        problem = (
            f"{path} was answered against sdmxlib {run.sdmxlib}; this is {sdmxlib_version()}. "
            "Re-assess with --from its directory to carry the answers over"
        )
        _fail(ApplyError([problem]), EXIT_BAD_INPUT)
    if run.target != parsed.target.label:
        problem = (
            f"{path} was answered for {run.target}; {parsed.target.label} is configured. "
            "Re-assess with --from its directory to carry the answers over"
        )
        _fail(ApplyError([problem]), EXIT_BAD_INPUT)
    sources = _selected(parsed, [source for source, _ in run.pulls])
    try:
        pulled = [load_pull(pulls / source / pull) for source, pull in run.pulls]
        # What the registry held when the run was assessed against it: the plan the answers were given to.
        held = (
            None
            if run.against is None
            else Against(run.against[0], _holdings(load_pull(pulls / registry_key(run.against[0]) / run.against[1])))
        )
    except PullError as err:
        _fail(err, EXIT_BAD_INPUT)
    subjects = [Subject(s, _holdings(p), names, parsed.target, held) for s, p in zip(sources, pulled, strict=True)]
    assessment = assess_subjects(subjects)
    subject = next((s for s in subjects if s.source.id == meta.source), None)
    if subject is None:
        _fail(ApplyError([f"{path} answers {meta.source}, which its run {meta.run} did not read"]), EXIT_BAD_INPUT)
    try:
        answers = read_answers_file(path, assessment) if _is_answers_file(path) else read_answers(path, assessment)
    except (AnswersError, WorkbookError) as err:
        _fail(err, EXIT_BAD_INPUT)
    return meta, subject, assessment, _inherit(answers, _catalogue(config), assessment)


def _migration(path: Path, config: Path, pulls: Path) -> tuple[Meta, Migration]:
    meta, subject, assessment, answers = _answered(path, config, pulls)
    try:
        return meta, migrate(subject, assessment, answers, sdmxlib=sdmxlib_version())
    except ApplyError as err:
        _fail(err, EXIT_BAD_INPUT)


def _fmr_release(parsed: Config) -> str:
    # The FMR release a load is for: only a migration for FMR can be loaded into one.
    if not isinstance(parsed.target, FmrTarget):
        _fail(FmrError(f"loading needs an FMR target; {parsed.target.label} is configured"), EXIT_BAD_INPUT)
    return parsed.target.release


def _connect(fmr: Fmr, release: str) -> Connection:
    # An FMR of the release the plan is for, connected.
    try:
        info = product_info(fmr)
    except FmrUnavailableError as err:
        _fail(err, EXIT_FAILED)
    if info.version != release:
        _fail(FmrError(f"the plan is for FMR {release}; FMR {info.version} answers at {fmr.url}"), EXIT_BAD_INPUT)
    try:
        return connect(fmr, version=info.version)
    except FmrError as err:
        _fail(err, EXIT_FAILED)


def _write_load(report: LoadReport, directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"load~fmr-{report.fmr}.json"
    _ = path.write_bytes(msgspec.json.format(msgspec.json.encode(report)))
    for line in report_lines(report):
        typer.echo(line)
    typer.echo(f"  {path}")


@app.command("apply")
def apply_command(
    answered: Annotated[
        Path,
        typer.Argument(help="An answered workbook (decisions-<source>.xlsx) or answers file (answers-<source>.toml)."),
    ],
    *,
    config: Annotated[
        Path, typer.Option("--config", "-c", envvar="SDMXLIB_MIGRATE_CONFIG", help="The sources file.")
    ] = DEFAULT_CONFIG,
    pulls: Annotated[Path, typer.Option("--pulls", help="Where pulls are kept.")] = DEFAULT_PULLS,
    out: Annotated[Path, typer.Option("--out", help="Where migrations go.")] = Path("data/apply"),
) -> None:
    """Apply a source's answers: write its structures for the target, and the archive of what is left out."""
    meta, migration = _migration(answered, config, pulls)
    directory = out / meta.run / meta.source
    write_migration(migration, directory)
    mapped = renames(migration.report)
    write_renames(mapped, directory)
    for line in (*apply_lines(migration.report), *rename_lines(mapped)):
        typer.echo(line)
    typer.echo(f"  {directory}")


def _registry(parsed: Config, to: str) -> Fmr:
    # The FMR `--to` names: `local`, or one of [registries].
    if to == LOCAL:
        return parsed.fmr
    found = parsed.registries.get(to)
    if found is None:
        named = ", ".join([LOCAL, *parsed.registries])
        _fail(ConfigError(f"no FMR named {to!r} in the sources file; it names {named}"), EXIT_BAD_INPUT)
    return found


@app.command("answers")
def answers_command(
    workbook: Annotated[Path, typer.Argument(help="An answered workbook (decisions-<source>.xlsx).")],
    *,
    config: Annotated[
        Path, typer.Option("--config", "-c", envvar="SDMXLIB_MIGRATE_CONFIG", help="The sources file.")
    ] = DEFAULT_CONFIG,
    pulls: Annotated[Path, typer.Option("--pulls", help="Where pulls are kept.")] = DEFAULT_PULLS,
    out: Annotated[
        Path | None,
        typer.Option("--out", help="The answers file; answers-<source>.toml beside the workbook by default."),
    ] = None,
) -> None:
    """Export a workbook's answers to an answers file, to review and commit as text."""
    meta, _, assessment, answers = _answered(workbook, config, pulls)
    catalogue = _catalogue(config)
    path = workbook.with_name(answers_name(meta.source)) if out is None else out
    write_answers_file(answers, assessment, path, catalogue)
    own = own_only(answers, catalogue)
    typer.echo(f"{meta.source}: {len(own.policies)} policies and {len(own.questions)} questions answered")
    typer.echo(f"  {path}")


@app.command("deploy")
def deploy_command(
    answered: Annotated[
        list[Path],
        typer.Argument(
            help="One answered workbook (decisions-<source>.xlsx) or answers file (answers-<source>.toml) per "
            "source; several are deployed as one load."
        ),
    ],
    *,
    to: Annotated[str, typer.Option("--to", help="The FMR to deploy to: local, or a name under [registries].")],
    config: Annotated[
        Path, typer.Option("--config", "-c", envvar="SDMXLIB_MIGRATE_CONFIG", help="The sources file.")
    ] = DEFAULT_CONFIG,
    pulls: Annotated[Path, typer.Option("--pulls", help="Where pulls are kept.")] = DEFAULT_PULLS,
    confirm: Annotated[
        str | None, typer.Option("--confirm", help="The FMR's name again, to deploy without being asked.")
    ] = None,
) -> None:
    """Deploy sources' answers to an FMR: a dry run first, then, confirmed, the load and its read-back.

    A local FMR is replaced in. Any other is only added to: what it does not
    hold, and nothing it holds is replaced. A run assessed against it
    (assess --against) sends under replace each version it does not hold of
    an artefact it holds that was answered so, and stops when it has taken a
    version since that no answer knew of.

    Several sources go as one load, so the versions of an artefact they
    share are sent in ascending order whichever source holds them: FMR
    refuses a version below the highest it holds in the same major, so
    loaded one after the other each could block the other's. They must all
    be assessed against the same copy of the FMR, or none, and an artefact
    two of them hold with different content stops the deploy.
    """
    parsed = _config(config)
    fmr = _registry(parsed, to)
    if confirm is not None and confirm != to:
        _fail(FmrError(f"--confirm {confirm!r} is not --to {to!r}"), EXIT_BAD_INPUT)
    migration, assessed = _deployable(answered, to, config, pulls)
    directory = _deploy_directory(migration, answered, to)
    with _connect(fmr, _fmr_release(parsed)) as connection:
        # Assessed against this FMR, everything it holds now is read, to predict from and to compare.
        held = None if assessed is None else Since(assessed, _pull_registry(to, fmr, connection, pulls))
        dry, sending = dry_run(migration, connection, to=to, url=fmr.url, held=held)
        _ = (directory / "dry-run.json").write_bytes(msgspec.json.format(msgspec.json.encode(dry)))
        for line in dry_run_lines(dry):
            typer.echo(line)
        typer.echo(f"  {directory / 'dry-run.json'}")
        _settled(dry, to)
        if len(dry.sends) == 0:
            typer.echo(f"Nothing to send: {to} holds every artefact.")
            return
        if confirm is None and not _confirmed(to, len(dry.sends), fmr.url):
            typer.echo("Stopped; nothing was sent.")
            return
        report = load(migration, connection, sdmxlib=sdmxlib_version(), started=datetime.now(UTC), sending=sending)
    _write_load(report, directory)


def _deployable(answered: Sequence[Path], to: str, config: Path, pulls: Path) -> tuple[Migration, Against | None]:
    # Each source's migration, as one load, and what the FMR held when they were assessed against it.
    parsed = _config(config)
    fmr = _registry(parsed, to)
    sources = [_answered_meta(path).source for path in answered]
    if len(set(sources)) < len(sources):
        _fail(FmrError(f"each source is deployed once: {sources}"), EXIT_BAD_INPUT)
    for source in sources:
        _receives(fmr, to, source)
    migrations: list[Migration] = []
    against: list[Against | None] = []
    for path in answered:
        _, subject, assessment, answers = _answered(path, config, pulls)
        against.append(_assessed_against(subject, to, path))
        try:
            migrations.append(migrate(subject, assessment, answers, sdmxlib=sdmxlib_version()))
        except ApplyError as err:
            _fail(err, EXIT_BAD_INPUT)
    copies = {None if one is None else one.holdings.pull.id for one in against}
    if len(copies) > 1:
        named = ", ".join(sorted("none" if copy is None else copy for copy in copies))
        problem = (
            f"sources deployed as one load are assessed against the same copy of {to}, or none; these were "
            f"against {named}: assess them again together with --against {to}"
        )
        _fail(FmrError(problem), EXIT_BAD_INPUT)
    try:
        return together(migrations), against[0]
    except ConflictError as err:
        _fail(err, EXIT_FAILED)


def _deploy_directory(migration: Migration, answered: Sequence[Path], to: str) -> Path:
    # One source's deploy goes beside its run; one load of several, under when it was made, naming the runs.
    if len(answered) == 1:
        directory = DEFAULT_DEPLOYS / migration.report.run / migration.report.source / to
        directory.mkdir(parents=True, exist_ok=True)
        return directory
    directory = DEFAULT_DEPLOYS / TOGETHER / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") / to
    directory.mkdir(parents=True, exist_ok=True)
    runs = {path.name: _answered_meta(path).run for path in answered}
    _ = (directory / "runs.json").write_bytes(msgspec.json.format(msgspec.json.encode(runs)))
    return directory


def _assessed_against(subject: Subject, to: str, answered: Path) -> Against | None:
    # What the FMR deployed to held when the run was assessed against it. A run assessed against another
    # goes only to local, as one assessed against none does.
    against = subject.against
    if against is not None and to not in {against.name, LOCAL}:
        problem = (
            f"{answered} was assessed against {against.name}: deploy it there, or assess again with --against {to}"
        )
        _fail(FmrError(problem), EXIT_BAD_INPUT)
    return against if against is not None and against.name == to else None


def _receives(fmr: Fmr, to: str, source: str) -> None:
    # Refuse a source the FMR is not configured to receive.
    if not fmr.receives(source):
        receives = [] if fmr.sources is None else list(fmr.sources)
        _fail(FmrError(f"{to} does not receive {source}: its sources are {receives}"), EXIT_BAD_INPUT)


def _settled(dry: DryRun, to: str) -> None:
    # Stop a deploy to an FMR that holds any of it with other content, or has taken a version nobody was asked about.
    if len(dry.taken) > 0:
        named = ", ".join(urn.split("=", 1)[1] for urn in dry.taken)
        msg = (
            f"{to} has taken {len(dry.taken)} versions since {dry.run} was assessed against it, of artefacts this "
            f"sends another version of, and no answer knew of them: assess again with --against {to} and --from "
            f"the answers' directory, then deploy that; nothing was sent ({named[:2000]})"
        )
        _fail(ConflictError(msg), EXIT_FAILED)
    if len(conflicts := dry.conflicts) > 0:
        named = ", ".join(a.urn.split("=", 1)[1] for a in conflicts)
        msg = (
            f"{to} holds {len(conflicts)} of these artefacts with other content, and nothing chooses between "
            f"them: settle each where it is maintained, then deploy again; nothing was sent ({named[:2000]})"
        )
        _fail(ConflictError(msg), EXIT_FAILED)


def _confirmed(to: str, sends: int, url: str) -> bool:
    # A person typing the FMR's name; no input at all stops.
    typer.echo(f"Type {to} to send {sends} artefacts to {url}; anything else stops: ", nl=False)
    return sys.stdin.readline().strip() == to
