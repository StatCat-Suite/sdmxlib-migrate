# sdmxlib-migrate

[![Docs](https://github.com/StatCat-Suite/sdmxlib-migrate/actions/workflows/docs.yml/badge.svg)](https://statcat-suite.github.io/sdmxlib-migrate/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)

Migrate an SDMX catalogue to a target: SDMX 3.0, and a registry such as the
Fusion Metadata Registry (FMR). It is the workflow around
[sdmxlib](https://github.com/StatCat-Suite/sdmxlib)'s migration planner
(`sl.migration`): read every structure a source holds, plan what the target
changes for it, let the people who own it decide what needs a person, apply
those answers, and take the result to the registry.

Status: alpha. Built for .Stat Suite data spaces moving from SDMX 2.1 (NSI)
to FMR, and works with any SDMX REST 2.1 source.

## The flow

```
pull ──► assess ──► answer ──► apply ──► deploy
 │         │          │          │          │
 │         │          │          │          └─ dry run against the FMR, then load and read back
 │         │          │          └─ structures for the target, the archive, the rename map
 │         │          └─ the decisions workbook (Excel) or answers file (TOML)
 │         └─ sdmxlib's plan: automatic changes, decisions, what blocks
 └─ a byte-faithful copy of every structure the source holds
```

- **pull** keeps exactly what the source served, with a digest per file, so
  every later step can be re-run from it.
- **assess** plans the migration with sdmxlib and writes one decisions
  workbook per source: policies (one answer for every artefact a rule finds),
  per-artefact decisions, the automatic changes, and what is blocked and why.
- **answer** in the workbook, or in a TOML answers file you can review in a
  pull request. `answers-catalogue.toml` answers once for every source.
- **apply** rebuilds the plan with the answers and writes the migrated
  structures, an archive of what was left out, and the **rename map**: each
  source URN with its URN in the target.
- **deploy** compares with what the target FMR holds, asks you to confirm,
  loads, and reads everything back to check FMR kept what was sent.
- **verify** is sdmxlib's own conformance check against a local FMR: does FMR
  do what sdmxlib predicts?

## Install

Needs Python 3.14 and [uv](https://docs.astral.sh/uv/); Docker for the local
FMR, and [just](https://just.systems/) for its recipes.

```bash
uv tool install git+https://github.com/StatCat-Suite/sdmxlib-migrate
sdmxlib-migrate --help
```

## A worked example

[`examples/`](examples) migrates SIS-CC's public .Stat Suite demo space to
FMR 12.5.0. Copy the two files beside your work, as `sources.toml` and
`agencies.toml`, or point at them with `-c examples/sources.toml`.

```bash
sdmxlib-migrate pull -c examples/sources.toml     # data/raw/siscc-demo/<when>/
sdmxlib-migrate assess -c examples/sources.toml   # data/assess/<run>/decisions-siscc-demo.xlsx
```

The demo space holds about 3,100 artefacts. Assessing it gives 11 policies
to answer (some 2,000 per-artefact decisions, each following its policy),
4,200 automatic changes, and a list of what blocks: among them the 45
agencies FMR must declare, which the demo does not name. Name them in
`agencies.toml`, answer the workbook, then:

```bash
sdmxlib-migrate answers data/assess/<run>/decisions-siscc-demo.xlsx -c examples/sources.toml
sdmxlib-migrate apply data/assess/<run>/answers-siscc-demo.toml -c examples/sources.toml
```

(On 2026-12-18 the demo's own NSI failed to serve one hierarchical
codelist. `pull` reports it and exits non-zero; `assess` lists it as a
blocked finding.)

The [tutorial](https://statcat-suite.github.io/sdmxlib-migrate/tutorial/) walks through all of it, into a local FMR,
with the files in [`examples/siscc-demo/`](examples/siscc-demo): a sources
file, a name for every agency (placeholders) and an answer to every policy.
`just docs` serves it as a site.

## Assessing

```bash
sdmxlib-migrate pull siscc-demo
sdmxlib-migrate assess siscc-demo
```

`assess` writes `data/assess/<run>/decisions-<source>.xlsx` and
`summary.json`. The run id names the pulls, the sdmxlib version and the
target it was computed from, so the same inputs give the same run. After a
new pull, carry the answers already given into the new workbooks:

```bash
sdmxlib-migrate assess --from data/assess/<previous run>
```

### Against a registry that already holds artefacts

A registry that other sources were deployed to holds artefacts this source
also has, often at another version. Assess against it:

```bash
sdmxlib-migrate assess siscc-demo --against staging   # a name under [registries], or local
```

`--against` pulls everything the registry holds, as `pull` does a source,
into `data/raw/registry.<name>/<started>/`, and gives it to sdmxlib's plan.
The plan then asks `fmr.held-version` about each version the registry does
not hold of an artefact it holds at a stable version: send it under
`replace`, where FMR adds it beside the versions it holds, or leave it out
with what references it. sdmxlib recommends neither. The other version
rules judge against the registry too (`fmr.lower-version`,
`fmr.version-increment`).

The run id ends `~against-<name>@<pull>`, so `apply`, `answers` and `deploy`
read the same registry pull the answers were given against, offline.

## The answers file

Owners answer in the workbook; the answers are kept as text, to review in a
pull request and commit with the deployment:

```bash
sdmxlib-migrate answers data/assess/<run>/decisions-siscc-demo.xlsx
# writes answers-siscc-demo.toml beside it
```

`answers-<source>.toml` is keyed as the workbook is: each policy and
question by key, with `choice` (an option id, or `follow-policy`),
`decided_by` and `notes`, and `held_back`, the automatic changes not to
apply. Each entry is commented with what was asked and what it offers, and
each open one is commented out: uncomment it and give its choice to answer
without Excel. `apply`, `deploy` and `assess --from` take either; when a
directory holds both for a source and they answer differently, `assess
--from` refuses rather than pick one.

## Answering once for every source

Sources share artefacts: a design space and its release space, a shared
space that others reference. Answered differently in two workbooks, one
artefact gets two identities. `answers-catalogue.toml`, beside the sources
file, answers once for all: keyed as a source's answers file is, less the
`<source>:` that begins each key (`version.non-final:policy`,
`fmr.id-case@urn:…`). Each source inherits what it does not answer itself:
its own answer to a question first, then the catalogue's, then its own
policy, then the catalogue's. Workbooks are written with what is inherited
filled in; what reads back as the catalogue's is never exported as the
source's own.

```bash
sdmxlib-migrate catalogue --from data/assess
```

reads every source together and reports the questions asked in more than
one (and where their answers differ), the artefacts held by more than one
source with different content (with `sl.diff`'s paths), and catalogue
entries no source asks any more. It also writes `answers-catalogue.toml`
with every shared question it does not yet answer commented out, to fill
and copy beside the sources file.

An artefact held differently blocks only where one registry receives two of
the sources that hold it: each `[registries.<name>]` may list its `sources`
(every source when left out), and `deploy` refuses a source its registry
does not receive. Nothing chooses between them: `catalogue` ends with an
error naming each blocking conflict, until the sources agree or no
registry receives both.

## Applying the answers

```bash
sdmxlib-migrate apply data/assess/<run>/decisions-siscc-demo.xlsx
sdmxlib-migrate apply answers-siscc-demo.toml       # the same, from the answers file
```

It refuses while a question is open, or an agency sdmxlib must declare has
no name in agencies.toml, or the answers were given for another run, target
or sdmxlib, naming every entry; otherwise it writes
`data/apply/<run>/<source>/structures/` (one SDMX-ML file per artefact, in the
target's version), `archive/`, `apply.json` (every artefact's fate and
why), and the **rename map**: `renames.csv` and `renames.json`, each source
URN with the URN the target registry holds it under (what sdmxlib migrated
it to, then what FMR does to that: it upper-cases ids), which parts of its
identity changed, or why it was left out; the JSON adds a summary by agency
and class. When a data space's structures move and its data stays, this is
what re-links the data and re-points every consumer holding a URN or a
`flowRef`.

## Deploying

```bash
just deploy data/assess/<run>/decisions-siscc-demo.xlsx           # to the local FMR
sdmxlib-migrate deploy <answers> --to staging                     # a name under [registries]
```

First a dry run, which writes nothing: each artefact is looked up where the
FMR would hold it, and found new, identical (differing only as sdmxlib
predicts FMR to), changed, or unread; an agency scheme the FMR holds
without every agency the migration declares is found to add agencies. It
also says what sdmxlib expects FMR to refuse of what would be sent. It goes
in `data/deploy/<run>/<source>/<to>/dry-run.json`. Then it asks for the FMR's
name to be typed (or `--confirm <name>`), loads, and reads back as `verify`
does.

The local FMR is replaced in. Any other FMR is only **added to**: only what
it does not hold is sent, and nothing it holds is replaced; the load's
report is of what was sent. If it holds any of the migration with other
content (another source's version, or one changed there), the deploy stops
after the dry run, naming each, and sends nothing: what references it would
load against content it was not made for, and which is right is a person's
call.
Agencies are added to an agency scheme it holds, `SDMX:AGENCIES` among
them, and every agency it declares stays as it is.

A run assessed against the FMR it is deployed to (`assess --against`) sends
under `replace` each version answered so (`fmr.held-version`), and each
version of an artefact an earlier deploy of the run added, where append
would refuse it. Everything else goes under `append`: sdmxlib itself sends a
later stable version of an artefact the load adds under `replace`
(`FmrRegistry.submit`). Only a URN the
FMR does not hold is sent under `replace`, so nothing it holds changes, and
the dry run lists what goes under `replace`. The deploy pulls the registry
again first. If it has taken a version since the assessment, of an artefact
the deploy sends another version of, no answer was given knowing of it: the
deploy stops, sends nothing, and says to assess again with `--against` and
`--from`. A run assessed against one registry deploys to that registry and
to `local`.

Adding is stricter than replacing. FMR refuses, under append, any version
of an artefact it already holds at a stable version (`1.0.0` and up, no
suffix), so of two stable versions of one artefact the second is refused,
with what references it. It also refuses what references an artefact that
is neither sent nor held. sdmxlib predicts these (`fmr.append-held`,
`fmr.append-reference`), and the dry run lists them before anything is
sent. `assess --against` is the way to send such a version. The dry run compares what the FMR holds with what sdmxlib expects it
to hold when added to, so an agency scheme that keeps its own agencies is
identical, not changed.

### Several sources into one registry

FMR refuses a stable version lower than the highest it holds of the
artefact in the same major, under append and under replace: once it holds
`1.1.0`, it never takes `1.0.0`. So sources that hold one artefact at
different versions can block each other deployed one after the other. If one
holds a codelist at `1.0` and `1.1` and another only at `1.1`, the first
must go first; if the second also holds another codelist below the first's
version, it must go first too, and no order works.

Deploy them as one load instead:

```bash
sdmxlib-migrate deploy data/assess/<run a>/answers-a.toml data/assess/<run b>/answers-b.toml --to staging
```

Each source keeps its own run and answers; only the load is shared
(`sl.migration.combine`). It sends the versions of each artefact in
ascending order, whichever source holds them, and an artefact several hold
with the same content once. One two of them hold with other content stops
the deploy, naming it, as `catalogue` does: nothing chooses between them.
They must all be assessed against the same copy of the registry
(`assess --against`), or none. The dry run and the load report say what
each source brought, and go in `data/deploy/together/<when>/<to>/`, with
`runs.json` naming the runs.

## Verifying sdmxlib against a local FMR

The strong test of sdmxlib's FMR rules: load a source and see whether FMR
does what sdmxlib predicted. This tests sdmxlib, not a migration.

```bash
echo 'FMR_PASSWORD=password' > .env   # the container's default; .env is gitignored
just fmr-up
just verify siscc-demo                 # report in data/verify/<source>@<pull>/load~fmr-<version>.json
sdmxlib-migrate verify siscc-demo --keep   # also send what FMR is predicted to refuse
```

It migrates the source at sdmxlib's recommendations, sends it with sdmxlib's
`FmrRegistry.submit`, reads each artefact back as SDMX 3.0, and reports
FMR's verdicts, what it changed (`sl.diff`), and which of sdmxlib's
predictions were wrong. An agency with no name in agencies.toml is left out,
with what it maintains. It replaces what FMR holds, so it refuses an FMR
that is not on this machine.

## The sources file

`sources.toml` names the sources to migrate, what they migrate to, the local
FMR (`[fmr]`), and the FMRs deployed to (`[registries.<name>]`, each with
`url`, `user`, `credential_env` and optionally `sources`). Beside it,
`agencies.toml` holds the names of the agencies sdmxlib declares, which a
source does not always publish: decisions, not sources, so they are kept
apart. See [`examples/`](examples) for both, commented.

A source with no profile is read as SDMX alone. `profile = "dotstat"` adds
what .Stat Suite does beyond it: a 501 from NSI means none held, a DSD's
`METADATA` annotation references its MSD, and each annotation type in use is
reported, since .Stat acts on several. Credentials stay out of the file: it
names the environment variable that holds each one, and the values go in
`.env` (gitignored), which `just` loads.

```bash
sdmxlib-migrate sources
```

### Leaving an agency out

Some of what a source holds is not meant to move: test and training
agencies, and artefacts a tool keeps for itself. Most .Stat Suite spaces
hold four codelists under an agency `MA` (`CL_UPDATE_STATUS`,
`SDMX_H_PERIODS`, `SDMX_M_PERIODS`, `SDMX_Q_PERIODS`), which no agency
scheme declares and nothing references. They look like the bookkeeping of
.Stat's mapping tooling, not content an agency maintains, and since `MA` has
no name, `apply` stops at `agency.unnamed` until one is invented for it.

Nothing is left out by default. To leave an agency out, name it in the
source's `test_agencies`:

```toml
[[sources]]
id = "siscc-demo"
url = "https://nsi-demo-stable.siscc.org/rest"
profile = "dotstat"
test_agencies = ["MA"]
```

`assess` then lists each artefact the agency maintains on the Automatic
sheet, as `agency.omitted` ("maintained by MA, which the caller leaves
out"), and `apply` leaves them out and keeps them, as pulled, under
`archive/`. The agency needs no name in `agencies.toml`.

Two things to check before relying on it:

- **What references them goes too.** An artefact that references one left
  out is left out as well, and so on, so the result never names something
  it does not hold. Each is its own `agency.omitted` row, saying what it
  references. Read those rows: for `MA` there should be none beyond the
  four codelists. A data structure among them means the space uses what
  you took for bookkeeping, and the agency should stay.
- **A sub-agency is named in full.** `"CA1.TEST"` leaves out that agency;
  naming `CA1` does not leave out its sub-agencies.

To bring an agency back, take it off the list and assess again.

## The local FMR

```bash
just fmr-up      # start it (127.0.0.1:8180) and wait until it answers
sdmxlib-migrate fmr info
just fmr-down    # stop it; `just fmr-reset` also discards what was loaded
```

`verify` never goes to a shared or production FMR: it replaces what an
agency maintains there, and `deploy` only adds to one. The image is pinned
exactly in `deploy/fmr/compose.yaml` (override with `FMR_IMAGE`). The `fmr-*`
recipes use `docker compose` where it is installed, and otherwise run the
same container with plain `docker` (a bare Docker CLI, as with Colima). FMR
is free to use under the BIS SDMX Community Tools Public License.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Licensed under
[Apache-2.0](LICENSE).
