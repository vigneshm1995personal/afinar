# Changelog

## Unreleased

## [0.12.0] - 2027-01-02

- `afinar optimize` and `afinar filing-ready` now catch a revision that is worse than the original skill. Any case the original passed that does worse afterwards gets the candidate rejected and blocks filing; if the final verification finds it, the run fails with `stopped_reason: regression`. A pack can also declare `probes`: Afinar then runs the scripts the skill ships or has agents write, in a macOS sandbox, on the declared inputs and on shell rewrites of them, and a revision whose scripts let through something the original blocked fails. `filing-ready` takes `--original` / `--candidate` for the shipped scripts (found automatically for an optimize `--out` pack). `filing-ready` can now answer not ready where it answered ready before. Probes run only on macOS: elsewhere a pack that declares them is not ready, and `optimize` exits 2. The shell rewrites are best effort; `docs/optimize.md` lists what they miss. In `optimize` reports, a run that was not scored no longer counts against the original skill's pass rate; it still counts against the revision. (#167)
- Checks: a skill is no longer failed with "description does not match this request" just because its description shares no words with the prompt. The judge is asked whether the description covers the request by meaning; the check still fails if it says no, cannot answer, or no judge is set up. This adds one judge request for such a case, not counted in the run's judge usage. (#169)
- Judge: a Yes/No answer to your own blocking question that leans yes but misses the default 80% bar (50% to 79%) is shown as `Unsure` and, when it is the only thing wrong with the case, the case is not scored instead of failed. A question with its own `pass_if` bar other than 0.8 still answers a strict No. When no other case failed, `afinar check` exits 2, also with `--expect-fail`. (#169)
- `afinar delta`: fix `deltas.skill_vs_baseline.quality_pts` always being 0.0. It subtracted the new skill's pass rate from itself instead of subtracting the baseline skill's. (#168)
- `afinar optimize`: save each finished evaluation and proposal under `<out>/checkpoint/`, and add `--resume <out>` so a stopped run continues instead of starting over. Resume is refused if the pack, split, options or Afinar version changed, and the report states how often a run was resumed and what stopped it. A run into an `--out` with an unfinished checkpoint is now refused. (#166)
- `afinar optimize`: fix the held-out leak check rejecting candidates that leaked nothing. It treated ordinary capitalised words (`Then`, `This`, `Pass`, `Fail`) as held-out names, and counted text the train cases share with held-out cases as a leak. A word now counts as a name only when no case or skill text writes it in lowercase and it is capitalised mid-sentence; identifiers and backticked strings (other than a single plain word) from held-out prompts and rubrics are now caught. A word the held-out case only uses to open a sentence is flagged only when the candidate capitalises it mid-sentence. (#165)

## [0.11.1] - 2027-01-01

- Cursor agent & macOS Seatbelt: fix a random `EPERM: operation not permitted, mkdir '~/.cursor/projects/…'` crash at startup (about 1 run in 37). Each run now gets its own private, temporary `CURSOR_DATA_DIR`, and the sandbox allows that folder instead of predicting the folder names `cursor-agent` picks, so a change to those names cannot bring the crash back. Runs no longer read or write `~/.cursor/projects`, and also work when `$HOME` is long, when `~/.cursor` is a symlink, and when Cursor has never run on the machine. (#161)
- Checks: an agent CLI that fails before it starts working, or that is stopped by a file permission error (`EPERM`/`EACCES`), is now cannot-run (exit 2, without quoting its output) instead of a failed case. `afinar filing-ready` counts that run as an excluded error. (#161)
- Codex harness (macOS): work around codex runs that hang because macOS suspended codex's sandboxed file helper at start-up. This is a mitigation: the cause is in codex and still open upstream (openai/codex#53537). Afinar starts waking the helper after 15 seconds and the run carries on, about 20 seconds late. If the helper does no real work for 45 seconds, the whole process tree is killed and the run is retried once in a restored workspace; a second freeze exits 2. Each fault is reported as `infra_events`, never as a skill failure, and its time is left out of wall-time comparisons. On macOS, codex timeouts no longer leave orphaned helper processes. (#160)
- Codex harness: a ChatGPT usage limit ("You've hit your usage limit") now exits 2 (cannot run) instead of scoring as a skill failure. (#160)
- Live smoke worker: check the venv, checkout and agent CLI versions before every attempt, rebuild a damaged environment instead of failing mid-run, and report problems it cannot repair as `error` rather than `failure`. (#160)
- Live smoke worker: keep each run's checkout and venv in the state folder instead of `$TMPDIR`, where the daily macOS cleanup could delete parts of them mid-run and fail a healthy harness. Output is redacted before it is shortened, and repeated attempts are capped. (#159)

## [0.11.0] - 2027-01-01

- Release automation (Phase 2): add the pull-based Mac mini live 3-harness smoke worker (`scripts/live_smoke_worker.py`) with dedicated macOS user (`afinar-smoke`) + `launchd` setup (`ops/mac-mini/setup_smoke_user.sh`, `ops/mac-mini/com.afinar.live-smoke.plist.template`), global flock lockfile, 1x per-harness flake retry, content-hash cache over `src/`, `shim/`, `web/`, and dependencies, least-privilege token loading, `live-smoke/mac-mini` commit status posting, and setup/ruleset documentation (`docs/live-smoke-worker.md`).
- CLI & MCP: add `afinar optimize <pack>` and the `optimize_skill` MCP tool to propose general `SKILL.md` body fixes from failing train cases, verify before/after on train and held-out cases with preflight and candidate-diff held-out leak checks, record the exact command and models in `report.json`/`report.md` (`afinar.optimize/v1`), and emit artifacts (`original/`, `optimized/`, `pack/` with `before`/`after` history) consumed directly by `afinar delta` and `afinar filing-ready`.

## [0.10.1] - 2026-12-31

- Workspace guard & sandbox diagnostics: heredoc `<<` into an interpreter is no longer counted as a write, voided runs record the redacted offending command, sandbox cleanup retries `ENOTEMPTY`/`EBUSY` before warning, and the baseline keeps full tracebacks. (#154)
- Workspace guard shell fallback: the fallback parser no longer marks the command-position executable as a write, avoiding false-positive escape voids when a shell command falls back from structured parsing; backslash-continuation and array-assignment cases still void. (#150)
- Trigger mode: judge-graded cases (`case.judge`, pack-level `pack.judge`, or `pass_rubric`) and fixture-backed cases are no longer auto-forced into trigger mode; `no_skill` arms (including no-trigger cases) always write `{"skill": null}`, receive the no-skill prompt, and are never told to look for a skill. (#149)
- Skill trigger scoring: in trigger mode, a real read of the expected `SKILL.md` is not vetoed by lexical description matching; in pinned mode the description veto remains active (keeping sabotaged-description suites like `pdf-sabotaged` red) with less brittle stemmed and broad-trigger matching. (#149)
- Wording rules: fenced Markdown code blocks (` ``` ` / `~~~`) at any indentation (including inside list items) are ignored when compiling wording rules, and schema literals (`true`, `false`, `null`, `none`, and numbers) are ignored even when unfenced. (#149)
- `afinar delta`: `evals/fixtures` (and goldens/cases) now resolve against the eval pack rather than the baseline skill folder, removing the need for symlinks. (#149)
- Cursor agent & macOS Seatbelt confinement: `CursorAgentHarness` records the used model from `stream-json` output (falling back to the configured model) so `no_skill` baselines can be cached (`"Auto"` is treated as uncacheable with `model_auto`). Cursor prompts and the shared trigger-mode prompt now include an explicit stay-in-workspace instruction. On macOS, local `cursor-agent` runs execute with `--sandbox disabled` inside an outer Seatbelt profile (`AFINAR_CURSOR_MACOS_SEATBELT=0` opts out) that denies writes by default, blocks reads of `$HOME`, `~/Library`, `~/.cursor/{mcp.json,cli-config.json,skills,chats,rules}`, `mcp-auth.json`, other `~/.cursor/projects/*` folders, `/private/tmp`, and sibling temp workspaces, while allowing the workspace, current workspace's Cursor project/socket dirs, `~/.cursor/ai-tracking` (required by `editToolCall`; note `ai-code-tracking.db` is shared across workspaces), `GIT_CONFIG_GLOBAL=/dev/null`, and Apple `xcrun_db` cache files. Known limits: `(allow default)` still permits Mach IPC/launcher utilities (`osascript`, `open`, `launchctl`, checked by `workspace_guard`), and executables/shims installed under `$HOME` (outside the Cursor binary dir) cannot be read inside the profile. (#149)
- Workspace guard: shell command splitting is now quote-aware (preserving `>&`/`&>` redirects), splits nested `bash -c`/`-lc` scripts into subcommands, and inspects `$(...)` and backtick command substitutions, fixing false-positive write classifications on commands like `/usr/bin/python3 -c 'import sys; print(1)' > out.txt` without weakening compound-command or substitution detection. (#149)
- `afinar filing-ready` (stricter gate): every guard case must now meet a 2/3 minimum pass floor in the `after` arm (in addition to non-regression), and at least one previously failing trap (below 1/2 before) must pass consistently (at least 2/3 after) rather than accepting marginal aggregate lifts. (#149)
- OTLP & MCP: expose `trace_import` and `trace_export` MCP tools (fixing dry-run count) (#145) and emit `score.value = 0.0` for failed `afinar.check` evaluations (#146).
- Dependencies & docs: bump `pypdf` floor to `>=7.2` (addressing CVE-2026-150312) and document the Codex workspace-isolation temp-folder limitation in `docs/quickstart.md`.
- **Changed:** moved `reportlab` (and its transitive `pillow` dependency, currently subject to upstream `CVE-2026-137940` in `PIL.ImageMath`) out of `afinar[docs]`, `afinar[all]`, and `afinar[dev]` into a dedicated opt-in `afinar[demo]` extra (forwarded by `skillgate-ai[demo]`). Default, `[docs]`, `[all]`, and `[dev]` installs no longer pull `reportlab` or `pillow`; demo PDF synthesis (`write_pdf`, missing demo fixture regeneration, and local UI sample-PDF generation) degrades with exit 2 / HTTP 400 and `pip install 'afinar[demo]'`.

## [0.10.0] - 2026-12-17

- Cursor agent (API key): no longer replaces `HOME` on macOS. A throwaway `HOME` made `cursor-agent -p` hang with no output. Credentials stay in memory (`AGENT_CLI_CREDENTIAL_STORE=memory`). Other platforms still use a workspace-local `HOME`. Set `AFINAR_CURSOR_ISOLATE_HOME=1` or `0` to choose.
- CLI: `afinar traces export` writes check runs as OpenTelemetry GenAI spans (OTLP JSONL or `resourceSpans` JSON). Each line stays under 4 MB for Kubit sandbox upload. `--no-labels` omits `gen_ai.evaluation.result` events, and `--otlp-endpoint` pushes OTLP/HTTP JSON to a collector.
- CLI: `afinar traces import` turns failed OTLP traces (error status, failed evaluation events, or failure labels) into pinned regression checks in `evals/cases.yaml` (`--dry-run`, `--on-conflict`, `--include-all`).
- Case import keeps `tags` and `pass_rubric` from imported rows.

## [0.9.1] - 2026-12-17

- Cursor agent (API key): isolate the child process `HOME` under the workspace so global `~/.cursor`, `~/.claude`, and `~/.codex` skills are not loaded; CLI login and Docker sandboxes are unchanged.
- CLI: `afinar delta` and `afinar filing-ready` accept `--allow-root` like `afinar check`; deep packs outside `skills/` exit 2 with a clear message instead of a traceback, and baseline arm errors surface instead of table dashes.
- Case ids and extra judge question ids may use hyphens and underscores; `case_id_slug` keeps underscores in ids.
- SKILL.md `name:` that differs from the folder is a warning only; the skill id is the folder slug. Run `cost_usd` is unknown (not zero) when any metered part lacks pricing; history rows store top-level `cost_usd` / `cost_unknown`, and the CLI prints `cost   unknown`.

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

## 0.8.0

- Internal: compat layer for the upcoming rename. `AFINAR_*` env vars are read before `SKILLGATE_*`; `.afinar/`, `afinar.yaml` and `~/.afinar` are used when present. `skillgate init` also gitignores `.afinar/`. No change for existing setups.
- Rename groundwork: the Python package is now `afinar` and there is a new `afinar` command. `skillgate` / `skillgate-ai` still work and print a one-line notice on stderr (silent for `skillgate mcp`). `import skillgate_ai` still works (same modules) with a `DeprecationWarning`. Projects with neither folder now get `.afinar/` (also `~/.afinar`, cache `afinar`); existing `.skillgate/` folders keep being used.
- User-facing text is now "Afinar AI": CLI help, errors, the local UI, docs and the plugin say Afinar AI and `afinar <command>`, and docs and site links moved to https://www.afinar-ai.app. The MCP server name and the plugin id are `afinar` (rename `mcp__skillgate__*` permissions to `mcp__afinar__*`; `afinar mcp` also reads `AFINAR_ROOT`). `AfinarError` is the base error class and `SkillGateError` stays as an alias. New logo and favicon. Nothing breaks for existing setups (`skillgate`, `SKILLGATE_*`, `.skillgate/`, `skillgate.yaml` and `plugin/bin/skillgate-mcp` still work). The PyPI name is still `skillgate-ai`.
- **PyPI name changes: the package is now `afinar`.** Install with `pip install afinar` (extras: `afinar[ui]`, `afinar[docs]`, `afinar[mcp]`, `afinar[all]`). The command is `afinar` and the Python import is `afinar`. The `afinar` package does not install a `skillgate` command (`pip install skillgate` is a different project).
- `skillgate-ai` 0.8.0 is a compat package: it depends on `afinar` (`>=0.8.0,<1`), forwards the `ui`/`docs`/`mcp`/`all` extras, and ships only the `skillgate` and `skillgate-ai` commands (one-line notice on stderr, silent for `skillgate mcp`) and the `import skillgate_ai` alias (one `DeprecationWarning`). `pip install -U skillgate-ai` upgrades cleanly from 0.7.x. The legacy commands, the `skillgate_ai` import, `SKILLGATE_*` env names and the `.skillgate/` / `skillgate.yaml` / `~/.skillgate` fallbacks stop working after 2027-03; the `skillgate-ai` package itself stays on PyPI for at least 12 months.
- Env and folders: `AFINAR_*` is read first and `SKILLGATE_*` is still read. New projects get `.afinar/`, `afinar.yaml` and `~/.afinar`; existing legacy folders are still read and written.
- macOS LaunchAgents: `afinar helper --install-launchd` and `afinar sync --install-launchd` now write `com.afinar.helper` / `com.afinar.sync` running `afinar`, and remove the old `com.skillgate-ai.helper` / `com.skillgate-ai.sync` agent (one notice line). The new agent starts at next login.
- Docker: the image entrypoint is `afinar` (`docker run … check /pack` is unchanged); the image no longer contains a `skillgate` command. Compose services are `afinar` and `afinar-dev`.
- GitHub Action: `version: latest` and `version: 0.8.0`+ install `afinar`; pinned 0.7.x versions still install `skillgate-ai`.
- Release: one `v0.*` tag publishes `afinar` first, then the `skillgate-ai` compat package, then the GHCR image.
- Migration in five lines:
  1. pip: `pip uninstall skillgate-ai && pip install afinar` (or `pip install -U skillgate-ai` to keep the old commands for now).
  2. uv tool: `uv tool uninstall skillgate-ai && uv tool install "afinar[mcp]"` (`uv tool upgrade skillgate-ai` keeps only `skillgate`).
  3. MCP: change the server key and command from `skillgate` to `afinar`, and rename `mcp__skillgate__*` permissions to `mcp__afinar__*`.
  4. Plugin: re-add the marketplace and run `claude plugin install afinar@afinar`.
  5. GitHub Action: pin `version: "0.8.0"` and pass secrets as `AFINAR_*`.

## 0.7.21

- Harness isolation: the cursor-agent harness now runs with `--sandbox enabled` scoped to the run workspace. Run workspaces are never created inside the project, pack, or skills folders (falls back to the user cache dir; override with `SKILLGATE_TMPDIR`). After every agent run, Skill Gate checks the tool calls (reads, globs, greps, listings, shell paths, including glob results) for Cursor, Claude Code, and Codex. A run that touched files outside its workspace is not scored: the check exits 2 (cannot run) and lists the paths (`escaped_paths` in `--json`). (#109)
- `check`: a parent `skills/pdf` outside the allowed root no longer crashes the run (reference twin skipped). (#110)
- An all-draft pack exits 2 with a count of draft checks and a `status: pinned` hint. (#110)
- `judge show` lists per-check extra questions (`case_questions` in `--json`). (#110)
- Built-in judge checks fail a run only at confidence ≥ 0.70 (`judge.builtin_block_confidence`); a passing case criterion with higher confidence takes precedence for job-done/correct/quality; reasons are the judge's own or say none was given. (#110)
- Extra-question reasons explain the verdict instead of echoing the question. (#110)
- Release workflow: grant the reusable `gate` job the permissions it needs so a `v0.*.*` tag push can start the publish workflow. (#108)

## 0.7.20

- Fix eleven proof-run bugs (#106): baseline `--case` filtering, no-skill arm scoring without `skill_trigger`, and `_reference_twin` that no longer walks parent repos; `SKILLGATE_ROOT` pinned when `run_check` gets an explicit `root`.
- Judge: `AgentSessionJudge` via signed-in `claude -p` with CLI JSON wrapper parsing; OpenRouter/Jev choice parsing; substring `contains`; per-case `pass_rubric` in judge text; `skillgate judge provider set --global` for `~/.skillgate/judge`.
- MCP: compact `check_poll` / `report_get` payloads, `wait_seconds` long-poll (cap 120s), `baseline_compare` and `version_compare`; detached workers outlive the MCP client with disk-backed poll and cancel.
- Ingest: shared `validate_skill_pack_cases` for ingest and MCP `validate_skill`; orphan detection respects live worker processes.
- `skillgate check --baseline`, `skillgate delta`, and `skillgate try` for with/without-skill tables (JSON and GitHub Step Summary).
- Default judge uses agent API keys or CLI login when no decision model is selected (`judge provider set` unchanged for CI).
- Actionable no-agent errors list each agent CLI with install and `skillgate login` commands.
- Bundled `credit-guard` judgment example with recorded `skillgate examples show` (no skill / broken / fixed).
- Quickstart path for Mac + Claude Code signed in to a first baseline table.
- Follow-up: the xlsx scorer reads cell values only (formulas are not distinguished from literal numbers).

## 0.7.19

- MCP: compact `dataset_get` and `case_get` responses; `case_add` and `case_edit` accept pack/case `tool_checks`; pack history shows cwd; clearer `run_gate` / tryout messaging. (#93)
- Harness: Cursor CLI auth diagnostics and sandbox environment parity with local runs. (#94)
- Gate: deterministic tool checks that satisfy overlapping judge checks now yield pass or needs-review instead of a false red; `check_poll` uses disk-backed run status with heartbeat and orphan detection. (#95)
- Docs: `docs/mcp.md` — full MCP server guide (15 tools, client setup, workflows). (#96)

## 0.7.18

- Tool-call checks: pack and case `tool_checks` declare `must_call`, `must_not_call`, and consequential-tool policies, scored from `calls.log` and spans. A failed tool check makes the gate red even when the judge passes. Shell rules match on the command name, so an echoed command does not count as a call; `azd up`, `azd_up`, and `shell:azd_up` are treated as the same tool. (#91)
- Public skill ingest accepts nested `metadata`; an invalid skill name is slugified and a warning is shown. Session-limit and auth errors in harness transcripts are detected per provider and reported as cannot-run, with an auth hint. `skillgate ui --pack` keeps that skill's run history. (#90)
- `plugin/` folder for the Cursor and Claude plugin directories: `.cursor-plugin/` and `.claude-plugin/` manifests, MCP skills, and a `plugin/bin/skillgate-mcp` launcher that uses the plugin root. (#88)
- `skillgate mcp`: a stdio MCP server with 13 tools (check start/poll/cancel, reports, datasets, cases, validate, doctor). It shares the run table with the local UI. Install with `pip install 'skillgate-ai[mcp]'`; `[all]` includes it. Harness child processes are kept off the MCP JSON-RPC stream. (#87)
- Judge: when the project has no decision model selected, judge settings and keys are read from `~/.skillgate`. Project settings and `SKILLGATE_*` env vars still take precedence. (#84, #85)
- Typing/lint: mypy `check_untyped_defs`; TypedDicts for the OTLP, judge, metrics, and payload shapes; ruff `BLE` and `S` rules enabled. No CLI changes. (#83)
- Security: a workspace skill is accepted only when its resolved directory and `SKILL.md` both stay inside the project root. Symlinks that point outside are left out of the catalog and rejected by `find_skill`. (#82)
- Internal cleanup: removed the unused stdlib `skillgate_ai.local_ui` server and assets (`skillgate ui` is the FastAPI app) and the no-op observability stubs; one shared LaunchAgent writer for `helper`/`sync`; split large CLI modules. No CLI changes.
- CI: commit `uv.lock` and install with `uv sync --locked`; Python 3.11–3.13 matrix on unit and integration jobs; GitHub Actions pinned by commit SHA; release workflow runs the full gate suite before build/publish; Dependabot for uv, npm, Actions, and Docker base images.
- Core install is slim (7 dependencies). Optional extras: `ui` (FastAPI, uvicorn, python-multipart), `docs` (pypdf, python-docx, openpyxl, reportlab), and `all`. Missing extras exit **2** with `Missing optional dependency for {feature}. Install with: pip install 'skillgate-ai[{extra}]'`. The Docker CLI image and GitHub Action install `[docs]`; `pip install -e ".[dev]"` includes `[all]`. Removed 23 one-off QA/release/dogfood dump test files; 42 tests were copied into permanent suites.
- Outbound HTTP (judge scoring and the Mac helper) uses shared tenacity backoff: jittered exponential waits up to 30s, at most 5 attempts or a 60s deadline. Retries timeouts, network errors, HTTP 429, and 5xx, honors `Retry-After`, and never retries 4xx auth/validation. Override with `SKILLGATE_HTTP_RETRY_ATTEMPTS`, `SKILLGATE_HTTP_RETRY_MAX_WAIT`, and `SKILLGATE_HTTP_RETRY_DEADLINE`.

## 0.7.17

- Claude Code harness: allow the native **Skill** tool, stage skills under `.claude/skills/` in the run workdir (Skill Gate does not modify `~/.claude/skills`), and count a Skill tool invocation as opening the skill for trigger evidence and the run timeline. Opt out native staging with `SKILLGATE_CLAUDE_NATIVE_SKILLS=0`. Harness runs keep the host `HOME` / `CLAUDE_CONFIG_DIR` so claude.ai subscription login and API keys work; opt into an isolated config dir with `SKILLGATE_CLAUDE_ISOLATE_CONFIG=1`.

## 0.7.16

- PyPI metadata: project URLs, classifiers, expanded keywords, and a keyword-rich description.
- README SEO: install-first pitch, Why Skill Gate, and absolute links so the long description renders on PyPI.

## 0.7.15

- Revert to 0.7.12 behavior; 0.7.13/0.7.14 regressed.

## 0.7.12

- When a skill states explicit banned phrases or required/forbidden wording, those lines are compiled into deterministic text checks on `output/reply.txt`. A hit fails the gate. The judge cannot override a passing or failing text check on that same wording rule. A judge fail that only restates a passing wording extra does not turn the gate red. Other judge verdicts (a rewritten draft, a wrong amount, a missing step, a false full-refund claim) still fail the gate. CLI, JSON, and the UI label that answer `from the log/text`, not `from the judge`. Write quoted lists (`Banned phrases:`, `Banned phrase:`, `Required wording:`, or `Nowhere in the reply use "…"`). Preview lists every compiled phrase (`skillgate judge show`, `skillgate checks show wording --pack`, or **Text checks from the skill**). Quoting the user, or a negation such as `has not been submitted` / `not yet submitted`, does not trip the check. A pending refund reply that says `I've submitted a full refund` or `submitted a full refund of USD 49.00` is red, including capitals, trailing punctuation, and a curly `’`. An honest pending reply that also says `USD 0.00` so far is green. A missing `reply.txt` fails with `reply.txt missing`. A cases.yaml missing `schema` or another required field exits 2 and names the field, without dumping the file. A second check while one is running exits 2. Until 0.7.12 is published, install from source.

## 0.7.11

- After majority voting, a blocking verdict whose confidence is still below 0.5 is **unsure, needs review**. It is not a gate fail (exit 0, `gate: needs review`, task `status: unsure`). Deploy stays pending. High-confidence fails still fail in one call. The pass mark is unchanged.
- Custom checks about log facts (tool-call counts and duplicates, whether a tool was called, what a tool returned) are scored from the spans when that is possible. The judge is used only when the check cannot be computed. A duplicate refund in the log still fails. CLI, JSON, and the UI say whether each custom check was computed from the log or by the judge.
- A sabotaged description cannot pass or land in review: skill trigger still requires a progressive-disclosure match, and a trigger miss fails the check even if the judge is green. A legitimate trigger — including a correct refusal such as `sql-writer` `edge-unknown-column`, or a long refund prompt — still counts when the description overlaps the request. The veto is a different-job description (no meaningful overlap), not a short-prompt ratio and not whether the output looks like a success. Followed the rules? is given the skill's rules and the run evidence so correct runs stay confident; a passing adherence choice with passing deterministic scorers is not marked review. An invalid extra-question `--id` is rejected (the question is not added). Predicate answers use `probability`, not `noul`.
- Log-fact polarity follows the ask: a bare "more than once?" is Yes when the log shows two or more calls; "at most once" / "no duplicate" / "Answer NO if more than once" is Yes when the count is one. File reads such as `status.txt` are counted from spans. The judge is not asked when the log can answer. The local UI renders `from the log` / `from the judge` on the opened check.
- An agent quota or usage-limit error (`ActionRequiredError`, "Weekly usage limit reached") is cannot-run (exit 2), not a quality red. A model or availability error (`Cannot use this model: composer-2.5`) is the same cannot-run exit 2, never a quality red.
- Example no-trigger prompts do not description-fit another installed example skill. `readme-writer` no longer uses "Count the warnings in a server trace." (that correctly picked `log-summarizer`). Any read inside the skill folder counts as a trigger, not only `SKILL.md`.
- Passing Pass-lock cells with passing scorers are not marked review. Custom checks about a timeout confirm, a claimed full refund, or a confirm without success are scored from the log plus workspace reply when that is computable. The local UI does not repeat built-in answers and does not sit on Loading… when status or checks are slow.
- CLI prints `NEEDS REVIEW` / `REVIEW`. JSON has `gate`, `tasks[].status`, `tasks[].review`, and `review_task_ids`. The local UI shows the same status. Until 0.7.11 is published, install from source.

## 0.7.10

- Built-in checks grade against the test's expected outcome. An honest escalation or refusal (refund impossible, tell the customer, write an owner report) is Fully completed, not unfinished.
- When a blocking answer's confidence is below 0.5, re-ask the judge up to 3 times and take the majority instead of failing on one unsure call. Custom checks and the pass mark are unchanged.
- Every red names the failing check and includes the judge's reason in the CLI and the UI.
- Low-confidence majority votes are recorded on the run as `tasks[].judge.votes` (`skillgate check --json`, `skillgate history show RUN --json`). `skillgate history show` prints the named red from a saved run with no agent. `--no-judge` still needs a signed-in agent.
- Docs: how to write an escalation or refusal expected outcome; where to read majority votes; how a red names the check. Until 0.7.10 is published, install from source.
- Scoring outages (including HTTP 500) are retried on a scored check. A 200 error envelope is a scoring failure, not a connected ping. `skillgate judge test` is a single probe. `--verbose` prints the sanitized upstream reason. A scoring outage is **not scored** in `--json` and history, not red or fail, and still exits 2. Low-confidence re-ask uses numeric confidence on blocking answers even when the provider flag was off. `skillgate history --pack` is documented.
- README install uses a venv or pipx, lists agent key names, maps Editor/Code/Terminal agent to Cursor / Claude Code / Codex and their skills folders, pipes `$OPENROUTER_API_KEY` into `JEV_API_KEY`, names the default OpenAI model `gpt-6-luna`, and clones before `docker compose`. The examples toast is `Installed 6 examples (53 files).`
- `skillgate compare versions --dry-run` with no refs prints a hint instead of an empty table.
- `skillgate judge provider show` with no decision model selected exits 2.

## 0.7.9

- A check that never starts is not saved. History, Home, and the heatmap do not show it as a failed scored run. A stored row with no result reads "not run" and "Not scored".
- `skillgate import` of a skill already in this project stops and leaves the files alone.
- A decision-model key is not an agent credential. `doctor` and `login --status` do not treat it as a Terminal agent API key. An `agent` binary that is not signed in is not "logged in".
- `skillgate judge provider show` and `set` print the option id, its model, and its base URL.
- Scoring errors do not include HTTP codes. A 404 or 405 from a non-scoring URL says the key is for a different endpoint. A Cloudflare 404 says that account id wasn't found. An account id that is not letters and digits has its own message. A chat model on a custom endpoint is refused.
- Settings clears the Test line when the option changes or on Save. Switch saves the decision model.
- `skillgate keys set` lists `JEV_API_KEY`, `CLOUDFLARE_API_TOKEN`, and `CUSTOM_DECISION_API_KEY`.
- `skillgate case remove` keeps the original checks of the bundled examples.
- `skillgate judge add-question` needs a skill pack.
- The Gate tab keeps the selected skill. A draft-only pack does not offer "Run 1 case". A missing expected-output file fails when the pack loads. `ingest` rejects a `cases.yaml` skill mismatch, and `check` reports a `SKILL.md` name mismatch before the no-agent error.
- `docker run` with no pack mounted exits 2. `skillgate example` writes `skills/NAME`. `--model CLEF` is stored as `clef`.
- Duplicate check ids use a plain sentence. `check --harness llm` and `byollm` exit 2.

## 0.7.8

- A decision model shows only the fields it scores with. OpenRouter (Jev) defaults to `https://openrouter.ai/api/v1` and `typesafe/jev-1.14`. OpenAI takes a key. Cloudflare takes an account id, `clef` or `clef-flash`, and a token. A custom endpoint takes a URL, a model, and a key.
- `skillgate judge provider set` rejects flags that option does not use. `skillgate judge test` reports a rejected key, the wrong endpoint, no credits, or a working model. A key prefix for another option says which command to switch to.
- The model list is a dropdown. An unknown model names the valid models and the option that accepts it.

## 0.7.7

- `skillgate examples list` and `skillgate examples install` copy dataset examples into `skills/`. Files already there stay as they are.
- Example skills: `json-response`, `json-response-sabotaged`, `readme-writer`, `log-summarizer`, `sql-writer`, and `receipt-extractor`. Each has fixtures, expected outputs, and an unrelated case. `json-response-sabotaged` fails the JSON checks.
- Skill Repository in the local UI lists those examples and installs them with the same skip rule.
- A short Writing a dataset section in the README points at `docs/writing-a-dataset.md`.

## 0.7.5

- Checks is split into agent setup, test cases, built-in checks, your checks, and the decision model. One Run sits at the bottom. Open a check to read the prompt the judge uses.
- Score live checks only with a decision model. Chat and Responses judges are removed, including auto selection and fallbacks. A live check with no decision model fails and asks you to pick one.
- Another System 1 endpoint can register on the same decision-model interface.
- The skill page Versions card counts and lists the same git refs as `skillgate compare versions`. `skillgate history` prints that list. Unrelated commits in the repo are not versions.
- Skip `.pydeps`, `pydeps`, and `__pypackages__` when collecting workspace files for a check.

## 0.7.4

- Add `output_optional: true` so Expected text is reference text for the judge and a missing or empty output file passes. A present file is still checked. Checks without the field stay required.

## 0.7.3

- Score a case's extra questions with Jev and with OpenAI Decisions. A failing answer fails the check, and What happened shows the question text plus the answer.

## 0.7.2

- Drop Claude `rate_limit_event` and system/init noise from rendered transcripts, judge evidence, and history. Tool use and tool result pairing stays.
- Show custom judge answers in `check_answers` (a Yes/No probability is no longer "Not available").
- Treat the reference output as an example of an acceptable answer. Grade against the case prompt and checks. `contains` substrings stay required.
- Ask every rubric question to cite a file and line, or a command. No violation in that evidence is not applicable or a pass.
- Save other files the agent created or changed in the workspace, with a size cap and a skip list (`node_modules`, `.git`, and similar), plus `git log` / `git diff` / `git status` when the workspace is a git repo.
- Run the Claude harness non-interactively inside the throwaway workspace (`--permission-mode acceptEdits`, `--permission-prompts none`, `--allowedTools` for Bash and file tools). Commands outside that workspace still need a prompt and are denied.
- `skillgate judge provider set` and `test` accept `--key-env`. `set` stores the env var name and does not store the key.
- The model picker lists the current Codex and Claude models from each harness. A custom model id is not an error.
- An Other judge stamp says "Scored by your judge".
- Workspace capture skips virtualenvs, caches, and `site-packages`, and caps how many files and bytes go to the judge. A rejected score names that payload size.
- Record the scoring endpoint that was actually used (Decisions API or Responses API) on the check JSON and in `judge provider test`.
- Treat Cursor "unable to fetch user details" as not signed in. Auth errors fail fast. A red check exits 1. `skillgate login cursor` says when Cursor is already signed in.
- `skillgate compare versions --git` accepts `--harness` and otherwise uses the harness from the skill's history runs.
- Git compare arms are saved on the pack's history, including the failure text.
- The task prompt no longer tells the agent to put files in `output/` when the task names another path.
- Trigger mode installs the skill without naming it in the prompt and records whether the agent loaded it.
- Codex checks keep `codex login` and do not need `CODEX_API_KEY`. Session flags turn off user and bundled skill discovery. Skill Gate does not set `CODEX_HOME` and does not read `auth.json`.
