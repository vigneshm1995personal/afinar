## Summary

<!-- What changed and why. Link any relevant issue or spec. -->

## Checks

Follow [AGENTS.md](../AGENTS.md) (and `.cursor/skills/pre-pr-checklist/SKILL.md`):

- [ ] Python lint, format, types, and import layering pass (`ruff check`, `ruff format --check`, `mypy`, `lint-imports`)
- [ ] Unit tests with coverage floor and integration tests pass (`pytest -q -m "not integration" --cov`, `pytest -q -m integration tests/integration`)
- [ ] Web checks pass if `web/` changed (`pnpm typecheck && pnpm test && pnpm build`, plus `pnpm exec eslint` on changed files; tokens, contrast, accessibility, and copy rules respected)
- [ ] `CHANGELOG.md` (`## Unreleased`) and affected `docs/` updated for user-visible changes (or `no-changelog` label applied for internal-only changes)
- [ ] No `version` bump in a feature PR (version bumps belong in a dedicated release PR per `docs/releasing.md`)
- [ ] If `pyproject.toml` dependencies changed, `uv.lock` was updated with `uv lock`

## Live smoke gate (if applicable)

<!-- Required before merging changes to src/afinar/harness/, src/afinar/sandbox.py, src/afinar/workspace_guard*.py, or src/afinar/cli/. Paste the pass/fail line for cursor-agent, claude, and codex, or write "N/A — no harness/sandbox/guard/CLI changes". -->
