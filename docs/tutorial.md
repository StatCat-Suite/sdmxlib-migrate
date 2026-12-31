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
0.105.0. The demo space changes, so yours will differ a little.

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
siscc-demo: 3094 artefacts; 2060 decision, 4221 automatic, 84 other
  data/assess/siscc-demo@20261218T215234Z~sdmxlib-0.105.0~fmr-12.5.0/decisions-siscc-demo.xlsx
```

`assess` asks sdmxlib to plan the migration and writes the plan as a
workbook. The directory's name is the **run**: the pull, the sdmxlib version
and the target. The same three give the same run.

The workbook has a sheet for each kind of finding:

| Sheet | Rows | What it holds |
|---|---|---|
| Policies | 13 | One question per rule, answered once for every artefact the rule finds |
| Decisions | 2,047 | The same questions, one row per artefact, each following its policy |
| Automatic | 4,221 | Changes that need no answer, with the value before and after |
| Other | 84 | What blocks, and what is only worth knowing |
| Rules | 26 | Each rule: what it is and what drives it |

### What "2,060 decisions" means

It means 13 answers. Every one of the 2,047 rows on the Decisions sheet sits
under a policy and follows it. A row is answered on its own only when one
artefact should be an exception.

| Policy | Artefacts | The question |
|---|---|---|
| `version.non-final` | 1,661 | Not final in 2.1: a draft, or final, in 3.0? |
| `fmr.actual-constraint` | 256 | FMR refuses actual data constraints: leave them out? |
| `fmr.id-case` | 35 | FMR upper-cases an id: rename it first? |
| `fmr.version-increment` | 32 | A version numbered below the step its change needs: renumber it? |
| `version.semantic-non-final` | 27 | `1.0.0` marked not final: a draft? |
| `fmr.empty-constraint` | 13 | A constraint that constrains nothing: leave it out? |
| `fmr.unstable-reference` | 9 | A final artefact references a draft: which one moves? |
| `version.semantic-clash` | 5 | Held at `1.0` and at `1.0.0`: what does `1.0` become? |
| `fmr.constraint-code` | 5 | A constraint names a code its codelist lacks: take the value out? |
| `fmr.partial-codelist` | 1 | A partial codelist: strip the flag, or leave it out? |
| `version.external` | 1 | Referenced and not in the source: which version to name? |
| `fmr.repeated-concept` | 1 | A metadata structure FMR refuses: leave it out? |
| `fmr.time-period-id` | 1 | An attribute with the id `TIME_PERIOD`, which FMR reserves: leave the data structure out? |

sdmxlib recommends an answer for eight of them. The other five
(`version.semantic-clash`, `version.external`, `fmr.constraint-code`,
`fmr.time-period-id`, `fmr.repeated-concept`) have no one safe default and
wait for a person.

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

!!! tip "An agency nobody owns"
    One of them, `MA`, maintains four codelists that .Stat's tooling keeps
    for itself. Rather than invent a name for it, a source can leave it
    out: `test_agencies = ["MA"]` in the sources file. The
    [README](https://github.com/StatCat-Suite/sdmxlib-migrate#leaving-an-agency-out)
    says what that does and what to check. The tutorial keeps `MA`, so its
    numbers include those four.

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
| `version.semantic-clash` | `bump` | Keeps both contents: `1.0` moves to the next free minor version, or the next major where FMR would refuse the minor. |
| `version.external` | `draft` | Its owner's other metadata structures are drafts. |
| `fmr.repeated-concept` | `omit` | FMR refuses it as it is; fixing it is its owner's. |
| `fmr.time-period-id` | `omit` | The same. |
| `fmr.constraint-code` | `strip` | Keeps each constraint, without the values FMR cannot resolve. |

And three exceptions, rows answered apart from their policy. One is a
choice:

```toml
[questions."siscc-demo:version.semantic-clash@urn:sdmx:org.sdmx.infomodel.codelist.Codelist=CH1:CL_UNIT_MULT(1.1)"]
choice = "keep-semantic"
decided_by = "practice run"
notes = "1.1 and 1.1.0 are equal, so one is enough."
```

The other two are constraints `strip` cannot keep, `BE2:CR_A_DF_CAPSTOCK2010`
and `OECD:CR_A_DF_REGION`: every value they allow on one component is a code
its codelist lacks, so nothing would be left. A row is not offered an option
that cannot work for it, and these two are answered `omit`.

Answers belong to a run. To use the example's answers with your own pull,
assess again and carry them over:

```bash
uv run sdmxlib-migrate assess --from examples/siscc-demo
```

```
siscc-demo: 3094 artefacts; 2060 decision, 4221 automatic, 84 other; answers carried from examples/siscc-demo/answers-siscc-demo.toml
```

The workbook in the run's directory is now answered. This is also how
answers survive a new pull or a new sdmxlib: `assess --from <previous run>`.

!!! tip "Try your own answer"
    Change `version.non-final` to `final` in a copy of the answers file and
    run the next step again. The rename map shows what moved.

## 4. Apply

```bash
RUN="data/assess/siscc-demo@20261218T215234Z~sdmxlib-0.105.0~fmr-12.5.0"
uv run sdmxlib-migrate apply "$RUN/decisions-siscc-demo.xlsx"
```

```
siscc-demo for fmr-12.5.0: 2827 migrated, 267 left out
  added by sdmxlib: 10
  left out by fmr.actual-constraint: 256
  left out by fmr.empty-constraint: 6
  left out by fmr.time-period-id: 3
  left out by version.semantic-clash: 1
  left out by fmr.repeated-concept: 1
  identity: 116 kept, 2711 changed (32 id, 2711 version)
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
| `AU1:CS_ATTRIBUTE(1.0.3)` | `AU1:CS_ATTRIBUTE(1.1.0)` | `fmr.version-increment`: it adds a concept to 1.0.0 |
| `OECD:CS_CRS1(1.0)` | `OECD:CS_CRS1(1.0.0-draft)` | `fmr.unstable-reference`: it references a draft |
| `CH1:CL_UNIT_MULT(1.1)` | left out | The exception above; references name `1.1.0` |
| `CH1:DSI_LIK(1.0.0)` | left out | `fmr.time-period-id`: it references `CH1:DSD_LIK_2020(1.0)`, which that answer left out |

References follow: an artefact that referenced `LU1:CL_Transaction(1.0)`
now references `LU1:CL_TRANSACTION(1.0.0-draft)`.

Of the versions, 1,422 two-part versions became drafts and 1,286 became
final, which is `version.non-final` at work. The ten artefacts sdmxlib added
are agency schemes: FMR looks an agency up in its parent's scheme.

## 5. Deploy

```bash
just deploy "$RUN/decisions-siscc-demo.xlsx"
```

`deploy` goes to `local` unless told otherwise, and starts with a dry run,
which only reads:

```
siscc-demo to local (FMR 12.5.0 at http://127.0.0.1:8180), dry run: 2836 new, 1 adds agencies
  adds agencies to SDMX:AGENCIES(1.0): FAO, UNSD, UNICEF, EC_ECFIN, TN1, AU1, BE2, …
  deploying replaces: sends all 2837, as local is on this machine
  data/deploy/<run>/siscc-demo/local/dry-run.json
Type local to send 2837 artefacts to http://127.0.0.1:8180; anything else stops:
```

Each artefact is looked up in the FMR and found **new**, **identical**,
**changed** or **unread**, and a changed one is listed with the first thing
that differs. This dry run is against an empty FMR, so everything is new
but `SDMX:AGENCIES`: every FMR ships with that scheme, and the load adds the
demo's agencies to it. Against an FMR that holds an earlier load, most would
be identical.

Type the FMR's name and the load begins: one artefact at a time, then each
one read back and compared with what was sent. For the demo that takes
about half an hour.

```
siscc-demo into FMR 12.5.0: 2837 artefacts; 2837 accepted
  held 2837; identical to what was sent 2561
  sdmxlib's predictions: 2837 of 2837 right
  FMR changed what no rule predicted, on 0 paths:
  data/deploy/<run>/siscc-demo/local/load~fmr-12.5.0.json
```

### Reading the report

- **accepted, unchanged, refused** are FMR's verdicts. The tool does not
  trust a 200: it compares the URNs FMR's report accepted with what was
  sent. An artefact FMR already holds as sent is **unchanged**.
- **identical to what was sent** counts what reads back with no difference
  at all. The rest differ as sdmxlib predicted FMR would change them, such
  as a text format FMR writes its own way, or the agencies FMR keeps in
  `SDMX:AGENCIES`.
- **predictions** is the check on sdmxlib itself. A refusal it did not
  predict, or a difference no rule covers, is a gap in sdmxlib's knowledge
  of FMR, and an issue for
  [sdmxlib](https://github.com/StatCat-Suite/sdmxlib/issues).

FMR accepted everything the demo's answers send, as sdmxlib predicted. That
is the plan doing its work: each of the 267 artefacts left out, and each
version renumbered, is something FMR would have refused, found and
answered before the load and not by it.

It is not what a first load of your own source will always show. When FMR
refuses something the plan predicted accepted, the report names it with
FMR's reason:

```
    predicted accepted, got refused: CA1:MSD_STC_FOOTNOTES(1.1.0) Version is lower then the expected version of 2.0.0
```

That line is from this demo on sdmxlib 0.104.1, which did not yet know FMR
wants the next major for that change. The way on is back at step 3: answer
differently for that artefact, then apply and deploy again, and report the
gap. That loop, answer, apply, rehearse, is the work of a migration.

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
FMR does not hold, and agencies to an agency scheme it holds. If it holds
any of the migration with other content, the deploy stops after the dry
run, naming each, and sends nothing: which is right is a person's call.

Adding has one rule to plan around. Once FMR holds an artefact at a stable
version (`1.0.0` and up), it refuses every other version of it under
append. A catalogue with several stable versions of one artefact cannot be
added one version at a time: of the demo's artefacts, some 660 are such a
version or reference one. The dry run lists them before anything is
sent.

To send them, assess against the registry:

```bash
uv run sdmxlib-migrate assess siscc-demo --against staging --from "$RUN"
```

This pulls what `staging` holds and plans against it. The workbook gains a
`fmr.held-version` policy and a row for each version `staging` does not hold
of an artefact it holds: `replace` sends it, and FMR adds it beside the
versions it holds; `omit` leaves it out with what references it. Deploying
that run sends those versions under `replace` and everything else under
`append`. Nothing `staging` holds changes.

With several sources going to one registry, deploy their answers together
(`deploy <answers a> <answers b> --to staging`): one load sends each
artefact's versions oldest first, whichever source holds them. One after
the other, a source that brought `1.1.0` first would block another's
`1.0.0` for good, as FMR never takes a version below one it holds in the
same major.

## Where to go from here

- Run it on a source of your own: copy `examples/sources.toml` and
  `examples/agencies.toml` beside your work and name your source.
- With two or more sources, `sdmxlib-migrate catalogue` shows the questions
  they share and writes `answers-catalogue.toml`, which answers once for
  all of them.
- The [README](https://github.com/StatCat-Suite/sdmxlib-migrate#readme)
  describes each command and file in full.
