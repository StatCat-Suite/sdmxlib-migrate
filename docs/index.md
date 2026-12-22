# sdmxlib-migrate

Migrate an SDMX catalogue to a target: SDMX 3.0, and a registry such as the
Fusion Metadata Registry (FMR). It is the workflow around
[sdmxlib](https://statcat-suite.github.io/sdmxlib/)'s migration planner:
read every structure a source holds, plan what the target changes for it,
let the people who own it decide what needs a person, apply those answers,
and take the result to the registry.

```
pull ──► assess ──► answer ──► apply ──► deploy
```

| Step | What it does | What it leaves |
|---|---|---|
| **pull** | Copies every structure the source serves, byte for byte | `data/raw/<source>/<when>/` |
| **assess** | Plans the migration with sdmxlib | A decisions workbook per source |
| **answer** | A person answers the policies, in the workbook or a TOML file | `answers-<source>.toml` |
| **apply** | Rebuilds the plan with the answers | Structures for the target, an archive, the rename map |
| **deploy** | Compares with what the FMR holds, asks, loads, reads back | A dry run and a load report |

## Where to start

- The [tutorial](tutorial.md) takes SIS-CC's public .Stat Suite demo space
  through every step, into an FMR on your machine. Its sources file, agency
  names and answers are in the repository, under
  [`examples/siscc-demo/`](https://github.com/StatCat-Suite/sdmxlib-migrate/tree/main/examples/siscc-demo).
- The [README](https://github.com/StatCat-Suite/sdmxlib-migrate#readme) is
  the reference for each command and file.

## Install

Needs Python 3.14 and [uv](https://docs.astral.sh/uv/); Docker for the local
FMR, and [just](https://just.systems/) for its recipes.

```bash
uv tool install git+https://github.com/StatCat-Suite/sdmxlib-migrate
sdmxlib-migrate --help
```
