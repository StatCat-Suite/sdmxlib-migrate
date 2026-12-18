# Contributing

## How to contribute

Open an [issue](https://github.com/StatCat-Suite/sdmxlib-migrate/issues) to
report a bug or propose a change, and discuss it there before writing a large
pull request. If you do not have write access, GitHub forks the repository
when you edit a file, and you send the pull request from your fork.

Everyone taking part follows the [Code of Conduct](CODE_OF_CONDUCT.md).

**Do not report a security issue in public.** See [SECURITY.md](SECURITY.md).

A problem in how SDMX is read, planned, migrated, submitted or compared
belongs to [sdmxlib](https://github.com/StatCat-Suite/sdmxlib/issues): this
tool does none of that itself, and does not work around sdmxlib.

## Before you open a pull request

- **Run `just ci` and read its last line.** It runs lint, the format check,
  pyrefly, yamllint and the unit tests, as GitHub does. `just test-fmr` runs
  the tests that need the local FMR (`just fmr-up`).
- **Write commits as conventional commits** that name the issue:
  `fix(apply): keep the archive when nothing is left out (GH-12)`. The type
  decides where the change lands in the changelog; a `!` after the type or
  scope marks a breaking change.
- **Fix a lint or type finding in the code.** A suppression comment
  (`# noqa`, `# pyrefly: ignore[...]`) needs the maintainer's agreement, and
  `ruff.toml` and `pyrefly.toml` are changed only after discussion.
- **Mark every test** `unit`, `fmr` or `live`. Warnings are errors.

[CLAUDE.md](CLAUDE.md) holds the project's rules and where things are.
