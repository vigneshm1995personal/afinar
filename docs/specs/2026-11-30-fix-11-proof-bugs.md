# Skill Gate — fix 11 proof bugs (base a3e687a)

## Summary

One draft PR fixing baseline/MCP/judge/ingest issues found in `~/skillgate-proof` on Mac mini. Tests required per bug; no version bump or merge.

## DO-NOT-TOUCH

- `~/Developer/kwizzy-ai`, `~/Developer/workout-app`
- `MARKETING_VERSION`, `CURRENT_PROJECT_VERSION`, PyPI/GHCR publish, git tags
- Unrelated refactors, UI/web rebuild unless docs-only

## Step order

1. Bug 1 `_reference_twin` + gate `SKILLGATE_ROOT` pin for check target
2. Bug 2 `skill_arm=none` verdict
3. Bug 3 baseline `--case`
4. Bug 7 shared `validate_case_pack_file` (before 6 ingest)
5. Bug 5 judge write root + `--global`
6. Bug 6 Jev parse + `contains` + `pass_rubric`
7. Bug 4 `AgentSessionJudge`
8. Bug 9 compact poll payloads
9. Bug 10 detached subprocess runner
10. Bug 11 `wait_seconds` on `check_poll`
11. Bug 8 MCP `baseline_compare` / `version_compare`
12. Docs README + docs/mcp.md + docs/pack.md

## Bugs

### 1 — baseline parent `skills/pdf` crash

- **Change:** `engine/run_setup.py::_reference_twin` — only `root / "skills" / "pdf"`, no `parents`. `gate.run_check` sets `SKILLGATE_ROOT` to resolved project when unset.
- **Tests:** `test_reference_twin_does_not_walk_parents`, `test_baseline_check_no_parent_crash`
- **Repro:** `cd ~/skillgate-proof && skillgate check skills/xlsx --baseline` (no traceback)

### 2 — no-skill arm scoring

- **Change:** `engine/task.py::_judge_task` — if `skill_arm=="none"`, `trigger_passed=True`.
- **Tests:** `test_baseline_none_arm_ignores_skill_trigger`
- **Repro:** grade arms script shows none arm pass on output rules

### 3 — `--baseline --case`

- **Change:** `baseline.run_baseline_comparison(case_ids=...)`, filter suite; `cmd_gate._run_baseline_gate` passes `case_id`; unknown → exit 2.
- **Tests:** `test_baseline_honors_case_filter`, `test_baseline_unknown_case_exits_2`
- **Repro:** `skillgate check PACK --baseline --case foo` runs one case only

### 4 — AgentSessionJudge

- **Change:** `judge.py::AgentSessionJudge.judge` drives injectable CLI runner; parse JSON verdict.
- **Tests:** `test_agent_session_judge_parses_verdict`, `test_agent_session_judge_timeout`

### 5 — judge provider set path

- **Change:** `paths.project_write_root()`; `cmd_judge_provider` `--global`; exclude `Path.home()` from keys walk in `config_root_for`.
- **Tests:** `test_judge_provider_set_writes_cwd_skillgate`, `test_judge_provider_set_global_flag`

### 6 — scorer / contains / rubric

- **Change:** `judge_providers/jev.py` OpenRouter answers parsing; `scorers.py` substring `contains`; `case_pack.models` `pass_rubric`; docs.
- **Tests:** `test_jev_parses_openrouter_output_choices`, `test_contains_substring_not_exact`, `test_pass_rubric_scored_by_judge`

### 7 — ingest validation

- **Change:** `pack_validate.py::validate_skill_pack_cases`; `ingest._require_cases_match` + `validate_skill` share it.
- **Tests:** `test_ingest_rejects_invalid_cases_yaml`, `test_validate_skill_same_as_ingest_cases`

### 8 — MCP baseline tools

- **Change:** `mcp/tools.py` + `mcp/server.py` `baseline_compare`, `version_compare`
- **Tests:** `test_mcp_baseline_compare_smoke`, `test_mcp_version_compare_smoke`

### 9 — compact MCP reports

- **Change:** `mcp/compact.py`; `check_poll`/`report_get` default compact; `include_report=True` full
- **Tests:** `test_check_poll_compact_under_8k`, `test_report_get_full_only_when_requested`

### 10 — runs outlive MCP client

- **Change:** `run_registry.py` subprocess `skillgate-ai run-worker`; poll disk via `read_run_status`
- **Tests:** `test_mcp_run_survives_registry_reconnect`

### 11 — check_poll wait

- **Change:** `check_poll(..., wait_seconds: int | None)` cap 120s
- **Tests:** `test_check_poll_wait_until_done`

## Acceptance

- `pytest -q`, `ruff check`, `ruff format --check`, `mypy src` green locally and on GitHub CI
- Repro packs in `~/skillgate-proof` pass without known regressions
- Draft PR only