# Contributing

See [AGENTS.md](AGENTS.md) for the canonical coding standards, architecture boundaries, naming, error handling, security, web/page conventions, commit/PR rules, and release process.

## Setup

```bash
uv sync --locked --extra dev --python 3.12
source .venv/bin/activate
pre-commit install
```

Or with pip: `python3 -m venv .venv && source .venv/bin/activate && pip install -e ".[dev]"`.

## Dependencies / lockfile

CI and Docker install from the committed `uv.lock` with `uv sync --locked`. After changing dependencies in `pyproject.toml`, run `uv lock` and commit the updated lockfile. The repo pins **uv 0.12.13** (same as `UV_VERSION` in `.github/workflows/gate.yml`).

`pre-commit install` runs Ruff, Ruff format, mypy, `lint-imports`, and the basic file hooks on each commit.

## Tests

```bash
pytest -q -m "not integration"
pytest -q -m "not integration" --cov   # enforces fail_under in pyproject.toml
pytest -q -m integration tests/integration
```

For `web/` changes:

```bash
cd web && pnpm install --frozen-lockfile && pnpm typecheck && pnpm test && pnpm build
```

## Lint & architecture checks (required)

```bash
ruff check
ruff format --check
mypy src shim/skillgate-ai/src
lint-imports
```

CI fails if those commands fail. Fix with `ruff check --fix` and `ruff format` (safe fixes only; do not pass `--unsafe-fixes`).

## Pull requests & releases

- Use Conventional Commits (`feat(scope):`, `fix(scope):`, `docs:`, `refactor:`, `test:`, `chore:`).
- Update `CHANGELOG.md` (`## Unreleased`) and affected `docs/` when user-visible behavior changes (add the `no-changelog` label for internal-only changes).
- Feature PRs never bump `version`. On push to `main`, `.github/workflows/release-pr.yml` maintains the rolling `release/next` PR via `scripts/bump_release.py` (see [AGENTS.md](AGENTS.md), [docs/releasing.md](docs/releasing.md), and [docs/plans/autonomous-release-design.md](docs/plans/autonomous-release-design.md)).
- Complete the checklist in `.github/PULL_REQUEST_TEMPLATE.md`.
