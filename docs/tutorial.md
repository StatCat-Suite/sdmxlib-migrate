# Tutorial: migrating the SIS-CC demo

This tutorial takes one real source through every step: SIS-CC's public
.Stat Suite demo space, about 3,100 SDMX 2.1 structures, migrated to SDMX
3.0 and loaded into an FMR 12.5.0 on your machine. Nothing in it writes to a
registry anyone else uses.

Everything it needs is in the repository, under
[`examples/siscc-demo/`](https://github.com/StatCat-Suite/sdmxlib-migrate/tree/main/examples/siscc-demo):

| File | What it is |
|---|---|
| `sources.toml` | The source, the target (FMR 12.5.0) and the local FMR |
| `agencies.toml` | A name for each agency the demo does not name (placeholders) |
| `answers-siscc-demo.toml` | An answer to every policy the assessment asks |

The numbers below are from the demo as pulled on 2026-12-18, with sdmxlib
0.103.0. The demo space changes, so yours will differ a little.

## Before you start

Clone the repository and work from its root:

```bash
git clone https://github.com/StatCat-Suite/sdmxlib-migrate
cd sdmxlib-migrate
uv sync
export SDMXLIB_MIGRATE_CONFIG=examples/siscc-demo/sources.toml
```

`SDMXLIB_MIGRATE_CONFIG` names the sources file, so no command below needs
`-c`. Start the local FMR, and give the tool its password (the container's
default is `password`):

```bash
echo 'FMR_PASSWORD=password' >> .env
just fmr-up
uv run sdmxlib-migrate fmr info
```

```
FMR 12.5.0 at http://127.0.0.1:8180
```

!!! note "An empty FMR"
    Start from an empty container to see what the tutorial describes:
    `just fmr-reset`, then `just fmr-up`. What an FMR already holds changes
    what it accepts.

## 1. Pull

```bash
uv run sdmxlib-migrate pull
```

`pull` copies every structure the source serves into
`data/raw/siscc-demo/<when>/`, one file per kind (`codelist.xml`,
`dataflow.xml`, …), byte for byte and with a digest each. Every later step
reads the pull and never the source, so a step can be re-run and gives the
same result.

A source can fail to serve something. On 2026-12-18 the demo refused one
hierarchical codelist; `pull` reports it and exits non-zero, and the pull is
kept. `assess` lists it as blocked, so it is not forgotten.

## 2. Assess

```bash
uv run sdmxlib-migrate assess
```

```
siscc-demo: 3094 artefacts; 2051 decision, 4221 automatic, 84 other
  data/assess/siscc-demo@20261218T215234Z~sdmxlib-0.103.0~fmr-12.5.0/decisions-siscc-demo.xlsx
```

`assess` asks sdmxlib to plan the migration and writes the plan as a
workbook. The directory's name is the **run**: the pull, the sdmxlib version
and the target. The same three give the same run.

The workbook has a sheet for each kind of finding:

| Sheet | Rows | What it holds |
|---|---|---|
| Policies | 11 | One question per rule, answered once for every artefact the rule finds |
| Decisions | 2,040 | The same questions, one row per artefact, each following its policy |
| Automatic | 4,221 | Changes that need no answer, with the value before and after |
| Other | 84 | What blocks, and what is only worth knowing |
| Rules | 24 | Each rule: what it is and what drives it |

### What "2,051 decisions" means

It means 11 answers. Every one of the 2,040 rows on the Decisions sheet sits
under a policy and follows it. A row is answered on its own only when one
artefact should be an exception.

| Policy | Artefacts | The question |
|---|---|---|
| `version.non-final` | 1,661 | Not final in 2.1: a draft, or final, in 3.0? |
| `fmr.actual-constraint` | 256 | FMR refuses actual data constraints: leave them out? |
| `fmr.id-case` | 35 | FMR upper-cases an id: rename it first? |
| `fmr.version-increment` | 31 | A version numbered below the step its change needs: renumber it? |
| `version.semantic-non-final` | 27 | `1.0.0` marked not final: a draft? |
| `fmr.empty-constraint` | 13 | A constraint that constrains nothing: leave it out? |
| `fmr.unstable-reference` | 9 | A final artefact references a draft: which one moves? |
| `version.semantic-clash` | 5 | Held at `1.0` and at `1.0.0`: what does `1.0` become? |
| `fmr.partial-codelist` | 1 | A partial codelist: strip the flag, or leave it out? |
| `version.external` | 1 | Referenced and not in the source: which version to name? |
| `fmr.repeated-concept` | 1 | A metadata structure FMR refuses: leave it out? |

sdmxlib recommends an answer for eight of them. The other three
(`version.semantic-clash`, `version.external`, `fmr.repeated-concept`) have
no safe default and wait for a person.

One policy carries most of the migration. `version.non-final` covers four
artefacts in five, and decides whether they arrive as `1.0.0-draft` or
`1.0.0`: the URN everything else will use for them.

### What blocks

The Other sheet lists what stops `apply`. For the demo that is the agencies
with no name: SDMX requires a name for each agency an agency scheme
declares, FMR must declare every agency that maintains something, and the
demo does not publish most of theirs. Each one is a row,
`agency.unnamed`, until `agencies.toml` names it.

`examples/siscc-demo/agencies.toml` names them all, with placeholders:

```toml
"STATSNZ" = { en = "STATSNZ (placeholder name)" }
"OECD.WISE" = { en = "OECD.WISE (placeholder name)" }
```

That is enough to practise with. In a real migration each name comes from
the agency's owner.

## 3. Answer

There are two ways to answer, and they are interchangeable:

- in the workbook, on the Policies sheet (and the Decisions sheet for an
  exception), then `sdmxlib-migrate answers <workbook>` to export the
  answers as text;
- in `answers-<source>.toml` directly, which is what gets reviewed in a pull
  request and kept with the deployment.

The example's answers file has an entry per policy:

```toml
# version.non-final, for 1661 artefact(s): Non-final version: the answer for every artefact below, unless a row answers it.
# draft (recommended); final; omit
[policies."siscc-demo:version.non-final:policy"]
choice = "draft"
decided_by = "sdmxlib"
```

It takes sdmxlib's recommendation for seven policies. These are the ones it
decides for itself, each with its reason in `notes`:

| Policy | Choice | Why |
|---|---|---|
| `fmr.partial-codelist` | `strip`, not the recommended `omit` | A data structure references the codelist. Left out, that reference dangles and FMR refuses the data structure. |
| `version.semantic-clash` | `bump` | Keeps both contents: `1.0` moves to the next free minor version. |
| `version.external` | `draft` | Its owner's other metadata structures are drafts. |
| `fmr.repeated-concept` | `omit` | FMR refuses it as it is; fixing it is its owner's. |

And one exception, a row answered apart from its policy:

```toml
[questions."siscc-demo:version.semantic-clash@urn:sdmx:org.sdmx.infomodel.codelist.Codelist=CH1:CL_UNIT_MULT(1.1)"]
choice = "keep-semantic"
decided_by = "practice run"
notes = "1.1 and 1.1.0 are equal, so one is enough."
```

Answers belong to a run. To use the example's answers with your own pull,
assess again and carry them over:

```bash
uv run sdmxlib-migrate assess --from examples/siscc-demo
```

```
siscc-demo: 3094 artefacts; 2051 decision, 4221 automatic, 84 other; answers carried from examples/siscc-demo/answers-siscc-demo.toml
```

The workbook in the run's directory is now answered. This is also how
answers survive a new pull or a new sdmxlib: `assess --from <previous run>`.

!!! tip "Try your own answer"
    Change `version.non-final` to `final` in a copy of the answers file and
    run the next step again. The rename map shows what moved.

## 4. Apply

```bash
RUN="data/assess/siscc-demo@20261218T215234Z~sdmxlib-0.103.0~fmr-12.5.0"
uv run sdmxlib-migrate apply "$RUN/decisions-siscc-demo.xlsx"
```

```
siscc-demo for fmr-12.5.0: 2830 migrated, 264 left out
  added by sdmxlib: 10
  left out by fmr.actual-constraint: 256
  left out by fmr.empty-constraint: 6
  left out by version.semantic-clash: 1
  left out by fmr.repeated-concept: 1
  identity: 117 kept, 2713 changed (32 id, 2713 version)
```

`apply` rebuilds the plan with the answers and writes, under
`data/apply/<run>/siscc-demo/`:

| Path | What it is |
|---|---|
| `structures/` | Each migrated artefact as SDMX-ML 3.0, one file each, by kind |
| `archive/` | What was left out, as pulled, so nothing is lost |
| `renames.csv`, `renames.json` | The rename map |
| `apply.json` | Each artefact's fate and why |

### The rename map

Every source URN, with its URN in the target. It is what anything outside
the catalogue needs to follow the migration: data, dataflow subscriptions,
links.

| Source | Target | Why |
|---|---|---|
| `CH1:CL_DECIMALS(1.0)` | `CH1:CL_DECIMALS(1.1.0)` | `version.semantic-clash`, bumped clear of `1.0.0` |
| `LU1:CL_Transaction(1.0)` | `LU1:CL_TRANSACTION(1.0.0-draft)` | `fmr.id-case` and `version.non-final` |
| `CA1:CL_UNIT_MEASURE(1.5)` | `CA1:CL_UNIT_MEASURE(2.0.0)` | `fmr.version-increment`: it removes codes from 1.2 |
| `OECD:CS_CRS1(1.0)` | `OECD:CS_CRS1(1.0.0-draft)` | `fmr.unstable-reference`: it references a draft |
| `CH1:CL_UNIT_MULT(1.1)` | left out | The exception above; references name `1.1.0` |

References follow: an artefact that referenced `LU1:CL_Transaction(1.0)`
now references `LU1:CL_TRANSACTION(1.0.0-draft)`.

Of the versions, 1,423 two-part versions became drafts and 1,286 became
final, which is `version.non-final` at work. The ten artefacts sdmxlib added
are agency schemes: FMR looks an agency up in its parent's scheme.

## 5. Deploy

```bash
just deploy "$RUN/decisions-siscc-demo.xlsx"
```

`deploy` goes to `local` unless told otherwise, and starts with a dry run,
which only reads:

```
siscc-demo to local (FMR 12.5.0 at http://127.0.0.1:8180), dry run: 663 new, 2172 identical, 5 changed
  changed SDMX:AGENCIES(1.0): AgencyScheme.name (languages): ['ar', 'en', 'fr'] → ['en']
  …
  deploying replaces: sends all 2840, as local is on this machine
  data/deploy/<run>/siscc-demo/local/dry-run.json
Type local to send 2840 artefacts to http://127.0.0.1:8180; anything else stops:
```

Each artefact is looked up in the FMR and found **new**, **identical**,
**changed** or **unread**, and a changed one is listed with the first thing
that differs. This dry run is against an FMR that held an earlier load;
into an empty one nearly everything is new.

Type the FMR's name and the load begins: one artefact at a time, then each
one read back and compared with what was sent. For the demo that takes
about half an hour.

```
siscc-demo into FMR 12.5.0: 2840 artefacts; 648 accepted, 2172 unchanged, 20 refused
  held 2820; identical to what was sent 2549
  sdmxlib's predictions: 2834 of 2840 right
    of which refused only because what they reference was refused: 14
    predicted accepted, got refused: AU1:CS_ATTRIBUTE(1.0.3) Version is lower then the expected version of 1.1.0
    …
  data/deploy/<run>/siscc-demo/local/load~fmr-12.5.0.json
```

That report is from an FMR that already held most of the demo, so most of
it reads `unchanged`; into an empty one they are `accepted`.

### Reading the report

- **accepted, unchanged, refused** are FMR's verdicts. The tool does not
  trust a 200: it compares the URNs FMR's report accepted with what was
  sent.
- **identical to what was sent** counts what reads back with no difference
  at all. The rest differ as sdmxlib predicted FMR would change them, such
  as a text format FMR writes its own way.
- **predictions** is the check on sdmxlib itself. A refusal it did not
  predict, or a difference no rule covers, is a gap in sdmxlib's knowledge
  of FMR, and an issue for
  [sdmxlib](https://github.com/StatCat-Suite/sdmxlib/issues).

The demo's six unpredicted refusals show what a load teaches that a plan
did not:

| Refused | FMR's reason |
|---|---|
| `AU1:CS_ATTRIBUTE(1.0.3)` | A patch version that adds a concept; FMR wants `1.1.0` |
| `EC_ECFIN:CS_NA(1.12.0)` | A minor version that changes representations; FMR wants `2.0.0` |
| `CH1:CL_FREQ(2.2.0)` | The `bump` answer put older content after `2.1.0`, which reads as codes removed |
| `CH1:DSD_LIK_2020(1.0.0-draft)` | An attribute with the id `TIME_PERIOD`, which FMR reserves |
| `NL1:CR_DF_RKRF_CBS_AGE`, `NL1:CR_DF_RKRF_CBS_EDU` | A constraint naming a code its codelist does not hold |

The third is a consequence of an answer: `bump` suited four of the five
clashing codelists and not `CH1:CL_FREQ`. The way on is back at step 3:
answer that one row differently (`keep-semantic`, or `omit`), then apply
and deploy again. That loop, answer, apply, rehearse, is the work of a
migration.

## Deploying to a shared FMR

Everything above replaced what the local FMR held. An FMR anyone else uses
is never replaced in. Name it in the sources file:

```toml
[registries.staging]
url = "https://fmr.example.org"
user = "deployer"
credential_env = "STAGING_FMR_PASSWORD"
```

```bash
uv run sdmxlib-migrate deploy "$RUN/decisions-siscc-demo.xlsx" --to staging
```

The password is read from the environment variable `credential_env` names.

To any FMR that is not on this machine, `deploy` only **adds**: what the
FMR does not hold, and agencies to an agency scheme it holds. What it holds
with other content is reported as changed and left for a person.

Adding has one rule to plan around. Once FMR holds an artefact at a stable
version (`1.0.0` and up), it refuses every other version of it under
append. A catalogue with several stable versions of one artefact cannot be
added one version at a time: of the demo's 2,840 artefacts, some 660 are
such a version or reference one. The dry run lists them before anything is
sent.

## Where to go from here

- Run it on a source of your own: copy `examples/sources.toml` and
  `examples/agencies.toml` beside your work and name your source.
- With two or more sources, `sdmxlib-migrate catalogue` shows the questions
  they share and writes `answers-catalogue.toml`, which answers once for
  all of them.
- The [README](https://github.com/StatCat-Suite/sdmxlib-migrate#readme)
  describes each command and file in full.
