# sdmxlib-migrate

Migrate an SDMX catalogue to a target (SDMX 3.0, a registry such as FMR):
pull, assess, answer, apply, verify and deploy, on sdmxlib's `sl.migration`.
README.md describes the flow and each command.

## Rules

- **Python 3.14, fully typed.** pyrefly at `preset = "all"` and ruff at
  `select = ["ALL"]` with preview rules stay at **0 findings**. `ruff.toml`
  and `pyrefly.toml` are not edited, and no suppression comment (`# noqa`,
  `# type: ignore`, `# pyrefly: ignore`) is added, without asking first: fix
  the code, or show a minimal repro that the checker is wrong.
- **Parse, don't validate.** Input is parsed once, at the edge, into a type
  that cannot hold a bad value: TOML and JSON into frozen `msgspec.Struct`s,
  SDMX into sdmxlib's model, our own findings into frozen `attrs` classes.
  Past the edge, code trusts its types and re-checks nothing.
- **sdmxlib does the SDMX.** Downloading, reading, the migration plan and
  its application (`sl.migration`), submitting to FMR and diffing all go
  through sdmxlib's public API. A defect or a missing capability in sdmxlib
  is an issue on StatCat-Suite/sdmxlib, not a workaround here. A
  rule we write ourselves (`rules.OURS`) says so in its `driven_by`.
- **Never replace in a shared FMR.** Loading replaces what an agency
  maintains, so only the local container (`just fmr-up`) is replaced in:
  `verify` refuses any other, and `deploy` to any other only adds what it
  does not hold (`FmrRegistry.submit(only=)`), agencies to an agency scheme
  it holds included, after a dry run and a typed confirmation (`fmr.Write`).
  Nothing a shared FMR holds changes. The `replace` action is sent to one
  only for a URN it does not hold (`FmrRegistry.submit(replace=)`), where
  FMR adds a version beside the ones it holds: a version answered `replace`
  (`fmr.held-version`), or one of an artefact the migration brings more than
  one version of, and only in a run assessed against that FMR.
- **Do not trust a 200 from FMR.** Compare the URNs its submission report
  accepted with what was sent.
- **No secrets in the repo.** A sources file names environment variables;
  values live in `.env` (gitignored).
- **CLI is typer.** Commands end through `cli._fail`, not by raising
  `typer.Exit`, so a command's docstring stays its help text. Declare each
  parameter inline as `Annotated[T, typer.Option(...)]`: typer does not look
  through a `type X = Annotated[...]` alias and silently drops its options.

## Testing

```bash
just ci          # lint, checkfmt, typecheck, yamllint, unit tests, docs build
just test-fmr    # tests marked `fmr`, against `just fmr-up`
```

Mark every test `unit`, `fmr` or `live` (`strict = true` refuses others).
Warnings are errors.

## Commits

Conventional commits, `type(scope): subject`, with the GitHub issue as
`(GH-N)` at the end when there is one. git-cliff builds `CHANGELOG.md` from the
subjects: `feat`, `fix`, `docs`, `perf`, `refactor`, `test`, `chore`; `!` marks
a breaking change; `ci`, `chore(release)` and merges are skipped.

Nothing is signed with Claude: commit messages carry no `Co-Authored-By`
trailer, and pull request descriptions, issues and comments carry no
"Generated with Claude Code" footer.

## Where things are

- Repository: github.com/StatCat-Suite/sdmxlib-migrate.
- `src/sdmxlib_migrate/` — `config.py` (the sources file: sources, target; and `agencies.toml`),
  `profiles.py` (what a source's software does beyond SDMX: `dotstat`),
  `pull.py` (sdmxlib's byte-faithful download, where it lives; a registry
  deployed to is pulled the same way, into `registry.<name>/`),
  `holdings.py` (a pull read as one message), `rules.py` (sdmxlib's
  rule catalogue for the workbook, our own few rules, sdmxlib's target), `assess.py`
  (`sl.migration.plan` as the workbook's findings, given what a registry
  holds when assessed `--against` it),
  `assessment.py` (findings: automatic / decision / other, per source),
  `answers.py` (a source's answers; `answers-<source>.toml`, the file
  that keeps them for review; `answers-catalogue.toml`, answered once for
  every source and inherited), `catalogue.py` (every source together: shared
  questions, artefacts held differently, the catalogue template), `workbook.py` (one decisions workbook per
  source, and reading the answers back), `apply.py` (the answers through `Plan.apply`, each
  artefact's fate and what the load should expect), `renames.py` (the
  rename map: each source URN with its URN in the target), `fmr.py` (a
  connection: one `FmrRegistry` to load and read back through REST v2, and how
  it may be written: replaced in locally, added to elsewhere), `load.py`
  (`verify`, sdmxlib's FMR harness: submit, read back, `sl.diff`, score the
  predictions), `deploy.py` (the dry run against an FMR, then the
  load; several sources as one, `apply.together`), `cli.py`.
- `tests/fixtures/dotstat/` — a tiny SDMX 2.1 .Stat space with one artefact per case,
  served by a mock NSI (`tests/fixture.py`); `tests/fake_fmr.py` is a fake FMR
  doing what 12.5.0 was seen to do.
- `deploy/fmr/compose.yaml` — the local FMR, image pinned.
- `examples/` — a sources file and agency names for SIS-CC's public .Stat
  demo, to copy; `examples/siscc-demo/`, the tutorial's own: sources, a name
  for every agency (placeholders) and an answer to every policy.
  `tests/test_config.py` parses them all.
- `docs/` — the site, built by Zensical from `mkdocs.yml` (`just docs`,
  `just docs-build`); `docs/tutorial.md` is the SIS-CC demo end to end. Its
  suite block is copied from the StatCat Suite hub, not edited here.
- `data/` — pulls, runs and reports, gitignored.
