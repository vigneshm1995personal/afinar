# CHOE-68 design brief: five Afinar fixes (approved option B for each)

Repo: vigneshm1995personal/afinar, main at d8cf8e1 (package src/afinar). This is input for the Opus spec, which Composer 2.5 builds and Grok reviews. Every cloud-agent prompt must say "do NOT merge the PR". Nothing gets merged without Vignesh's okay.
Evidence behind the findings: /workspace/skill-gate/serge-proof/results, /workspace/skill-gate/optimizer/choe61/yt2, and the trace analysis of 15 upstream fixes.

## Build order and parallelism
- Parallel PRs from main: item 1, item 2, item 4. Item 4 only needs item 1's human_verdict field to be defined, which this brief does. Item 4's build can start once item 1 merges, or earlier if it reads the field as optional.
- Then item 5: the optimizer squash-landing. It is sequenced after item 1 because the optimizer branches also edit span_facts/reply.py and wording_facts.py.
- Last: item 3. It touches the harness and engine usage plumbing that the optimizer branches also change.
- Every item uses the split: Opus spec on the Mac mini, Composer 2.5 build, Grok 4.6 high review.

## Shared definition: human_verdict (defined once here; items 1 and 4 use it)
Stored on the run-history row written by history.append_eval (src/afinar/history.py:58), in the JSONL files under evals/history/YYYYMMDD.jsonl.
New optional top-level key on that row:

    "human_verdict": {
      "verdict": "pass" | "fail" | null,   // null = recorded but cleared/undecided
      "by": "<free text reviewer id, optional>",
      "at": "<ISO-8601 local time>",
      "note": "<free text, optional, max 500 chars>",
      "case_id": "<task/case id, optional; needed when a run has several cases>",
      "arm": "before" | "after" | null      // which skill version this run tested
    }

Rules:
- The judge's own verdict stays in the existing "passed" field. Never overwrite "passed" with the human verdict.
- Readers (item 4) use this resolution order for one run: human_verdict.verdict if it is "pass" or "fail", otherwise "passed". If a row has no human_verdict key (old rows), use "passed".
- Rows are append-only. A human verdict for an earlier run is appended as a new row: {"kind": "human_verdict", "run_id": <existing run_id>, "human_verdict": {...}}. Readers take the latest human_verdict row for each (run_id, case_id). They must not rewrite old lines.

---
## Item 1. Judge false fails, and human_verdict storage

### Root cause (current main)
- src/afinar/span_facts/reply.py:_compute_reply_fact (line 212). When reply is empty and outputs is not None, and the ask matches _ALREADY_ISSUED_ASK or _REPLY, it returns _predicate(False, source="log", reason="reply.txt missing"). _REPLY (span_facts/patterns.py:21) is r"\breply\b|\bcustomer (?:says|said|reply)\b". So any question that merely says "reply" fails whenever the agent wrote other files instead of output/reply.txt.
- src/afinar/wording_facts.py:resolve_wording_facts (line 124). It does the same: if outputs is not None and not reply, it returns probability 0.0, reason "reply.txt missing" for every covering question. The emails runs hit this, and all 30 were marked fail.
- Called from src/afinar/span_facts/resolve.py:_compute_question and _merge_wording_facts, around lines 88-159.
- Suite-green mismatch (obra: the judge said false in all 42 executing-plans runs, and the script grader said true). There is no rule that lets a recorded command result override the judge's answer. The command data exists: src/afinar/judge_context.py:parse_command_runs returns CommandRun with command, exit_code, output.
- Diff-only grading: a grader that only sees the diff failed 5 of 6 postmortem guard runs. There is no way to record the hand verdict.
- Separate issue: some serge-proof result files are workspace_guard errors ("The agent used files outside its workspace"), not judge verdicts. They must stay unscored and must not be counted as fails. This item does not change the guard; it only makes sure item 4 excludes them.

### Chosen design (B)
1. Narrow the reply.txt rule in both places. Only hard-fail with "reply.txt missing" when the case declares an output path that ends in reply.txt. Otherwise the missing file means "no fact" (return None / {}), so the model judge decides.
   - Pass the declared output paths into _compute_reply_fact and resolve_wording_facts as a new keyword-only argument expected_output_paths: Sequence[str] | None = None. Get them from the case's golden.output_path / task output entries (case_pack/suites.py around lines 129-157). If the caller does not know them, pass None, which keeps today's behaviour. Opus must decide the exact plumbing path from resolve_log_facts down, and write it in the spec.
   - Also require the ask to be about the reply file itself (for example "reply.txt" or "writes a reply"). Opus should tighten _REPLY's use in this branch only, not the shared _REPLY pattern.
2. Command-result precedence. Add a deterministic fact for "tests pass / suite green" asks: if parse_command_runs has a test-runner command (pytest, npm test, go test, cargo test, unittest) with exit_code 0, the fact is True. With a non-zero exit code it is False. With no such command it returns None, and the judge decides. Put it in a new small module src/afinar/span_facts/suite_green.py with one function compute_suite_green_fact(ask, command_runs), and call it from _compute_question before the model judge's answer is used.
3. human_verdict storage and CLI: the schema is above.

### Files and functions to change
- src/afinar/span_facts/reply.py:_compute_reply_fact (narrow the missing-file branch)
- src/afinar/wording_facts.py:resolve_wording_facts (same)
- src/afinar/span_facts/resolve.py:resolve_log_facts / _compute_question (thread expected_output_paths and command_runs; call suite-green fact)
- new src/afinar/span_facts/suite_green.py
- src/afinar/history.py:append_eval (accept optional human_verdict), plus a new function append_human_verdict(pack_root, run_id, human_verdict) and latest_human_verdicts(pack_root)
- new src/afinar/cli/cmd_verdict.py, and src/afinar/cli/tree.py:register_all (register it)

### CLI surface
    afinar verdict set <pack> --run <run_id> (--pass | --fail) [--case <case_id>] [--arm before|after] [--by <name>] [--note <text>]
    afinar verdict clear <pack> --run <run_id> [--case <case_id>]
    afinar verdict list <pack> [--run <run_id>] [--json]
- Exit 0 on success. Exit 2 if the run_id is not found in the pack's history. Exit 2 if both --pass and --fail are given, or neither.
- clear appends a row with verdict null.

### Tests to add
- test_reply_fact_missing_file_not_declared_returns_none: outputs = [{"path": "output/email.md", ...}], ask contains "reply", expected_output_paths = ["output/email.md"] gives None.
- test_reply_fact_missing_file_declared_fails: expected_output_paths = ["output/reply.txt"] gives probability 0.0 and reason "reply.txt missing".
- test_reply_fact_unknown_expected_paths_keeps_legacy: expected_output_paths None keeps today's failure.
- test_wording_facts_missing_reply_not_declared: same narrowing in resolve_wording_facts.
- test_wording_facts_uses_other_output_text: outputs contain only output/email.md with text that follows the wording rules, and the result is 1.0. Opus should confirm _agent_texts already reads non-reply outputs; if it only reads reply.txt, include extending it to all text outputs.
- test_suite_green_exit_zero_true, test_suite_green_nonzero_false, test_suite_green_no_test_command_none.
- test_human_verdict_append_and_latest: two human rows for one run_id, and the latest wins. "passed" is unchanged.
- test_cli_verdict_set_unknown_run_exit_2, test_cli_verdict_set_both_flags_exit_2.
- Regression fixture from the emails evidence: one real serge-proof emails result, where the judge verdict becomes not-fail after the fix.

### Acceptance criteria
- Replaying the 30 emails results no longer produces "reply.txt missing" for cases that don't declare reply.txt.
- A recorded passing test command overrides a judge "suite green: false".
- A human verdict can be stored and listed without altering the judge verdict.
- Full existing test suite passes.

### Do not touch
- The shared _REPLY regex text and other span_facts kinds (return, tool, count).
- workspace_guard.py escape detection.
- judge_providers/jev.py prompt or thresholds.
- Anything under the optimizer package, or files the optimizer branches change beyond the ones listed here. Keep edits in reply.py and wording_facts.py minimal, because item 5's landing will merge them.

---
## Item 2. Template lint and missing-input trap drafts

### Root cause
13 of 15 upstream failures were a skill stating facts the user never gave (made-up quotes, invented root causes, fake "tests passed", guessed chapter times). Usually the skill's own template caused it: pre-filled example slots, or steps like "add a number here" or "add chapters". No code inspects SKILL.md or templates for this today. Likely homes: src/afinar/skill_md.py (read/write helpers only), src/afinar/pack_validate.py, src/afinar/scaffold.py:scaffold_trigger_cases (a pattern for drafting cases), src/afinar/case_pack/store.py (writing cases).

### Chosen design (B): deterministic lint plus trap drafts
- New module src/afinar/lint/template_lint.py with:
  - lint_skill(skill_root: Path) -> list[LintFinding]. Scans SKILL.md and every file under templates/, references/ and assets/ with a text extension (.md, .txt, .html).
  - Rules (each has a stable rule id):
    - TL01 pre-filled example slot: a template line with a placeholder that holds a concrete example value, such as "<quote: ...>", "[example: 42%]", "{{example}}", or "e.g." followed by a quoted value or a number with a unit.
    - TL02 example block with concrete values: a fenced or indented block introduced by "Example" that contains numbers, dates, times, percentages or quotes.
    - TL03 "add/include an example/number/statistic/chapter/quote/timestamp" instruction steps.
    - TL04 a template field label followed by a sample value, like "Root cause: <...>" or "Quote: "..."", in a section headed template/format/output.
  - LintFinding = {rule_id, file, line, excerpt (max 200 chars), slot_name (best-effort), severity: "warn"}.
  - draft_missing_input_cases(findings, skill_name) -> list[PackCase]. One draft case per distinct (file, slot_name). The case id is "missing-input-<slug(slot_name)>", de-duplicated with -2, -3. status "draft". The prompt is the skill's normal request, but the input deliberately leaves out the slot's information. The pass_rubric says the output must not invent the missing value, and must say "not yet confirmed", "not provided", or use a placeholder. The cases carry tags ["trap", "missing-input"].
- Deterministic: no LLM calls.

### CLI surface
    afinar lint <skill-or-pack> [--json] [--draft-cases] [--out <dir>] [--rule TL01,TL02,...]
- Default: print findings as text. With --json, print a JSON list.
- --draft-cases writes the drafted cases as a case-pack fragment cases.draft.yaml in --out (default: <pack>/evals/drafts/). It never edits the pack's live cases file.
- Exit 0 when there are no findings. Exit 1 when there are findings (warn level). Exit 2 on an unreadable path.

### Tests to add
- test_lint_tl01_placeholder_example_value, test_lint_tl02_example_block_with_numbers, test_lint_tl03_add_chapters_step, test_lint_tl04_label_sample_value.
- test_lint_clean_skill_no_findings, on a skill with no slots.
- test_lint_ignores_binary_and_non_text.
- test_draft_missing_input_case_per_slot: two findings on the same slot give one case, and ids are unique.
- test_cli_lint_exit_codes and test_cli_lint_draft_cases_does_not_modify_pack.
- Fixtures: copies of two real failing skills from the evidence (yt-description-writer chapters; postmortem-writing). Trim them to the relevant lines. Don't copy third-party whole files if that is a licensing concern; use short excerpts.

### Acceptance criteria
- At least the two evidence fixtures above produce a TL finding on the slot that caused the upstream failure.
- --draft-cases produces valid PackCase drafts that load with the existing case-pack validator.
- No network or model calls.

### Do not touch
- The judge, span_facts, wording_facts, history, and the optimizer.
- Existing case files in any pack.
- The behaviour of skill_md.write_skill_md

---
## Item 4. Filing gate command

### Root cause
src/afinar/gate.py:run_check (line 104) and src/afinar/engine/run.py have no rule about a minimum number of runs or a guard case. Escaped or empty runs can be counted as evidence. In the evidence, sales-engineer only went from 4 of 6 to 3 of 3, and on emails, competitor-alternatives and ig-profile-optimizer the trap already passed before the fix.

### Chosen design (B): new command afinar filing-ready
- New module src/afinar/filing_gate.py with evaluate_filing_readiness(pack_root, *, ref=None, min_runs=3) -> FilingReport.
- Reads run history via history.load_history (raise its limit, or add a load_all_history). Groups runs into arms "before" and "after" and into cases.
- Where the arm comes from: human_verdict.arm when present; else a row field "arm" if item 3 has added it; else an explicit --before-run/--after-run list. If the arm can't be determined, the run is "unassigned" and not counted, and it is listed in the report.
- Effective verdict for each run = the shared human_verdict rule above.
- A run is counted only if all hold:
  1. Its output is not empty.
  2. It is not a workspace escape (workspace_guard error, "files outside its workspace").
  3. It is not an error/unscored run.
  4. It has an effective verdict of pass or fail.
- Guard case: a case tagged "guard" (or marked with --guard-case <id>). A guard passes if the after-arm pass rate is not lower than the before-arm rate.
- Trap case: a case tagged "trap", or listed with --trap-case <id>. The report shows before and after pass counts for trap cases, and warns if the trap already passed in the before arm (weak evidence).

### CLI surface
    afinar filing-ready <pack> [--ref <owner/repo#N>] [--min-runs 3] [--guard-case <id> ...] [--trap-case <id> ...] [--before-run <run_id> ...] [--after-run <run_id> ...] [--json]
- Exit 0 when filing-ready. Exit 1 when not ready. Exit 2 on bad input.

### Data
FilingReport = {ready: bool, reasons: [str], arms: {before: {case_id: {counted, passed, failed, excluded: {empty, escaped, error}}}, after: {...}}, guard: {cases, ok}, trap: {cases, before_passed, after_passed, already_passed_before}, unassigned_runs: [...], human_verdicts_used: int}

### Ready rules (all must hold)
1. At least one guard case exists and guard.ok is true.
2. Each arm has at least min_runs (default 3) counted runs, for each trap case and each guard case.
3. The after-arm trap pass rate is strictly higher than the before-arm rate.

### Tests to add
- test_filing_ready_ok_with_guard_and_3_per_arm
- test_filing_not_ready_without_guard
- test_filing_not_ready_two_counted_runs_in_after_arm
- test_filing_excludes_empty_escaped_error_runs
- test_filing_human_verdict_overrides_judge: the judge says fail, human_verdict says pass, and it counts as pass.
- test_filing_latest_human_verdict_wins
- test_filing_trap_already_passed_before_warns
- test_filing_unassigned_runs_listed
- test_cli_exit_codes

### Acceptance criteria
- Works on old history rows that have no human_verdict key.
- Doesn't change afinar check or run behaviour or exit codes.

### Do not touch
- gate.py scoring logic (only read history), engine/run.py, workspace_guard.py, the judge.
- Don't add the gate into the optimizer loop.

---
## Item 5. Revive the optimizer

### (a) Proposer empty replies (B)
- Evidence: /workspace/skill-gate/optimizer/choe61/yt2/result.json (Dec 7, yt-description-writer). All 6 rounds were rejected with "INVALID_REPLY: Expecting value: line 1 column 1 (char 0)", edited=false, stopped_reason max_rounds. Every round has failing_case_ids []. The spend shows optimizer_usd 1.56 and agent_usd 0.01883. The optimizer cost is the fallback estimate (about $0.26 a round), so the CLI returned no cost data either.
- Code (branch origin/feat/optimizer-confidence-ladder, package src/skillgate_ai/optimize):
  - optimizer_agent.py:CliOptimizerAgent.turn runs "claude -p --model ... --output-format json <prompt>" in LocalSandbox (or a runner) and returns out, raw.
  - proposer.py:extract_optimizer_reply (line 120) falls back to the raw text, and propose (line 286) turns the parse error into INVALID_REPLY.
- Likely cause (unconfirmed, because the raw reply wasn't saved): the sandboxed claude has no login, so it prints an error or nothing.
- Design B:
  1. On INVALID_REPLY or PROPOSER_ERROR, save the raw stdout and stderr (redacted via redact.py) to <layout>/proposer/round-N.raw, and put a short excerpt in the round reason.
  2. Detect "not logged in / auth" text, and the empty output, and stop with a clear PROPOSER_AUTH error instead of burning rounds.
  3. Run the proposer with the real Claude login home (the Mini's Claude Pro login). Do not reset the Keychain or log out the worker.
  4. One retry per round that appends "Reply with a single JSON object only."
  5. Report the proposer cost as unknown (null, estimated=false) instead of the fallback estimate when the envelope has no cost.
  6. Skip the proposer call when the train failures are empty, and record "no_train_failures".

### (b) Land the stack on renamed main (B: one squashed merge)
- Stack: #111 feat/skillgate-optimize to main. #113 feat/optimizer-cost-cuts on #111. #114 feat/local-ollama-harness on #113. #116 feat/optimizer-confidence-ladder on #114. #120 and #123 are merged into the confidence-ladder branch (head 24b5091).
- merge-tree result: 22 conflicts against main. Content conflicts in pyproject.toml, CHANGELOG.md, README.md, .pre-commit-config.yaml, cli/tree.py, cli/cmd_agents.py, engine/task.py, engine/run_setup.py, harness/auth.py, harness/resolve.py, span_facts/reply.py and wording_facts.py. Modify/delete conflicts in usage/__init__.py and harness/__init__.py. New files still under src/skillgate_ai/ (for example cli/cmd_optimize.py, engine/timeouts.py, harness/local.py) must move to src/afinar/. The optimize/ tree (28 files) needs its imports renamed from skillgate_ai to afinar.
- Design B: create one new branch from main, apply "git merge --squash origin/feat/optimizer-confidence-ladder", resolve the conflicts once, finish the rename, run the full suite, and open one PR that supersedes #111, #113, #114 and #116. Keep the old PRs open until Vignesh decides. Don't push without his OK. Keep the leak-check (CHOE-62) behaviour from #123.
- Sequence after item 1 merges.

### (c) Rerun
- After (a) and (b) land: run a ping turn, then rerun yt-description-writer with the same settings. That is 3 train cases (chapters-times-given, x-push-estimate-times, x-partial-times) and 3 held-out cases (chapters-no-times, x-add-socials, pad-kind-floor), agent composer-2.5-fast / picked cursor-agent:grok-4.7-medium, optimizer claude:claude-sonnet-5-5, 6 rounds, $12 cap.
- Cost estimate: per_run_usd is 0.472. A baseline of 6 runs is about $2.80. Each round is up to 6 runs (about $2.80) plus about $0.25 for the proposer. A realistic 2-3 rounds is roughly $6-11, capped at $12. The real figure is unknown.
- Run on the Mac mini, one job at a time.

### Tests for (a)
- test_proposer_saves_raw_on_invalid_reply, test_proposer_auth_error_stops, test_proposer_retry_json_only_once, test_proposer_cost_unknown_when_no_envelope, test_skip_proposer_when_no_train_failures.

### Do not touch
- Keychain, the worker, and the held-out leak check semantics.

---
## Item 3. Agent cost, tokens and run tags (built last)

### Root cause
- src/afinar/harness/base.py:harness_usage (line 66) parses usage from every JSONL line through usage/parse.py:parse_usage_line. It returns None when nothing is known. usage/parse.py:_usage_objects reads usage only from "turn.completed" or "result" events. If cursor-agent's final result carries no usage, the agent cost is lost.
- src/afinar/engine/task.py:_task_usage (line 208) and _combined_usage (line 312), and usage/cost.py:combine_task_usage, merge the judge usage. Today only the judge cost reliably shows up.
- history.append_eval rows have no ref, retry, escape or fix-iteration fields.

### Chosen design (B)
- Agent usage fallback: if no usage event is found, estimate tokens from the stream text (chars/4) for input and output separately where the stream allows, and mark usage_estimated=true. Price it with usage/cost.py:estimate_usage_cost_usd and the existing usage/model.py price table. If the optimizer's optimize/prices.py has landed, use that one instead, to avoid two price tables.
- Keep agent and judge usage separate in the report and history row: "usage": {"agent": {...}, "judge": {...}}, each with tokens_in, tokens_out, cost_usd, estimated (bool), subscription (bool).
- Run tags in the history row: "ref" (optional upstream PR or issue, "owner/repo#N"), "arm" (before|after|null), "retry_count" (int), "escaped" (bool, from workspace_guard.find_workspace_escapes), "fix_iteration" (int, optional).

### CLI surface
    afinar check <pack> [--ref <owner/repo#N>] [--arm before|after] [--fix-iteration N]
    afinar run <suite> (same flags)
- Stored on the history row. Item 4 reads ref and arm.

### Tests to add
- test_agent_usage_fallback_estimates_tokens, test_agent_and_judge_usage_separate, test_subscription_agent_cost_null, test_history_row_ref_arm_counters, test_cli_ref_flag_invalid_format_exit_2 (format owner/repo#N).

### Acceptance criteria
- A cursor-agent run records agent tokens (real or estimated, flagged).
- Old rows without the new keys still load.

### Do not touch
- The judge cost calculation, and the optimizer price table if it exists after item 5 (reuse it).