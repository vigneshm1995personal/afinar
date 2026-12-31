---
name: pre-pr-checklist
description: >-
  Use before opening or updating any pull request in this repo to verify tests,
  lint, types, architecture checks, docs, CHANGELOG, live smoke requirements,
  and release impact.
---
# Pre-PR checklist

Run every applicable check from [AGENTS.md](../../../AGENTS.md) before opening or updating a pull request.

## 1. Python checks (when Python files or configs changed)

- Run `ruff check` and `ruff format --check`.
- Run the full `mypy` command from `AGENTS.md` and `lint-imports`.
- Run `pytest -q -m "not integration" --cov` and confirm coverage stays at or above the `fail_under` floor in `pyproject.toml`.
- Run `pytest -q -m integration tests/integration`.
- Verify new or edited modules in `src/afinar/` stay under the 600-line cap (target ≤ 300 lines) and every `BLE001`/`S\d{3}` `# noqa` or `# type: ignore[code]` has a reason comment.

## 2. Web checks (when `web/` changed)

- From `web/`, run `pnpm typecheck`, `pnpm test`, and `pnpm build` (plus `pnpm exec eslint` on changed files).
- Confirm `web/src/lib/tokens.test.ts` and `web/src/lib/copy.test.ts` pass without weakening assertions.

## 3. Live smoke gate (when harness, sandbox, guard, or CLI changed)

- If the diff touches `src/afinar/harness/`, `src/afinar/sandbox.py`, `src/afinar/workspace_guard*.py`, or `src/afinar/cli/`, run the 3-harness live smoke (`cursor-agent`, `claude`, `codex`) per `AGENTS.md` and paste the pass/fail line for each harness into the PR description.

## 4. Docs, CHANGELOG, and release impact

- Update `CHANGELOG.md` under `## Unreleased` when user-visible behavior, CLI flags, MCP tools, or web UI changes (or apply the `no-changelog` label for internal-only changes).
- Update affected files in `docs/` and `README.md` (keep all `README.md` links absolute `https://` URLs).
- Confirm the PR does not bump package `version` (version bumps belong in a dedicated release PR per `docs/releasing.md`).
- If `pyproject.toml` dependencies changed, confirm `uv.lock` was updated with `uv lock`.
- Fill out `.github/PULL_REQUEST_TEMPLATE.md` accurately.
