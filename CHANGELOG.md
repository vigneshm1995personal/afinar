# Changelog

## Unreleased

## 0.9.0

- Fixed: `afinar try` no longer dead-ends with exit 2: it previews the drafted cases (labeled preview, never a gate pass/fail, ignored by `filing-ready`), then offers to pin them (`--pin/--no-pin`, `--expect ID=TEXT`). `--write-cases` is now the same as `--pin`. (#134, CHOE-69)
- CLI: `afinar check` runs a default no-skill control baseline after the skill run, with per-run cost, tokens, and wall time in the summary; use `--no-baseline` to skip or `--refresh-baseline` to refresh the cache. (#138)
- Judge: guard cases that supply their own facts (`*-given`) no longer fail on numbers or quotes that came from the prompt or bound fixture files; the judge now sees those inputs and a fail citing only supplied values is withdrawn with a visible warning.
- Workspace guard: only writes outside the workspace, reads of private user files (SSH/GPG keys, keychains, browser profiles, credential stores, .env), and reads of protected pack/suite folders void a run. Tool lookups and system-folder or workspace-parent listings are logged; reads of ~/.aws and ~/.azure are a warning. Both show on the task in the report and history (CHOE-69).
- CLI: `afinar lint` scans SKILL.md and template files for slots that invite made-up facts (rules TL01–TL04). Optional `--draft-cases` writes trap drafts to `evals/drafts/cases.draft.yaml` without touching `evals/cases.yaml`.
- Case packs: `PackCase` now supports an optional `tags` list (normalized on load; omitted from YAML when empty).
- CLI: `afinar filing-ready` reads pack history and reports whether before/after guard/trap evidence is strong enough to file upstream (read-only; exit 0/1/2).
- Judge: narrow the missing `reply.txt` log fact to cases that declare `output/reply.txt` (or equivalent); wording checks can use other `output/` files when reply is not declared.
- Judge: suite-green log facts answer test-pass questions from recorded test-runner exit codes when available.
- CLI: `afinar verdict set|clear|list` appends human verdict rows to pack history without changing judge `passed` / gate.

## 0.8.1

Docs and examples only. No CLI, API or GitHub Action behavior change.

- Docs: `afinar examples install` writes seven skills (`Installed 7 examples (57 files).` in the UI). Quickstart first-run commands now pass the pack: `afinar check . --baseline --skill versions/fixed` and `afinar delta versions/broken . --skill versions/fixed`.
- Docs: settings paths are correct. New projects write `.afinar/` (an existing `.skillgate/` keeps being used), `afinar judge provider set --global` writes `~/.afinar/judge`, and `afinar keys set` is project-only.
- Docs: plugin and MCP local-install paths use `/path/to/afinar`. The GitHub Action example uses `name: afinar` and `AFINAR_JEV_API_KEY` (legacy `SKILLGATE_*` names are still read; `AFINAR_*` wins).
- Examples: the bundled `pdf` and `pdf-sabotaged` packs now use "Hello Afinar AI" and "Meeting notes: ship the Afinar AI demo." (fixtures, goldens and checks). Example `SKILL.md` files list `author: afinar` and say `afinar check`.
- README, quickstart, judge docs, plugin manifests and the `skillgate-ai` compat package now pin 0.8.1 (`skillgate-ai` 0.8.1 depends on `afinar>=0.8.1,<1`).
- Release docs: new patch-release section, including moving the floating `v1` Action tag to the release.