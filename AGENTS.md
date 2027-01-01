# AGENTS.md — Afinar AI (OSS)

Canonical engineering standards and conventions for this repository (`vigneshm1995personal/afinar`).
Other tool entry points (`CLAUDE.md`, `GEMINI.md`, `.cursor/rules/afinar-standards.mdc`, `CONTRIBUTING.md`) point here rather than duplicating these rules.

Local Apache-2.0 gate for Agent Skills. One pack on disk + `afinar check` (exit 0/1/2). No account. PyPI package: `afinar` (the `skillgate-ai` compat shim lives in `shim/skillgate-ai/`). Hosted product lives in the private `skillgate-ai` repo.

## Stack & layout

- **Python ≥ 3.11** (`src/afinar/`), CLI via Typer (`afinar`; legacy `skillgate` / `skillgate-ai` only in `shim/skillgate-ai/`).
- **Local UI**: `afinar ui` (FastAPI `afinar.server`, optional `afinar[ui]` extra; React + Vite + Tailwind v4 app in `web/`, built into `src/afinar/web_static/`).
- **Docker**: ENTRYPOINT `afinar`, default CMD `check /pack`, non-root `appuser`.
- `src/afinar/` — package (FS core, domain/engine/optimize/judges/harnesses, HTTP/CLI/MCP surfaces)
- `web/` — React/TypeScript UI and marketing/legal pages (`@skillgate/ui` workspace package)
- `tests/` — pytest unit, integration, ratchet, and doc/surface tests
- `skills/` — seed packs (`pdf`, `pdf-sabotaged`, dataset examples)
- `docs/` — user docs (`quickstart.md`, `pack.md`, `judge.md`, `optimize.md`, `mcp.md`, `ui.md`, `otel.md`, `releasing.md`, `live-smoke-worker.md`, `writing-a-dataset.md`)
- `scripts/` — maintainer & release helpers (`bump_release.py`, `release_plan.py`, `github_release.py`, `check_version_consistency.py`, `live_smoke_worker.py`)
- `shim/skillgate-ai/` — `skillgate-ai` compat dist (depends on `afinar`)
- `.github/workflows/` — `gate.yml` (CI), `pr-hygiene.yml` (PR checks), `codeql.yml`, `release.yml`, `release-pr.yml`, `version-consistency.yml`, `skillgate-action.yml`

## Commands (from repo root)

```bash
uv sync --locked --extra dev --python 3.12   # repo pins uv 0.12.13
source .venv/bin/activate
pre-commit install
# Python lint, format, types, import layering
ruff check
ruff format --check
mypy src shim/skillgate-ai/src
lint-imports

# Python tests & coverage (fail_under = 84.0 in pyproject.toml)
pytest -q -m "not integration"
pytest -q -m "not integration" --cov
pytest -q -m integration tests/integration

# Web app (from web/)
pnpm install --frozen-lockfile
pnpm typecheck && pnpm test && pnpm build
pnpm exec eslint <changed-files>   # full `pnpm lint` has pre-existing React 19 hook errors (tracked follow-up)

# CLI smoke
afinar check skills/pdf
afinar check skills/pdf-sabotaged --expect-fail
afinar optimize skills/pdf --dry-run
afinar traces export skills/pdf --out /tmp/traces.jsonl
```

Docker: `docker build -t afinar:test --target runtime .` then `docker run --rm -v "$PWD/skills/pdf:/pack" afinar:test`.

## Architecture & module boundaries

Enforced by `import-linter` (`pyproject.toml` `[tool.importlinter]`, `tests/test_import_layering.py`, CI `lint`, pre-commit):

1. **FS primitives (leaves)**: `path_traversal`, `allow_root`, `agent_roots`, `compat_env`, `compat_paths` must not import higher FS modules.
2. **FS core**: `path_traversal`, `fs_anchor`, `contained_fs`, `pack_layout`, `allow_root`, `pack_io`, `paths`, `trusted_roots`, `agent_roots` must not import domain or surface modules.
3. **Domain**: `engine`, `gate`, `history`, `deploy`, `deploy_gate`, `case_pack`, `harness`, `judge_openai`, `report`, `compare`, `run_registry`, `run_status`, `scrub`, `agent_roots`, `no_skill_*`, `otlp_*`, `optimize` must not import HTTP (`api*`, `server`, `checks_show`), CLI (`cli`), or MCP (`mcp`) surfaces.
4. **HTTP surface**: `api*`, `server` must not import `cli` or `mcp`.
5. **OSS boundary** (`tests/test_oss_surface.py`): never import hosted modules (`auth_siwv`, `vault`, `store`, etc.) or hardcode hosted Afinar URLs in `src/afinar/`, `web/src/`, or `.env.example`.
6. **Core install isolation** (`gate.yml` `gate` job): core `afinar` must never pull `ui` (`fastapi`, `uvicorn`, `python-multipart`), `docs` (`pypdf`, `python-docx`, `openpyxl`), or `demo` (`reportlab`) extras. Import optional extras lazily via `afinar.extras.import_extra`.

## Naming conventions

- **Python**: `snake_case` modules, functions, variables; `PascalCase` classes/`TypedDict`/`dataclass`; `UPPER_SNAKE_CASE` constants. Prefix private helpers with `_`.
- **TypeScript / React (`web/`)**: `kebab-case.ts` / `kebab-case.tsx` filenames; `PascalCase` components and types; `camelCase` functions/hooks (`use-*` for hooks); colocated `*.test.ts` unit tests.
- **Branding & compat** (`tests/test_rename_allowlist.py`, `tests/test_user_text_brand.py`): all new user-facing text, CLI hints, docs, and identifiers use **Afinar AI** / `afinar` / `AFINAR_*` / `.afinar/`. Never introduce legacy `skillgate` identifiers or prose outside allowlisted compat files.

## File & function size limits

- **Module cap (enforced)**: every `src/afinar/**/*.py` (excluding `examples/`) must be **≤ 600 lines** (`tests/test_audit_ratchets.py::test_no_source_module_over_600_lines`).
- **New modules**: aim for **≤ 300 lines**; split cohesive responsibilities into submodules (like `engine/`, `case_pack/`, `compare/`, `judge_openai/`, `cli/`) rather than growing monoliths.
- **Functions**: keep functions focused and single-purpose (target **≤ 50 lines**); extract pure helpers when branching or nesting grows.

## Typing & lint hygiene

- Use `from __future__ import annotations` and Python 3.11+ syntax (`X | Y`, `list[...]`, `dict[...]`).
- Ruff (`pyproject.toml`): `line-length = 100`, double quotes, LF, rules `E, W, F, I, UP, B, SIM, BLE, S`. Fix with `ruff check --fix` and `ruff format` (never `--unsafe-fixes`).
- Mypy: `check_untyped_defs = true`, `warn_unused_ignores = true`; strict typing (`disallow_untyped_defs`, `disallow_incomplete_defs`, `disallow_any_generics`, `no_implicit_optional`, `warn_return_any`) is enforced on FS/security/compat modules (`[[tool.mypy.overrides]]`). Add new FS/security modules to the strict override list.
- **Typing ratchets** (`tests/test_audit_ratchets.py`): keep `dict[str, Any]` lines **≤ 500** across `src/afinar/` (`judge_openai/outcome.py` ≤ 11, `mcp/` frozen at 51) and `TypedDict` classes **≥ 29**. Prefer `TypedDict` or `dataclass` over untyped dicts for new structured payloads.
- **Suppression reasons (enforced)** (`tests/test_typing_lint_config.py`): every `BLE001` or `S\d{3}` `# noqa` in `src/` or `scripts/` must include a reason (`# noqa: BLE001 - reason` or `# BLE001: reason` on the preceding line), and every `# type: ignore[code]` in `src/` must specify a code and `# reason`.

## Error handling

- Raise `AfinarError` subclasses from `src/afinar/errors.py` (`IngestError`, `SuiteError`, `MissingLLMKeyError`, `HarnessError`, `WorkspaceEscapeError`, `SandboxError`, `DeployError`) with a short actionable `message`, optional `hint`, and semantic `exit_code`:
  - `0` — gate passed / command succeeded
  - `1` — gate failed / validation or runtime error
  - `2` — cannot run (missing key, missing extra, workspace escape, timeout, all-draft pack)
- Use `friendly_os_error`, `friendly_http_status`, `friendly_validation_error`, and `customer_job_error` — never expose raw tracebacks, internal paths, hashes, or Pydantic URLs as primary UX.
- **Broad `except Exception` cap (enforced)** (`tests/test_audit_ratchets.py`): ≤ 15 across `src/afinar/`, each documented at an explicit boundary with `# noqa: BLE001 - reason`. Prefer narrow exception tuples.

## Testing & TDD expectations

- Follow red-green-refactor (`.cursor/skills/test-driven-vibe/SKILL.md`): write failing tests for new behavior or bug fixes first, implement minimally, verify the suite passes. Never weaken or delete assertions to force green.
- Every behavior change in `src/afinar/` needs unit or integration tests covering both the primary path and edge/error cases; keep coverage **≥ 84.0%** (`pyproject.toml` `fail_under`).
- Web logic in `web/src/lib/` needs Vitest tests (`pnpm test`); UI copy and design-token invariants are checked by `web/src/lib/copy.test.ts` and `web/src/lib/tokens.test.ts`.
- Doc and CLI contracts are checked by `tests/test_docs.py`, `tests/test_user_text_brand.py`, and `tests/test_oss_surface.py`.

### Live smoke gate (mandatory)

Before merging any change to `src/afinar/harness/`, `src/afinar/sandbox.py`, `src/afinar/workspace_guard*.py`, or `src/afinar/cli/`, and before tagging any release, run the 3-harness live smoke on the Mac Mini with all three agent CLIs signed in (`cursor-agent`, `claude`, `codex`):

```bash
AFINAR_LIVE_SMOKE=1 AFINAR_LIVE_SMOKE_ROOT=/path/to/keyed-workspace \
  pytest -q -m integration tests/integration/test_live_smoke.py
```

`AFINAR_LIVE_SMOKE_HARNESSES=cursor-agent,claude,codex` picks harnesses (default: all three). Agent and judge keys must be in the keyed workspace (`afinar keys set`): pytest clears key variables from the shell. CI stays keyless; the live smoke is skipped there. Paste the pass/fail line for each harness into the PR.

## Dependency policy

- Pin `uv` to **0.12.13** (`UV_VERSION` in `gate.yml`). After editing `pyproject.toml`, run `uv lock` and commit `uv.lock`.
- `pip-audit --strict --disable-pip --require-hashes` runs in CI on all extras and fails on any known vulnerability.
- Keep core runtime dependencies minimal (`pyproject.toml` `[project.dependencies]`); put optional features in `[project.optional-dependencies]`: `ui` (`fastapi`, `uvicorn`, `python-multipart`), `docs` (`pypdf`, `python-docx`, `openpyxl`), `demo` (`reportlab`, for bundled PDF demo generation), `mcp` (`mcp`), and `all` (`afinar[ui,docs,mcp]`). Keep `shim/skillgate-ai/pyproject.toml` extras in sync.
- Web dependencies in `web/package.json` must keep `web/pnpm-lock.yaml` in sync (`pnpm install --frozen-lockfile`).

## Security & sandbox guard

- **BYO-key only**: never silently read ambient `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `CURSOR_API_KEY`, etc. Only read `AFINAR_*` (legacy `SKILLGATE_*`), vault keys (`afinar keys set`), or explicit `--key-env`. Keyless `afinar check` must exit 2 without making HTTP calls (`tests/test_oss_surface.py`).
- **Secrets hygiene**: never pass secret values on CLI arguments in docs or code (pipe via stdin to `afinar keys set`), never log or print raw secrets (redact via `afinar.redact` / `afinar.scrub`), and never commit `.env` or key files.
- **Path containment**: all pack/workspace file IO must go through `afinar.fs_anchor`, `afinar.contained_fs`, `afinar.path_traversal`, and `afinar.trusted_roots` to block symlink/traversal escapes.
- **Workspace guard & confinement**: agent runs are confined to isolated workspaces (macOS Seatbelt for `cursor-agent` + post-run `workspace_guard` checks); any write outside the workspace or private-file read voids the run with `WorkspaceEscapeError` (exit 2).

## Commits, PRs, docs & CHANGELOG

- **Commits**: use Conventional Commits (`feat(scope): ...`, `fix(scope): ...`, `docs: ...`, `refactor(scope): ...`, `test: ...`, `chore: ...`). Keep commits focused and diffs minimal.
- **PRs**: fill out `.github/PULL_REQUEST_TEMPLATE.md`. Run lint, mypy, `lint-imports`, pytest, and (if touching `web/`) `pnpm typecheck && pnpm test && pnpm build` (plus `pnpm exec eslint <changed-files>`) before opening or updating a PR.
- **CHANGELOG & docs**: whenever user-visible behavior, CLI flags, MCP tools, or web UI changes, add a bullet under `## Unreleased` in `CHANGELOG.md` and update affected docs under `docs/` or `README.md`. CI (`pr-hygiene.yml`) checks that PRs modifying `src/afinar/` (excluding `web_static/`) or non-test `web/src/` also touch `CHANGELOG.md`, `README.md`, or `docs/` (apply the `no-changelog` label for internal-only refactors/tests; automated `release/next` and bot PRs are exempt).
- **README links**: all links and image sources in `README.md` must be absolute `https://` URLs (`tests/test_docs.py::test_readme_links_are_absolute`) so PyPI renders them properly.

## Release follow-through (Phases 1–2)

- **Feature PRs never bump `version`** (`docs/releasing.md` §0.5); add user-visible bullets under `## Unreleased` in `CHANGELOG.md`.
- **Design doc**: [docs/plans/autonomous-release-design.md](docs/plans/autonomous-release-design.md); **runbook**: [docs/releasing.md](docs/releasing.md); **Mac mini smoke worker guide**: [docs/live-smoke-worker.md](docs/live-smoke-worker.md).
- **Rolling `release/next` PR**: on push to `main`, `.github/workflows/release-pr.yml` maintains a rolling `release/next` PR via `scripts/bump_release.py` whenever `CHANGELOG.md` `## Unreleased` is non-empty and ahead of PyPI (`patch` by default; `minor` on `feat:` commits or a `release:minor` label, overridable with `release:patch` / `release:minor` on the `release/next` PR). It uses `GITHUB_TOKEN` only and never tags or publishes in Phase 1/2.
- **Atomic version bumps (`scripts/bump_release.py`)**: updates all version surfaces (`pyproject.toml`, `src/afinar/__init__.py`, `shim/skillgate-ai/pyproject.toml` + pins, `shim/skillgate-ai/README.md`, both plugin manifests, `uv.lock`) and promotes `CHANGELOG.md` `## Unreleased` → `## [X.Y.Z] - YYYY-MM-DD`. Supports `--dry-run`, `--bump patch|minor|major`, and `--version X.Y.Z`, and is idempotent.
- **Cross-surface verification**: `.github/workflows/version-consistency.yml` runs weekly (`scripts/check_version_consistency.py`) to verify PyPI `afinar`, PyPI `skillgate-ai`, latest `v0.*.*` tag, GitHub Latest release, GHCR tag, and local repo surfaces agree.
- **Phase 2 Mac mini live smoke worker**: `scripts/live_smoke_worker.py` (installed via `ops/mac-mini/setup_smoke_user.sh` and `ops/mac-mini/com.afinar.live-smoke.plist.template`) runs under the dedicated `afinar-smoke` macOS user via `launchd`, polls `release/next` (and PRs labeled `live-smoke`), enforces a global flock lockfile, 1x per-harness flake retry, and a content-hash cache over `src/`, `shim/`, `web/`, `skills/`, smoke tests, and deps, and posts the `live-smoke/mac-mini` commit status using a least-privilege token.
- **Owner-only actions (Phases 1–2)**: tagging `vX.Y.Z` (triggers `.github/workflows/release.yml`: `gate` → `build` → `pypi-afinar` → `pypi-shim` + `ghcr` → `github-release`), verifying clean-machine installs, and moving the floating `v1` Action tag remain manual owner steps until Phase 3 (agents never tag or publish).

## Web & page conventions

- **Design tokens** (`web/src/tokens.css`, enforced by `web/src/lib/tokens.test.ts`):
  - Use the shared neutral OKLCH palette (`:root` and `.dark`) and `--radius: 0.75rem`. Never invent ad-hoc hex colors, radii, or spacing.
  - Display and body typography use `Geist Variable` (`--font-sans` / `--font-display`) — no serif display fonts or default Inter.
  - Chroma is reserved strictly for status marks/badges: `--success` (pass green) and `--destructive` (fail red); `--warning`, surfaces, and sidebars stay neutral gray.
- **Accessibility** (`web/src/lib/copy.test.ts`, `web/src/tokens.css`):
  - Preserve the keyboard skip-link (`href="#main"` targeting `id="main"` with `tabIndex={-1}`).
  - Every interactive element must be keyboard-operable (`Enter`/`Space`), have visible focus rings (`outline-ring/50`), and meet WCAG AA contrast (use `--muted-foreground` / `--placeholder`, never `/60` or `/70` washed-out opacity or `disabled:opacity-50`).
  - Respect `@media (prefers-reduced-motion: reduce)` for all CSS transitions/animations and JS scroll reveals.
  - Provide semantic landmarks (`<nav>`, `<main>`, `<footer>`, `aria-labelledby`), explicit image `alt`/`width`/`height`, and form `<label htmlFor=...>`.
- **SEO & meta**:
  - Public/marketing pages (`web/index.html`, `web/src/components/marketing/`) must have a clear `<title>`, `<meta name="description">`, single `<h1>`, clean heading hierarchy, semantic links, and `MarketingFooter`.
- **Copy style** (`web/src/lib/copy.test.ts`, `tests/test_docs.py`):
  - Plain, direct, user-facing language ("Afinar AI", "decision model", "Run details", "Deploy").
  - Never leak internal jargon: `CUSTOMER_DENY` in `web/src/lib/copy.test.ts` blocks UI phrases like "pack hash", "Cursor Agent harness", "built-in checker", "Scored by OpenAI", and "Bedrock"; `INTERNAL` in `tests/test_docs.py` blocks public-doc terms ("SIWV", "Neon", "BYOLLM", "BYO LLM").

## Agent skills

Project skills live in `.cursor/skills/` (valid Agent Skills format, checked by `afinar ingest` and `afinar lint` in tests):

- `plan-mode` — research and plan before non-trivial changes
- `clean-coder` — concise, idiomatic diffs without collateral refactors
- `test-driven-vibe` — write failing tests first, never weaken assertions
- `frontend-design` — strict design tokens, contrast, and anti-AI-aesthetic UI guardrails
- `error-driven-debugger` — root-cause analysis + regression tests for bugs
- `pre-pr-checklist` — tests, lint, types, import-linter, live smoke, docs, CHANGELOG, and release-impact check before opening a PR
- `new-web-page` — checklist for any new or edited `web/` UI, marketing, or docs page
- `code-review-rubric` — structured PR review checklist against these standards
