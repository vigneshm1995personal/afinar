# Contributing

## Setup

```bash
uv sync --locked --extra dev
source .venv/bin/activate
pre-commit install
```

Or with pip: `python3 -m venv .venv && source .venv/bin/activate && pip install -e ".[dev]"`.

## Dependencies / lockfile

CI and Docker install from the committed `uv.lock` with `uv sync --locked`. After changing dependencies in `pyproject.toml`, run `uv lock` and commit the updated lockfile. The repo pins **uv 0.12.13** (same as `UV_VERSION` in `.github/workflows/gate.yml`).

`pre-commit install` runs Ruff, Ruff format, mypy, and the basic file hooks on each commit.

## Tests

```bash
pytest -q -m "not integration"
pytest -q -m "not integration" --cov   # enforces fail_under in pyproject.toml
pytest -q -m integration tests/integration
```

## Lint (required)

```bash
ruff check
ruff format --check
mypy src shim/skillgate-ai/src
```

CI fails if those commands fail. Fix with `ruff check --fix` and `ruff format` (safe fixes only; do not pass `--unsafe-fixes`).

## Releases (Phase 1)

- Add user-visible changes as bullets under `## Unreleased` in `CHANGELOG.md`.
- On push to `main`, `.github/workflows/release-pr.yml` maintains a rolling `release/next` PR via `scripts/bump_release.py` whenever `## Unreleased` is non-empty and ahead of PyPI (`patch` by default; `minor` on `feat:` commits or a `release:minor` label, overridable with `release:patch`/`release:minor` on the `release/next` PR).
- To preview or run a bump locally: `python3 scripts/bump_release.py --bump patch --dry-run` (or `--version X.Y.Z`).
- `.github/workflows/version-consistency.yml` checks cross-surface version alignment weekly.
- Tagging (`vX.Y.Z`), publishing (`.github/workflows/release.yml`), and the 3-harness live smoke remain manual owner steps in Phase 1 (see [docs/releasing.md](docs/releasing.md) and [docs/plans/autonomous-release-design.md](docs/plans/autonomous-release-design.md)).
