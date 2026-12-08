# AGENTS.md — skillgate (OSS)

Local Apache-2.0 gate for Agent Skills. One pack on disk + `skillgate check` (exit 0/1). No account. PyPI package: `skillgate-ai`. Hosted product lives in the private `skillgate-ai` repo.

## Stack

- Python ≥ 3.11 (`src/afinar/`), CLI via Typer (`skillgate` / `skillgate-ai`)
- Optional local UI: `skillgate ui` (FastAPI `afinar.server`, needs `skillgate-ai[ui]`; React app from `web/` shipped as `src/afinar/web_static/`)
- Docker image ENTRYPOINT is `skillgate`; default CMD is `check /pack`

## Layout

- `src/afinar/` — package (CLI, gate, judges, local UI, sync/helper)
- `tests/` — pytest
- `skills/` — seed packs (`pdf`, `pdf-sabotaged`)
- `docs/` — quickstart, pack schema, plans
- `scripts/` — maintainer helpers
- `.github/workflows/gate.yml` — CI

## Commands (from repo root)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pre-commit install
pytest -q
pytest -q -m "not integration" --cov   # coverage floor from pyproject
skillgate check skills/pdf
skillgate check skills/pdf-sabotaged --expect-fail
ruff check
ruff format --check
mypy src shim/skillgate-ai/src
```

Lint is mandatory. CI runs `ruff check`, `ruff format --check`, and `mypy src shim/skillgate-ai/src`. Install git hooks with `pre-commit install` (see CONTRIBUTING.md).

Docker: `docker build -t skillgate:test --target runtime .` then `docker run --rm -v "$PWD/skills/pdf:/pack" skillgate:test`.

## Agent skills

Always apply the skills in `.cursor/skills`: plan-mode, clean-coder, test-driven-vibe, frontend-design (UI), error-driven-debugger (bugs). Run tests locally and push only when green.
