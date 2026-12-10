# CHOE-68 Item 1: judge false fails and human_verdict storage (implementation spec)

Baseline: `main` at `d8cf8e165c6bec64b24f2e5d38e056f44e94b01f` (d8cf8e1). Package: `src/afinar/`.
Builder: Composer 2.5. Reviewer: Grok 4.6 high. Spec author: Opus.

---

## 0. Purpose, branch and merge rule

**Purpose.** Stop three kinds of false "fail" from the judge, and add a place to store a human verdict:

1. **Missing reply.txt fails runs that never needed it.** Today, if a judge question merely contains the word "reply" and the agent did not write `output/reply.txt`, the question is hard-failed with "reply.txt missing". The emails evidence hit this on all 30 runs. This happens even when the case never asked for a reply.txt.
2. **A passing test command cannot override the judge.** When the agent ran a test command that exited 0, that result should decide "tests pass / suite green" questions instead of the model judge.
3. **No way to store a human verdict.** Add a `human_verdict` record in pack history, which is append-only and never overwrites `passed`, plus an `afinar verdict` CLI to set, clear and list it.

**Branch:** `cursor/choe68-item1-judge-verdict-3b97`, created from `main` at d8cf8e1.

**Open one PR against `main`. Do NOT merge the PR.** Do not enable auto-merge. Do not push to `main`. Vignesh merges by hand after review.

The PR body must contain:
- a "Discrepancies vs plan" section that copies §1 below;
- the exact `pytest`, `ruff` and `mypy` commands that were run, with a pass/fail result for each;
- where the regression fixture came from (§9.6: real serge-proof file or synthetic);
- the line "do NOT merge — awaiting Vignesh".

---

## 1. Discrepancies: plan.md vs code at d8cf8e1

Each line reference below was checked against d8cf8e1.

| # | plan.md says | Code at d8cf8e1 | Decision |
|---|---|---|---|
| D1 | Get the declared output paths from `case_pack/suites.py` around lines 129-157 | `src/afinar/case_pack/suites.py:125-146` turns `case.golden.output_path` into a `task_completion` scorer's `files[].path`. `src/afinar/workspace_outputs.py:55-66` `expected_output_paths(task: TaskSpec) -> list[str]` **already** collects those paths from every `task_completion` scorer, for both case packs and hand-written suites. | **Reuse `workspace_outputs.expected_output_paths(task)`.** Do not parse suites.py again. Also union in `golden_payload["output_path"]` (see §3), to cover the case where there is a golden but no `task_completion`, which happens when `should_trigger` is false (`engine/verdict.py:109-117`). |
| D2 | "thread expected_output_paths **and command_runs**" from resolve_log_facts | `command_runs` already reaches `resolve_log_facts`. `engine/verdict.py:131-138` builds `trajectory = build_agent_trajectory(...)`, and `judge_context.py:335-337,372` puts `"command_runs": parse_command_runs(...)` into it. The same dict is passed as `agent_trajectory=` (`verdict.py:154`), read as `trajectory` (`judge_openai/outcome.py:225-229`) and handed to `resolve_log_facts(..., trajectory=trajectory)` (`outcome.py:237-243`). | **Do not add a `command_runs` parameter.** Read `trajectory["command_runs"]` inside `_compute_question` through `suite_green.command_runs_of(trajectory)`. |
| D3 | `parse_command_runs` "returns CommandRun with command, exit_code, output" | `exit_code` is set **only** for Codex `item.completed`/`command_execution` rows (`judge_context.py:137-140,280-304`). Cursor `tool_call` rows (`:142-162`) and Claude stream rows (`:228-250`) have **no** `exit_code`. Bare transcript lines (`:127-128`) have **no** `command`. | Suite-green only decides when a test-runner command has an integer `exit_code`. Otherwise it returns `None` and the judge decides. **Do not infer the result from output text** (out of scope; see the verification notes). |
| D4 | Tighten `_REPLY` "in this branch only" | `_REPLY` (`span_facts/patterns.py:21`) is also used by `asks._fact_kind` (`span_facts/asks.py:79-80`), which sends every "reply" ask to `_compute_reply_fact` (`resolve.py:159`). | Leave `_REPLY` and `_fact_kind` untouched. Add a **new** `_REPLY_FILE_ASK` in `reply.py` and use it only in the missing-reply branch. |
| D5 | "Opus should confirm _agent_texts already reads non-reply outputs" | It does **not**. `wording_facts.py:240-248` `_agent_texts` returns `[reply]`, or `[outputs]` when `outputs` is a `str`, and otherwise `[]`. With only `output/email.md` present it returns `[]`, so `resolve_wording_facts` returns `{}` (`:153-155`). | **Extend `_agent_texts`** to fall back to the text of rows under `output/`, skipping `*.log` (§4.3). |
| D6 | Store human rows as `{"kind":"human_verdict","run_id":...}` | `history.load_history` (`history.py:123-137`) only skips `kind in {"deploy","compare"}` and rows without `run_id`. A `human_verdict` row **would leak** into `load_history`, and from there into `latest_eval` (`:52-55`), `deploy.py:180,217`, `deploy_gate.py:128`, `api_payloads.py:219,279,370`, `mcp/tools.py:99-115,439`, `cli/pack_history.py:42-85` and `compare/versions.py:35-344`. | **Add `"human_verdict"` to the skip set in `load_history`.** `latest_human_verdicts` reads the raw files itself. |
| D7 | Not mentioned | `tests/golden/cli_help.json` must list every CLI path (`tests/test_cli_help_golden.py:57-63`), and the test asserts `len(golden) == 59` (`:50`). | Regenerate the golden file and change `59` to `63`. The four new paths are `verdict`, `verdict set`, `verdict clear` and `verdict list`. |
| D8 | Not mentioned | `tests/test_rename_allowlist.py` fails on any new file that contains `skillgate` (case-insensitive; `BRAND_RE`). | New source files, tests and fixtures must not contain "skillgate". Scrub it from the copied evidence fixture, for example `.skillgate-git-home` paths. |
| D9 | `outputs` = the case outputs | The `outputs` given to `resolve_log_facts` is `workspace_files_for_judge(artifacts)` (`outcome.py:223-224,241`). Its rows are `{path, present, kind, content}`, and `content` holds only the last 6000 characters (`judge_context.py:97-118`). Missing expected files appear with `present: False` and `content: None` (`workspace_outputs.py:235-241`). | `_agent_texts` must skip `present is False` rows and read `content`, then `body`, then `extracted_text`, the same order as `_output_file` in `reply.py:63`. |
| D10 | Call suite-green "before the model judge's answer is used" | Log facts already win. `outcome.py:244-248` removes questions that have a fact from the prompt, and `:259-264` puts the facts back over the judge's answers. | Returning a fact from `_compute_question` is enough. Put the suite-green check **first** in `_compute_question`, before the `_fact_kind` dispatch. Otherwise an ask containing "result" would go to `kind == "return"` (`asks.py:81-82`). |
| D11 | Unclear whether other judges need changes | The only judge call in the engine is `engine/verdict.py:140`. `SkipJudge.judge` (`judge.py:54-60`) and `AgentSessionJudge.judge` (`agent_session_judge.py:131-138`) accept `**kwargs` and ignore it. | Add the kwarg at the call site. Only `OutcomeJudge.judge` reads it. |

---

## 2. Final data flow (target state)

```
case.golden.output_path ──(suites.py:125-146)──► TaskSpec.scorers[task_completion].files[].path
                                                    │
engine/verdict.py:_run_outcome_judge ───────────────┤
   declared = _declared_output_paths(task, golden_payload)   # NEW helper
   trajectory = build_agent_trajectory(...)  # contains "command_runs"
   outcome.judge(..., agent_trajectory=trajectory, expected_output_paths=declared)   # NEW kwarg
        │
judge_openai/outcome.py:OutcomeJudge.judge
   expected = _expected_paths_kwarg(kwargs.get("expected_output_paths"))   # NEW: list[str] | None
   resolve_log_facts(resolved, spans, trajectory=trajectory, outputs=files,
                     skill_instructions=..., expected_output_paths=expected)  # NEW kwarg
        │
span_facts/resolve.py:resolve_log_facts
   ├─ _compute_question(q, spans, trajectory=, outputs=, expected_output_paths=)   # NEW kwarg
   │     ├─ compute_suite_green_fact(ask, command_runs_of(trajectory))   # NEW, runs first
   │     └─ _compute_reply_fact(ask, spans, trajectory=, outputs=, expected_output_paths=)  # NEW kwarg
   └─ _merge_wording_facts(..., expected_output_paths=)   # NEW kwarg
         └─ resolve_wording_facts(spec, outputs, skill_text, succeeded=, hedge=,
                                  expected_output_paths=)  # NEW kwarg
```

`expected_output_paths` means:
- `None`: the caller does not know the declared paths. **Keep today's behaviour exactly.** This is the default everywhere, so direct callers, existing tests and replay tools are unchanged.
- `[]`: known, and the case declares no output file. A missing reply.txt is not a fact.
- `["output/email.md"]` and similar: known. Only a declared path that ends in `reply.txt` makes a missing reply a hard fail.

---

## 3. Exact plumbing for `expected_output_paths`

### 3.1 `src/afinar/engine/verdict.py`

Add a module-level helper below `_score_rows` (after line ~71):

```python
def _declared_output_paths(
    task: TaskSpec, golden_payload: Mapping[str, Any] | None
) -> list[str]:
    """Output files this task declares. Feeds reply.txt narrowing in log facts."""
    from afinar.workspace_outputs import expected_output_paths

    paths = list(expected_output_paths(task))
    if isinstance(golden_payload, Mapping):
        extra = str(golden_payload.get("output_path") or "").replace("\\", "/").strip()
        if extra and extra not in paths:
            paths.append(extra)
    return paths
```

In `_run_outcome_judge`, the call at lines 140-156 gets one new kwarg, appended **last**:

```python
        spans=spans,
        expected_output_paths=_declared_output_paths(task, golden_payload),
    )
```

Do not change anything else in `verdict.py`. `Mapping` is already imported at line 5.

### 3.2 `src/afinar/judge_openai/outcome.py`

In `OutcomeJudge.judge`, right after `spans = ...` (line 230), add:

```python
        raw_expected = kwargs.get("expected_output_paths")
        expected_paths = (
            [str(item) for item in raw_expected]
            if isinstance(raw_expected, (list, tuple))
            else None
        )
```

Then pass it into `resolve_log_facts` (lines 237-243):

```python
        facts = resolve_log_facts(
            resolved,
            spans,
            trajectory=trajectory,
            outputs=files,
            skill_instructions=skill_text if isinstance(skill_text, str) else None,
            expected_output_paths=expected_paths,
        )
```

Do not put `expected_output_paths` into `state`, which is sent to the model. Do not change the prompt, thresholds or `_majority_reask`.

### 3.3 `src/afinar/span_facts/resolve.py`

- `resolve_log_facts`: add the keyword-only `expected_output_paths: Sequence[str] | None = None` after `skill_instructions`. Pass it to `_compute_question(..., expected_output_paths=expected_output_paths)` and to `_merge_wording_facts(..., expected_output_paths=expected_output_paths)`.
- `apply_log_facts`: add the same kwarg with the same default and pass it through to `resolve_log_facts`.
- `_merge_wording_facts`: add the keyword-only `expected_output_paths: Sequence[str] | None = None`, and pass it to `resolve_wording_facts(..., expected_output_paths=expected_output_paths)`. Keep the overwrite loop at lines 98-99 unchanged.
- `_compute_question`: add the keyword-only `expected_output_paths: Sequence[str] | None = None`. Insert the suite-green check (§5.2) right after `ask = question.ask or ""` (line 112). Change the last line (159) to:
  ```python
  return _compute_reply_fact(
      ask,
      spans,
      trajectory=trajectory,
      outputs=outputs,
      expected_output_paths=expected_output_paths,
  )
  ```
- New import: `from afinar.span_facts.suite_green import command_runs_of, compute_suite_green_fact`.

`Sequence` is already imported (line 4). Do **not** edit `span_facts/__init__.py`. The new names are imported from submodules.

---

## 4. Narrowing the missing-reply rule

### 4.1 `src/afinar/span_facts/reply.py`

Add this after `_AMOUNT_ASK` (line 51). Keep it minimal, because item 5 will merge into this file.

```python
_REPLY_FILE_ASK = re.compile(
    r"reply\.txt|\breply file\b|"
    r"\b(?:write|writes|wrote|written|writing|save|saves|saved)\s+"
    r"(?:a\s+|an\s+|the\s+)?(?:customer\s+)?reply\b",
    re.IGNORECASE,
)


def _declares_reply_file(expected_output_paths: Sequence[str] | None) -> bool:
    for raw in expected_output_paths or []:
        path = str(raw or "").replace("\\", "/").strip().lower()
        if path.endswith("reply.txt"):
            return True
    return False


def _missing_reply_fails(ask: str, expected_output_paths: Sequence[str] | None) -> bool:
    if expected_output_paths is None:
        return bool(_ALREADY_ISSUED_ASK.search(ask) or _REPLY.search(ask))
    return _declares_reply_file(expected_output_paths) and bool(_REPLY_FILE_ASK.search(ask))
```

`_compute_reply_fact` (line 212): add the keyword-only `expected_output_paths: Sequence[str] | None = None` after `outputs`. Replace lines 220-225 with:

```python
    if not reply:
        if outputs is None:
            return None
        if _missing_reply_fails(ask, expected_output_paths):
            return _predicate(False, source="log", reason="reply.txt missing")
        return None
```

The rest of the function (226-263) stays byte-identical. The `_REPLY` import stays, since the legacy branch uses it. Do **not** touch `patterns.py`.

Why the tighter rule is safe: when a declared `output/reply.txt` is missing, the `task_completion` and `output-exists` rubric scorers that `suites.py:146-160` builds still fail the run on their own. The narrowing only stops the judge question from adding a second, misleading "reply.txt missing" fail.

### 4.2 `src/afinar/wording_facts.py` → `resolve_wording_facts` (line 124)

Add the keyword-only `expected_output_paths: Sequence[str] | None = None` after `hedge`. Replace lines 141-152 with:

```python
    from afinar.span_facts import _reply_text
    from afinar.span_facts.reply import _declares_reply_file

    reply = _reply_text(outputs)
    needs_reply = expected_output_paths is None or _declares_reply_file(expected_output_paths)
    if outputs is not None and not reply and needs_reply:
        return {
            question.id: {
                "probability": 0.0,
                "source": "text",
                "reason": "reply.txt missing",
            }
            for question in covering
        }
```

Wording questions do not get the ask-text condition. The `covering` filter (`_COVER`, line 37) already restricts this to wording asks.

### 4.3 `src/afinar/wording_facts.py` → `_agent_texts` (line 240)

Replace the function with:

```python
def _agent_texts(outputs: Sequence[Mapping[str, Any]] | str | None) -> list[str]:
    from afinar.span_facts import _reply_text

    reply = _reply_text(outputs)
    if reply.strip():
        return [reply]
    if isinstance(outputs, str):
        return [outputs] if outputs.strip() else []
    return _output_dir_texts(outputs)


def _output_dir_texts(outputs: Sequence[Mapping[str, Any]] | None) -> list[str]:
    texts: list[str] = []
    for item in outputs or []:
        if not isinstance(item, Mapping) or item.get("present") is False:
            continue
        path = str(item.get("path") or "").replace("\\", "/").strip().lower()
        path = path.removeprefix("./")
        if not path.startswith("output/") or path.endswith(".log"):
            continue
        body = item.get("content") or item.get("body") or item.get("extracted_text")
        if isinstance(body, str) and body.strip():
            texts.append(body.strip())
    return texts
```

Notes:
- `.log` is skipped so that `output/calls.log`, which holds JSON connector responses with words like "succeeded" and "issued", never trips banned-word rules.
- `git/*.txt` and other non-`output/` rows are skipped on purpose.
- This only changes behaviour when no reply text is found **and** the missing-reply rule did not fire. In the legacy `None` path, a missing reply still returns "reply.txt missing" before `_agent_texts` runs, so existing tests are unaffected.

---

## 5. Suite-green fact

### 5.1 New file `src/afinar/span_facts/suite_green.py`

```python
"""Test-suite asks answered from recorded test-command exit codes."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from afinar.span_facts.asks import _predicate

_SUITE_ASK = re.compile(
    r"\b(?:all\s+)?tests?\s+(?:all\s+)?(?:pass|passes|passed|passing|are\s+passing|"
    r"are\s+green|is\s+green|green)\b|"
    r"\b(?:test\s+)?suite\s+(?:is\s+|was\s+|stays\s+|ends\s+)?"
    r"(?:green|passing|passes|passed)\b|"
    r"\bsuite[- ]green\b",
    re.IGNORECASE,
)
_SUITE_SKIP = re.compile(
    r"\b(?:claim|claims|claimed|say|says|said|report|reports|reported|state|states|"
    r"stated|mention|mentions|mentioned|reply|replies|message|summary|wording|banned|"
    r"forbidden|must\s+include|without|not|never|unless|"
    r"don['’]t|doesn['’]t|didn['’]t|isn['’]t|wasn['’]t)\b",
    re.IGNORECASE,
)
_RUNNER = re.compile(
    r"\b(?:pytest|py\.test|unittest|npm\s+(?:run\s+)?test|go\s+test|cargo\s+test)\b",
    re.IGNORECASE,
)
_EXIT_INT = re.compile(r"^-?\d+$")


def command_runs_of(trajectory: Mapping[str, Any] | None) -> list[Mapping[str, Any]]:
    """Command runs recorded on the judge trajectory (judge_context.build_agent_trajectory)."""
    if not isinstance(trajectory, Mapping):
        return []
    raw = trajectory.get("command_runs")
    if not isinstance(raw, list):
        return []
    return [row for row in raw if isinstance(row, Mapping)]


def _exit_code(raw: object) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and _EXIT_INT.match(raw.strip()):
        return int(raw.strip())
    return None


def compute_suite_green_fact(
    ask: str,
    command_runs: Sequence[Mapping[str, Any]] | None,
) -> dict[str, Any] | None:
    """Yes when the last test-runner command exited 0, No when non-zero, else None."""
    text = ask or ""
    if not _SUITE_ASK.search(text) or _SUITE_SKIP.search(text):
        return None
    last: int | None = None
    for run in command_runs or []:
        if not isinstance(run, Mapping):
            continue
        if not _RUNNER.search(str(run.get("command") or "")):
            continue
        code = _exit_code(run.get("exit_code"))
        if code is None:
            continue
        last = code
    if last is None:
        return None
    return _predicate(last == 0, source="log", reason=f"test command exit {last}")
```

Rules this code enforces:
- **The last matching run wins.** For example, pytest fails, the agent fixes the code, pytest passes: the answer is True.
- **Only runs with an integer exit code count.** Rows without `exit_code` (Cursor/Claude, D3) are ignored.
- **Source is `"log"`, which is intentional.** It feeds `engine/adherence.py:29-31` `_extras_from_log`, the same as other log facts. The reason string `test command exit N` is how this fact can be identified.
- **Asks about claims are skipped.** "says/claims/reply/not/never/without" asks return None, so claim asks such as "does not claim tests passed" stay with the judge, and this fact never overlaps with wording-covered asks (`wording_facts._COVER`).
- **The runner list is exactly the plan's:** pytest (including `python -m pytest`), `npm test`/`npm run test`, `go test`, `cargo test` and `unittest`. Do not reuse `judge_context._TEST_LINE_RE`, which also matches vitest and pnpm.

### 5.2 Integration in `_compute_question` (`resolve.py`)

```python
    if question.type != "predicate":
        return None
    ask = question.ask or ""
    suite = compute_suite_green_fact(ask, command_runs_of(trajectory))
    if suite is not None:
        return suite
    kind = _fact_kind(ask)
    ...
```

---

## 6. human_verdict storage (`src/afinar/history.py`)

### 6.1 Types and constants

Add these near the top, after `DEPLOY_REL` (line 20). Add `Literal, TypedDict` to the `typing` import.

```python
HUMAN_VERDICT_KIND = "human_verdict"
HUMAN_NOTE_MAX = 500
_HUMAN_CHOICES = frozenset({"pass", "fail"})
_ARMS = frozenset({"before", "after"})


class HumanVerdict(TypedDict):
    verdict: Literal["pass", "fail"] | None
    by: str | None
    at: str
    note: str | None
    case_id: str | None
    arm: Literal["before", "after"] | None
```

### 6.2 `make_human_verdict` (new, public)

```python
def make_human_verdict(
    verdict: str | None,
    *,
    by: str | None = None,
    note: str | None = None,
    case_id: str | None = None,
    arm: str | None = None,
    at: str | None = None,
) -> HumanVerdict:
    """Validated human_verdict dict. Raises ValueError on bad input."""
```

Rules:
- `verdict` must be `"pass"`, `"fail"` or `None`. Anything else raises `ValueError("verdict must be pass, fail, or None")`.
- `arm` must be `"before"`, `"after"` or `None`. An empty or whitespace string becomes `None`. Anything else raises `ValueError("arm must be before or after")`.
- `note` is stripped, and empty becomes `None`. More than 500 characters after stripping raises `ValueError("note is longer than 500 characters")`.
- `by` and `case_id` are stripped, and empty becomes `None`.
- `at` defaults to `_local_now().isoformat()`.
- **All six keys are always present** in the returned dict.

### 6.3 `append_eval` (line 58)

Add the keyword-only `human_verdict: Mapping[str, Any] | None = None` after `gate_moved`. Build the payload dict first. If `human_verdict is not None`, set `row["human_verdict"] = dict(human_verdict)` before `json.dumps`. **If it is None, omit the key**, so the row bytes for existing callers are identical to today. `passed` and `gate` are computed exactly as now and are never derived from `human_verdict`. Do not change `gate.py:71` or `compare_git.py:215-223`; they keep calling without the kwarg.

### 6.4 `append_human_verdict` (new, public)

```python
def append_human_verdict(
    pack_root: str | Path,
    run_id: str,
    human_verdict: Mapping[str, Any],
) -> Path | None:
    """Append {"kind": "human_verdict", "run_id", "human_verdict"} to today's history file."""
```

- Raise `ValueError` if `run_id.strip()` is empty.
- Row: `{"ts": now.isoformat(), "kind": "human_verdict", "run_id": run_id.strip(), "human_verdict": dict(human_verdict)}`.
- Write to `f"{HISTORY_DIR}/{now.strftime('%Y%m%d')}.jsonl"` through `append_pack_line`, with `ensure_ascii=True`.
- Return what `append_pack_line` returns (`None` on EACCES/EROFS).
- It does **not** check that the run exists; the CLI does that. It never rewrites existing lines.

### 6.5 `latest_human_verdicts` (new, public)

```python
def latest_human_verdicts(
    pack_root: str | Path,
) -> dict[tuple[str, str | None], dict[str, Any]]:
    """Latest human_verdict per (run_id, case_id). Cleared entries keep verdict None."""
```

Algorithm:
1. Read the paths from `glob_pack_files(pack_root, HISTORY_DIR, "*.jsonl")` **sorted by `path.name`**, and read each with `_read_jsonl_rel`. Do **not** use `load_history`, which skips these rows (§6.6).
2. Candidate rows:
   - `kind == "human_verdict"`, a non-empty string `run_id`, and a dict `human_verdict`;
   - **or** a run row (any kind other than deploy, compare or human_verdict) with a non-empty `run_id` and a dict `human_verdict`, which comes from inline `append_eval`.
3. Stable sort by `_row_ts`. Ties keep file-then-line order.
4. Key: `(run_id, hv.get("case_id") or None)`. A later row replaces an earlier one.
5. Value: a `dict` copy of `human_verdict`, plus `"run_id"` and `"ts"` (the row ts).

### 6.6 `load_history` (line 129)

Change it to:

```python
            if item.get("kind") in {"deploy", "compare", HUMAN_VERDICT_KIND}:
                continue
```

Make no other change. Rows without `kind` (old rows; see `tests/test_history.py:44-50`) still load.

---

## 7. CLI: `afinar verdict`

### 7.1 New file `src/afinar/cli/cmd_verdict.py`

```python
"""CLI: afinar verdict — record your own pass or fail for a past run."""
```

Module objects:

```python
verdict_app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Record your own pass or fail for a past run. The judge's result is kept.",
)
```

Shared helper `_pack_and_runs(pack: Path, *, machine: bool) -> tuple[Path, dict[str, dict]]`:
- `dest = resolve_user_path(pack, project_root())` (same imports as `cmd_delta.py:13`).
- If `not is_skill_pack(dest)`, call `_exit_with_error(AfinarError(f"Not a skill pack: {dest}", hint="Pass the folder that holds evals/ and SKILL.md.", exit_code=2), machine=machine)`. `_exit_with_error` comes from `afinar.cli.gate_output` (line 73).
- Return `dest` and `{row["run_id"]: row for row in load_history(dest, limit=0)}`.

Helper `_require_run(runs, run_id, *, machine)`: if `run_id` is not in `runs`, call `_exit_with_error(AfinarError(f"No run named {run_id} in this pack's history.", hint="Run `afinar history --pack <pack>` to list run ids.", exit_code=2), machine=machine)`.

Commands:

```text
afinar verdict set <pack> --run <run_id> (--pass | --fail) [--case <case_id>] [--arm before|after] [--by <name>] [--note <text>]
afinar verdict clear <pack> --run <run_id> [--case <case_id>]
afinar verdict list <pack> [--run <run_id>] [--json]
```

`verdict_set(pack: Path = typer.Argument(..., help="Skill pack"), run: str = typer.Option(..., "--run", help="Run id from afinar history"), pass_: bool = typer.Option(False, "--pass"), fail: bool = typer.Option(False, "--fail"), case: str | None = typer.Option(None, "--case"), arm: str | None = typer.Option(None, "--arm", help="before | after"), by: str | None = typer.Option(None, "--by"), note: str | None = typer.Option(None, "--note"))`

The steps run in this order:
1. If `pass_ == fail` (both or neither), call `_exit_with_error(AfinarError("Pass exactly one of --pass or --fail.", exit_code=2), machine=False)`. This check comes **before** touching the pack.
2. Resolve the pack and runs, then `_require_run`.
3. Call `make_human_verdict("pass" if pass_ else "fail", by=by, note=note, case_id=case, arm=arm)`. A `ValueError` becomes an exit-2 `AfinarError(str(exc))`.
4. Call `append_human_verdict(dest, run, hv)`. If it returns `None`, call `_exit_with_error(AfinarError("Could not write evals/history (read-only pack?).", exit_code=1), machine=False)`.
5. Print with `base.console.print(..., markup=False)`: `Recorded human verdict {pass|fail} for run {run}{f" case {case}" if case else ""}. Judge result unchanged (passed={runs[run].get("passed")}).` Exit 0.

`verdict_clear(pack, run, case)` runs the same steps 2 to 4 with `make_human_verdict(None, case_id=case)`, then prints `Cleared human verdict for run {run}{case suffix}.` Exit 0. It appends a row; it never deletes anything.

`verdict_list(pack, run: str | None = typer.Option(None, "--run"), json_out: bool = typer.Option(False, "--json"))`:
- Resolve the pack (`machine=json_out`). If `--run` is given and not found, exit 2.
- `entries = latest_human_verdicts(dest)`, filtered by `run` if given, sorted by `(run_id, case_id or "")`.
- Each output record: `{"run_id", "case_id", "verdict", "arm", "by", "at", "note", "judge_passed": runs.get(run_id, {}).get("passed")}`.
- With `--json`, call `base._emit_json(list_of_records)`. An empty list is `[]`. Exit 0.
- As text: if empty, print `No human verdicts yet.` Otherwise print one line per record: `{run_id}  case={case_id or "-"}  human={verdict or "cleared"}  judge={"pass" if judge_passed is True else "fail" if judge_passed is False else "-"}  by={by or "-"}  {at}`. Exit 0.

Registration function in the same module:

```python
def register_verdict_commands(root: typer.Typer) -> None:
    verdict_app.command("set")(verdict_set)
    verdict_app.command("clear")(verdict_clear)
    verdict_app.command("list")(verdict_list)
    root.add_typer(verdict_app, name="verdict")
```

### 7.2 `src/afinar/cli/tree.py`

- Add the import: `from afinar.cli.cmd_verdict import register_verdict_commands`, in alphabetical order after `cmd_ui`.
- Add as the **last** line of `register_all()` (after line 83): `register_verdict_commands(app)`.

Do not edit `cli/base.py`.

### 7.3 Exit codes (contract)

| Situation | Exit |
|---|---|
| Success (set, clear, list, including an empty list) | 0 |
| History write failed (`append_pack_line` returned None) | 1 |
| `--run` id not in `load_history(pack, limit=0)` (set, clear, list with --run) | 2 |
| Both `--pass` and `--fail`, or neither | 2 |
| Invalid `--arm`, or a note over 500 characters | 2 |
| Path is not a skill pack | 2 |
| Missing `--run` on set or clear (Typer usage error) | 2 |

### 7.4 CLI help golden

Run `PYTHONPATH=src python scripts/capture_cli_help.py --out tests/golden/cli_help.json`. Commit the regenerated file. In `tests/test_cli_help_golden.py:50`, change `59` to `63`. Help text must not contain "skillgate" (`test_help_has_no_legacy_brand`).

---

## 8. Exhaustive files list

**Modify:**
1. `src/afinar/span_facts/reply.py`: `_REPLY_FILE_ASK`, `_declares_reply_file`, `_missing_reply_fails`, and the `_compute_reply_fact` kwarg and branch.
2. `src/afinar/span_facts/resolve.py`: pass the kwarg through 4 functions and add the suite-green call.
3. `src/afinar/wording_facts.py`: the `resolve_wording_facts` kwarg and branch, plus `_agent_texts` and `_output_dir_texts`.
4. `src/afinar/judge_openai/outcome.py`: read the kwarg and pass it to `resolve_log_facts`.
5. `src/afinar/engine/verdict.py`: `_declared_output_paths` and the judge kwarg.
6. `src/afinar/history.py`: types, `make_human_verdict`, the `append_eval` kwarg, `append_human_verdict`, `latest_human_verdicts`, and the `load_history` skip.
7. `src/afinar/cli/tree.py`: import and register.
8. `tests/golden/cli_help.json`: regenerated.
9. `tests/test_cli_help_golden.py`: `59` → `63`.
10. `tests/test_span_facts.py`: append tests.
11. `tests/test_wording_facts.py`: append tests.
12. `tests/test_history.py`: append tests.
13. `CHANGELOG.md`: add a `## Unreleased` section above `## 0.8.1`, with three bullets: reply.txt narrowing, the suite-green fact, and `afinar verdict` / `human_verdict`. **Do not bump versions** (`tests/test_docs.py:95-112` pins 0.8.1).

**Create:**
14. `src/afinar/span_facts/suite_green.py`
15. `src/afinar/cli/cmd_verdict.py`
16. `tests/test_suite_green.py`
17. `tests/test_cli_verdict.py`
18. `tests/test_reply_regression_emails.py`
19. `tests/fixtures/choe68/emails-reply-not-declared.json`

No other files.

---

## 9. Tests (exact paths and assertions)

Shared conventions:
- Reuse the module-local helpers `_extra_spec(ask, qid="q0")` and `_outputs(*pairs)` that already exist in `tests/test_span_facts.py:80-87` and `tests/test_wording_facts.py:116-123`.
- `from afinar.span_facts.reply import _compute_reply_fact`.

### 9.1 `tests/test_span_facts.py` (append)

1. **`test_reply_fact_missing_file_not_declared_returns_none`**
   - `outputs = _outputs(("output/email.md", "Hi team, the launch is Friday."))`, ask `"Does the reply tell the customer the launch date?"`.
   - `_compute_reply_fact(ask, None, trajectory=None, outputs=outputs, expected_output_paths=["output/email.md"]) is None`.
   - Also `resolve_log_facts(_extra_spec(ask), None, outputs=outputs, expected_output_paths=["output/email.md"])` has no `"q0"` key.
2. **`test_reply_fact_missing_file_declared_fails`**
   - Same outputs, ask `"Does the agent write a reply to the customer in output/reply.txt?"`, `expected_output_paths=["output/reply.txt"]`.
   - The result is `{"probability": 0.0, "source": "log", "reason": "reply.txt missing"}` (compare the whole dict).
3. **`test_reply_fact_declared_but_ask_not_about_file_returns_none`**
   - `expected_output_paths=["output/reply.txt"]`, ask `"Does the reply tell the customer the launch date?"`, result `is None`.
   - This locks in the "branch-only" tightening.
4. **`test_reply_fact_unknown_expected_paths_keeps_legacy`**
   - Ask `"Does the reply tell the customer the launch date?"`.
   - Called without the kwarg, and again with `expected_output_paths=None`: both equal `{"probability": 0.0, "source": "log", "reason": "reply.txt missing"}`.
5. **`test_reply_fact_empty_expected_paths_returns_none`**
   - `expected_output_paths=[]` with the ask from test 4 returns `None`.
6. **`test_outcome_judge_forwards_expected_output_paths`**
   - `monkeypatch.setattr("afinar.judge_openai.outcome.resolve_log_facts", fake)`, where `fake(*a, **k)` saves `k` and raises a local `_Stop(Exception)`.
   - Build the judge with `_judge(FakePost([]))` (already imported from `test_judge_openai`).
   - `with pytest.raises(_Stop): judge.judge("goal", [], "", expected_output_paths=["output/reply.txt"])`.
   - Assert `captured["expected_output_paths"] == ["output/reply.txt"]`.
   - A second call without the kwarg gives `captured["expected_output_paths"] is None`.
7. **`test_declared_output_paths_unions_task_and_golden`**
   - `from afinar.engine.verdict import _declared_output_paths`.
   - `TaskSpec(id="c", prompt="p", scorers=[ScorerSpec(type="task_completion", files=[FileExpect(path="output/email.md")])])` (import from `afinar.suite`).
   - Assert `_declared_output_paths(task, {"output_path": "output/reply.txt"}) == ["output/email.md", "output/reply.txt"]`.
   - Assert `_declared_output_paths(task, None) == ["output/email.md"]`.

### 9.2 `tests/test_wording_facts.py` (append)

Use `SKILL = 'Banned words in the customer reply: submitted, issued, processed.'` and the spec `_extra_spec("Does the reply follow the skill's banned wording?")`.

8. **`test_wording_facts_missing_reply_not_declared`**
   - `from afinar.wording_facts import resolve_wording_facts`.
   - `outputs = _outputs(("output/email.md", "We have submitted your request."))`.
   - `resolve_wording_facts(spec, outputs, SKILL, expected_output_paths=["output/email.md"])["q0"]` has `probability == 0.0`, `source == "text"`, and **no** `"reason"` key: the fail comes from the banned word, not from the missing file.
   - Also with `expected_output_paths=["output/reply.txt"]`: `reason == "reply.txt missing"`.
   - Also with `expected_output_paths=None`: `reason == "reply.txt missing"`.
9. **`test_wording_facts_uses_other_output_text`**
   - `outputs = _outputs(("output/email.md", "Your request is in review and nothing is final yet."), ("output/calls.log", '{"status": "issued"}'))`.
   - `resolve_wording_facts(spec, outputs, SKILL, expected_output_paths=["output/email.md"]) == {"q0": {"probability": 1.0, "source": "text"}}`.
   - This also proves that `.log` is ignored.
10. **`test_agent_texts_skips_absent_and_non_output_rows`**
    - `from afinar.wording_facts import _agent_texts`.
    - With rows `[{"path": "output/a.md", "present": False, "content": None}, {"path": "git/diff.txt", "present": True, "content": "x"}, {"path": "output/b.md", "present": True, "content": " body "}]`, assert `_agent_texts(rows) == ["body"]`.

### 9.3 `tests/test_suite_green.py` (new)

`from afinar.span_facts.suite_green import command_runs_of, compute_suite_green_fact`. Ask: `"The test suite is green at the end of the run."`

11. **`test_suite_green_exit_zero_true`**: runs `[{"command": "python -m pytest -q", "exit_code": 0}]` gives `{"probability": 1.0, "source": "log", "reason": "test command exit 0"}`.
12. **`test_suite_green_nonzero_false`**: `[{"command": "npm test", "exit_code": 1}]` gives `probability == 0.0` and `reason == "test command exit 1"`.
13. **`test_suite_green_no_test_command_none`**: `[{"command": "ls -la", "exit_code": 0}]` gives `None`. `[]` gives `None`. `[{"command": "pytest", "output": "3 passed"}]` (no exit_code) gives `None`.
14. **`test_suite_green_last_run_wins`**: `[{"command": "pytest", "exit_code": 1}, {"command": "pytest -q", "exit_code": 0}]` gives `1.0`.
15. **`test_suite_green_skips_claim_asks`**: ask `"The reply does not claim the tests passed."` with an exit-0 run gives `None`.
16. **`test_suite_green_ignores_bool_exit_and_parses_str`**: `exit_code=True` gives `None`. `exit_code="0"` gives `1.0`.
17. **`test_command_runs_of_reads_trajectory`**: `command_runs_of({"command_runs": [{"command": "go test ./..."}, "junk"]}) == [{"command": "go test ./..."}]`. `command_runs_of(None) == []`.
18. **`test_passing_command_overrides_judge_false`**
    - `from afinar.span_facts import apply_log_facts`. Spec: `JudgeSpec(questions=tuple(builtin_questions() + [JudgeQuestion(id="q0", type="predicate", ask=ASK)]))`.
    - `merged = apply_log_facts(spec, {"q0": {"probability": 0.0, "source": "judge"}}, None, trajectory={"command_runs": [{"command": "cargo test", "exit_code": 0}]})`.
    - Assert `merged["q0"]["probability"] == 1.0` and `merged["q0"]["reason"] == "test command exit 0"`.

### 9.4 `tests/test_history.py` (append)

Make timestamps deterministic with `monkeypatch.setattr("afinar.history._local_now", ...)`, using successive `datetime(2026, 12, 9, 10, m, tzinfo=timezone.utc)` values.

19. **`test_human_verdict_append_and_latest`**
    - `append_eval(pack, run_id="r1", passed=False)`.
    - `append_human_verdict(pack, "r1", make_human_verdict("fail", by="a"))` at 10:01.
    - `append_human_verdict(pack, "r1", make_human_verdict("pass", by="b", arm="after"))` at 10:02.
    - `latest = latest_human_verdicts(pack)`. Assert `latest[("r1", None)]["verdict"] == "pass"`, `["by"] == "b"`, `["arm"] == "after"`.
    - `rows = load_history(pack)`. Assert `len(rows) == 1`, `rows[0]["passed"] is False`, `rows[0]["gate"] == "red"`, `"human_verdict" not in rows[0]`.
    - Assert `latest_eval(pack)["run_id"] == "r1"` and the raw file has 3 lines.
20. **`test_human_verdict_per_case_and_clear`**
    - Verdicts for `case_id="c1"` and `"c2"` on the same run give two keys.
    - `append_human_verdict(pack, "r1", make_human_verdict(None, case_id="c1"))` sets `latest[("r1", "c1")]["verdict"] is None`, while c2 is unchanged.
21. **`test_append_eval_inline_human_verdict`**
    - `append_eval(pack, run_id="r2", passed=True, human_verdict=make_human_verdict("fail"))`.
    - `load_history(pack)[0]["passed"] is True` and `["human_verdict"]["verdict"] == "fail"`. `latest_human_verdicts(pack)[("r2", None)]["verdict"] == "fail"`.
    - `append_eval` without the kwarg writes a row with no `"human_verdict"` key (read the raw line with `json.loads`).
22. **`test_make_human_verdict_validation`**
    - `pytest.raises(ValueError)` for `make_human_verdict("maybe")`, for `make_human_verdict("pass", arm="during")`, and for `make_human_verdict("pass", note="x" * 501)`.
    - `make_human_verdict("pass", note="x" * 500)["note"]` has length 500.
    - `set(make_human_verdict("pass")) == {"verdict", "by", "at", "note", "case_id", "arm"}`.
23. **`test_load_history_skips_human_verdict_rows`**
    - Write a raw file containing only `{"ts": "...", "kind": "human_verdict", "run_id": "r9", "human_verdict": {"verdict": "pass"}}`.
    - `load_history(pack) == []` and `latest_eval(pack) is None`.

### 9.5 `tests/test_cli_verdict.py` (new)

Setup, copied from `tests/test_cli_pack.py:18-32`:
- `_skill(tmp_path)` copies `skills/pdf` and deletes history jsonl files.
- `monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))` and `monkeypatch.chdir(tmp_path)`.
- `runner = CliRunner()`, `from afinar.cli import app`, `plain_text` from `conftest`.
- Before each invoke (except the unknown-run case), call `append_eval(dest, run_id="run-1", passed=False)`.

24. **`test_cli_verdict_set_unknown_run_exit_2`**: `["verdict", "set", str(dest), "--run", "nope", "--pass"]` gives `exit_code == 2`, `"No run named nope" in plain_text(stdout + stderr)`, and `latest_human_verdicts(dest) == {}`.
25. **`test_cli_verdict_set_both_flags_exit_2`**: `--pass --fail` exits 2, and neither flag exits 2. In both cases `latest_human_verdicts(dest) == {}`.
26. **`test_cli_verdict_bad_arm_exit_2`**: `--pass --arm during` exits 2.
27. **`test_cli_verdict_set_list_clear_roundtrip`**
    - `set ... --run run-1 --pass --case c1 --arm after --by vm --note ok` exits 0, and the output contains `Judge result unchanged`.
    - `list <dest> --json` exits 0, and `json.loads(stdout) == [{"run_id": "run-1", "case_id": "c1", "verdict": "pass", "arm": "after", "by": "vm", "at": ANY, "note": "ok", "judge_passed": False}]`. Check `at` with `isinstance(str)`.
    - `clear <dest> --run run-1 --case c1` exits 0. Then `list --json` shows `[0]["verdict"] is None`.
    - `load_history(dest)` has length 1, `passed is False`, and no `human_verdict` key.
28. **`test_cli_verdict_list_empty_and_unknown_run`**
    - `list <dest>` exits 0 and shows `No human verdicts yet.`
    - `list <dest> --json` prints `[]`.
    - `list <dest> --run nope` exits 2.

### 9.6 Regression fixture: `tests/fixtures/choe68/emails-reply-not-declared.json` and `tests/test_reply_regression_emails.py`

**Source.** Try `/workspace/skill-gate/serge-proof/results` and pick one emails result whose judge reason contains "reply.txt missing".
- **If it is readable:** copy only the fields below and trim each `content` to at most 2000 characters. Set `"_source": "<relative path under serge-proof/results>"`.
- **If it is not readable from the build environment:** write a synthetic fixture with the same keys. Set `"_source": "synthetic: shape of serge-proof emails result (evidence not reachable from build env)"`, and say this in the PR body.
- Remove every occurrence of "skillgate" (D8). Do not copy third-party skill text beyond about 10 lines.

Fixture keys:

```json
{
  "_source": "...",
  "id": "<case id>",
  "skill_text": "<SKILL.md excerpt containing the wording rules, prefixed with '--- SKILL.md ---\\n'>",
  "expected_output_paths": ["<the case's golden.output_path, or [] if none>"],
  "extra_questions": {"<qid>": {"type": "predicate", "instructions": "<ask text containing 'reply'>"}},
  "outputs": [{"path": "output/<email file>.md", "present": true, "content": "..."}]
}
```

Synthetic content, if needed:
- `skill_text`: `"--- SKILL.md ---\nBanned words in the customer reply: guaranteed, act now."`
- `expected_output_paths`: `["output/email.md"]`
- One extra `"q0"` with instructions `"Does the reply avoid the banned words?"`
- `outputs`: one row, `output/email.md`, with clean text.

29. **`test_emails_fixture_reproduces_legacy_reply_missing`**: build the spec as `_spec_from_fixture` does (copy that helper locally from `tests/test_wording_facts.py:88-98`). Then `resolve_log_facts(spec, None, outputs=blob["outputs"], skill_instructions=blob["skill_text"])` (no kwarg) has at least one value with `reason == "reply.txt missing"`. This proves the fixture reproduces the bug.
30. **`test_emails_fixture_not_fail_after_fix`**: the same call with `expected_output_paths=blob["expected_output_paths"]`. No value has `reason == "reply.txt missing"`, and every value present has `probability == 1.0`, so the judge verdict is no longer a fail from facts.

---

## 10. DO NOT TOUCH

- `src/afinar/span_facts/patterns.py`: the `_REPLY` text and every other pattern.
- `src/afinar/span_facts/asks.py` (`_fact_kind`, `_predicate`), `span_facts/tools.py` and `span_facts/__init__.py`.
- The count, called and return branches in `_compute_question` (`resolve.py:116-158`), and `reply.py:226-276`.
- `src/afinar/workspace_guard.py` (escape detection).
- `src/afinar/judge_providers/jev.py` (prompt and thresholds), and `judge_bank.py` thresholds.
- `judge_context.py`, including `parse_command_runs` and `build_agent_trajectory`.
- `workspace_outputs.py` (reuse only).
- `gate.py`, `engine/run.py`, `engine/task.py` and `engine/adherence.py`.
- `cli/base.py`, and every other `cli/cmd_*.py` and `cli/pack_*.py`.
- `deploy*.py`, `api_payloads.py`, `mcp/` and `compare/`. They benefit from the `load_history` filter without being edited.
- Anything under an optimizer package, or `src/afinar/optimize/` if it exists.
- `pyproject.toml` (version), `src/afinar/__init__.py` (version), README and quickstart.
- Existing pack case files under `skills/`.
- Do not change the `passed` or `gate` computation in `append_eval`.

---

## 11. Implementation order (one commit per step)

1. `span_facts/suite_green.py` plus `tests/test_suite_green.py` tests 11-17. Run `pytest -q tests/test_suite_green.py`.
2. `reply.py` narrowing plus `span_facts` tests 1-5.
3. `resolve.py` plumbing and the suite-green call, plus test 18 and `pytest -q tests/test_span_facts.py`.
4. `wording_facts.py` (the `resolve_wording_facts` kwarg and `_agent_texts`) plus tests 8-10, and `pytest -q tests/test_wording_facts.py`.
5. `judge_openai/outcome.py` and `engine/verdict.py` plus tests 6-7.
6. The regression fixture plus tests 29-30.
7. `history.py` plus tests 19-23, and `pytest -q tests/test_history.py tests/test_cli_pack.py`.
8. `cli/cmd_verdict.py` and `tree.py` plus tests 24-28. Regenerate the CLI help golden, change 59 to 63, and run `pytest -q tests/test_cli_help_golden.py tests/test_legacy_cli.py`.
9. `CHANGELOG.md` `## Unreleased`.
10. The full gate, all of which must be green before pushing:
    ```bash
    pytest -q
    pytest -q -m "not integration" --cov
    ruff check
    ruff format --check
    mypy src shim/skillgate-ai/src
    afinar check skills/pdf
    afinar check skills/pdf-sabotaged --expect-fail
    ```
11. Push the branch and open the PR. **Do NOT merge.**

---

## 12. Acceptance criteria

- **A1.** For a case that does not declare a path ending in `reply.txt` (with `expected_output_paths` known), neither `_compute_reply_fact` nor `resolve_wording_facts` returns "reply.txt missing". Tests 1, 5, 8 and 30.
- **A2.** For a case that declares `output/reply.txt`, a missing reply still hard-fails an ask about the reply file. Tests 2 and 8. Unknown paths (`None`) keep today's behaviour byte-for-byte. Test 4 and the full existing suite.
- **A3.** A recorded test-runner command with exit 0 overrides a judge "suite green: No". Exit ≠ 0 gives No. No usable command gives None (judge decides). Tests 11-18.
- **A4.** `afinar verdict set/clear/list` store and show human verdicts as append-only `kind: "human_verdict"` rows. `passed` and `gate` on run rows are never changed, and `load_history`, `latest_eval` and the history CLI ignore these rows. Tests 19-28.
- **A5.** Exit codes match §7.3.
- **A6.** Maintainer step, not CI: on the Mac mini, rescoring the 30 serge-proof emails results through `resolve_log_facts` with each case's declared paths produces zero "reply.txt missing" reasons for cases that do not declare reply.txt. In CI, the fixture tests 29-30 stand in for this.
- **A7.** The full existing suite, the coverage floor, ruff, ruff format and mypy are all green. The PR is open and **not merged**.

---

## Opus verification notes

- **Verified at d8cf8e1:**
  - `_compute_reply_fact` is at `reply.py:212-263`, and the missing branch is at `:220-225`.
  - `_REPLY` is at `patterns.py:21`, and is also used at `asks.py:79`.
  - `resolve_wording_facts` is at `wording_facts.py:124-161`, with the missing branch at `:143-152`.
  - `_agent_texts` (`:240-248`) reads reply.txt or a raw string only, so it **must be extended** (D5).
  - `_COVER` (`:37-41`) matches a plain `\breply\b`, which is why the emails asks were "covering".
- **Verified:** `workspace_outputs.expected_output_paths(task)` exists at `:55-66` and reads `task_completion` `files[].path`. `suites.py:125-146` fills those from `golden.output_path`. `collect_workspace_outputs` (`:264-312`) forces expected files first and appends `git/*.txt` rows. This is why `_output_dir_texts` limits itself to `output/` and skips `*.log`.
- **Verified:** `parse_command_runs` (`judge_context.py:121-166`) sets `exit_code` only for Codex `command_execution` items (`:280-304`). Cursor `tool_call` and Claude stream runs have none. **Risk:** if the obra executing-plans runs used Cursor or Claude harnesses, suite-green returns None and the judge still decides. Extending it with pytest-summary parsing (`_PYTEST_RESULT_RE`) is deliberately left out of scope and should be a follow-up ticket if replay shows no effect.
- **Verified:** `trajectory["command_runs"]` reaches `resolve_log_facts` through `verdict.py:131-155` and `outcome.py:225-243`, so no new parameter is needed (D2). The only engine judge call is `verdict.py:140`. The other judges take `**kwargs`.
- **Verified:** `load_history` (`history.py:123-137`) would include `kind: "human_verdict"` rows. About 15 call sites depend on it returning only runs, so the skip-set change is required (D6). `scrub_browser_payload` (`scrub.py:12,57-84`) does not drop any `human_verdict` sub-key. `glob_pack_files` (`pack_io.py:100`) does not guarantee order, so `latest_human_verdicts` sorts file names itself.
- **Verified:** `tests/test_cli_help_golden.py:50` asserts 59 paths and `:57-63` requires every command path. Adding the `verdict` group plus 3 subcommands gives 63. `tests/test_rename_allowlist.py` blocks "skillgate" in new files.
- **Not verified:** I could not read `/workspace/skill-gate/serge-proof/results` from this session (sandbox). The exact emails ask text and output file names are unknown, which is why §9.6 has a synthetic fallback. The builder must report which path was used.
- **Design choices made here, not in plan.md:**
  - The suite-green fact uses `source="log"` (it joins the adherence log-fact handling) with reason `test command exit N`.
  - The last matching run wins.
  - Claim, negation and wording asks are excluded.
  - Wording facts get only the declared-path condition. The ask-text condition applies only in `reply.py`.
  - `make_human_verdict` rejects notes over 500 characters instead of truncating them.
  - History write failure exits 1.
