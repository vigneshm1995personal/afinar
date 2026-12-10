# CHOE-68 Item 4: Filing gate command (`afinar filing-ready`)

> **Builder: Composer 2.5. Reviewer: Grok 4.6 high. Spec: Opus.**
> **Branch:** `cursor/choe68-item4-filing-ready-3b97`, cut from **`cursor/choe68-item1-judge-verdict-3b97`** (stacks on Item 1). Open the PR with base `cursor/choe68-item1-judge-verdict-3b97`.
> **do NOT merge the PR.** Nothing gets merged without Vignesh's okay. Open it, push, report the URL, and stop.

---

## 0. Summary

Add a read-only command, `afinar filing-ready <pack>`. It reads the pack's whole run history (`evals/history/*.jsonl`), works out the effective verdict for each (run, case) using the shared `human_verdict` rule, puts runs into a `before` arm and an `after` arm, excludes runs that are empty, escaped or errored, and decides whether the evidence is good enough to file upstream:

- at least one guard case exists, and no guard case regressed;
- every guard and trap case has at least `min_runs` counted runs in each arm;
- the after-arm trap pass rate is strictly higher than the before-arm rate.

Exit codes: 0 = ready, 1 = not ready, 2 = bad input. The command never runs an agent, never writes history, and never changes what `afinar check` / `afinar run` do or return.

---

## 1. Shared definition: human_verdict (quoted exactly from plan.md)

This is copied word for word from `.choe68-spec-work/plan.md`, section "Shared definition: human_verdict". Item 1 implements the storage. Item 4 only **reads** it.

> Stored on the run-history row written by history.append_eval (src/afinar/history.py:58), in the JSONL files under evals/history/YYYYMMDD.jsonl.
> New optional top-level key on that row:
>
> ```
>     "human_verdict": {
>       "verdict": "pass" | "fail" | null,   // null = recorded but cleared/undecided
>       "by": "<free text reviewer id, optional>",
>       "at": "<ISO-8601 local time>",
>       "note": "<free text, optional, max 500 chars>",
>       "case_id": "<task/case id, optional; needed when a run has several cases>",
>       "arm": "before" | "after" | null      // which skill version this run tested
>     }
> ```
>
> Rules:
> - The judge's own verdict stays in the existing "passed" field. Never overwrite "passed" with the human verdict.
> - Readers (item 4) use this resolution order for one run: human_verdict.verdict if it is "pass" or "fail", otherwise "passed". If a row has no human_verdict key (old rows), use "passed".
> - Rows are append-only. A human verdict for an earlier run is appended as a new row: {"kind": "human_verdict", "run_id": <existing run_id>, "human_verdict": {...}}. Readers take the latest human_verdict row for each (run_id, case_id). They must not rewrite old lines.

What this means for Item 4:
- Item 4 never writes `human_verdict` and never writes any history line.
- Item 4 never reads a human verdict out of `"passed"`, and never writes one into it.
- Old rows with no `human_verdict` key fall back to `"passed"` (see acceptance criteria §12).

---

## 2. Item 4 brief (quoted from plan.md, for traceability)

> ### Root cause
> src/afinar/gate.py:run_check (line 104) and src/afinar/engine/run.py have no rule about a minimum number of runs or a guard case. Escaped or empty runs can be counted as evidence. In the evidence, sales-engineer only went from 4 of 6 to 3 of 3, and on emails, competitor-alternatives and ig-profile-optimizer the trap already passed before the fix.
>
> ### Chosen design (B): new command afinar filing-ready
> - New module src/afinar/filing_gate.py with evaluate_filing_readiness(pack_root, *, ref=None, min_runs=3) -> FilingReport.
> - Reads run history via history.load_history (raise its limit, or add a load_all_history). Groups runs into arms "before" and "after" and into cases.
> - Where the arm comes from: human_verdict.arm when present; else a row field "arm" if item 3 has added it; else an explicit --before-run/--after-run list. If the arm can't be determined, the run is "unassigned" and not counted, and it is listed in the report.
> - Effective verdict for each run = the shared human_verdict rule above.
> - A run is counted only if all hold:
>   1. Its output is not empty.
>   2. It is not a workspace escape (workspace_guard error, "files outside its workspace").
>   3. It is not an error/unscored run.
>   4. It has an effective verdict of pass or fail.
> - Guard case: a case tagged "guard" (or marked with --guard-case <id>). A guard passes if the after-arm pass rate is not lower than the before-arm rate.
> - Trap case: a case tagged "trap", or listed with --trap-case <id>. The report shows before and after pass counts for trap cases, and warns if the trap already passed in the before arm (weak evidence).
>
> ### CLI surface
>     afinar filing-ready <pack> [--ref <owner/repo#N>] [--min-runs 3] [--guard-case <id> ...] [--trap-case <id> ...] [--before-run <run_id> ...] [--after-run <run_id> ...] [--json]
> - Exit 0 when filing-ready. Exit 1 when not ready. Exit 2 on bad input.
>
> ### Data
> FilingReport = {ready: bool, reasons: [str], arms: {before: {case_id: {counted, passed, failed, excluded: {empty, escaped, error}}}, after: {...}}, guard: {cases, ok}, trap: {cases, before_passed, after_passed, already_passed_before}, unassigned_runs: [...], human_verdicts_used: int}
>
> ### Ready rules (all must hold)
> 1. At least one guard case exists and guard.ok is true.
> 2. Each arm has at least min_runs (default 3) counted runs, for each trap case and each guard case.
> 3. The after-arm trap pass rate is strictly higher than the before-arm rate.

---

## 3. Facts verified on current code (main @ d8cf8e1)

Read these before writing code. Line numbers are from main and may move slightly on the Item 1 branch.

### 3.1 `src/afinar/history.py`
- `HISTORY_DIR = "evals/history"`. Rows go to `evals/history/YYYYMMDD.jsonl` (`append_eval`, line 58).
- A run row written by `append_eval` has these keys: `ts`, `kind: "run"`, `run_id`, `passed` (bool | None), `gate`, `report` (dict | None), `error` (dict | None), `config`, `tryout`, `gate_moved`. Item 1 adds an optional `human_verdict`.
- `load_history(pack_root, *, limit: int = 50)` (line 123):
  - globs every `*.jsonl` under `evals/history`;
  - skips `kind in {"deploy", "compare"}` and rows with no `run_id`;
  - passes each row through `_scrub_history_row` → `scrub.scrub_browser_payload`;
  - sorts by `_row_ts` (ISO `ts`; missing or bad `ts` sorts first as `datetime.min`). The sort is stable, so append order breaks ties within one file;
  - **`limit > 0` returns `rows[-limit:]`. `limit <= 0` already returns all rows.** The default of 50 is the trap: one pack with 3 cases × 2 arms × 3+ runs, plus retries and tryouts, goes past 50 quickly.
  - `kind: "human_verdict"` rows (Item 1) **have** a `run_id`, so today's `load_history` returns them mixed in with run rows. Item 4 must filter by kind itself (§6.2).
- `latest_eval` uses `load_history(limit=1)`. Don't change it.

### 3.2 `src/afinar/gate.py`
- `run_check` (line 104) → `_execute_check` (line 212) → `persist_eval` → `append_eval`.
- When the run fails with an `AfinarError` whose `exit_code == 2` after the run has started (escapes, timeouts, usage limits, model unavailable), it persists `passed=None`, `error=err`, `report=None`, `gate_moved=False` (lines 310–320).
- Any other `AfinarError` after start persists `passed=False`, `error=err`, `report=None`, `gate_moved=True` (lines 321–330). **That row has an error and no report. Item 4 must treat it as error/unscored, not as a fail**, even though `passed is False`.
- Item 4 **reads only**. Do not import `run_check` and do not change anything in `gate.py`.

### 3.3 Workspace escape: the real strings
- `src/afinar/errors.py:98`:
  `WORKSPACE_ESCAPE_MESSAGE = "The agent used files outside its workspace. This check cannot run."`
- `WorkspaceEscapeError(HarnessError)`, `exit_code = 2`, sets `escaped_paths` and `escaped_path_count`.
- `error_payload(exc)` (errors.py:118) returns `{"message": exc.message, "hint": ..., "escaped_paths": [...], "escaped_path_count": N}` when escaped paths exist.
- The hint text starts with `"Afinar AI did not score this run. Paths outside the workspace:\n"`.
- It is raised from `workspace_guard.raise_if_workspace_escaped` (workspace_guard.py:374–393) through `guard_harness_run`, called at `engine/task.py:435`. It propagates out of the whole run, so **an escaped run is persisted as a row with `report=None`, `passed=None`, and `error` holding the message above.** No per-case task data survives.
- `cli/gate_output.py:113` stderr text: `"Warning: the agent used files outside its workspace; run not scored.\n"`.
- Detection in Item 4 (§6.5) imports `WORKSPACE_ESCAPE_MESSAGE` from `afinar.errors` and also matches the substring `"files outside its workspace"`. That substring appears in both the error message and the stderr warning, which covers imported or hand-edited result rows such as the serge-proof ones. **Do not import from or edit `workspace_guard.py`.**

### 3.4 Report task dicts (`src/afinar/report/dicts.py:_task_to_dict`)
Each element of `row["report"]["tasks"]` has, among other keys:
- `id` (the case id; `case_pack/suites.py` maps `PackCase.id` → `TaskSpec.id`), `passed` (bool | None), `review` (bool), `status` (`"pass" | "fail" | "unsure" | "not scored"`, plus non-`"done"` progress states), `skipped`, `failures` (list[str]), `files` (list), `outputs` (list of `{path, present, kind, size, body, ...}` from `workspace_outputs.py`), `judge` (dict with `status`, e.g. `"error"`, `"skip"`).
- Tasks that never finished (`task.status != "done"` in progress dicts) carry `passed: None`.
- `report["pack_case_ids"]` lists the case ids in the run.

### 3.5 Case tags: **not modelled today**
- `case_pack/models.py:PackCase` has **no `tags` field**. `PackCase` uses Pydantic's default `extra="ignore"`, so a `tags:` key in `evals/cases.yaml` is accepted and then silently dropped by `load_case_pack`.
- Item 2 (a parallel PR) drafts cases with `tags: ["trap", "missing-input"]`. It may or may not add a `tags` field to `PackCase`.
- **Decision:** Item 4 reads tags from the raw YAML (`read_pack_text(root, CASES_REL)` + `yaml.safe_load`) and keeps the existing model unchanged, so it can't conflict with Item 2. It still calls `load_case_pack(pack_root)` first, so an invalid `cases.yaml` fails with the existing error (→ exit 2).
- Tag normalisation: `tags` may be a string or a list. Lower-case and strip each entry. Recognised tags: `"guard"` and `"trap"`. Ignore anything else.

### 3.6 CLI registration and the help golden file
- `src/afinar/cli/tree.py:register_all` registers commands in a fixed order. This is the "CLI surface contract".
- `tests/test_cli_help_golden.py` compares `scripts/capture_cli_help.py` output with `tests/golden/cli_help.json`, and `test_help_has_no_legacy_brand` asserts `len(golden) == 59` on main. Item 1 adds `verdict` commands and bumps that number. **Item 4 adds exactly one key (`filing-ready`): regenerate the golden file and set the count to Item 1's value + 1.**
- Help text must not contain "skillgate" / "skill gate" (`_LEGACY_BRAND`).
- Error-exit helper: `cli/gate_output.py:_exit_with_error(exc, *, machine)`. JSON emitter: `cli/base.py:_emit_json`.

---

## 4. Dependency on Item 1 (consume it, don't reimplement it)

Item 1 adds these to `src/afinar/history.py`:
- `append_eval(..., human_verdict=...)` (optional inline verdict on a run row)
- `append_human_verdict(pack_root, run_id, human_verdict)`, which appends a `{"kind": "human_verdict", "run_id": ..., "human_verdict": {...}}` row
- `latest_human_verdicts(pack_root)`
- the `afinar verdict set|clear|list` CLI (`cli/cmd_verdict.py`)

Item 4 rules:
1. **Call `history.latest_human_verdicts(pack_root)`.** Don't re-parse `kind: "human_verdict"` rows yourself, and don't copy or reimplement any part of `cmd_verdict.py`. Item 4 adds no verdict-writing CLI.
2. Before coding, open Item 1's `latest_human_verdicts` on the base branch and record its real return shape in the PR description. The expected shape is a mapping keyed by `(run_id, case_id_or_None)` whose values are the `human_verdict` dicts. If the real shape differs (for example a list of rows, or a `dict[str, dict[str|None, ...]]`), adapt it in **one** private function in `filing_gate.py`:
   ```python
   def _human_verdict_index(pack_root: Path) -> dict[tuple[str, str | None], dict[str, Any]]:
       """Adapter over history.latest_human_verdicts (Item 1). Single place that knows its shape."""
   ```
   Nothing else in Item 4 touches Item 1's shape.
3. Inline `human_verdict` on run rows: if Item 1's `latest_human_verdicts` already includes inline verdicts from `kind: "run"` rows, use it as is. If it only covers appended `kind: "human_verdict"` rows, the adapter fills the index from inline verdicts first (keyed by `(run_id, hv.get("case_id"))`), then lets the appended rows override. An appended row is always later than the run it annotates, so "latest wins" still holds. Note which case applied in the PR.
4. If the base branch does not have `latest_human_verdicts` (a stacking mistake), **stop and report it**. Do not add your own version.

---

## 5. Files

### New
| Path | Purpose |
|---|---|
| `src/afinar/filing_gate.py` | Pure evaluation: `evaluate_filing_readiness`, `FilingReport` and helper dataclasses. No Typer, no printing. |
| `src/afinar/cli/cmd_filing.py` | `filing_ready_cmd` Typer command: argument parsing, text/JSON output, exit code. |
| `tests/test_filing_gate.py` | Unit tests for the evaluator (the brief's list plus extras). |
| `tests/test_filing_ready_cli.py` | CLI exit codes and JSON shape. |

### Modified (minimal)
| Path | Change |
|---|---|
| `src/afinar/history.py` | Add `load_all_history(pack_root) -> list[dict[str, Any]]` that returns `load_history(pack_root, limit=0)`. Don't change `load_history`'s default, signature or behaviour. Put it directly under `load_history`. |
| `src/afinar/cli/tree.py` | Import `filing_ready_cmd`. In `register_all`, add `app.command("filing-ready")(filing_ready_cmd)` **after** Item 1's `verdict` registration (or directly after `app.command("delta")(delta_cmd)` if Item 1 registered `verdict` through a sub-app). Keep every existing line in order. |
| `tests/golden/cli_help.json` | Regenerate with `python scripts/capture_cli_help.py --out tests/golden/cli_help.json`. |
| `tests/test_cli_help_golden.py` | Change the `len(golden) == N` assertion to Item 1's N + 1. |
| `docs/filing-ready.md` (new, short) | What the command checks, the flags, the exit codes, and one example. Link it from `docs/` index/README only if an index already lists sibling commands. |

---

## 6. `src/afinar/filing_gate.py`: design

### 6.1 Public API

```python
"""Filing readiness: is there enough clean before/after evidence to file upstream?

Read-only over pack history. Never runs an agent, never writes history.
"""

from __future__ import annotations

ARMS: tuple[str, str] = ("before", "after")
RUN_BUCKET = "__run__"          # escaped/errored runs with no per-case report
ESCAPE_MARKER = "files outside its workspace"

@dataclass
class ExcludedCounts:
    empty: int = 0
    escaped: int = 0
    error: int = 0

@dataclass
class CaseArmCounts:
    counted: int = 0
    passed: int = 0
    failed: int = 0
    excluded: ExcludedCounts = field(default_factory=ExcludedCounts)

@dataclass(frozen=True)
class GuardSummary:
    cases: list[str]
    ok: bool

@dataclass(frozen=True)
class TrapSummary:
    cases: list[str]
    before_passed: int
    after_passed: int
    before_counted: int          # additive: needed to show the rate
    after_counted: int           # additive
    already_passed_before: list[str]   # trap case ids with before-arm passed > 0

@dataclass(frozen=True)
class UnassignedRun:
    run_id: str
    case_id: str | None
    ts: str | None
    reason: str                  # "no arm"

@dataclass(frozen=True)
class FilingReport:
    ready: bool
    reasons: list[str]
    arms: dict[str, dict[str, CaseArmCounts]]   # {"before": {case_id: ...}, "after": {...}}
    guard: GuardSummary
    trap: TrapSummary
    unassigned_runs: list[UnassignedRun]
    human_verdicts_used: int
    warnings: list[str]          # additive: weak-evidence notes (trap already passed before)
    min_runs: int                # additive: echo
    ref: str | None              # additive: echo

    def to_dict(self) -> dict[str, Any]: ...

def evaluate_filing_readiness(
    pack_root: str | Path,
    *,
    ref: str | None = None,
    min_runs: int = 3,
    guard_cases: Sequence[str] = (),
    trap_cases: Sequence[str] = (),
    before_runs: Sequence[str] = (),
    after_runs: Sequence[str] = (),
) -> FilingReport:
```

- The brief's signature is `(pack_root, *, ref=None, min_runs=3)`. The extra keyword-only arguments carry the CLI flags. Keep their defaults empty so the brief's call form still works.
- `to_dict()` must produce **exactly** the brief's keys (`ready`, `reasons`, `arms`, `guard{cases, ok}`, `trap{cases, before_passed, after_passed, already_passed_before}`, `unassigned_runs`, `human_verdicts_used`), plus only the additive keys marked above. `arms[arm][case_id]` is `{"counted", "passed", "failed", "excluded": {"empty", "escaped", "error"}}`. Sort case ids and list contents so the JSON is deterministic.
- Bad input raises `AfinarError(..., exit_code=2)` (`afinar.errors`). The CLI turns it into exit 2. Bad input means:
  - `pack_root` is not a skill pack (`afinar.paths.is_skill_pack` is false and there is no `SKILL.md`);
  - `min_runs < 1`;
  - one run id appears in both `before_runs` and `after_runs`;
  - a `--before-run`/`--after-run` id is not a `run_id` of any `kind: "run"` row in the history;
  - a `--guard-case`/`--trap-case` id appears neither in `evals/cases.yaml` nor in any history task id;
  - `ref` is given and does not match `^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#[0-9]+$`;
  - `evals/cases.yaml` exists but `load_case_pack` raises (re-raise as exit 2 and keep its message and hint).
- An empty history is **not** bad input. It gives `ready=False` with reasons (exit 1).

### 6.2 Loading history

```python
rows = load_all_history(pack_root)
run_rows = [r for r in rows if r.get("kind", "run") == "run"]
```
- Old rows may lack `kind`. Treat a missing kind as `"run"`.
- Drop `kind: "human_verdict"` rows here. They are consumed only through `_human_verdict_index` (§4).
- `deploy` and `compare` rows are already filtered by `load_history`.
- **Duplicate run_id rows** (rare; e.g. hand-imported): keep the latest by `ts` (the last one in the sorted list) and ignore the earlier ones.
- `tryout: true` rows are real runs and are evaluated like any other row. Note this choice in the PR (see §11, O5).

### 6.3 Expanding a run row into (run, case) units

For each run row:
- If `row["report"]` is a dict with a `tasks` list: make one unit per task dict, with `case_id = str(task.get("id"))`. Skip tasks with no `id`.
- Otherwise (no report: escape, error or cannot-run rows): make **one** unit with `case_id = None`. It can only ever land in an `excluded` bucket. Its arm counts go under the pseudo-case key `RUN_BUCKET = "__run__"`. That key can never collide with a real case id, because case ids must match `_CASE_ID_RE` (lowercase, digits, hyphens). `__run__` is never a guard or trap case and never takes part in the ready rules.

### 6.4 Arm resolution (order is from the brief; first non-null wins)

For a unit `(run_id, case_id)`:
1. `hv_case = hv_index.get((run_id, case_id))` → `hv_case.get("arm")` if it is `"before"` or `"after"`.
2. `hv_run = hv_index.get((run_id, None))` → `hv_run.get("arm")` if valid. This is a run-wide human verdict with no case_id.
3. Row field: `row.get("arm")`, else `(row.get("config") or {}).get("arm")`, if valid. This is forward-compatible with Item 3; today it is always absent.
4. Explicit lists: `run_id in before_runs` → `"before"`; `run_id in after_runs` → `"after"`.
5. Otherwise the unit is **unassigned**. Append `UnassignedRun(run_id, case_id, row.get("ts"), "no arm")`. It is not counted and not excluded; it only appears in `unassigned_runs`.

Units with `case_id is None` (no report) use only steps 2–4.

### 6.5 Exclusion classification (exactly one bucket, checked in this order)

```python
def _is_escape(row, task) -> bool:
    err = row.get("error") if isinstance(row.get("error"), dict) else {}
    if err.get("escaped_paths"):
        return True
    text = " ".join(str(err.get(k) or "") for k in ("message", "hint"))
    if WORKSPACE_ESCAPE_MESSAGE in text or ESCAPE_MARKER in text:
        return True
    if task is not None:
        for f in task.get("failures") or []:
            if ESCAPE_MARKER in str(f):
                return True
    return False
```
`WORKSPACE_ESCAPE_MESSAGE` is imported from `afinar.errors`, and `ESCAPE_MARKER = "files outside its workspace"`. Match case-sensitively. Both real strings use this exact casing.

Then, per unit:
1. **escaped**: `_is_escape(row, task)` → `excluded.escaped += 1`.
2. **error/unscored** (`excluded.error += 1`) if any of these hold:
   - `row["error"]` is a non-empty dict (any non-escape error, including the `passed=False` error rows from gate.py:321–330);
   - `task is None` (no per-case report) and the row was not escaped;
   - `task.get("skipped")` is truthy;
   - `task.get("status") == "not scored"`, or a status that is none of `pass`/`fail`/`unsure`;
   - `isinstance(task.get("judge"), dict) and task["judge"].get("status") == "error"`.
3. **empty** (`excluded.empty += 1`) when `"outputs"` is present in the task and:
   - no entry in `task["outputs"]` has `present` truthy and (`size` > 0, or a non-blank `body`); and
   - `task.get("files")` is empty.
   If the `"outputs"` key is **absent** (very old rows), don't classify the unit as empty. Unknown is not empty. This keeps old history usable.
4. **no effective verdict**: compute the effective verdict (§6.6). If it is `None`, `excluded.error += 1`. This is the brief's "unscored".
5. Otherwise the unit is **counted**: `counted += 1`, and `passed += 1` or `failed += 1`.

Rule 2 follows the brief literally: an error or unscored run is excluded even if someone recorded a human verdict for it. Document this in the PR (§11, O3).

### 6.6 Effective verdict (the shared rule, applied per unit)

```python
def _effective_verdict(task, hv_case, hv_run) -> tuple[str | None, bool]:
    """Return (verdict, from_human). verdict in {"pass","fail",None}."""
    hv = hv_case if hv_case is not None else hv_run
    v = (hv or {}).get("verdict")
    if v in ("pass", "fail"):
        return v, True
    passed = task.get("passed")
    if passed is True:
        return "pass", False
    if passed is False:
        return "fail", False
    return None, False
```
- **Precedence:** the case-specific verdict `(run_id, case_id)` wins over the run-wide one `(run_id, None)`. If the latest case-specific row was cleared (`verdict: null`), the result falls back to `"passed"`, **not** to the run-wide row. This is the literal "latest human_verdict row for each (run_id, case_id)" rule. Run-wide `hv_run` is used only when no case-specific entry exists.
- The judge's `"passed"` is read from the **task** dict, not the row, because the row-level `passed` is the suite result.
- `status == "unsure"` (`review: true`) with `passed: True` counts as `"pass"`, per the rule ("use passed"). Note it (§11, O4).
- `human_verdicts_used` counts **counted** units where `from_human` is True. Excluded units are not counted even if they have a human verdict.

### 6.7 Case roles

```python
tags = _raw_case_tags(pack_root)          # {case_id: frozenset[str]} from raw cases.yaml
guard_ids = sorted({c for c, t in tags.items() if "guard" in t} | set(guard_cases))
trap_ids  = sorted({c for c, t in tags.items() if "trap"  in t} | set(trap_cases))
```
- `_raw_case_tags`: if `is_pack_file(root, CASES_REL)` is false, return `{}`. Otherwise call `load_case_pack(root)` (validation only), then `yaml.safe_load(read_pack_text(root, CASES_REL))`, iterate `raw["cases"]`, and read `item.get("id")` and `item.get("tags")`. Use `CASES_REL` from wherever `case_pack/store.py` imports it. Don't hard-code `"evals/cases.yaml"`.
- One case may be both guard and trap. It is evaluated under both roles and counted once in `arms`.

### 6.8 Ready rules and reasons (deterministic order)

Compute every rule (don't stop at the first failure), and add reasons in this order. Use these exact strings, because the tests assert them:

1. **Guard.**
   - If `guard_ids` is empty: reason `"no guard case: tag a case \"guard\" or pass --guard-case <id>"`, and `guard.ok = False`.
   - For each guard id `g`, take `b = arms["before"][g]` and `a = arms["after"][g]`. If `b.counted == 0` or `a.counted == 0`, that guard is not ok (rate undefined). Reason: `f"guard {g}: no counted runs in the {arm} arm"`. Otherwise it is ok iff `a.passed * b.counted >= b.passed * a.counted`. Use integer cross-multiplication, never floats. If not ok: `f"guard {g}: after pass rate {a.passed}/{a.counted} is lower than before {b.passed}/{b.counted}"`.
   - `guard.ok = bool(guard_ids) and all(per-guard ok)`.
2. **min_runs.** For each id in `sorted(set(guard_ids) | set(trap_ids))` and each arm in `("before", "after")`: if `counted < min_runs`, reason `f"{role} {cid}: {counted} counted run(s) in the {arm} arm, need {min_runs}"`. `role` is `"guard"`, `"trap"` or `"guard/trap"`.
3. **Trap.**
   - If `trap_ids` is empty: reason `"no trap case: tag a case \"trap\" or pass --trap-case <id>"`.
   - Otherwise pool across the trap cases: `before_passed`, `before_counted`, `after_passed`, `after_counted`. If either counted total is 0, reason `"trap: no counted runs in one arm"`. Otherwise require `after_passed * before_counted > before_passed * after_counted`, strictly. If that fails, reason `f"trap: after pass rate {after_passed}/{after_counted} is not higher than before {before_passed}/{before_counted}"`.
   - `already_passed_before = sorted(c for c in trap_ids if arms["before"][c].passed > 0)`. For each one, add a **warning** (not a reason): `f"trap {c} already passed {p}/{n} in the before arm (weak evidence)"`. Warnings never change `ready`.

`ready = not reasons`.

Make sure every guard and trap id has an entry in both `arms["before"]` and `arms["after"]`, a zero `CaseArmCounts` if needed, so the JSON shape is stable.

### 6.9 Purity
- No network, no model calls, no subprocesses, no writes.
- Use `afinar.history.load_all_history`, `afinar.history.latest_human_verdicts`, `afinar.case_pack.store.load_case_pack`, `afinar.pack_io.is_pack_file` / `read_pack_text`, `afinar.paths.is_skill_pack`, and `afinar.errors.AfinarError` / `WORKSPACE_ESCAPE_MESSAGE`.
- No imports from `gate`, `engine`, `workspace_guard`, `judge*`, `optimizer`.

---

## 7. `src/afinar/cli/cmd_filing.py`

```python
"""CLI: afinar filing-ready — is the before/after evidence good enough to file upstream?"""

def filing_ready_cmd(
    pack: Path = typer.Argument(..., help="Skill pack with evals/history"),
    ref: str | None = typer.Option(None, "--ref", help="Upstream target, owner/repo#N (echoed in the report)"),
    min_runs: int = typer.Option(3, "--min-runs", help="Counted runs needed per arm for each guard and trap case"),
    guard_case: list[str] | None = typer.Option(None, "--guard-case", help="Treat this case id as a guard (repeatable)"),
    trap_case: list[str] | None = typer.Option(None, "--trap-case", help="Treat this case id as a trap (repeatable)"),
    before_run: list[str] | None = typer.Option(None, "--before-run", help="Run id tested the old skill (repeatable)"),
    after_run: list[str] | None = typer.Option(None, "--after-run", help="Run id tested the new skill (repeatable)"),
    json_out: bool = typer.Option(False, "--json", help="Machine JSON"),
) -> None:
    """Exit 0 when filing-ready, 1 when not ready, 2 on bad input. Read-only."""
```

- Resolve `pack` with `resolve_user_path(pack, project_root())`, the same as `cmd_delta.py`.
- Wrap the call in `try/except AfinarError as exc: _exit_with_error(exc, machine=json_out)`.
- `--json`: `base._emit_json(report.to_dict())`, then `raise typer.Exit(0 if report.ready else 1)`.
- Text output (`base.console.print(..., markup=False)`), for example:
  ```
  Filing ready: no
  Reasons:
    - guard checkout-happy: 2 counted run(s) in the after arm, need 3
  Warnings:
    - trap missing-quote already passed 1/3 in the before arm (weak evidence)
  case                arm     counted  pass  fail  empty  escaped  error
  checkout-happy      before  3        3     0     0      1        0
  checkout-happy      after   2        2     0     0      0        1
  ...
  Unassigned runs: 4 (pass --before-run/--after-run or set the arm with `afinar verdict set --arm`)
  Human verdicts used: 2
  ```
  Print only the sections that apply. `__run__` rows are printed only when they have non-zero excluded counts.
- No `--key-env`, no harness options. The command never touches a model.
- Help text must not contain the legacy brand.

---

## 8. `src/afinar/history.py` addition (only this)

```python
def load_all_history(pack_root: str | Path) -> list[dict[str, Any]]:
    """Every eval row (newest-last). Same filtering and scrubbing as ``load_history``."""
    return load_history(pack_root, limit=0)
```
Before relying on the scrubbed rows, check that `scrub_browser_payload` keeps `error.message`, `error.escaped_paths`, `report.tasks[*].outputs/files/passed/status/judge.status/failures`, `arm`, and `human_verdict`. It is documented as only scrubbing provider/model names. If it strips any of those, **stop and report it**. Don't add an unscrubbed loader without approval.

---

## 9. Tests

Shared fixture (in `tests/test_filing_gate.py`, reused by the CLI tests through a small local helper or `conftest`-free copy):

```python
def _pack(tmp_path, cases):  # cases: list[dict(id, tags?)]
    root = tmp_path / "demo"
    (root / "evals" / "history").mkdir(parents=True)
    (root / "SKILL.md").write_text("---\nname: demo\ndescription: Demo skill.\n---\n# Demo\n")
    (root / "evals" / "cases.yaml").write_text(yaml.safe_dump({
        "schema": 1, "skill": "demo",
        "cases": [{"id": c["id"], "status": "draft", "prompt": "p", **({"tags": c["tags"]} if "tags" in c else {})} for c in cases],
    }))
    return root

def _task(case_id, *, passed=True, status=None, outputs=True, files=(), judge=None, failures=()):
    return {"id": case_id, "passed": passed,
            "status": status or ("pass" if passed else "fail" if passed is False else "not scored"),
            "skipped": False, "failures": list(failures), "files": list(files),
            "outputs": [{"path": "output/a.md", "present": True, "kind": "text", "size": 5, "body": "hello"}] if outputs else [],
            "judge": judge or {"status": "ok"}}

def _run(run_id, tasks, *, ts, arm=None, error=None, passed=True, hv=None):
    row = {"ts": ts, "kind": "run", "run_id": run_id, "passed": passed,
           "report": None if error else {"tasks": tasks}, "error": error}
    if arm: row["arm"] = arm
    if hv: row["human_verdict"] = hv
    return row

def _write(root, rows, name="20261201.jsonl"):
    with (root / "evals" / "history" / name).open("a") as fh:
        for r in rows: fh.write(json.dumps(r) + "\n")
```
Write appended human verdict rows with **Item 1's `history.append_human_verdict`**, not hand-built JSON, so the test exercises the real Item 1 path. The one exception is the "latest wins" test, which needs to control `ts`; it may write rows by hand in the exact Item 1 shape `{"kind": "human_verdict", "run_id": ..., "human_verdict": {...}, "ts": ...}`.

Use fixed ISO timestamps like `2026-12-01T10:00:0Xxx+00:00` so the ordering is deterministic.

### 9.1 Brief-mandated tests (names are exact)

`tests/test_filing_gate.py`:
1. **`test_filing_ready_ok_with_guard_and_3_per_arm`**: cases `g` (tags guard) and `t` (tags trap). Before arm: 3 runs, `g` pass ×3, `t` fail ×3. After arm: 3 runs, `g` pass ×3, `t` pass ×3. Arms come from row `arm`. Expect `ready is True`, `reasons == []`, `guard.ok is True`, `trap.before_passed == 0`, `trap.after_passed == 3`, and `arms["after"]["t"].counted == 3`.
2. **`test_filing_not_ready_without_guard`**: same as 1 but no case is tagged guard and no `guard_cases` are passed. Expect `ready is False`, `guard.cases == []`, `guard.ok is False`, and the `"no guard case: ..."` reason present.
3. **`test_filing_not_ready_two_counted_runs_in_after_arm`**: like 1, but only 2 after runs. Expect not ready, with reasons containing `"guard g: 2 counted run(s) in the after arm, need 3"` and `"trap t: 2 counted run(s) in the after arm, need 3"`.
4. **`test_filing_excludes_empty_escaped_error_runs`**: on top of a ready dataset, add after-arm rows:
   - one with task `t` with `outputs=[]` and `files=[]` → `empty`;
   - one row with `report=None`, `passed=None`, and `error={"message": WORKSPACE_ESCAPE_MESSAGE, "hint": "...", "escaped_paths": ["/etc/x"], "escaped_path_count": 1}`, `arm="after"` → `arms["after"]["__run__"].excluded.escaped == 1`;
   - one with `error={"message": "The agent timed out. This check cannot run."}`, `report=None` → `__run__` `error == 1`;
   - one with task `t` `judge={"status": "error"}` → `arms["after"]["t"].excluded.error == 1`;
   - one with task `t` `passed=None`, `status="not scored"` → error;
   - one with `report=None`, `passed=False`, `error={"message": "boom"}` (the gate.py:321 shape) → error, **not** failed.
   
   Assert the counted/passed/failed numbers are unchanged from the base dataset and `ready` is still True. Also assert a task whose `failures` contains `"The agent used files outside its workspace."` (with a report) goes to `escaped`.
5. **`test_filing_human_verdict_overrides_judge`**: after-arm `t` task `passed=False`. Item 1's `append_human_verdict(root, run_id, {"verdict": "pass", "case_id": "t", "arm": "after", "at": ...})`. Expect it counted as passed, `human_verdicts_used >= 1`, and the stored row's `report.tasks[0].passed` still `False` (re-read the raw JSONL; nothing was rewritten).
6. **`test_filing_latest_human_verdict_wins`**: one run, two appended human verdict rows for `(run_id, "t")`: an earlier `"fail"`, then a later `"pass"`. Expect it counted as pass. Add a third, later row with `verdict: null` → it falls back to the judge's `passed` (assert both states, rebuilding the pack between them or using two packs).
7. **`test_filing_trap_already_passed_before_warns`**: before arm `t` passes 1/3, after 3/3. Expect `trap.already_passed_before == ["t"]`, a warning string with `"already passed 1/3 in the before arm (weak evidence)"`, and `ready is True` (a warning does not block).
8. **`test_filing_unassigned_runs_listed`**: add 2 rows with no `arm`, no human verdict and no CLI list. Expect `len(unassigned_runs) == 2` (per task unit), `reason == "no arm"`, and neither is counted anywhere in `arms`.

`tests/test_filing_ready_cli.py`:

9. **`test_cli_exit_codes`** (`typer.testing.CliRunner` on `afinar.cli.app` after `register_all`, the same way existing CLI tests do it):
   - ready dataset → exit 0;
   - not-ready dataset (no guard) → exit 1;
   - nonexistent pack path → exit 2;
   - `--min-runs 0` → exit 2;
   - same id in `--before-run` and `--after-run` → exit 2;
   - unknown `--before-run abc` → exit 2;
   - bad `--ref nope` → exit 2.
   
   Check the `--json` output parses and has the brief's top-level keys.

### 9.2 Extra tests (required)
10. `test_filing_old_rows_without_human_verdict_use_passed`: rows with no `human_verdict` key and no `kind` key are treated as runs and use `passed`.
11. `test_filing_arm_precedence`: human_verdict.arm `"after"` beats row `arm: "before"`, which beats `--before-run` / `--after-run`.
12. `test_filing_guard_regression_not_ready`: guard 3/3 before, 2/3 after → reason `"guard g: after pass rate 2/3 is lower than before 3/3"`.
13. `test_filing_trap_rate_must_strictly_increase`: 2/3 → 2/3 is not ready (equal rates).
14. `test_filing_cli_guard_and_trap_flags_without_tags`: no tags in `cases.yaml`, and `guard_cases=["g"]`, `trap_cases=["t"]` give the same result as test 1.
15. `test_filing_loads_beyond_50_rows`: 60 rows, with all the before-arm evidence in the oldest 15. Still ready. This guards against `load_history`'s default limit.
16. `test_load_all_history_returns_everything` (in the existing history tests file or the new file): 60 rows → `len(load_all_history(root)) == 60` (counting run rows; note that Item 1's human_verdict rows also have `run_id`).
17. `test_filing_report_json_shape`: `to_dict()` keys equal the brief's set ∪ `{"warnings", "min_runs", "ref"}`, and `trap` keys ⊇ the brief's set.
18. `test_filing_is_read_only`: hash every file under `evals/` before and after `evaluate_filing_readiness` and the CLI → identical.

### 9.3 Existing tests that must stay green
- The full `pytest -q`, especially `tests/test_cli_help_golden.py` after regeneration, the gate/check tests, the history tests, and Item 1's verdict tests.

---

## 10. DO NOT TOUCH

- `src/afinar/gate.py`: scoring logic, `run_check`, `persist_eval` and exit codes. **Read-only reference.**
- `src/afinar/engine/` (`run.py`, `task.py`, `verdict.py` and the rest).
- `src/afinar/workspace_guard.py` and `workspace_guard_transcript.py`: escape detection. Item 4 only *recognises* the persisted message, via `afinar.errors`.
- `src/afinar/errors.py`: don't change `WORKSPACE_ESCAPE_MESSAGE` or `WorkspaceEscapeError`.
- The judge: `judge.py`, `judge_providers/` (including `jev.py`), `judge_*`, `span_facts/`, `wording_facts.py`.
- Item 1's code: `history.append_eval` / `append_human_verdict` / `latest_human_verdicts` behaviour, and `cli/cmd_verdict.py`. Consume them; don't edit them. If they have a bug, report it in the PR; don't fix it here.
- `history.load_history` signature, default `limit=50`, and filtering. Only add `load_all_history`.
- `case_pack/models.py:PackCase` (no `tags` field; that belongs to Item 2), `case_pack/store.py` writing paths, and any pack's `cases.yaml`.
- The optimizer package. **Don't add the filing gate to the optimizer loop.**
- `afinar check` / `afinar run` behaviour, output and exit codes.
- The MCP server tools (no new MCP tool in this item).

---

## 11. Opus verification notes (for the builder and Grok)

**V1: Stack check.** Run `git log --oneline cursor/choe68-item1-judge-verdict-3b97 -5` and confirm that `history.latest_human_verdicts` and `append_human_verdict` exist on the base. Write the real return shape of `latest_human_verdicts` into the PR description (§4).

**V2: The limit trap.** `load_history` defaults to `limit=50` and slices `rows[-limit:]`. Grep `filing_gate.py` and make sure it never calls `load_history(` without `limit=0`. It should use only `load_all_history`. Test 15 locks this in.

**V3: The human_verdict rows leak into `load_history`.** They carry `run_id`, so `load_history` returns them. `filing_gate` must filter to `kind in (None, "run")`. Test 5/6 would double-count or crash if it didn't. Check the same filter isn't missing elsewhere in Item 4 code.

**V4: Escape strings are the real ones.** The detection must reference `afinar.errors.WORKSPACE_ESCAPE_MESSAGE` (`"The agent used files outside its workspace. This check cannot run."`) and the substring `"files outside its workspace"`. Those are the only two strings in the repo (`errors.py:98`, `cli/gate_output.py:113`). Also `escaped_paths` from `error_payload`. Don't invent other spellings.

**V5: Error rows with `passed=False`.** gate.py:321–330 persists `passed=False` with an error and no report for non-exit-2 errors. Those must go to `excluded.error`, never to `failed`. Test 4 covers it.

**V6: Integer rate comparison.** Grep for `/` division in rule code. Guard and trap comparisons must cross-multiply integers (`a.passed * b.counted >= b.passed * a.counted`). Floats are not allowed.

**V7: Tags read from raw YAML.** `PackCase` drops `tags` (Pydantic `extra="ignore"`). Confirm `_raw_case_tags` reads the raw YAML and that `PackCase` is unchanged. Known risk, outside this item: `save_case_pack` → `_dump_pack` will drop `tags:` the next time anything rewrites `cases.yaml` through the model (for example `afinar case add`). Report this in the PR as a follow-up for Item 2 (add `tags: list[str]` to `PackCase`). Don't fix it here.

**V8: Help golden.** After registering, regenerate `tests/golden/cli_help.json` with `scripts/capture_cli_help.py`. The diff should add exactly one key, `"filing-ready"`, and the count assertion goes up by exactly 1 from Item 1's value. No other help text may change.

**V9: Read-only.** `filing_gate.py` and `cmd_filing.py` must not call `append_*`, `write_pack_text`, `open(..., "w"/"a")`, or the run lock. Test 18 checks this.

**V10: No check/run drift.** `git diff cursor/choe68-item1-judge-verdict-3b97 -- src/afinar/gate.py src/afinar/engine src/afinar/workspace_guard.py src/afinar/judge* src/afinar/span_facts src/afinar/wording_facts.py src/afinar/case_pack` must be empty.

### Decisions to state in the PR (so a reviewer can push back)
- **O1:** The `--ref` value is validated and echoed only. It does not filter history (no row carries a ref yet; Item 3 may add run tags later).
- **O2:** Escaped and errored runs without a report can't be tied to a case, so they are counted under `arms[arm]["__run__"]` and are left out of the ready rules.
- **O3:** Error/unscored/skipped tasks stay excluded even if a human verdict exists. This follows the brief literally ("counted only if all hold"). A human verdict rescues judge *verdicts*, not judge *errors*.
- **O4:** `status: "unsure"` (review) with `passed: True` counts as pass, per "use passed".
- **O5:** `tryout` rows are counted like other runs.
- **O6:** A cleared case-specific human verdict (`verdict: null`) falls back to the judge's `passed`, not to a run-wide human verdict (literal latest-per-(run_id, case_id)).
- **O7:** Rows with no `outputs` key (very old) are not treated as empty.

---

## 12. Acceptance criteria

1. `afinar filing-ready <pack>` exists and returns exit 0 (ready), 1 (not ready) or 2 (bad input) exactly as in §6.1 / §7.
2. It works on old history rows with no `human_verdict` and no `kind` key (test 10).
3. Effective verdicts follow the quoted shared rule, and the latest human verdict per (run_id, case_id) wins (tests 5, 6). The stored `"passed"` is never changed.
4. Empty, escaped and error/unscored runs are excluded and counted in their buckets (test 4).
5. The ready rules match §6.8, with the exact reason strings.
6. History beyond 50 rows is considered (test 15).
7. `afinar check` / `afinar run` behaviour and exit codes are unchanged. The full suite passes, and the CLI help golden changes by exactly one command.
8. Lint is clean: `ruff check`, `ruff format --check`, `mypy src shim/skillgate-ai/src`.

---

## 13. Build and verify commands (run locally; push only when green)

```bash
git fetch origin
git checkout cursor/choe68-item1-judge-verdict-3b97
git checkout -b cursor/choe68-item4-filing-ready-3b97
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pre-commit install

# after implementing
python scripts/capture_cli_help.py --out tests/golden/cli_help.json
pytest -q tests/test_filing_gate.py tests/test_filing_ready_cli.py tests/test_cli_help_golden.py
pytest -q
pytest -q -m "not integration" --cov
ruff check && ruff format --check && mypy src shim/skillgate-ai/src

# smoke (no model needed)
afinar filing-ready skills/pdf ; echo "exit=$?"         # expect 1 (no guard/trap evidence), not a crash
afinar filing-ready skills/pdf --json | python -m json.tool >/dev/null
afinar filing-ready skills/pdf --min-runs 0 ; echo "exit=$?"   # expect 2
afinar check skills/pdf-sabotaged --expect-fail          # behaviour unchanged (if a key/harness is configured)
```

---

## 14. PR

- **Title:** `feat(cli): afinar filing-ready gate (CHOE-68 item 4)`
- **Base:** `cursor/choe68-item1-judge-verdict-3b97`
- **Head:** `cursor/choe68-item4-filing-ready-3b97`
- **Body** must include: a summary; the real `latest_human_verdicts` shape (V1); decisions O1–O7; the V7 tags follow-up; test list and results; and the line **"Stacked on Item 1. do NOT merge the PR. Waiting for Vignesh's okay."**
- **do NOT merge the PR.** Don't enable auto-merge, and don't merge or rebase Item 1 into main.
