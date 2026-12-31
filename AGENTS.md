# AGENTS.md — skillgate (OSS)

Local Apache-2.0 gate for Agent Skills. One pack on disk + `afinar check` (exit 0/1). No account. PyPI package: `afinar` (the `skillgate-ai` compat shim lives in `shim/skillgate-ai/`). Hosted product lives in the private `skillgate-ai` repo.

## Stack

- Python ≥ 3.11 (`src/afinar/`), CLI via Typer (`afinar`; legacy `skillgate` / `skillgate-ai` only in the shim)
- Optional local UI: `afinar ui` (FastAPI `afinar.server`, needs `afinar[ui]`; React app from `web/` shipped as `src/afinar/web_static/`)
- Docker image ENTRYPOINT is `afinar`; default CMD is `check /pack`

## Layout

- `src/afinar/` — package (CLI, gate, judges, local UI, sync/helper)
- `tests/` — pytest
- `skills/` — seed packs (`pdf`, `pdf-sabotaged`)
- `docs/` — quickstart, pack schema, plans
- `scripts/` — maintainer helpers
- `.github/workflows/gate.yml` — CI
- `shim/skillgate-ai/` — `skillgate-ai` compat dist (legacy commands + import alias; depends on `afinar`)
- `.github/workflows/release.yml` — release ([docs/releasing.md](docs/releasing.md))

## Commands (from repo root)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pre-commit install
pytest -q
pytest -q -m "not integration" --cov   # coverage floor from pyproject
AFINAR_LIVE_SMOKE=1 AFINAR_LIVE_SMOKE_ROOT=... pytest -q -m integration tests/integration/test_live_smoke.py
afinar check skills/pdf
afinar traces export skills/pdf --out /tmp/traces.jsonl
afinar check skills/pdf-sabotaged --expect-fail
ruff check
ruff format --check
mypy src shim/skillgate-ai/src
```

Lint is mandatory. CI runs `ruff check`, `ruff format --check`, and `mypy src shim/skillgate-ai/src`. Install git hooks with `pre-commit install` (see CONTRIBUTING.md).

Docker: `docker build -t afinar:test --target runtime .` then `docker run --rm -v "$PWD/skills/pdf:/pack" afinar:test`.

## Live smoke gate (mandatory)

Before merging any change to `src/afinar/harness/`, `src/afinar/sandbox.py`, `src/afinar/workspace_guard*.py` or `src/afinar/cli/`, and before tagging any release, run the 3-harness live smoke on the Mac Mini with all three agent CLIs signed in (`cursor-agent`, `claude`, `codex`):

```bash
AFINAR_LIVE_SMOKE=1 AFINAR_LIVE_SMOKE_ROOT=/path/to/keyed-workspace \
  pytest -q -m integration tests/integration/test_live_smoke.py
```

`AFINAR_LIVE_SMOKE_HARNESSES=cursor-agent,claude,codex` picks harnesses (default: all three). Agent and judge keys must be in the keyed workspace (`afinar keys set`): pytest clears key variables from the shell. CI stays keyless; the live smoke is skipped there. Paste the pass/fail line for each harness into the PR.

## Release flow (Phase 1)

- Design doc: [docs/plans/autonomous-release-design.md](docs/plans/autonomous-release-design.md); runbook: [docs/releasing.md](docs/releasing.md).
- `scripts/bump_release.py` atomically updates all version surfaces (`pyproject.toml`, `src/afinar/__init__.py`, `shim/skillgate-ai/pyproject.toml` + pins, `shim/skillgate-ai/README.md`, both plugin manifests, `uv.lock`) and promotes `CHANGELOG.md` `## Unreleased` → `## [X.Y.Z] - YYYY-MM-DD`. Supports `--dry-run`, `--bump patch|minor|major`, and `--version X.Y.Z`, and is idempotent.
- `.github/workflows/release-pr.yml` maintains a rolling `release/next` PR whenever `main` has non-empty `## Unreleased` entries ahead of PyPI (default `patch`; `minor` on `release:minor` label or `feat:` commits). It uses `GITHUB_TOKEN` only and never tags or publishes in Phase 1.
- `.github/workflows/version-consistency.yml` runs weekly (`scripts/check_version_consistency.py`) to verify PyPI `afinar`, PyPI `skillgate-ai`, latest `v0.*.*` tag, GitHub Latest release, GHCR tag, and local repo surfaces agree.
- In Phase 1, the 3-harness live smoke and tagging `vX.Y.Z` to trigger `.github/workflows/release.yml` remain manual owner steps.

## Agent skills

Always apply the skills in `.cursor/skills`: plan-mode, clean-coder, test-driven-vibe, frontend-design (UI), error-driven-debugger (bugs). Run tests locally and push only when green.