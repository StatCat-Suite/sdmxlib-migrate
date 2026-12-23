set shell := ["bash", "-euo", "pipefail", "-c"]
set dotenv-load

export FMR_PORT := env("FMR_PORT", "8180")
compose_file := "deploy/fmr/compose.yaml"
compose := "docker compose -f " + compose_file
# Without the compose plugin (a bare docker CLI, as with Colima), the same container with plain docker.
has_compose := "docker compose version >/dev/null 2>&1"
fmr_container := "sdmxlib-migrate-fmr-1"

default:
    @just --list

# ── dev ──────────────────────────────────────────────────────────────────────

# Lint, with ruff warnings failing the gate: ruff exits 0 on a `warning:` line
[group('dev')]
lint:
    #!/usr/bin/env bash
    set -uo pipefail
    out=$(uv run ruff check . 2>&1)
    status=$?
    echo "$out"
    if [[ $status -ne 0 ]]; then exit $status; fi
    if grep -q "^warning:" <<< "$out"; then
        echo "error: ruff emitted warnings; they fail the gate." >&2
        exit 1
    fi

# Check formatting without changing anything
[group('dev')]
checkfmt:
    uv run ruff format --check .

# Format and apply ruff's fixes (the only place fixes are applied)
[group('dev')]
fmt:
    uv run ruff format .
    uv run ruff check --fix .

# pyrefly at `preset = "all"`; keep it at 0 findings
[group('dev')]
typecheck:
    uv run pyrefly check

# Lint the YAML (CI and compose files)
[group('dev')]
yamllint:
    uvx yamllint .

[group('dev')]
check: lint checkfmt typecheck yamllint

# ── test ─────────────────────────────────────────────────────────────────────

# Unit tests: no network, no containers
[group('test')]
test *ARGS:
    uv run pytest -m unit -n auto {{ ARGS }}

# Unit tests with branch coverage (fails under 80%)
[group('test')]
coverage:
    uv run pytest -m unit --cov --cov-report=term-missing

# Tests against the local FMR container (`just fmr-up` first)
[group('test')]
test-fmr *ARGS:
    uv run pytest -m fmr {{ ARGS }}

# The merge gate; CI runs the same recipes
[group('test')]
ci: check test docs-build

# ── docs ─────────────────────────────────────────────────────────────────────

# Serve the docs site with Zensical (hot-reload)
[group('docs')]
docs:
    uv run zensical serve

# Build the docs site from `mkdocs.yml` into site/; --strict fails on a broken link
[group('docs')]
docs-build:
    uv run zensical build --strict

# ── fmr ──────────────────────────────────────────────────────────────────────

# Start the local FMR and wait until it answers
[group('fmr')]
fmr-up:
    #!/usr/bin/env bash
    set -euo pipefail
    if {{ has_compose }}; then
        {{ compose }} up -d
    elif [[ -n "$(docker ps -aq -f name='^{{ fmr_container }}$')" ]]; then
        docker start {{ fmr_container }} >/dev/null
    else
        # The image compose.yaml pins, so the pin stays in one place.
        image="${FMR_IMAGE:-$(sed -n 's/.*image: \${FMR_IMAGE:-\(.*\)}.*/\1/p' {{ compose_file }})}"
        docker run -d --name {{ fmr_container }} -p "127.0.0.1:${FMR_PORT}:8080" --restart unless-stopped "$image" >/dev/null
    fi
    just _fmr-wait

_fmr-wait:
    @echo "waiting for FMR on 127.0.0.1:${FMR_PORT} (first start takes a minute or two)..."
    @for _ in $(seq 1 90); do \
        if uv run sdmxlib-migrate fmr info 2>/dev/null; then exit 0; fi; sleep 2; \
    done; echo "FMR did not come up; see 'just fmr-logs'" >&2; exit 1

# Check sdmxlib against the local FMR: each source's latest pull, loaded at the recommendations and read back
[group('fmr')]
verify *SOURCES:
    uv run sdmxlib-migrate verify {{ SOURCES }}

# Deploy an answered workbook to an FMR: a dry run, then, once its name is typed, the load
[group('fmr')]
deploy WORKBOOK TO="local":
    uv run sdmxlib-migrate deploy {{ WORKBOOK }} --to {{ TO }}

# Stop the local FMR, keeping its container
[group('fmr')]
fmr-down:
    if {{ has_compose }}; then {{ compose }} stop; else docker stop {{ fmr_container }}; fi

# Remove the local FMR and everything loaded into it
[group('fmr')]
fmr-reset:
    if {{ has_compose }}; then {{ compose }} down --volumes; else docker rm -f -v {{ fmr_container }}; fi

[group('fmr')]
fmr-logs:
    if {{ has_compose }}; then {{ compose }} logs -f fmr; else docker logs -f {{ fmr_container }}; fi

# ── release ──────────────────────────────────────────────────────────────────

# Show the changelog entries since the last tag
[group('release')]
changelog-preview:
    git cliff --unreleased

# Bump the version from the commits, write CHANGELOG.md, commit and tag
[group('release')]
release:
    #!/usr/bin/env bash
    set -euo pipefail
    if [[ -n "$(git status --porcelain)" ]]; then echo "error: working tree is dirty" >&2; exit 1; fi
    version=$(git cliff --bumped-version)
    uv version "${version#v}"
    git cliff --bump -o CHANGELOG.md
    git add pyproject.toml CHANGELOG.md
    git commit -m "chore(release): ${version#v}"
    git tag -a "${version}" -m "${version}"
    echo "tagged ${version}; push with: git push --follow-tags"
