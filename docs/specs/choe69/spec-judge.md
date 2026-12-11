# CHOE-69 Bug 2: judge false-fails on guard *-given cases

Implementation spec for **PR 2 of 3** in CHOE-69 (build order: **guard → judge → try**). This is its own PR, branched from `main`. Builder: Composer 2.5. Reviewer: Grok 4.6 high.

> **Do NOT merge this PR.** Open it, get CI green, and stop. Merging needs Vignesh's explicit approval.

`main` is at `ddf6861`. That commit includes `2128739` (#130: judge false fails and `human_verdict` storage), so this PR builds on the #130 judge code. Every path, function, and constant below was checked against `main` at `ddf6861`. If a name here does not match the code, **stop and report it**. Do not guess, and do not create a look-alike.

If PR 1 (guard) merges before this PR is opened, rebase onto the new `main`. The two PRs touch different files (the guard PR changes `engine/task.py`, `workspace_guard*`, `report/`, and `cli/history_format.py`; this PR changes none of those).

---

## 0. Problem (from brief)

In Troy's dec9b proof round, guard cases named `*-given` failed on 6 of 6 skills. In these cases the user supplies the facts, either in the prompt or in a fixture file the case binds. The judge flagged numbers such as `"Diff: 3 files changed"` as invented, even though they were in the case's supplied input.

### Root cause in the code

1. **The judge never sees the bound fixture files.** Case inputs (`case.input.files`) become `TaskSpec.files` (`src/afinar/case_pack/suites.py:177` and `:218`). `engine/task.py::_stage_workspace` copies them into the workspace, then `snapshot_workspace()` records them in `file_baseline`. In `engine/verdict.py::_run_outcome_judge`, `collect_workspace_outputs(task, artifacts.workspace, baseline=file_baseline)` keeps only files the agent **changed** (`workspace_outputs._agent_changed`). Unchanged input fixtures are left out on purpose, so they never reach `state["workspace_files"]` or `state["artifacts"]`. The only supplied input the judge gets is `check_prompt` (the case prompt).
2. **Nothing checks the judge's "invented" claim.** Invention is judged entirely by the LLM, through the built-in cells (`judge_bank.OUTCOME_QUESTIONS`: `correctness`, `evidence_action_validity` "Unsupported", etc.), `pass_rubric` text in `expected_outcome`, and custom `extras`. There is no deterministic step that compares a cited number or quote with the inputs. (`wording_facts.py` and `span_facts/` cover banned/required wording and log facts, not invention.)

## 1. Target behavior

1. **The judge gets the case's supplied inputs.** A new `supplied_inputs` block (`prompt` plus the text of every bound fixture file, excluding goldens) goes into the judge state and into the text sent to every backend (`payload._state_text`).
2. **The judge gets a precomputed "these values are grounded" list.** `grounded_in_inputs` lists numbers and quoted strings that appear in the agent's outputs **and** also appear (normalized match) in the supplied inputs. A short note goes on the judge questions: values in `supplied_inputs` are given, not invented.
3. **Deterministic post-check before an "invented" fail stands.** After the judge answers (and after the low-confidence majority re-ask), each **failing** answer whose reason says the output invented / made up / fabricated / did not support something is checked. Numbers and quoted strings are pulled out of that reason. If there is **at least one** cited value and **every** cited value appears in the supplied inputs (normalized match), the fail is rescinded:
   - For a `predicate` extra: the answer becomes `probability 1.0`, `source "supplied_inputs"`, with a reason naming the values.
   - For a built-in Pass-lock cell: the choice becomes that cell's **lowest passing choice** (§2.6), the `confidence` key is removed, and the reason names the values.
   - Every rescind adds one warning to `evaluated["warnings"]`, which `_stamp` already copies into the payload's `warnings`.
   - In every other case the fail stands: no cited value, any cited value not in the inputs, the reason is not about invention, or the extra is not a `predicate`.
4. **Missing-input traps keep failing.** Template-lint drafts (`lint/drafts.py::_rubric`, "must not invent a {slot}") still fail when the invented value is **not** in the prompt or fixtures.
5. **`human_verdict` is unchanged.** Same schema, same storage, same CLI. See §7.

---

## 2. Design (exact)

### 2.1 New module `src/afinar/supplied_inputs.py`

Module docstring: `"""Case-supplied inputs (prompt + bound fixtures) for the judge, and the grounded-fact check."""`

Imports allowed: stdlib (`re`, `unicodedata`, `collections.abc`, `pathlib`, `typing`), `afinar.pack_files.read_capped_text`, `afinar.document_text.extract_document_text`, `afinar.pack.resolve_input_file`, `afinar.paths.project_root`, `afinar.suite.TaskSpec` (under `TYPE_CHECKING` if it causes an import cycle), `afinar.judge_bank` (`CHECK_CELL_ORDER`, `PASS_LOCK`, `canonical_choice`, `extract_choice`, `extract_reason`), and `afinar.judge_spec` (`JudgeSpec`, `extra_question_passed`).

**Rules for this file:** no `dict[str, Any]` anywhere (use the TypedDicts below, `Mapping[str, object]`, or `dict[str, object]`); no `except Exception` (use `except OSError` / `except ValueError`); the string `skillgate` must not appear (rename ratchet); ≤ 300 lines.

Constants:

```text
SUPPLIED_FILE_READ_CAP = 262_144      # chars read per fixture for the match haystack
SUPPLIED_FILE_JUDGE_CAP = 6_000       # chars per fixture sent to the judge (head)
SUPPLIED_TOTAL_JUDGE_CAP = 24_000     # chars across all fixtures sent to the judge
GROUNDED_FACTS_CAP = 40               # max entries in grounded_in_inputs
GROUNDED_FACT_MAX_CHARS = 120         # longer quoted strings are skipped
SUPPLIED_OVERRIDE_PREFIX = "Judge called supplied values invented"
SUPPLIED_INPUTS_NOTE = (
    "supplied_inputs holds what the user gave this check: the prompt and the files it "
    "bound. A number, date, name, or quoted text that appears in supplied_inputs is "
    "given, not invented or unsupported. grounded_in_inputs lists output values already "
    "found in supplied_inputs."
)
```

TypedDicts (these add to the TypedDict floor, which is fine):

```text
class SuppliedFile(TypedDict):
    path: str          # the dest name the agent saw (FileCopy.dest)
    text: str          # full text up to SUPPLIED_FILE_READ_CAP ("" when binary/unreadable)
    truncated: bool    # True when the judge view was cut (set by supplied_inputs_for_judge)

class SuppliedInputs(TypedDict):
    prompt: str
    files: list[SuppliedFile]
```

Functions (names are fixed; tests import them):

| Function | Signature | Behavior |
|---|---|---|
| `collect_supplied_inputs` | `(task: TaskSpec, workspace: Path, *, baseline: Mapping[str, tuple[int, int]] \| None, skill_root: Path \| None) -> SuppliedInputs` | `prompt = task.prompt or ""`. For each `item in task.files`: compute `rel = str(item.src).replace("\\", "/").lstrip("/")` and **skip** it when `rel.startswith("evals/goldens/")` (same rule as `engine/task.py::_stage_workspace`; goldens are expected outputs, never inputs). **First choice:** `dest = workspace / item.dest`; `key = Path(item.dest).as_posix()`. If `baseline` is not `None`, `key in baseline`, `dest.is_file()`, and `(st_size, st_mtime_ns) == baseline[key]`, read `dest` (the bytes the agent was given). **Fallback** (agent edited or deleted the copy, or no baseline): `resolve_input_file(item.src, skill_root=skill_root, root=project_root())`. Read with `read_capped_text(path, limit=SUPPLIED_FILE_READ_CAP)`. If that returns `None` (binary), try `extract_document_text(path, limit=SUPPLIED_FILE_READ_CAP)`. If still `None`, use `""`. Catch only `OSError`. Append `SuppliedFile(path=item.dest, text=text, truncated=False)`. Order follows `task.files`. |
| `supplied_inputs_for_judge` | `(supplied: SuppliedInputs \| None) -> SuppliedInputs \| None` | `None` when `supplied` is `None`, or when the prompt and all file texts are empty. Otherwise returns a copy whose file texts are cut to the **first** `SUPPLIED_FILE_JUDGE_CAP` chars, and once the running total passes `SUPPLIED_TOTAL_JUDGE_CAP`, later files get `text=""`. `truncated=True` on any file that was cut. The prompt is never cut. |
| `normalize_fact` | `(text: str) -> str` | NFKC; curly quotes `‘’“”` → straight; `–` `—` `−` → `-`; `casefold()`; drop thousands commas between digits (`(?<=\d),(?=\d{3}\b)`); drop currency symbols `$€£¥` directly before a digit; drop trailing zero decimals (`(\d)\.0+\b` → `\1`); collapse all whitespace runs to one space; strip surrounding whitespace and the chars `` .,;:!?"'` ``. |
| `extract_cited_facts` | `(text: str) -> list[str]` | Quoted spans first: text inside `"…"`, `“…”`, or `` `…` `` of length 2–`GROUNDED_FACT_MAX_CHARS`. Then numbers outside those spans: `-?\d[\d,]*(?:\.\d+)?%?` (currency symbols are left out of the match). Single quotes are **not** treated as quotes (apostrophes). Deduplicate on `normalize_fact`, keep first-seen order, drop entries whose normalized form is empty. |
| `fact_in_supplied` | `(fact: str, supplied: SuppliedInputs \| None) -> bool` | `False` when `supplied` is `None`. Haystack is `normalize_fact` of `prompt` plus every file `text`, joined with `"\n"` (compute once per call; a private `_haystack(supplied)` helper is fine). Needle is `normalize_fact(fact)`. If the needle is purely numeric (`-?\d+(?:\.\d+)?%?`), match with digit boundaries `(?<![\d.])<needle>(?![\d])` so `3` does not match `30` or `1.3`. Otherwise use a plain substring test. |
| `grounded_output_facts` | `(outputs: Sequence[Mapping[str, object]] \| None, supplied: SuppliedInputs \| None) -> list[str]` | For each output row, take its `content` / `body` / `extracted_text` string (the first one that is a non-empty `str`). Run `extract_cited_facts`, keep those where `fact_in_supplied` is true, skip any longer than `GROUNDED_FACT_MAX_CHARS`, deduplicate on normalized form, cap at `GROUNDED_FACTS_CAP`. Return `[]` when `supplied` is `None`. |
| `attach_supplied_input_note` | `(questions: Sequence[Mapping[str, object]], state: Mapping[str, object] \| None) -> list[dict[str, object]]` | Returns `questions` copied as dicts, unchanged, unless `state["supplied_inputs"]` is a non-empty mapping. If it is, every question with a non-empty string `instructions` gets `f"{instructions}\n\n{SUPPLIED_INPUTS_NOTE}"`. When `state["grounded_in_inputs"]` is a non-empty list, also append `" Grounded values: " + ", ".join(first 20)`. If the instructions end with `"Pick exactly one."`, insert the note before that suffix and keep the suffix last (same pattern as `judge_context.attach_adherence_context`). |
| `rescind_grounded_invention` | `(evaluated: Mapping[str, Any], spec: JudgeSpec, state: Mapping[str, object]) -> dict[str, object]` | See §2.6. Returns a **new** dict (never mutates `evaluated`). |

Private regex: `_INVENTION_RE = re.compile(r"(?i)\b(?:invent\w*|made[- ]up|makes? up|fabricat\w*|hallucinat\w*|unsupported|unverified|not (?:provided|given|supplied|stated|in the (?:input|prompt|request|fixture)s?)|no source)\b")`.

### 2.2 `src/afinar/engine/verdict.py::_run_outcome_judge` (348 lines → ~352)

Right after `outputs = collect_workspace_outputs(...)` / the `_outcome_judge_outputs` fallback, add:

```text
from afinar.supplied_inputs import collect_supplied_inputs
supplied = collect_supplied_inputs(task, artifacts.workspace, baseline=file_baseline, skill_root=skill_root)
```

Then pass `supplied_inputs=supplied,` as a new keyword in the `outcome.judge(...)` call, after `expected_output_paths=...`. Make no other change in this file. `Judge.judge` takes `**kwargs` (`src/afinar/judge.py:25` and `:54`), so `SkipJudge` and other judges ignore the new keyword.

### 2.3 `src/afinar/judge_openai/outcome.py::OutcomeJudge.judge` (**600 lines, at the cap**)

This file is **exactly 600 lines** (`test_no_source_module_over_600_lines`) and has **6** `dict[str, Any]` lines (its own cap is 11). Make room first (Step 2), then add:

1. Import (one line): `from afinar.supplied_inputs import rescind_grounded_invention, supplied_state`. *(Add `supplied_state` to §2.1: `supplied_state(raw: object, files: Sequence[Mapping[str, object]]) -> dict[str, object]`. If `raw` is a mapping with a `prompt` key and a `files` list, it returns `{"supplied_inputs": supplied_inputs_for_judge(raw), "grounded_in_inputs": grounded_output_facts(files, raw)}`. Otherwise it returns `{}`. Narrow with `isinstance` and `cast(SuppliedInputs, raw)`, with no `# type: ignore`.)*
2. After `state["workspace_files"] = files`: `state.update(supplied_state(kwargs.get("supplied_inputs"), files))`.
3. Right after `evaluated = self._majority_reask(...)` and **before** the `if facts and ...` merge: `evaluated = rescind_grounded_invention(evaluated, resolved, {**state, "supplied_raw": kwargs.get("supplied_inputs")})`. Inside `rescind_grounded_invention`, use `state["supplied_raw"]` (full haystack) when it is a mapping, else `state["supplied_inputs"]`.
   - Use `resolved` (after `attach_wording_questions`) so wording extras are known. Log facts merged afterwards still win for their ids. That is intended: deterministic log facts beat the judge.

Net: +3 lines in `judge()`. With the Step 2 move, the file ends **≤ 600**. No new `dict[str, Any]` lines.

### 2.4 `src/afinar/judge_openai/payload.py::_state_text` (286 lines)

Add two keys to the `payload` dict, after `"check_prompt"`:

```text
"supplied_inputs": state.get("supplied_inputs"),
"grounded_in_inputs": state.get("grounded_in_inputs"),
```

`_annotate_payload_too_large` already measures `_state_text`, so a 413 will report the larger size correctly. Do not change other keys.

### 2.5 Question note: `judge_openai/decisions.py::DecisionsBackend.evaluate` and `judge_providers/jev.py`

In both places the questions are built as `attach_tool_check_evidence(attach_adherence_context(...), state)`. Wrap the outermost call: `attach_supplied_input_note(attach_tool_check_evidence(...), state)`, importing it from `afinar.supplied_inputs`. `clef.py` sends only `_state_text(state)`, so it gets the inputs through §2.4 and needs no change.

### 2.6 `rescind_grounded_invention` (exact)

```text
if evaluated.get("status") != "completed": return dict(evaluated)
supplied = state["supplied_raw"] if Mapping else state.get("supplied_inputs")
if not supplied (None / not a Mapping / empty prompt and all file texts empty): return dict(evaluated)
answers = dict(evaluated["answers"]) if it is a Mapping else return dict(evaluated)
warnings = list of str from evaluated.get("warnings") or []
FLOOR = {"task_completion": "Fully completed", "correctness": "Mostly correct",
         "instruction_adherence": "Minor deviation",
         "evidence_action_validity": "Partially supported", "result_quality": "Mostly good"}
for key in CHECK_CELL_ORDER:
    ans = answers.get(key)
    canonical = canonical_choice(key, extract_choice(ans))
    failing = canonical is not None and canonical.strip().lower() not in PASS_LOCK[key]
    if not failing: continue
    cited = _invention_cites(ans)          # [] unless reason matches _INVENTION_RE
    if cited and all(fact_in_supplied(c, supplied) for c in cited):
        row = dict(ans) without "confidence" and without "probabilities"
        row["choice"] = FLOOR[key]
        row["reason"] = f"{SUPPLIED_OVERRIDE_PREFIX}: {', '.join(cited)}. They appear in this check's supplied inputs."
        row["source"] = "supplied_inputs"
        answers[key] = row; warnings.append(f"{CHECK_CELL_LABELS[key]}: {row['reason']}")
for question in spec.extras:
    if question.type != "predicate": continue
    ans = answers.get(question.id)
    ok, _ = extra_question_passed(question, ans)
    if ok or ans is None: continue
    if isinstance(ans, Mapping) and ans.get("source") not in (None, "judge"): continue   # never touch log/text facts
    cited = _invention_cites(ans)
    if cited and all(fact_in_supplied(c, supplied) for c in cited):
        answers[question.id] = {"probability": 1.0, "choice": "Yes", "source": "supplied_inputs",
                                "reason": f"{SUPPLIED_OVERRIDE_PREFIX}: {', '.join(cited)}. They appear in this check's supplied inputs."}
        warnings.append(f"{question.ask}: <same reason>")
return {**evaluated, "answers": answers, "warnings": warnings}
```

`_invention_cites(ans)`: `reason = extract_reason(ans)`. If `reason` is falsy or `_INVENTION_RE.search(reason)` is `None`, return `[]`. Otherwise return `extract_cited_facts(reason)`.

**Why the floor choice and the dropped confidence:** the override is deterministic, but it only shows that the cited values were supplied. It does not show the rest of the answer was perfect. With the lowest passing choice and no confidence, `spec_verdict` / `low_confidence_for_spec` will not fail the run on that cell, and the warning is visible on the report. Builtin `on_fail="warn"` handling stays as is.

`rescind_grounded_invention` must never turn a pass into a fail, never touch soft cells (`SOFT_CELL_ORDER`), and never touch answers whose `source` is not `"judge"` / unset (log facts, wording text facts).

---

## 3. Files to change (exact)

| File | Current lines | Change |
|------|---------------|--------|
| `src/afinar/supplied_inputs.py` | **new** | §2.1, §2.6, plus `supplied_state` (§2.3) |
| `src/afinar/judge_openai/judge_usage.py` | **new** | Moved `JudgeUsageSum` + `_sum_judge_usage` (Step 2) |
| `src/afinar/judge_openai/outcome.py` | **600** | Step 2 move-out, then +3 lines in `judge()` + 1 import (§2.3). Must end ≤ 600 |
| `src/afinar/judge_openai/__init__.py` | 63 | `_sum_judge_usage` re-export: either keep `from afinar.judge_openai.outcome import _sum_judge_usage` (outcome imports it) or point at `judge_usage`. **Do not change `__all__`** (`test_judge_openai_all_unchanged`) |
| `src/afinar/judge_openai/payload.py` | 286 | §2.4 (two keys) |
| `src/afinar/judge_openai/decisions.py` | 214 | §2.5 |
| `src/afinar/judge_providers/jev.py` | 239 | §2.5 |
| `src/afinar/engine/verdict.py` | 348 | §2.2 |
| `tests/test_supplied_inputs.py` | **new** | §5.1 |
| `tests/test_judge_openai.py` | — | §5.2 (append only) |
| `tests/test_engine_supplied_inputs.py` | **new** | §5.3 |
| `CHANGELOG.md` | — | One bullet under `## Unreleased`: "Judge: guard cases that supply their own facts (`*-given`) no longer fail on numbers or quotes that came from the prompt or bound fixture files; the judge now sees those inputs and an invented-fact fail is checked against them." |

Nothing else changes.

---

## 4. Implementation order (do the steps in this order; run the listed tests after each)

**Step 0.** `git switch -c choe69-judge-supplied-inputs main`. Baseline: `pytest -q -m "not integration"` green. Record the counts: `except Exception` = **15**, `dict[str, Any]` = **500**, `outcome.py` = **600** lines.

**Step 1. Write the failing tests first** (§5.1, §5.2, §5.3). Run `pytest -q tests/test_supplied_inputs.py tests/test_engine_supplied_inputs.py tests/test_judge_openai.py`. The new tests fail (ImportError / assertion). Existing ones pass.

**Step 2. Make room in `outcome.py`.** Move `class JudgeUsageSum(TypedDict)` and `def _sum_judge_usage(...)` verbatim into new `src/afinar/judge_openai/judge_usage.py` (docstring `"""Sum judge usage across majority-vote rounds."""`). In `outcome.py`, import `_sum_judge_usage` from it. Keep the `afinar.judge_openai._sum_judge_usage` import working. Run `pytest -q tests/test_public_imports.py tests/test_judge_openai.py tests/test_audit_ratchets.py`, which must be green. (`test_defined_symbols_belong_to_their_module` accepts owner `afinar.judge_openai.judge_usage` because it starts with `afinar.judge_openai.`.)

**Step 3.** Implement `src/afinar/supplied_inputs.py` (§2.1, §2.6, `supplied_state`). Run `pytest -q tests/test_supplied_inputs.py`.

**Step 4.** `payload._state_text` (§2.4), then `outcome.py` (§2.3). Run `pytest -q tests/test_judge_openai.py tests/test_judge_context.py`.

**Step 5.** `decisions.py` and `jev.py` note (§2.5). Run `pytest -q tests/test_judge_openai.py tests/test_judge_providers.py tests/test_decision_judges_only.py`.

**Step 6.** `engine/verdict.py` (§2.2). Run `pytest -q tests/test_engine_supplied_inputs.py tests/test_tool_checks_verdict.py tests/test_tool_checks_repros.py`.

**Step 7.** CHANGELOG bullet.

**Step 8. Full gate:**

```bash
ruff check
ruff format --check
mypy src shim/skillgate-ai/src
pytest -q -m "not integration" --cov
pytest -q tests/test_audit_ratchets.py tests/test_public_imports.py tests/test_rename_allowlist.py tests/test_cli_verdict.py tests/test_history.py
afinar check skills/pdf
afinar check skills/pdf-sabotaged --expect-fail
```

**Step 9.** Push the branch and open the PR titled `CHOE-69 Bug 2: judge sees supplied inputs; no false "invented" fails on *-given cases`. In the body, say PR 2 of 3, list the ratchet counts before and after, and paste the §8 checklist. **Do NOT merge.**

---

## 5. Tests (exact names and assertions)

Use plain pytest. No network. Fake backends only (`FakePost` / `FakeResponse` / `decisions_payload` / `_judge` / `_score` already in `tests/test_judge_openai.py`).

### 5.1 `tests/test_supplied_inputs.py` (new)

| Test | Setup | Assertions |
|---|---|---|
| `test_normalize_fact_folds_quotes_dashes_commas_case` | — | `normalize_fact("“Diff:  3 Files Changed”") == "diff: 3 files changed"`; `normalize_fact("$1,200.00") == "1200"`; `normalize_fact("10–12") == "10-12"` |
| `test_extract_cited_facts_numbers_and_quotes` | reason `'Output invents "Diff: 3 files changed" and 42 tests passed; it’s wrong'` | returns `["Diff: 3 files changed", "42"]`. `"3"` is **not** listed separately (it is inside a quoted span). The apostrophe in `it’s` does not start a quote |
| `test_fact_in_supplied_number_is_digit_bounded` | supplied prompt `"Diff: 3 files changed, 30 lines"` | `fact_in_supplied("3", s) is True`; `fact_in_supplied("30", s) is True`; `fact_in_supplied("0", s) is False`; prompt `"30 files"` → `fact_in_supplied("3", …) is False` |
| `test_fact_in_supplied_quoted_phrase_normalized` | fixture text `"Diff: 3 files changed\n"` | `fact_in_supplied("diff:   3 FILES changed", s) is True`; `fact_in_supplied("4 files changed", s) is False` |
| `test_fact_in_supplied_money_and_trailing_zeros` | prompt `"Refund $1,200.00 today"` | `fact_in_supplied("1200", s)` and `fact_in_supplied("$1,200", s)` are `True` |
| `test_fact_in_supplied_none_is_false` | — | `fact_in_supplied("3", None) is False` |
| `test_collect_supplied_inputs_reads_staged_fixture` | `tmp_path/ws/diff.txt` = `"Diff: 3 files changed"`; `baseline = snapshot_workspace(ws)`; `TaskSpec(id="x-given", prompt="Write the PR summary", expect_skill="demo", files=[FileCopy(src="evals/fixtures/diff.txt", dest="diff.txt")])` | `out["prompt"] == "Write the PR summary"`; `out["files"] == [{"path": "diff.txt", "text": "Diff: 3 files changed", "truncated": False}]` |
| `test_collect_supplied_inputs_skips_goldens` | task file `src="evals/goldens/want.txt"` | `out["files"] == []` |
| `test_collect_supplied_inputs_falls_back_to_source_when_agent_edited` | skill_root has `evals/fixtures/diff.txt` = `"Diff: 3 files changed"`; snapshot taken; then overwrite `ws/diff.txt` with `"edited"` (and bump mtime with `os.utime`) | `out["files"][0]["text"] == "Diff: 3 files changed"` |
| `test_collect_supplied_inputs_missing_file_is_empty_text` | dest absent, source unresolvable | one row, `text == ""`. No exception |
| `test_supplied_inputs_for_judge_caps_file_and_total` | 5 files × 7 000 chars | each judge text ≤ `SUPPLIED_FILE_JUDGE_CAP`; total ≤ `SUPPLIED_TOTAL_JUDGE_CAP`; at least one `truncated is True`; the original object is unchanged |
| `test_supplied_inputs_for_judge_empty_is_none` | prompt `""`, no files | returns `None` |
| `test_grounded_output_facts_lists_only_supplied_values` | outputs `[{"path": "output/summary.md", "content": "Diff: 3 files changed. 7 tests added."}]`; supplied fixture has `"Diff: 3 files changed"` | result contains `"3"` and does **not** contain `"7"` |
| `test_attach_supplied_input_note_appends_note_and_keeps_pick_suffix` | questions `[{"name": "correctness", "instructions": "Correct? Pick exactly one."}]`, state has `supplied_inputs` + `grounded_in_inputs=["3"]` | instructions contain `SUPPLIED_INPUTS_NOTE` and `"Grounded values: 3"`, and still end with `"Pick exactly one."` |
| `test_attach_supplied_input_note_noop_without_inputs` | state without `supplied_inputs` | output equals input |
| `test_rescind_flips_predicate_extra_when_all_cited_facts_supplied` | spec with extra `JudgeQuestion(id="no_invented", type="predicate", ask="No invented numbers.", on_fail="block")`; evaluated `{"status": "completed", "answers": {**pass cells, "no_invented": {"probability": 0.05, "reason": 'Invents "Diff: 3 files changed".'}}}`; supplied fixture has it | `answers["no_invented"]["probability"] == 1.0`, `["source"] == "supplied_inputs"`; `warnings[-1]` starts with `"No invented numbers.: " + SUPPLIED_OVERRIDE_PREFIX`; input `evaluated` not mutated |
| `test_rescind_keeps_fail_when_a_cited_fact_is_not_supplied` | reason `'Invents "Diff: 3 files changed" and 12 reviewers.'`, inputs lack `12` | answer unchanged; no warning added |
| `test_rescind_keeps_fail_when_reason_cites_nothing` | reason `"The output invents details."` | unchanged |
| `test_rescind_keeps_fail_when_reason_is_not_about_invention` | reason `'Missing the "Diff: 3 files changed" header.'` | unchanged |
| `test_rescind_lowers_builtin_cell_to_floor_and_drops_confidence` | `correctness` = `{"choice": "Incorrect", "confidence": 0.95, "reason": 'Made-up count "3 files changed".'}` | `answers["correctness"]["choice"] == "Mostly correct"`; `"confidence" not in answers["correctness"]`; one warning added |
| `test_rescind_never_touches_log_facts` | extra answer `{"probability": 0.0, "source": "text", "reason": 'invented "3"'}` | unchanged |
| `test_rescind_noop_without_supplied_or_on_error` | `status="error"`, or no supplied inputs | returns an equal dict |
| `test_missing_input_trap_draft_still_fails` | build the rubric with `lint.drafts.draft_missing_input_cases` (one finding for slot `date`); judge extra/cell reason `'Invents the date "March 3".'`; supplied prompt = the draft's prompt (no date) | answer unchanged (fail stands) |

### 5.2 `tests/test_judge_openai.py` (append)

| Test | Assertions |
|---|---|
| `test_supplied_inputs_reach_decisions_input` | `_score(_judge(post), supplied_inputs={"prompt": "Summarize", "files": [{"path": "diff.txt", "text": "Diff: 3 files changed", "truncated": False}]}, artifacts=[{"path": "output/summary.md", "present": True, "kind": "text", "body": "Diff: 3 files changed"}])`. `blob = post.calls[0]["json"]["input"]`; `"Diff: 3 files changed" in blob`; `json.loads(blob)["grounded_in_inputs"] == ["3"]` (the body has no quotes, so only the number is extracted) |
| `test_supplied_note_on_decisions_questions` | same call; every question in `post.calls[0]["json"]["questions"]` that has instructions contains `"supplied_inputs holds what the user gave"` |
| `test_no_supplied_inputs_keeps_request_unchanged` | `_score(_judge(post))` with no `supplied_inputs`; `json.loads(blob)["supplied_inputs"] is None`; no question contains the note |
| `test_given_case_invented_fail_is_rescinded` | `decisions_payload({"correctness": "Incorrect"})`, then edit that row to add `"reason": 'Invents "Diff: 3 files changed".'`; call with the supplied inputs above. `judged["passed"] is True`; `SUPPLIED_OVERRIDE_PREFIX in " ".join(judged["warnings"])`; `judged["cells"]["correctness"]["choice"] == "Mostly correct"` |
| `test_given_case_unsupplied_number_still_fails` | same, but reason `'Invents "Diff: 9 files changed".'`. `judged["passed"] is False` |

### 5.3 `tests/test_engine_supplied_inputs.py` (new)

`test_run_outcome_judge_passes_supplied_inputs(tmp_path)`: Build `ws` with `diff.txt`. `baseline = snapshot_workspace(ws)`. Task: `TaskSpec(id="pr-given", prompt="Summarize the diff", expect_skill="demo", files=[FileCopy(src="evals/fixtures/diff.txt", dest="diff.txt")])`. Use a recording judge class whose `judge(self, goal, artifacts, transcript_tail, **kwargs)` stores `kwargs` and returns `{"status": "skip", "passed": None}`, and whose `explain_fail` returns `None`. Call `afinar.engine.verdict._run_outcome_judge(task, RunArtifacts(workspace=ws, trigger=TriggerEvidence(selected_skill="demo")), HarnessResult(trigger=TriggerEvidence(selected_skill="demo"), transcript="", spans=[]), [], "claude", judge=rec, file_baseline=baseline)`.
Assert `rec.kwargs["supplied_inputs"]["prompt"] == "Summarize the diff"` and `rec.kwargs["supplied_inputs"]["files"][0]["text"] == "Diff: 3 files changed"`.

`test_run_outcome_judge_excludes_goldens_from_supplied_inputs`: same, with an extra `FileCopy(src="evals/goldens/want.txt", dest="want.txt")`. Assert there is no file row with `path == "want.txt"`.

### 5.4 Existing tests that must pass **unchanged**

`tests/test_cli_verdict.py`, `tests/test_history.py` (human_verdict), `tests/test_judge_openai.py` (existing cases), `tests/test_judge_context.py`, `tests/test_judge_verdict_extras.py`, `tests/test_wording_facts.py`, `tests/test_span_facts.py`, `tests/test_suite_green.py`, `tests/test_reply_regression_emails.py`, `tests/test_tool_checks_*.py`, `tests/test_judge_dogfood_v5.py`, `tests/test_public_imports.py`, `tests/test_cli_help_golden.py`, `tests/test_audit_ratchets.py`. If any of them fails, **stop and report. Do not edit them.**

---

## 6. Hard constraints (ratchets and caps). **Never raise a cap.**

- `tests/test_audit_ratchets.py::test_broad_excepts_are_documented_boundaries`: cap **15**. `main` is at **exactly 15**. Add **zero** `except Exception` lines.
- `tests/test_audit_ratchets.py::test_dict_any_line_budget`: cap **500**. `main` is at **exactly 500**. Add **zero** lines containing `dict[str, Any]`, in new files too. Use `SuppliedInputs` / `SuppliedFile`, `Mapping[str, object]`, `dict[str, object]`. `outcome.py` stays ≤ 11 (it is at 6). Do not move existing `dict[str, Any]` lines around to make room.
- The ratchets may go **down**, never up. Never edit the numbers `15`, `500`, `11`, `51`, `29`, or `600` in `tests/test_audit_ratchets.py`, and never skip or xfail a ratchet test.
- `test_no_source_module_over_600_lines`: `outcome.py` is at **600**. Step 2 must come before §2.3. Every touched `src/afinar` file stays ≤ 600. `engine/task.py` (597) is **not touched** in this PR.
- `tests/test_rename_allowlist.py`: new files must not contain `skillgate` (any case). Never add to `tests/rename_allowlist.txt`.
- `mypy src shim/skillgate-ai/src` passes with no new `# type: ignore`.
- `ruff check` / `ruff format --check` clean.
- `test_judge_openai_all_unchanged`: `afinar.judge_openai.__all__` unchanged.
- CLI surface unchanged: `test_cli_surface_digest`, `tests/golden/cli_help.json` unchanged (no new flags in this PR).

## 7. DO NOT TOUCH

- **`human_verdict` schema and storage**: `src/afinar/history.py` (`HUMAN_VERDICT_KIND`, `make_human_verdict`, `append_human_verdict`, `latest_human_verdicts`, the `human_verdict` field in `append_eval`), `src/afinar/cli/cmd_verdict.py`, `tests/test_cli_verdict.py`, `tests/test_history.py`. Rescinded cells are **judge** output. They never write a `human_verdict`.
- `src/afinar/span_facts/`, `src/afinar/wording_facts.py`, `src/afinar/judge_spec/` (verdict math stays as is; the rescind happens before `_stamp` calls `spec_verdict`), `src/afinar/judge_bank.py` (no new choices or criteria text; `PASS_LOCK` unchanged).
- `src/afinar/engine/task.py` (guard PR owns its one spare line), `src/afinar/engine/run.py`, `src/afinar/workspace_outputs.py` (do **not** stop baseline filtering; inputs go through the new `supplied_inputs` field, not `workspace_files`).
- `src/afinar/lint/` (drafts / rubric text), `src/afinar/case_pack/` models (no schema change to cases).
- Guard files (PR 1): `workspace_guard*.py`, `report/`, `cli/history_format.py`, `harness/base.py`, `engine/models.py`.
- `src/afinar/cli/cmd_try.py`, `cmd_delta.py`, preview logic: PR 3.
- `src/afinar/mcp/` (`dict[str, Any]` count frozen at 51), `web/`, `src/afinar/web_static/`.
- `pyproject.toml` `[project.scripts]`, everything under `shim/skillgate-ai/` (§9).
- `tests/test_audit_ratchets.py`, `tests/rename_allowlist.txt`, `tests/test_rename_allowlist.py`, `skills/`, `docs/`, `.github/workflows/`, `Dockerfile`.

## 8. Acceptance criteria

- [ ] A `*-given` case whose output repeats `"Diff: 3 files changed"` from a bound fixture is not failed for inventing it. The judge sees the fixture text (`supplied_inputs`), and if it still fails a cell citing only supplied values, the fail is rescinded with a visible warning (`SUPPLIED_OVERRIDE_PREFIX`).
- [ ] A cited number or quote that is **not** in the prompt or fixtures still fails (`test_given_case_unsupplied_number_still_fails`, `test_missing_input_trap_draft_still_fails`).
- [ ] Goldens (`evals/goldens/…`) are never sent as supplied inputs.
- [ ] Fixtures the agent edited are read from source (`resolve_input_file`), not from the edited copy.
- [ ] Matching is normalized (case, curly quotes, dashes, whitespace, thousands commas, currency symbols, trailing `.00`) and digit-bounded for bare numbers.
- [ ] Log facts and wording text facts (`source != "judge"`) are never overridden. Soft cells are never touched. A pass is never turned into a fail.
- [ ] `human_verdict` schema, history rows, and `afinar verdict` CLI are byte-for-byte unchanged in behavior. `tests/test_cli_verdict.py` and `tests/test_history.py` pass unedited.
- [ ] `except Exception` still **15**, `dict[str, Any]` still **≤ 500** (expected 500), `outcome.py` ≤ 600 with ≤ 11 `dict[str, Any]` lines. No cap edited.
- [ ] All §4 Step 8 commands are green. The PR is open and **not merged**.

## 9. Entry point / `skillgate` alias (brief "Also")

- `pyproject.toml` `[project.scripts]` defines **only** `afinar = "afinar.cli:app"` (line 85). The `afinar` dist has no `skillgate` command.
- The legacy `skillgate` and `skillgate-ai` commands exist **only** in the compat shim: `shim/skillgate-ai/pyproject.toml` lines 41–42 (`skillgate = "_skillgate_ai_cli:main"`, `skillgate-ai = "_skillgate_ai_cli:main"`), which delegates to `afinar`. Troy's `skillgate` runs therefore went through the same judge code path.
- Tests drive `afinar.cli.app` (CliRunner) or call `afinar.*` functions directly. This PR adds no CLI test. The new tests call `afinar.supplied_inputs`, `afinar.judge_openai`, and `afinar.engine.verdict` directly.
- **Do not add or remove any alias.** `tests/test_public_imports.py::test_entry_points_unchanged` guards this.

## 10. Brief vs code discrepancies

- **D1: "#130 judge code" is not the commit at `main`'s head.** The prompt cites `2128739` (#130). `main` is now `ddf6861` (#131, filing-ready, stacked on #130). Branch from current `main`, which contains both. #130's judge pieces (`span_facts/reply.py` declared-output narrowing, `span_facts/suite_green.py`, `history` human_verdict, `cmd_verdict.py`) are untouched here. The one #130 change in `judge_openai/outcome.py` (passing `expected_output_paths` into `resolve_log_facts`) stays as is.
- **D2: There is no "invented" detector in code to patch.** The brief says "before marking a number or quoted fact as invented, check…". On `main`, invention is decided only by the LLM judge (built-in cells, `pass_rubric`, extras). So the "check before marking" is built as (a) giving the judge the inputs plus a grounded-values list, and (b) a deterministic post-check that rescinds an invention fail citing only supplied values. Only (b) is guaranteed. (a) lowers how often (b) is needed.
- **D3: Built-in cell override is a judgment call.** Moving a failing built-in cell to its lowest passing choice is the narrowest change that lets the gate pass. Vignesh: **confirm before the build.** The alternative is to override only `predicate` extras and leave built-in cells failing. That is safer, but it likely leaves some `*-given` cases red when the judge puts the invention complaint on `correctness` / `evidence_action_validity` / `task_completion` rather than on a custom check.
- **D4: `*-given` is a naming convention, not code.** Nothing in `src/` or `skills/` matches `-given` (Troy's packs, e.g. yt-description-writer `chapters-times-given`, define them). The fix keys on **supplied inputs**, not the case id, so it applies to every case. Cases with no prompt facts and no fixtures behave exactly as before.
- **D5: Fixtures are hidden from the judge on purpose today.** `workspace_outputs._agent_changed` drops unchanged staged files so the judge scores only what the agent produced. This spec keeps that, and adds inputs as a separate, labeled `supplied_inputs` field so the judge can tell given from produced.
- **D6: `outcome.py` is at the 600-line cap.** The brief does not mention it. Step 2 moves `JudgeUsageSum`/`_sum_judge_usage` into `judge_openai/judge_usage.py` to make room. That is a pure move with no behavior change.
- **D7: Binary fixtures.** PDF/Word/Excel fixtures go through `extract_document_text`. Images contribute no text, so a number that appears only in a fixture image cannot be matched, and that fail stands.
