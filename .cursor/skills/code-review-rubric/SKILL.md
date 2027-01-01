---
name: code-review-rubric
description: >-
  Use when reviewing a pull request or diff in this repository to check
  architecture boundaries, typing and size ratchets, error handling, security,
  tests, web conventions, and docs/CHANGELOG hygiene.
---
# Code review rubric

Review diffs against [AGENTS.md](../../../AGENTS.md). Prioritize blocking defects (correctness, security, broken contracts) over style nits.

## 1. Architecture & boundaries

- Respect the four `import-linter` contracts in `pyproject.toml` (FS primitives are leaves; FS core never imports domain/surfaces; Domain never imports HTTP/CLI/MCP surfaces; HTTP surface never imports CLI/MCP).
- Keep OSS free of hosted modules and hosted URLs (`tests/test_oss_surface.py`).
- Keep core `afinar` free of `ui`, `docs`, and `demo` extras; optional extras must load lazily via `afinar.extras.import_extra`.

## 2. Size, typing & lint hygiene

- No `src/afinar/**/*.py` file (excluding `examples/`) exceeds 600 lines; new modules stay focused (≤ 300 lines) and functions stay readable (≤ ~50 lines).
- Structured payloads use `TypedDict` or `dataclass` rather than growing `dict[str, Any]` usage.
- Every `BLE001`/`S\d{3}` `# noqa` and `# type: ignore[code]` includes a clear justification.

## 3. Error handling & security

- User-facing failures raise `AfinarError` subclasses with actionable `message`, optional `hint`, and correct `exit_code` (0/1/2); no raw tracebacks, paths, hashes, or Pydantic URLs leak to users.
- Broad `except Exception` handlers stay at documented boundaries only.
- Secrets follow BYO-key rules (never read ambient provider env vars silently; never pass secrets on CLI args; redact logs).
- File IO uses `fs_anchor`/`contained_fs`/`path_traversal` and respects workspace confinement.

## 4. Tests, web, docs & release hygiene

- New behavior and bug fixes include focused tests without weakening existing assertions or ratchets.
- Changes under `web/` honor `web/src/tokens.css`, WCAG AA contrast, keyboard/reduced-motion accessibility, and customer copy rules.
- Behavior changes update `CHANGELOG.md` (`## Unreleased`) and relevant `docs/` (unless marked `no-changelog`), and feature PRs do not bump `version`.
- Changes to `harness/`, `sandbox.py`, `workspace_guard*.py`, or `cli/` include 3-harness live smoke results before merge.
