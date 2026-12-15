# CHOE-74 — Default no-skill baseline + per-arm time / cost / tokens

Status: implementation spec (no code in this PR's spec commit). Target branch: off `main` @ `aebfc2d`.
Brief: `/Users/vigneshmurali/oss/specs/choe74/brief.md`. Reference: Caliper `e6195fd` (`/Users/vigneshmurali/oss/caliper`).

> **Implementer rules (read first)**
> - Do exactly what this spec says. If the code disagrees with the spec, stop and add a row to §13 instead of improvising.
> - `tests/test_audit_ratchets.py` is **at its caps today**: `except Exception` = **15/15** lines, `dict[str, Any]` = **500/500** lines, every module ≤ **600** lines. Add **zero** `except Exception` and **zero** `dict[str, Any]` lines. Never raise a cap. Use `TypedDict`, `Mapping[str, object]`, `dict[str, object]` and narrow `except (A, B)` tuples.
> - mypy is pinned at **v2.4.1** (`.pre-commit-config.yaml` `mirrors-mypy rev: v2.4.1`; CI runs `mypy src shim/skillgate-ai/src`). Code must pass it unchanged.
> - **Open the PR. Do not merge it.**

---

## 1. Summary

Today Afinar only measures "does the skill beat no skill?" when the user asks for it: `afinar check --baseline`, `afinar check --baseline-skill`, `afinar delta`, `afinar try`, or the MCP `baseline_compare` / `version_compare` tools. Each of those runs the no-skill (control) arm live every time, and none of them reports time or money per arm. CHOE-74 makes a **no-skill control arm part of every pack `afinar check` / `afinar run` by default**. The control result is **cached on disk**, keyed by everything that can change the control's outcome: harness, resolved model and run parameters, judge, Afinar version, the pinned case set, and the bytes of fixtures and goldens. The SKILL.md text is not in the key, because the skill is never staged in the control arm. The control is reused until one of those inputs changes. `--no-baseline` turns it off and `--refresh-baseline` forces a rerun.

The control arm is **comparison only**. It never changes the skill gate's pass/fail or exit code. It never moves the deploy gate, and it is never counted by filing readiness. When the skill scores below no-skill, the default path prints a **WARNING** (CLI, JSON, history row) and keeps the exit code from the existing gate. This is the owner decision. The legacy paths that already exit 1 on regression (`afinar delta`, `afinar check --baseline`/`--baseline-skill`, `afinar try`) are **left unchanged** and are flagged for the owner (§3, §14).

Every arm (no-skill, baseline skill, current skill) also reports **wall time, USD cost, and input/output tokens per run**, with skill−control deltas in the CLI table, JSON, and history. Prices come only from the existing `afinar.usage` table (`_MODEL_USD_PER_MILLION` in `src/afinar/usage/model.py`, applied by `estimate_usage_cost_usd` / `combine_task_usage` in `src/afinar/usage/cost.py`). Unknown values show `n/a`, never `$0`. A cached control keeps its original metrics and is labelled as costing $0 this run. This matches Caliper's ablate + compare on score, tokens, and wall time, where the control is paid for once and reused (Caliper ADR 0015, ADR 0006), and adds USD cost, which Caliper deliberately omits.

---

## 2. Current behavior (verified on `main` @ `aebfc2d`)

### 2.1 CLI registration
- `src/afinar/cli/tree.py:56-59` registers `app.command("check")(check_pack)`, `("delta")(delta_cmd)`, `("try")(try_cmd)`, `("run")(run_suite)`.
- **There is no `afinar gate` command.** "Default gate" in the brief means `afinar check <pack>` (and `afinar run <pack>`), both of which go through `afinar.cli.cmd_gate._run_gate`.

### 2.2 `afinar check` (`src/afinar/cli/cmd_gate.py`)
- `check_pack(...)` (L177-250) has the flags `--baseline` (bool, L213), `--baseline-skill PATH` (L218, "Implies --baseline"), and `--skill PATH` (L223, the skill arm folder with `--baseline`). It calls `_run_gate(..., baseline=baseline or baseline_skill is not None, ...)`.
- `run_suite(...)` (L253-292) is `afinar run`. It has no baseline flags and calls `_run_gate` with `baseline=False`.
- `_run_gate(...)` (L103-174):
  - If `baseline or baseline_skill is not None`, it calls `_run_baseline_gate(...)`, which **always raises `typer.Exit`**, so the normal path never runs.
  - Otherwise: `--case` → `_tryout_checks` → `run_check(..., checks=..., tryout=True)`. The run is wrapped in `except subprocess.TimeoutExpired` → `timeout_harness_error` → `_exit_with_error`, and `except PathTraversalError` → exit 2. It ends with `_finish_gate(result, machine=..., summary=..., verbose=...)`.
- `_run_baseline_gate(...)` (L40-100) calls `afinar.baseline.run_baseline_comparison(...)` and prints `format_baseline_table(comp)`. With `--json` it emits `comp.to_dict()` plus `"report": merge_baseline_into_report({}, comp)`. It then does **`raise typer.Exit(comp.exit_code)`** (L100). The skill arm's own gate pass/fail is **not** used for the exit code.

### 2.3 `_finish_gate` (`src/afinar/cli/gate_output.py:92-140`)
- Human (`summary == "cli"`): `_present_check` → `format_cli(report)`, then `raise typer.Exit(result.exit_code)`.
- `--json` / `--summary json`: `base._emit_json(scrub_browser_payload(report_to_dict(report)))`. On error it emits `{"error", "hint", "exit_code", [auth_diagnostics], [escaped_paths, escaped_path_count]}` and writes the workspace-escape warning to **stderr** (L112-114).
- `--summary github`: prints `format_github(report)` and appends it to `$GITHUB_STEP_SUMMARY`.
- The exit code is always `result.exit_code` from `run_check`.

### 2.4 `run_check` / `_execute_check` (`src/afinar/gate.py`)
- `run_check(target, *, skill, harness, sandbox, demo, live, expect_fail, model, timeout, temperature, reasoning_effort, on_progress, control, run_id, source, root, checks, tryout, no_judge, eval_config_extra)` (L104-209) takes `project_run_lock(project)` for each call and then calls `_execute_check`.
- `_execute_check` (L212-378):
  - It resolves `run_cfg` (`resolve_eval_config` → `stamp_resolved` → `with_judge(run_cfg, judge_stamp(outcome_judge))`).
  - It builds `run_config = run_cfg.to_dict()` and then `run_config.update(eval_config_extra)` (L262-264). **`eval_config_extra` reaches `run_eval` only.** After the run, `report.config = run_cfg.to_dict()` (L285) **overwrites** it, so `skill_arm` / `baseline_arm` are **never persisted** in the report or history.
  - It persists through `persist_eval(pack_root=..., run_id=rid, passed=report.passed, report=payload, config=run_cfg, tryout=tryout)` (L289-296) with **no `gate_moved`**. `afinar.deploy_gate.infer_gate_moved` therefore returns `True` for non-tryout runs.
  - Errors: `except (AfinarError, subprocess.TimeoutExpired)` maps timeouts with `timeout_harness_error`, which returns `agent_timeout_error` (exit 2, message `AGENT_TIMEOUT_MESSAGE = "The agent timed out. This check cannot run."`, `src/afinar/errors.py:131-139`). The run is persisted with `gate_moved=False` (exit 2) or `True` (other), and a `CheckResult(report=None, exit_code=exc.exit_code, error=err)` is returned.
  - Exit: `0 if report.passed else 1`; `expect_fail` inverts it; judge errors or skips on live harness → 2 (L359-371).
- A per-task timeout surfaces in `src/afinar/engine/task.py:429-433` (`_harness_result_or_skip`): `subprocess.TimeoutExpired` → `raise timeout_harness_error(...)`. **Any task timeout aborts the whole arm with exit 2.**
- `run_check` does **not** measure wall time. The only wall-time measurement on main is `afinar.compare.models._run_arm` (`time.monotonic()`, `duration_sec`, L102-116).

### 2.5 `afinar.baseline` (`src/afinar/baseline.py`)
- `build_arms(...)` returns `[none, (baseline), skill]`. `BaselineArm(id, label, skill_path, skill_arm)`.
- `run_baseline_comparison(pack, *, baseline_skill, skill_version, harness, sandbox, model, timeout, no_judge, source, skill_label, baseline_label, case_id)` (L114-210):
  - It runs each arm sequentially through `run_check(..., eval_config_extra={"skill_arm": arm.skill_arm, "baseline_arm": arm.id})`. The **no-skill arm runs first**.
  - If any arm returns `exit_code == 2`, it returns a `BaselineComparison(exit_code=2, message=error message + hint)` right away. Timeouts therefore give exit 2.
  - Otherwise it calls `regression, activation_pct = _analyze(rows, arms)` and sets **`exit_code = 1 if regression or activation_pct <= 0.0 else 0`** (L194).
  - Message: `"Regression: the skill arm is worse than no skill or the baseline skill on a case."` or `"0% activation: the skill never changed outcomes versus no skill."`.
- `_analyze(rows, arms)` (L213-234): `regression = True` if, on **any case**, skill failed while none (or baseline) passed. `activation = improved / trigger_rows * 100`.
- `BaselineComparison.to_dict()` keys: `pack, arms[{id,label,skill_path}], cases[{id,passed{arm_id: bool|None}}], exit_code, regression, activation_pct, message, summary_table`.
- `format_baseline_table(comp)` prints a markdown-ish table with `case | <arm labels> | delta (skill − none)` plus an `Activation: N%` line.
- `merge_baseline_into_report(report_dict, comp)` sets `out["baseline"] = comp.to_dict()`.
- `load_recorded_baseline(path)` reads a JSON file written in that shape.
- **No time, tokens, or cost appear anywhere in `baseline.py`.**

### 2.6 `afinar delta` (`src/afinar/cli/cmd_delta.py`)
- `delta_cmd(baseline_skill, pack, --skill, --harness, --sandbox, --summary, --json, --model, --timeout, --no-judge, --key-env)` calls `run_baseline_comparison(... skill_label="skill (new)", baseline_label="skill (baseline)")` and then `_finish_baseline(comp, machine, summary)`.
- `_finish_baseline` (L16-36) prints the table or JSON and then **`raise typer.Exit(comp.exit_code)`**. Its docstring says: "exit 1 on regression or 0% activation."

### 2.7 `afinar try` (`src/afinar/cli/cmd_try.py`)
- `try_cmd(skill_dir, --harness, --sandbox, --json, --model, --timeout, --no-judge, --key-env, --write-cases)` drafts three cases from SKILL.md (`_draft_cases_from_skill`). If the folder is not a full pack it does a dry run (exit 0). Otherwise it runs `run_baseline_comparison(skill_path, ...)` (none + skill, both live, every time) and **`raise typer.Exit(comp.exit_code)`**, so it **exits 1 on regression or 0% activation**.

### 2.8 MCP
- `src/afinar/mcp/tools.py:494-533`: `baseline_compare` and `version_compare` call `run_baseline_comparison(..., source="mcp")` and return `{"ok": comp.exit_code != 2, "exit_code": comp.exit_code, "baseline": comp.to_dict()}`.
- MCP `check_start` → `afinar.run_worker` (L50) → `run_check(...)` does **not** run a baseline.

### 2.9 Local UI
- `src/afinar/run_registry.py:335` → `run_check(...)` does not run a baseline.
- `src/afinar/api_payloads.py:324,363`: `history_payload` / `workspace_history` return `"baseline": None`.
- `src/afinar/api_shims.py:~50` `POST /api/evals/baseline` is a stub that echoes `run_id`.
- `web/src/components/dashboard/gate-page.tsx:824-905` and `checks-results-table.tsx` / `check-list.tsx` (`vs_baseline`) render a **pinned-run / last-deploy baseline** (`BaselineRef` in `web/src/lib/types.ts:537,572`). This is not a with-vs-without-skill comparison. **The web UI does not render the no-skill comparison today.**

### 2.10 History (`src/afinar/history.py`)
- Pack-local, append-only JSONL at `evals/history/YYYYMMDD.jsonl` (`HISTORY_DIR = "evals/history"`). `.gitignore` covers `**/evals/history/*.jsonl`.
- `append_eval(pack_root, *, run_id, passed, report, error, config, tryout, gate_moved, human_verdict)` writes `{"ts","kind":"run","run_id","passed","gate","report","error","config","tryout","gate_moved",["human_verdict"]}`.
- `load_history(pack_root, *, limit=50)` **skips kinds `{"deploy","compare","human_verdict"}`**, then scrubs rows with `scrub_browser_payload` and sorts them by `ts`. `load_all_history` = `limit=0`.
- `latest_human_verdicts` uses `skip_kinds = {"deploy","compare",HUMAN_VERDICT_KIND}`.
- `append_compare` / `load_compares` handle `kind == "compare"` rows.

### 2.11 Deploy gate and filing readiness
- `src/afinar/deploy_gate.py`: `row_gate_moved(row)` uses the explicit `gate_moved` bool, else `infer_gate_moved`. `pack_gate_decision` uses `newest_gate_moving_row(load_history(pack, limit=0))`.
- `src/afinar/filing_gate.py`: `evaluate_filing_readiness(...)` reads `load_all_history`. Each task is assigned to an arm (`before`/`after`) by `_resolve_arm(...)`, which uses human verdict `arm`, else `row["arm"]`, else `row["config"]["arm"]`, else `--before-run`/`--after-run` ids. Otherwise the task goes to `unassigned_runs` with reason `"no arm"`.

### 2.12 Usage, cost and pricing (`src/afinar/usage/`)
- `src/afinar/usage/model.py`:
  - `Usage(tokens_in, tokens_out, tokens_total, cost_usd)` (frozen dataclass; `.known`, `.to_dict()`).
  - `_MODEL_USD_PER_MILLION: dict[str, tuple[float, float]]` (the only price table).
  - `SUBSCRIPTION_COST_LABEL = "subscription (not metered)"`.
- `src/afinar/usage/cost.py`:
  - `estimate_usage_cost_usd(model, usage) -> float | None` returns `None` for an unknown model, for zero tokens with no total, or when `usage` is None.
  - `combine_task_usage(agent, judged, *, agent_model, judge_model, agent_subscription)` merges harness + judge usage. It emits `agent_cost_usd`, `judge_cost_usd`, `agent_cost_label` (subscription), and `cost_unknown: True` when tokens were seen but the cost is unknown.
- `src/afinar/engine/models.py` `SuiteReport.usage_totals` (property) sums task `usage`: `tokens_in, tokens_out, tokens_total, cost_usd, agent_cost_usd, judge_cost_usd`, `agent_cost_label` (when there is exactly one), and `cost_unknown`.
- `src/afinar/report/dicts.py:61` `report_to_dict(...)["usage"] = report.usage_totals`.
- `src/afinar/report/formatting.py:88-98` `_cost_line` prints `cost   $X.XX` or the subscription label.
- `src/afinar/compare/models.py` (`afinar compare models`):
  - `_live_arm_row` → `usage = _usage_for_task_ids(report, ids)`; `duration_sec` comes from `_run_arm`.
  - The **USD spend cap** is `max_spend_usd` (default `DEFAULT_MAX_SPEND_USD = 5.0`, `src/afinar/compare/core.py:16`), enforced in `_run_models_compare`.
  - **This is the only USD cost cap in the product.** `afinar check` has no USD cap. Per-case **token** budgets exist (`src/afinar/metrics.py`, `CaseBudgets.tokens_total`, `budget_gate_reason`).

### 2.13 Fingerprints available for a cache key
- `afinar.case_pack.suites.pack_fingerprint(pack: CasePack) -> str` (16 hex). It covers pinned cases' `id, prompt, should_trigger, input, golden` (the spec, not the file bytes), effective `budgets`, case `judge`, `tool_checks`, `output_optional/contains`, pack-level `judge` and `tool_checks`. **It does not hash fixture or golden file bytes.**
- `afinar.case_pack.store.load_case_pack(skill_path) -> CasePack | None`.
- `afinar.eval_config.config_fingerprint(run)` covers harness, model, timeout, temperature, and effective reasoning_effort. **It does not cover the judge.**
- `afinar.judge.judge_stamp(judge)` → `{provider, backend, display_name, model?, chosen}`. It lives in `report.config["judge"]`.
- `afinar.__version__ = "0.8.1"` (`src/afinar/__init__.py:3`).

---

## 3. Skill worse than no-skill / exit codes (OWNER DECISION)

> ### ⚠️ VERIFIED ON MAIN: these commands ALREADY exit 1 when the skill is worse than no skill
> | Command | Code path | Exit rule today |
> |---|---|---|
> | `afinar delta <baseline> <pack>` | `cmd_delta.delta_cmd` → `run_baseline_comparison` → `cmd_delta._finish_baseline` → `typer.Exit(comp.exit_code)` | **1** if `_analyze` finds any case where skill failed and none (or baseline skill) passed, **or** activation ≤ 0%. 2 if any arm cannot run. |
> | `afinar check <pack> --baseline` / `--baseline-skill P` | `cmd_gate._run_gate` → `_run_baseline_gate` → `typer.Exit(comp.exit_code)` | Same as delta (`baseline.py:194`). **The skill gate's own green/red is ignored.** |
> | `afinar try <skill>` | `cmd_try.try_cmd` → `typer.Exit(comp.exit_code)` | Same as delta. |
> | MCP `baseline_compare` / `version_compare` | `mcp/tools.py` | Returns `exit_code` 1 in the payload (no process exit). |
>
> **CHOE-74 does NOT change any of these.** Per the brief, they remain exit 1 on regression and are flagged for the owner in §14.

**Default path (new in CHOE-74):** `afinar check <pack>` and `afinar run <pack>` without `--baseline`/`--baseline-skill`.
- The exit code is **exactly** `result.exit_code` from the skill arm's `run_check` (0/1/2, including the `--expect-fail` inversion and the judge-error → 2 rule). The no-skill arm never changes it.
- When the matched-case skill pass rate is **strictly below** the no-skill pass rate, emit a WARNING:
  - Constant `SKILL_BELOW_NO_SKILL_WARNING = "WARNING: skill scored below no-skill baseline by {pts:.1f} pts (skill {skill_pct:.0f}% vs no skill {none_pct:.0f}%)."`. Define it in `src/afinar/no_skill_baseline.py`.
  - CLI human: print it after the comparison table (`markup=False`).
  - `--json`: `no_skill_baseline.warning` = the string. Also write the same string + `\n` to **stderr**, matching the existing escape-warning pattern at `gate_output.py:112-114`.
  - `--summary github`: append it to the summary text.
  - History: it is stored inside the `no_skill_baseline` block (§6), so `row["no_skill_baseline"]["warning"]`.
- Equal or higher score → `warning: null`.
- Per-case regressions (skill fail, none pass) are listed in `regressed_case_ids` for information only. They do **not** trigger the warning on their own. The warning is score-level, as in Caliper's score-only regression (`docs/CONTEXT.md` "Regression").
- Activation 0% → **no warning and no exit change** on the default path. That rule belongs to delta only.
- **Named test (in build scope):** `tests/test_no_skill_cli.py::test_check_skill_below_no_skill_warns_and_keeps_gate_exit` (§10.3).

---

## 4. Change 1: default no-skill baseline

### 4.1 When the default baseline runs (decision table)

The `_run_gate` gate predicate is `default_baseline = not no_baseline and not (baseline or baseline_skill) and not case_id and not expect_fail`, plus the target must resolve to a skill pack directory. When it holds, the default baseline runs after the skill arm.

| Invocation | Default no-skill baseline? | `no_skill_baseline` in JSON |
|---|---|---|
| `afinar check <pack>` | **Yes** (cache or fresh) | block |
| `afinar run <pack>` | **Yes** | block |
| `afinar run <suite.yaml>` (no pack) | No (no pack to cache into) | `null` |
| `--no-baseline` | No | `null` |
| `--case/--id X` (try-out) | No. A try-out does not move the gate (`deploy_gate.infer_gate_moved` tryout → False). Same rule as `afinar try` in §4.9. | `null` |
| `--expect-fail` | No. It is a sabotage self-test; the skill-vs-none signal is meaningless and doubles CI cost. **Owner flag §14.** | `null` |
| `--baseline` / `--baseline-skill` | No new path. The legacy `_run_baseline_gate` runs unchanged (§4.6). | legacy shape |
| Skill arm returns `error` (exit 2 cannot-run/timeout, or exit 1 AfinarError) | Control is **not** run | block with `status: "skipped"`, `reason: "skill_arm_error"` |
| UI (`run_registry`), MCP `check_start` (`run_worker`), `afinar compare models` (`compare/models.py`) | **No** (out of scope; §13, §14) | n/a |

**Order:** run the **skill arm first**, then the control. The skill arm's resolved `report.config` (harness, actual model, judge stamp, effective timeout) is what the cache key needs (§4.2). Running it first also means the gate result is already final before any control spend.

### 4.2 Cache key

The key is built by `afinar.no_skill_cache.build_key_parts(pack: Path, skill_report: SuiteReport, *, sandbox: str) -> tuple[NoSkillKeyParts | None, str | None]`, which returns `(parts, None)` or `(None, reason)`.

`NoSkillKeyParts` (TypedDict, all keys required):

| Field | Source | Notes |
|---|---|---|
| `schema` | literal `1` (`CACHE_SCHEMA`) | Bump to invalidate every entry. |
| `afinar_version` | `afinar.__version__` | Judge prompts and scoring code change across releases. |
| `harness` | `skill_report.config["harness"]` | Resolved name, not `auto`. |
| `model` | `skill_report.config["model"]` | The actual model (`with_model` on main). If it is empty or None, return `(None, "model_unknown")`. Never cache when the model is unknown, because a harness default could change silently. |
| `temperature` | `skill_report.config["temperature"]` | |
| `reasoning_effort` | `skill_report.config["reasoning_effort"]` | Raw value. |
| `timeout_sec` | `skill_report.config["timeout_effective"]` or `["timeout_sec"]` or `0` | Same precedence as `config_fingerprint`. |
| `sandbox` | the `sandbox` arg (`local`/`docker`) | |
| `judge` | `{"provider","backend","model"}` from `skill_report.config["judge"]` (missing → `""`). `--no-judge` yields `provider == "skip"`. | `display_name`/`chosen` are excluded; they do not affect scoring. |
| `pack_fingerprint` | `pack_fingerprint(load_case_pack(pack))` computed **from disk**. If `load_case_pack` returns None → `(None, "no_case_pack")`. Catch `(AfinarError, OSError, ValueError)` → `(None, "no_case_pack")`. | Prompts, triggers, inputs, golden specs, budgets, judge criteria, tool checks. |
| `inputs_sha256` | `inputs_sha256(pack)` (below) | Fixture and golden **bytes**. |

- `cache_key(parts) = sha256(json.dumps(parts, sort_keys=True, separators=(",", ":"), ensure_ascii=True)).hexdigest()[:16]`.
- `inputs_sha256(pack: Path) -> str`:
  - For each of `FIXTURE_DIR` and `GOLDEN_DIR` (`afinar.pack.constants`, `"evals/fixtures"` / `"evals/goldens"`), walk `sorted((pack / d).rglob("*"))`. Skip directories, and skip names whose lowercase form is in `{".ds_store", "thumbs.db"}`.
  - For a symlink, hash `"L" + os.readlink(...)` and do not follow it.
  - For a file, read the bytes with `afinar.pack_io.read_pack_bytes(pack, rel_posix)`. Feed `rel_posix + "\0" + sha256(bytes).hexdigest() + "\n"` into one running sha256.
  - Return the hexdigest truncated to `[:16]`. A missing directory contributes nothing.
  - On `PathTraversalError` or `OSError` for one file, feed `rel_posix + "\0unreadable\n"`. Do not raise.
- **The SKILL.md text and skill folder are NOT in the key.** The control never stages the skill (`engine/task.py:136-137`, `skill_arm == "none"` → `staged = []`). This is Caliper's "an ablated run is a property of the tasks, never of the skill's text" (ADR 0015).

### 4.3 Storage location and file format
- Path: **pack-local** `evals/history/no-skill-baseline.json`. Add the constant `NO_SKILL_CACHE_REL = "evals/history/no-skill-baseline.json"` in `src/afinar/no_skill_cache.py`.
  - It is a `.json` file, so `load_history`'s `*.jsonl` glob never reads it.
  - Read and write only with `afinar.pack_io.read_pack_text` / `write_pack_text` (contained FS, like history).
  - Add the `.gitignore` line `**/evals/history/no-skill-baseline.json` next to the existing history lines.
- Format (UTF-8 JSON, `indent=2`, `sort_keys=True`):
```json
{
  "schema": 1,
  "entries": {
    "<cache_key>": {
      "cache_key": "<16 hex>",
      "key_parts": { "...NoSkillKeyParts..." },
      "created_at": "<ISO-8601 local, history._local_now().isoformat()>",
      "source_run_id": "<run_id of the fresh control run_check>",
      "control_model": "<control report.config['model'] or null>",
      "passed": { "<case_id>": true, "<case_id2>": false, "<case_id3>": null },
      "metrics": { "wall_sec": 41.2, "tokens_in": 1200, "tokens_out": 300, "tokens_total": 1500, "cost_usd": 0.0123, "cost_note": null }
    }
  }
}
```
- At most `CACHE_MAX_ENTRIES = 8` entries. On write, add or replace the entry, then evict the oldest by `created_at` until ≤ 8 remain.

### 4.4 Read, write and invalidation rules
- `read_entry(pack, key) -> NoSkillCacheEntry | None`:
  - Return None (and **never raise**) on: a missing file; `OSError`, `UnicodeDecodeError`, `json.JSONDecodeError`, or `PathTraversalError`; a top level that is not a dict; `schema != 1`; a missing or non-dict `entries`; a missing key; or an entry that fails `_valid_entry`.
  - `_valid_entry`: all keys present; `passed` is a dict of `str → bool|None`; `metrics` is a dict; `entry["cache_key"] == key`; `entry["key_parts"]` re-hashes to `key`.
  - Use a narrow exception tuple. **No `except Exception`.**
- `write_entry(pack, entry) -> bool`:
  - If the existing file is corrupt, start from `{"schema":1,"entries":{}}`.
  - Catch `(OSError, PathTraversalError)` → return False (read-only pack is fine; the run continues). The control result is still used for this run.
- The cache is **invalidated** (a miss) when any key part changes. Each one has a named test in §10.2:
  - model or harness or temperature or reasoning_effort or timeout or sandbox change;
  - judge provider/backend/model change, including `--no-judge` vs a judge;
  - Afinar version change;
  - any pinned case field change, including judge criteria in `evals/cases.yaml`;
  - any fixture or golden byte change, file add, or file remove.
- **Write only when:** status `"ok"`, the control was fresh, key parts are available, the control `CheckResult.error is None`, `report is not None`, `exit_code in (0, 1)`, and `report.incomplete is False`.
- **Never cache** an unavailable, timed-out, not-scored, or partial control.
- Do **not** delete the file on corruption. Overwrite it on the next successful write.

### 4.5 Flags
- `--no-baseline`: skip the default baseline (block `null`).
- `--refresh-baseline`: skip `read_entry` and run the control live. On success, overwrite the entry for this key.
- Conflicts (exit 2 through `_exit_with_error(AfinarError(..., exit_code=2))`, before any run):
  - `--no-baseline` with `--refresh-baseline` → `"Pick one: --no-baseline or --refresh-baseline."`
  - `--no-baseline` with `--baseline`/`--baseline-skill` → `"--no-baseline cannot be combined with --baseline or --baseline-skill."`
  - `--refresh-baseline` with `--baseline`/`--baseline-skill` → `"--refresh-baseline applies to the default no-skill baseline; --baseline always reruns it."`
- `--refresh-baseline` with `--case` or `--expect-fail` is not an error. It is ignored because no default baseline runs.

### 4.6 `--baseline` / `--baseline-skill` compatibility
- **Keep `_run_baseline_gate` exactly as today**: same arms, same live control, same output, same `typer.Exit(comp.exit_code)`. It neither reads nor writes the cache.
- **Do not make `--baseline` a no-op.** That would change its exit semantics, from exit 1 on regression/0% activation to the gate exit, which the owner decision forbids (§3). It remains a legacy "strict comparison" mode.
- Only additive changes:
  - Change 2 metrics: `arm_metrics` / `deltas` keys in `to_dict()` and metric lines in `format_baseline_table` (§5.4).
  - Help text, which becomes: `"Legacy strict comparison: rerun no skill live and exit 1 on regression or 0% activation. Plain `check` already includes a cached no-skill baseline."`

### 4.7 `afinar delta` compatibility
- No behavior change. The arms, exit codes (`_finish_baseline` → `comp.exit_code`), and messages stay the same.
- Only additive Change 2 fields and table lines via `afinar.baseline` (§5.4).
- It neither reads nor writes the default cache.

### 4.8 Comparison only: gate, deploy and filing isolation
- **Gate:** `_run_gate` passes `result.exit_code` to `typer.Exit` unchanged. Nothing in the block can change it.
- **History row of a fresh control:**
  - Add the keyword-only parameter `comparison_only: bool = False` to `run_check` and thread it to `_execute_check`.
  - When True:
    1. Every `persist_eval(...)` call in `_execute_check` passes `gate_moved=False`. This covers both the success path at L289 and the two error-path calls at L311-330, overriding their `False/True`.
    2. On the success path, set `payload["comparison_arm"] = "no_skill"` before `persist_eval`.
  - `deploy_gate.newest_gate_moving_row` then ignores the control row, so the control can never clear or block Deploy.
- **Filing:** in `filing_gate.evaluate_filing_readiness`, change `raw_run_rows` to also drop rows where `isinstance(row.get("report"), dict) and row["report"].get("comparison_arm") == "no_skill"`. Do this before `all_run_ids` is computed. A control run_id passed to `--before-run`/`--after-run` then gets the existing unknown-run validation error, and the control never appears in `unassigned_runs`.
- `CheckResult` stays unchanged.

### 4.9 `afinar try` policy
- **Unchanged.** `afinar try` already always runs none + skill live through `run_baseline_comparison` (try-out preview, no cache), and keeps `typer.Exit(comp.exit_code)`, which is 1 on regression/0% activation (owner flag §14).
- It does not read or write the cache and gains no new flags. It gets only the additive Change 2 metrics through `afinar.baseline`.
- `afinar check --case X` (single-check try-out) does **not** run the default baseline (§4.1).

### 4.10 Failure handling (no crash, gate exit unchanged)

Implemented in `afinar.no_skill_baseline.run_default_baseline` (signature in §9). Each control outcome maps to a block:

| Control outcome | Block |
|---|---|
| `run_check` returns `error` with `message == AGENT_TIMEOUT_MESSAGE` | `status:"unavailable"`, `reason:"timeout"`, `message: <error message>` |
| `run_check` returns any other `error` | `status:"unavailable"`, `reason:"error"`, `message` |
| `run_check` returns a report with `exit_code == 2` (judge errored/skipped) | `status:"unavailable"`, `reason:"not_scored"` |
| `run_check` raises `AfinarError`, `PathTraversalError`, `subprocess.TimeoutExpired`, or `OSError` | caught by **that exact tuple** → `status:"unavailable"`, `reason:"timeout"` for `TimeoutExpired`, else `"error"`, `message=str(exc)[:300]` |

- In all of these cases the human CLI prints `No-skill baseline unavailable: <message>`.
- The exit code is always the skill arm's.

---

## 5. Change 2: time, cost and tokens per arm

### 5.1 Measurement
- **Wall time per run** = `time.monotonic()` around the **whole** `run_check` call for that arm, rounded to 3 decimals. This is the same technique as `compare/models._run_arm`.
  - Skill arm (default path): measured in `cmd_gate._run_gate` around its `run_check` and passed as `skill_wall_sec`.
  - Control arm: measured inside `run_default_baseline`.
  - Legacy `run_baseline_comparison`: each arm is measured around its `run_check`.
- **Tokens and cost per run** = `report.usage_totals` (`engine/models.py`). This is agent + judge, already priced by `combine_task_usage` → `estimate_usage_cost_usd`.
  - **Do not import `_MODEL_USD_PER_MILLION`, do not call `estimate_usage_cost_usd` again, and do not add any price table.**
  - The CLI labels it `cost (agent+judge)`. Caliper excludes the judge (§13).

### 5.2 `ArmMetrics` (new, `src/afinar/no_skill_baseline.py`)
```python
class ArmMetricsDict(TypedDict):
    wall_sec: float | None
    tokens_in: int | None
    tokens_out: int | None
    tokens_total: int | None
    cost_usd: float | None
    cost_note: str | None   # e.g. SUBSCRIPTION_COST_LABEL, "unknown price", "cached: $0 this run"

def arm_metrics(usage: Mapping[str, object] | None, *, wall_sec: float | None) -> ArmMetricsDict
```

**n/a rules (exact):**
1. If `usage` is None or empty, all token and cost fields are None and `cost_note = "unknown"`.
2. Tokens: read `tokens_in`, `tokens_out`, `tokens_total` as `int` when they are an int or float, else None. **If both `tokens_in` and `tokens_out` are None or 0, and `tokens_total` is None or 0, set all three to None.** This covers zero-token providers such as local Ollama.
3. Cost:
   - If `usage.get("agent_cost_label")` is a non-empty str: `cost_usd = None`, `cost_note = <label>`.
   - Else if `usage.get("cost_unknown") is True` or `cost_usd` is None: `cost_usd = None`, `cost_note = "unknown price"`.
   - Else if `cost_usd == 0.0` and the tokens are None after rule 2: `cost_usd = None`, `cost_note = "unknown price"`. **`$0` is never presented as real.**
   - Else `cost_usd = round(float, 6)`, `cost_note = None`.
4. `wall_sec` None only if not measured.

### 5.3 Deltas
- `metric_delta(skill, control) -> float | int | None` is `None` if either side is None; otherwise `skill - control`. Floats are rounded: 3 decimals for `wall_sec`, 6 for `cost_usd`.
- Deltas are computed for `wall_sec`, `tokens_in`, `tokens_out`, `tokens_total`, and `cost_usd`. **Unknown never becomes 0** and never skews a delta.
- Quality:
  - `matched_case_ids` are the case ids present in both arms with a non-None verdict in **both**.
  - `pass_rate_pct(arm) = 100 * passed / len(matched)`, rounded to 1 decimal. It is None if `matched` is empty.
  - `quality_delta_pts = skill − none`, rounded to 1 decimal, or None.
- Sign convention: a **positive delta means the skill arm is higher**. Higher quality is good; higher time, tokens, and cost are worse. The CLI shows a sign and no colour.

### 5.4 Legacy comparison (`afinar.baseline`)

All changes are additive.
- In `run_baseline_comparison`, measure each arm's wall time. Store `ArmMetricsDict` per arm in the new field `BaselineComparison.arm_metrics: dict[str, ArmMetricsDict]`. Give it `field(default_factory=dict)` so `load_recorded_baseline` and existing constructors keep working.
- `to_dict()` adds:
  - `"arm_metrics": {arm_id: ArmMetricsDict}`
  - `"deltas": {"skill_vs_none": DeltasDict, "skill_vs_baseline": DeltasDict | None}`
- `format_baseline_table` appends one line per arm after the `Activation:` line, using `format_metrics_line` (§8.1).
- `load_recorded_baseline` reads `arm_metrics` if present and otherwise uses `{}`, so old files still load.
- `exit_code`, `regression`, `activation_pct`, and `message` logic are **untouched**.

### 5.5 Cached control
- With a cache hit, the control's `metrics` are the **stored original** `wall_sec`/tokens/cost.
- The block sets:
  - `cache.cached = true`, `cache.created_at`, `cache.key`, `cache.source_run_id`;
  - `extra_cost_usd_this_run = 0.0`;
  - `cache.note = "Cached no-skill result from {created_at} (key {key}); cost $0 this run."`. The CLI prints this note under the table.
- With a fresh control: `extra_cost_usd_this_run = control cost_usd` (None if unknown), and `cache.cached = false`.

---

## 6. Schema / history

### 6.1 New block: `NoSkillBaselineDict` (TypedDict, `src/afinar/no_skill_baseline.py`)
```python
class NoSkillCacheInfoDict(TypedDict):
    cached: bool
    key: str | None            # None when uncacheable
    created_at: str | None     # cache entry time (cached) or now (fresh)
    source_run_id: str | None  # control run_id that produced the numbers
    refreshed: bool            # --refresh-baseline was set
    uncacheable_reason: str | None   # "model_unknown" | "no_case_pack" | None
    note: str | None

class NoSkillArmDict(TypedDict):
    pass_rate_pct: float | None
    passed: dict[str, bool | None]
    metrics: ArmMetricsDict

class DeltasDict(TypedDict):
    quality_pts: float | None
    wall_sec: float | None
    tokens_in: int | None
    tokens_out: int | None
    tokens_total: int | None
    cost_usd: float | None

class NoSkillBaselineDict(TypedDict):
    schema: int                       # 1
    status: str                       # "ok" | "unavailable" | "skipped"
    reason: str | None                # None | "timeout" | "error" | "not_scored" | "skill_arm_error"
    message: str | None
    comparison_only: bool             # always True
    cache: NoSkillCacheInfoDict
    skill: NoSkillArmDict | None
    no_skill: NoSkillArmDict | None
    deltas: DeltasDict | None
    matched_case_ids: list[str]
    regressed_case_ids: list[str]
    warning: str | None
    extra_cost_usd_this_run: float | None
```
`status:"ok"` has every field filled. `"unavailable"` has `skill` filled, and `no_skill`, `deltas`, and `warning` None. `"skipped"` has `skill`, `no_skill`, and `deltas` None.

### 6.2 History storage
- The skill arm's run row is persisted inside `_execute_check` **before** the control runs. To attach the block without rewriting the append-only log, add a **follow-up row**. In `src/afinar/history.py`:
  - Add `NO_SKILL_BASELINE_KIND = "no_skill_baseline"`.
  - Add `append_no_skill_baseline(pack_root: str | Path, *, run_id: str, block: Mapping[str, object]) -> Path | None`. It writes `{"ts", "kind": "no_skill_baseline", "run_id", "no_skill_baseline": block}` to today's `HISTORY_DIR` file through `append_pack_line`. It raises `ValueError` on an empty `run_id`, like `append_human_verdict`.
  - In `load_history`, skip `NO_SKILL_BASELINE_KIND` rows in the main loop. Collect the **latest by `ts`** per `run_id` in a side map. After the loop, set `row["no_skill_baseline"] = <block>` on the matching run rows. Rows with no block are **left without the key**; readers use `.get("no_skill_baseline")`.
  - Add `NO_SKILL_BASELINE_KIND` to `skip_kinds` in `latest_human_verdicts`.
  - `load_compares` already filters `kind == "compare"`; no change.
- `run_default_baseline` calls `append_no_skill_baseline(pack, run_id=skill_result.run_id, block=...)` **only** when `status in ("ok", "unavailable")` and `skill_result.run_id` is non-empty. Catch `(OSError, PathTraversalError, ValueError)` → ignore.
- The fresh control's **own** run row carries `report.comparison_arm == "no_skill"` and `gate_moved: false` (§4.8).

### 6.3 Migration of old rows
- No rewrite. Old run rows have no `no_skill_baseline` key and old reports have no `comparison_arm`; every reader uses `.get(...)`, so they render as "no baseline".
- `deploy_gate`, `filing_gate`, `api_payloads`, and `cli/history_format.py` must not raise on them. Tests are in §10.2.
- Old legacy `--baseline` control rows (no marker, `gate_moved` inferred True) **stay as they are**. See §14.

---

## 7. CLI flags

| Command | Flag | Type / default | Behavior |
|---|---|---|---|
| `afinar check` | *(none)* | — | **New:** skill arm, then default no-skill baseline (cached or fresh). Exit = skill gate. |
| `afinar check` | `--no-baseline` | bool, False | **New.** No control; `no_skill_baseline: null`. |
| `afinar check` | `--refresh-baseline` | bool, False | **New.** Ignore the cache, rerun the control, overwrite the entry. |
| `afinar check` | `--baseline` | bool, False | **Unchanged legacy** strict comparison (live control, `exit = comp.exit_code`). New help text (§4.6). |
| `afinar check` | `--baseline-skill PATH` | path | **Unchanged legacy**; implies `--baseline`. |
| `afinar check` | `--skill PATH` | path | Unchanged (legacy skill-arm folder). |
| `afinar check` | `--case/--id X` | str | Unchanged; **no default baseline**. |
| `afinar check` | `--expect-fail` | bool | Unchanged; **no default baseline**. |
| `afinar check` | `--json`, `--summary cli\|github\|json` | — | Adds `no_skill_baseline` (§8). |
| `afinar run` | `--no-baseline`, `--refresh-baseline` | bool, False | **New** on `run_suite`, same semantics. A suite YAML target ignores both. |
| `afinar delta` | all existing | — | **Unchanged** behavior and exit codes; additive metrics only. **No new flags.** |
| `afinar try` | all existing | — | **Unchanged**; additive metrics only. **No new flags.** |

Help strings:
- `--no-baseline`: `"Skip the no-skill comparison (default: on, cached)."`
- `--refresh-baseline`: `"Rerun the no-skill comparison instead of using the cached result."`

Update `tests/golden/cli_help.json` by regenerating it with the repo's existing golden-update mechanism in `tests/test_cli_help_golden.py`. Read that file for the mechanism. Do not hand-edit unrelated entries.

---

## 8. Report / JSON output (exact)

### 8.1 CLI (human, `--summary cli`)
After `format_cli(report)` output (`_present_check`), and only when the block is not None, print `format_no_skill_block(block)`.

`status == "ok"`:
```
No-skill baseline (comparison only — does not change the gate)
arm        | quality | wall     | tokens in | tokens out | cost (agent+judge)
---        | ---     | ---      | ---       | ---        | ---
skill      | 80%     | 52.1s    | 14,210    | 2,031      | $0.0412
no skill   | 40%     | 41.2s    | 9,800     | 1,400      | $0.0290
delta      | +40.0   | +10.9s   | +4,410    | +631       | +$0.0122
Cached no-skill result from 2026-12-15T10:02:11-08:00 (key 3f9a1c0b2e4d5f60); cost $0 this run.
```
- Unknown cells print `n/a`. When `cost_note` is the subscription label, the cost cell prints that label.
- Number formats:
  - quality `{:.0f}%`, delta `{:+.1f}`;
  - wall `{:.1f}s`, delta `{:+.1f}s`;
  - tokens `{:,}`, delta `{:+,}`;
  - cost `${:.4f}`, delta `+$x.xxxx` / `-$x.xxxx`.
- The cache-note line appears only when `cache.cached`.
- When fresh and `extra_cost_usd_this_run` is known, print `No-skill run cost ${:.4f} this run.`
- The warning line (if any) comes last.

Other statuses:
- `"unavailable"`: the header line, then `No-skill baseline unavailable: {message}`.
- `"skipped"`: `No-skill baseline skipped: the skill run did not finish.`

`format_metrics_line(label, m)`, used by the legacy table: `"{label}: wall {wall} · tokens in {tin} · out {tout} · cost {cost}"` with the same n/a rules.

### 8.2 `--summary github`
- Append `"\n" + format_no_skill_block(block) + "\n"` to the text that is printed and appended to `$GITHUB_STEP_SUMMARY` in `_finish_gate`.

### 8.3 JSON (`--json` / `--summary json`)
- Success: the payload is `scrub_browser_payload(report_to_dict(report))` plus the top-level key **`"no_skill_baseline"`**: `NoSkillBaselineDict | null`.
  - The key is **always present** on the default `afinar check`/`afinar run` JSON, with `null` when not run.
  - It is a new name; it does **not** reuse `"baseline"`, which is taken by `merge_baseline_into_report` and the web UI's `BaselineRef`.
- Error (skill arm error): the existing error payload plus `"no_skill_baseline": {status:"skipped", reason:"skill_arm_error", ...}`.
- Warning → also written to stderr (§3).
- The existing `report.usage` key is unchanged and remains the **skill arm only**.

### 8.4 History row
- `load_history` rows gain the optional `row["no_skill_baseline"]` (same `NoSkillBaselineDict`).
- Fresh control rows gain `row["report"]["comparison_arm"] = "no_skill"` and `gate_moved: false`.

### 8.5 Legacy JSON (`delta`, `check --baseline`, `try`, MCP `baseline_compare`/`version_compare`)
- `BaselineComparison.to_dict()` gains `"arm_metrics"` and `"deltas"` (§5.4). All existing keys and values are unchanged.

### 8.6 Web UI
- **No React/TypeScript change** in CHOE-74.
- Verified: the web UI does not render a with-vs-without-skill comparison (§2.9). The `api_payloads` run/history payloads pass the history row through. Do **not** add `no_skill_baseline` to `web/src/lib/types.ts` in this PR.
- Do not rebuild `src/afinar/web_static/`.

---

## 9. Implementation steps (ordered)

1. **`src/afinar/no_skill_cache.py`** (new, ≤ 250 lines):
   - Constants: `CACHE_SCHEMA = 1`, `CACHE_MAX_ENTRIES = 8`, `NO_SKILL_CACHE_REL`.
   - TypedDicts: `NoSkillKeyParts`, `NoSkillCacheEntry`, `NoSkillCacheFile`.
   - Functions: `inputs_sha256(pack: Path) -> str`, `build_key_parts(pack, skill_report, *, sandbox) -> tuple[NoSkillKeyParts | None, str | None]`, `cache_key(parts) -> str`, `read_entry(pack, key) -> NoSkillCacheEntry | None`, `write_entry(pack, entry) -> bool`.
   - Imports allowed: `afinar.pack_io`, `afinar.pack.constants`, `afinar.case_pack.store.load_case_pack`, `afinar.case_pack.suites.pack_fingerprint`, `afinar.path_traversal.PathTraversalError`, `afinar.errors.AfinarError`, `afinar.engine.SuiteReport` (TYPE_CHECKING ok), `afinar.history._local_now`. **No CLI/API/MCP imports.**
2. **`src/afinar/no_skill_baseline.py`** (new, ≤ 450 lines):
   - TypedDicts from §5.2 and §6.1, `ArmMetricsDict`, and `SKILL_BELOW_NO_SKILL_WARNING`.
   - Functions: `arm_metrics(...)`, `metric_delta(...)`, `compute_deltas(skill: ArmMetricsDict, control: ArmMetricsDict, quality_pts: float | None) -> DeltasDict`, `pass_map(report: SuiteReport | None) -> dict[str, bool | None]` (same logic as `baseline._task_pass_map`), `compare_pass_maps(skill, control) -> tuple[list[str], float | None, float | None, list[str]]` (matched, skill_pct, none_pct, regressed), `format_no_skill_block(block: NoSkillBaselineDict) -> str`, `format_metrics_line(label, m) -> str`, `skipped_block(reason: str) -> NoSkillBaselineDict`.
   - `run_default_baseline(pack: Path, skill_result: CheckResult, *, skill_wall_sec: float, harness: str | None, sandbox: str, model: str | None, timeout: int | None, temperature: float | None, reasoning_effort: str | None, no_judge: bool, refresh: bool, source: str = "cli") -> NoSkillBaselineDict`:
     - a. If `skill_result.error` or `skill_result.report is None` → return `skipped_block("skill_arm_error")` with no control call and no history append.
     - b. `parts, why = build_key_parts(pack, skill_result.report, sandbox=sandbox)`, then `key = cache_key(parts) if parts else None`.
     - c. If `key` and not `refresh` → `entry = read_entry(pack, key)`. On a hit, build an `ok` block from the entry (cached). **Do not call `run_check`.**
     - d. Otherwise call `run_check(pack, skill=None, harness=harness, sandbox=sandbox, model=model, timeout=timeout, temperature=temperature, reasoning_effort=reasoning_effort, source=source, no_judge=no_judge, eval_config_extra={"skill_arm": "none", "baseline_arm": "none"}, comparison_only=True)`. Time it, and apply the §4.10 mapping inside a narrow `try/except (AfinarError, PathTraversalError, subprocess.TimeoutExpired, OSError)`.
     - e. On a usable fresh control with `key` set → `write_entry(...)`.
     - f. Build the block (quality, deltas, `regressed_case_ids`, warning, `extra_cost_usd_this_run`).
     - g. `append_no_skill_baseline(...)` (§6.2). Return the block.
   - Import `run_check` at module level as `from afinar.gate import run_check` so tests can monkeypatch `afinar.no_skill_baseline.run_check`.
3. **`src/afinar/gate.py`**:
   - Add `comparison_only: bool = False` to `run_check` and `_execute_check`.
   - Apply §4.8: `gate_moved=False` on all three `persist_eval` calls when True, and `payload["comparison_arm"] = "no_skill"`.
   - No other change. Stay ≤ 600 lines (currently 426).
4. **`src/afinar/history.py`**: add `NO_SKILL_BASELINE_KIND`, `append_no_skill_baseline`, the `load_history` merge, and the `latest_human_verdicts` skip (§6.2).
5. **`src/afinar/filing_gate.py`**: exclude `comparison_arm == "no_skill"` rows from `raw_run_rows` (§4.8).
6. **`src/afinar/baseline.py`**: per-arm wall time + `arm_metrics` + `deltas` + table lines + `load_recorded_baseline` tolerance (§5.4). **Do not touch** `_analyze`, the `exit_code` expression at L194, or the messages.
7. **`src/afinar/cli/cmd_gate.py`**:
   - Add `no_baseline` / `refresh_baseline` options to `check_pack` and `run_suite`, and thread them into `_run_gate`.
   - Run the conflict checks (§4.5) first.
   - Time the skill `run_check`.
   - Compute `default_baseline` (§4.1). Pack resolution: `resolve_user_path(target, project_root())` is a dir with `SKILL.md` (`is_skill_pack`).
   - Call `run_default_baseline(...)`, then `_finish_gate(result, ..., no_skill=block, no_skill_enabled=default_baseline)`.
   - Leave `_run_baseline_gate` byte-identical except the `--baseline` help string on `check_pack`.
8. **`src/afinar/cli/gate_output.py`**: `_finish_gate(result, *, machine, summary, verbose, no_skill: NoSkillBaselineDict | None = None, no_skill_enabled: bool = False)` → §8.1-8.3. When `machine and no_skill_enabled is False`, still emit `"no_skill_baseline": None`. Exit stays `result.exit_code`.
9. **`.gitignore`**: add `**/evals/history/no-skill-baseline.json`.
10. **`pyproject.toml`**: add `"afinar.no_skill_baseline"` and `"afinar.no_skill_cache"` to `source_modules` of the importlinter contract `"Domain does not import HTTP, CLI or MCP surfaces"`. Do **not** change contract names, because `tests/test_import_layering.py::test_importlinter_contract_names` pins them.
11. **Docs**:
    - `docs/quickstart.md`: a short "No-skill baseline" paragraph covering default on, cache location, `--no-baseline`, `--refresh-baseline`, the warning, and the note that `--baseline`/`delta` remain strict exit-1 modes.
    - `README.md`: one line where `--baseline` is mentioned.
12. **Existing tests**:
    - Run `pytest -q`. If an existing CLI test now fails *only* because the default control ran (extra `run_check` call or extra history row), add `"--no-baseline"` to that test's argv. **Do not weaken its assertions.**
    - Regenerate `tests/golden/cli_help.json`.
13. Add the new tests (§10).
14. Run `pytest -q`, `pytest -q -m "not integration" --cov`, `ruff check`, `ruff format --check`, `mypy src shim/skillgate-ai/src`, `afinar check skills/pdf --no-baseline` (smoke), and `afinar check skills/pdf-sabotaged --expect-fail`. All must be green.
15. Open the PR with the §14 owner flags copied into the description. **Do not merge.**

---

## 10. Test matrix

All new tests use fakes. Monkeypatch `afinar.no_skill_baseline.run_check` for the control and `afinar.cli.cmd_gate.run_check` for the skill arm, returning `afinar.gate.CheckResult` with hand-built `SuiteReport`/`TaskReport`, as in `tests/test_baseline.py::test_run_baseline_comparison_monkeypatched`. Packs live in `tmp_path` with `SKILL.md` + `evals/cases.yaml` (pinned cases) + `evals/fixtures/`. No live agent and no network.

### 10.1 Happy
- `tests/test_no_skill_cli.py::test_check_default_includes_no_skill_baseline_without_flag`: plain `afinar check <pack> --json` calls the control once, and its JSON has a `no_skill_baseline` block with `status == "ok"` and `comparison_only is True`.
- `tests/test_no_skill_baseline.py::test_skill_improves_positive_quality_and_metric_deltas`: skill 2/2 vs none 0/2 with known usage on both arms gives `deltas.quality_pts == 100.0`, signed `wall_sec`/`tokens_in`/`tokens_out`/`cost_usd` deltas equal to skill−control, and `warning is None`.
- `tests/test_no_skill_cli.py::test_check_human_output_prints_comparison_table`: human output contains `No-skill baseline (comparison only`, the `skill`/`no skill`/`delta` rows, and the cost column header `cost (agent+judge)`.
- `tests/test_no_skill_cli.py::test_check_github_summary_appends_no_skill_table`: `--summary github` with `GITHUB_STEP_SUMMARY` set to a tmp file appends the no-skill table to that file.
- `tests/test_no_skill_cli.py::test_run_pack_includes_default_baseline`: `afinar run <pack> --json` also includes the `no_skill_baseline` block.
- `tests/test_baseline_metrics.py::test_legacy_comparison_reports_arm_metrics_and_deltas`: `run_baseline_comparison` with fake arms returns `to_dict()["arm_metrics"]` for `none`/`skill`/`baseline`, plus `deltas.skill_vs_none`, and `format_baseline_table` includes one metrics line per arm.
- `tests/test_history_no_skill.py::test_history_row_carries_no_skill_block`: after `append_eval` + `append_no_skill_baseline` with the same run_id, `load_history` returns that run row with `row["no_skill_baseline"]["status"] == "ok"` and no separate `no_skill_baseline`-kind row.

### 10.2 Edge
- `tests/test_no_skill_cache.py::test_cache_hit_reuses_control_without_provider_call`: a second `run_default_baseline` with unchanged inputs does not call `run_check` (fake asserts the call count stays 1), and the block has `cache.cached is True`, `extra_cost_usd_this_run == 0.0`, and a note containing `"cost $0 this run"`.
- `tests/test_no_skill_cache.py::test_cached_control_keeps_original_metrics`: the cached block's `no_skill.metrics` equals the metrics stored at first run (`wall_sec`, tokens, `cost_usd`), not zeros.
- `tests/test_no_skill_cache.py::test_cache_invalidated_when_model_changes`: changing `report.config["model"]` on the skill result gives a new key, and the control runs again.
- `tests/test_no_skill_cache.py::test_cache_invalidated_when_harness_or_params_change`: each of harness, temperature, reasoning_effort, timeout, and sandbox changes the key (parametrized).
- `tests/test_no_skill_cache.py::test_cache_invalidated_when_judge_changes`: changing the judge provider/backend/model, or switching to `--no-judge` (`provider "skip"`), changes the key.
- `tests/test_no_skill_cache.py::test_cache_invalidated_when_afinar_version_changes`: monkeypatching `afinar.__version__` changes the key.
- `tests/test_no_skill_cache.py::test_cache_invalidated_when_case_prompt_changes`: editing a pinned case prompt in `evals/cases.yaml` changes `pack_fingerprint` and the key.
- `tests/test_no_skill_cache.py::test_cache_invalidated_when_criterion_changes`: editing a case or pack `judge` criterion in `evals/cases.yaml` changes the key.
- `tests/test_no_skill_cache.py::test_cache_invalidated_when_fixture_bytes_change`: changing one byte of `evals/fixtures/x.txt` changes `inputs_sha256` and the key, and the control reruns.
- `tests/test_no_skill_cache.py::test_cache_invalidated_when_fixture_added_or_removed_or_golden_changes`: adding or removing a fixture, or editing a golden under `evals/goldens/`, changes the key.
- `tests/test_no_skill_cache.py::test_skill_md_change_does_not_invalidate_cache`: editing `SKILL.md` keeps the key, so the cache hits.
- `tests/test_no_skill_cache.py::test_unknown_model_is_uncacheable`: `report.config["model"]` None gives `cache.key is None` and `uncacheable_reason == "model_unknown"`; the control always runs and nothing is written.
- `tests/test_no_skill_cache.py::test_cache_evicts_oldest_beyond_max_entries`: writing 9 distinct keys leaves 8 entries, and the oldest `created_at` is gone.
- `tests/test_no_skill_cli.py::test_refresh_baseline_forces_rerun_and_overwrites`: with a populated cache, `--refresh-baseline` calls the control, the block has `cache.refreshed is True` and `cached is False`, and the entry's `source_run_id` is updated.
- `tests/test_no_skill_cli.py::test_no_baseline_skips_control`: `--no-baseline` never calls the control, and the JSON has `"no_skill_baseline": null`.
- `tests/test_no_skill_cli.py::test_no_baseline_and_refresh_conflict_exit_2`: `--no-baseline --refresh-baseline` exits 2 with `"Pick one"` and calls no `run_check` at all.
- `tests/test_no_skill_cli.py::test_no_baseline_with_legacy_baseline_conflict_exit_2`: `--no-baseline --baseline` exits 2.
- `tests/test_no_skill_cli.py::test_case_tryout_and_expect_fail_skip_default_baseline`: `--case X` and `--expect-fail` (parametrized) do not call the control, and the JSON has `no_skill_baseline: null`.
- `tests/test_no_skill_cli.py::test_legacy_baseline_flag_unchanged_path`: `--baseline` still routes to `run_baseline_comparison` (monkeypatched) and never calls `run_default_baseline` or reads the cache.
- `tests/test_no_skill_baseline.py::test_zero_token_provider_shows_na`: usage `{"tokens_in":0,"tokens_out":0,"cost_usd":0.0}` gives None tokens and cost, `cost_note == "unknown price"`, None token/cost deltas, and `n/a` in the formatted table.
- `tests/test_no_skill_baseline.py::test_missing_price_shows_na_not_zero`: usage with tokens but `cost_unknown: True` / no `cost_usd` gives `cost_usd is None`, a `cost_usd` delta of None, and a table cell of `n/a` (never `$0.0000`).
- `tests/test_no_skill_baseline.py::test_subscription_cost_label_passthrough`: usage with `agent_cost_label == SUBSCRIPTION_COST_LABEL` gives `cost_usd is None`, `cost_note` = the label, and the table shows the label.
- `tests/test_no_skill_baseline.py::test_metrics_use_existing_usage_totals_only`: `afinar.no_skill_baseline` source text contains neither `_MODEL_USD_PER_MILLION` nor `estimate_usage_cost_usd` (no second pricing path).
- `tests/test_history_no_skill.py::test_old_rows_without_new_fields_load_and_render`: a JSONL fixture with pre-CHOE-74 run rows (no `no_skill_baseline`, no `comparison_arm`) loads through `load_history` and renders through `afinar.cli.history_format` and `afinar.deploy_gate.pack_gate_decision` without error.
- `tests/test_history_no_skill.py::test_latest_no_skill_block_wins_per_run_id`: two `no_skill_baseline` rows for one run_id merge the later `ts` one.
- `tests/test_baseline_metrics.py::test_load_recorded_baseline_without_arm_metrics`: an old recorded-baseline JSON without `arm_metrics` loads with `arm_metrics == {}`.

### 10.3 Failure
- `tests/test_no_skill_cli.py::test_check_skill_below_no_skill_warns_and_keeps_gate_exit`: **(owner decision)** parametrized over the skill fake's `CheckResult.exit_code` in `(1, 0)`, with the skill report 1/2 passed and none 2/2. The process exit equals that fake exit code exactly (1 → 1, 0 → 0), which proves the warning never changes the exit. In both cases JSON `no_skill_baseline.warning` starts with `"WARNING: skill scored below no-skill baseline by 50.0 pts"`, and stderr contains the same string. (The 0 case is a synthetic fake. A real green gate implies a 100% skill pass rate, so on real runs the warning only appears alongside the gate's own exit 1.)
- `tests/test_no_skill_cli.py::test_skill_below_no_skill_human_output_warns`: human output contains the WARNING line, and the exit equals the skill `CheckResult.exit_code`.
- `tests/test_no_skill_baseline.py::test_control_provider_error_reports_unavailable`: control `CheckResult(error={"message":"boom"}, exit_code=2)` gives `status "unavailable"`, `reason "error"`, and no cache write.
- `tests/test_no_skill_cli.py::test_control_error_does_not_change_gate_exit`: the skill arm green (0) with a control error exits 0. The skill arm red (1) with a control error exits 1. The human output says `No-skill baseline unavailable`.
- `tests/test_no_skill_baseline.py::test_control_timeout_reports_unavailable_timeout`: a control error message equal to `AGENT_TIMEOUT_MESSAGE` gives `reason "timeout"`, and nothing is cached.
- `tests/test_no_skill_baseline.py::test_control_raised_timeoutexpired_is_caught`: the fake control raising `subprocess.TimeoutExpired` gives `status "unavailable"`, `reason "timeout"`, and no exception escapes.
- `tests/test_no_skill_baseline.py::test_control_not_scored_exit2_with_report_is_unavailable`: a control `CheckResult(report=..., exit_code=2)` gives `reason "not_scored"`, and nothing is cached.
- `tests/test_no_skill_cli.py::test_skill_arm_error_exit_code_and_no_control`: a skill arm returning `error` with `exit_code=2` exits 2, prints the existing error, never calls the control, and the JSON error payload has `no_skill_baseline.status == "skipped"` with `reason == "skill_arm_error"`.
- `tests/test_no_skill_cli.py::test_skill_arm_timeout_exit_2_no_crash`: a skill arm returning `AGENT_TIMEOUT_MESSAGE` (exit 2) exits 2 with that message, no traceback, and the control not called.
- `tests/test_no_skill_cli.py::test_skill_arm_timeoutexpired_raised_maps_to_exit_2`: the skill-arm fake raising `subprocess.TimeoutExpired` hits the existing `_run_gate` handler → exit 2, with no control call.
- `tests/test_baseline_metrics.py::test_delta_arm_timeout_exit_2_unchanged`: `run_baseline_comparison` where the skill arm returns the timeout error gives `exit_code == 2` and a message containing `AGENT_TIMEOUT_MESSAGE` (existing behavior pinned).
- `tests/test_baseline_metrics.py::test_delta_regression_still_exits_1`: **(owner flag pin)** `afinar delta` with a regression still exits 1 via `_finish_baseline` (CliRunner, monkeypatched comparison).
- `tests/test_baseline_metrics.py::test_check_legacy_baseline_regression_still_exits_1`: **(owner flag pin)** `afinar check --baseline` with a regression still exits 1.
- `tests/test_no_skill_cache.py::test_corrupt_cache_file_ignored_and_control_reruns`: invalid JSON in `evals/history/no-skill-baseline.json` makes `read_entry` return None, the control runs, and a later write replaces the file with a valid one.
- `tests/test_no_skill_cache.py::test_wrong_shape_cache_entry_ignored`: `schema: 2`, non-dict `entries`, an entry whose `key_parts` rehash ≠ key, and `passed` with non-bool values (parametrized) all give None and a rerun.
- `tests/test_no_skill_cache.py::test_unreadable_cache_file_ignored`: a `read_pack_text` monkeypatched to raise `OSError` gives None and a rerun, with no crash.
- `tests/test_no_skill_cache.py::test_readonly_pack_write_failure_does_not_fail_run`: `write_pack_text` raising `OSError` makes `write_entry` return False, and the block is still `status "ok"`.
- `tests/test_no_skill_baseline.py::test_control_token_budget_fail_does_not_change_gate`: a control report with a pinned token-budget failure (`metrics.blocking`) does not alter the skill exit code; the budget applies per arm.
- `tests/test_no_skill_baseline.py::test_extra_cost_reported_for_fresh_control`: a fresh control with known cost sets `extra_cost_usd_this_run` to the control's `cost_usd`; an unknown cost gives None.
- `tests/test_no_skill_baseline.py::test_compare_models_does_not_run_default_baseline`: `afinar.compare.models.run_models_compare` with a counting `run_check_fn` and 2 arms calls the runner exactly 2 times. The compare spend cap (`max_spend_usd`) is unaffected by CHOE-74.
- `tests/test_gate.py::test_comparison_only_run_does_not_move_gate` (append to the existing file): `run_check(..., comparison_only=True)` persists a row with `gate_moved is False` and `report.comparison_arm == "no_skill"`, and `deploy_gate.pack_gate_decision` ignores it.
- `tests/test_filing_no_skill.py::test_filing_ignores_no_skill_control_rows`: a history with a `comparison_arm: "no_skill"` row neither counts it in any arm nor lists it in `unassigned_runs`.

---

## 11. Acceptance criteria
- [ ] `afinar check <pack>` runs a no-skill control by default and shows the comparison in CLI, `--json`, `--summary github`, and the history row.
- [ ] The second identical run reuses the cache with zero control `run_check` calls, labelled cached with `created_at`, key, and a "$0 this run" note.
- [ ] The cache invalidates on model, harness, params, sandbox, judge, Afinar version, case, criterion, fixture, or golden changes. A SKILL.md edit does not invalidate.
- [ ] `--no-baseline` and `--refresh-baseline` work on `check` and `run`. Conflicts exit 2.
- [ ] `--baseline`, `--baseline-skill`, `afinar delta`, `afinar try`, and the MCP baseline tools have **identical exit codes and messages** to main, with only additive metrics keys and lines.
- [ ] The default path's exit code always equals the skill arm's `CheckResult.exit_code`. Skill-below-no-skill emits the WARNING (CLI, JSON + stderr, history) and does not change the exit.
- [ ] Control error or timeout → `status "unavailable"`, gate exit unchanged, nothing cached. Skill-arm error or timeout → existing exit (2 for timeout/cannot-run), control not run, no traceback.
- [ ] A corrupt, unreadable, or wrong-shape cache is ignored and the control reruns. A write failure is non-fatal.
- [ ] Fresh control rows have `gate_moved: false` and `comparison_arm: "no_skill"`. They never affect Deploy or filing readiness.
- [ ] Every arm reports `wall_sec`, `tokens_in`, `tokens_out`, `tokens_total`, and `cost_usd` (agent+judge), plus skill−control deltas. Unknown shows `n/a`/null, never `$0`. No new price table.
- [ ] Old history rows and old recorded-baseline JSON load and render.
- [ ] Every test in §10 exists by its exact name and passes. `pytest -q`, coverage floor, `ruff check`, `ruff format --check`, and `mypy src shim/skillgate-ai/src` (v2.4.1) are green.
- [ ] `tests/test_audit_ratchets.py` passes **with unchanged caps** (15 / 500 / 600 / MCP 51).
- [ ] PR opened, **not merged**. The PR body lists §14 owner flags and the per-test pass list from §10.

---

## 12. DO NOT TOUCH
- **Do not** add any `except Exception` (cap 15, currently 15). **Do not** add any line containing `dict[str, Any]` (cap 500, currently 500). **Do not** raise any cap in `tests/test_audit_ratchets.py`, including the 600-line module cap and `test_mcp_dict_any_lines_frozen == 51`. Do not add `dict[str, Any]` under `src/afinar/mcp/`.
- **Do not** change the mypy pin (`.pre-commit-config.yaml` `rev: v2.4.1`) or the `[tool.mypy]` settings in `pyproject.toml`.
- **Do not** add or remove `skillgate` / `skillgate-ai` shim aliases or anything under `shim/skillgate-ai/`.
- **Do not** change `afinar.baseline._analyze`, the `exit_code` expression in `run_baseline_comparison` (`baseline.py:194`), `cmd_delta._finish_baseline`, `cmd_gate._run_baseline_gate` exit behavior, or `cmd_try.try_cmd` exit behavior.
- **Do not** change `estimate_usage_cost_usd`, `combine_task_usage`, `_MODEL_USD_PER_MILLION`, or `SuiteReport.usage_totals`. Do not add a second price table.
- **Do not** change `report_to_dict`'s existing keys, including `"usage"`, or the `"baseline"` key from `merge_baseline_into_report`.
- **Do not** touch `web/` or `src/afinar/web_static/`.
- **Do not** add the default baseline to `run_registry.py`, `run_worker.py`, MCP tools, or `compare/`.
- **Do not** rewrite or migrate existing history files.
- **Do not merge the PR.** The implementer opens the PR only.

---

## 13. Discrepancies (brief vs code)

| # | Brief / prompt claim | What the code actually does | Spec resolution |
|---|---|---|---|
| 1 | "default `afinar gate`" | There is no `gate` command; the gate is `afinar check` (and `afinar run`) through `cmd_gate._run_gate`. | Default baseline goes on `check` and `run <pack>`. |
| 2 | "Keep `--baseline` working (now a no-op or alias)" | `--baseline` is a separate strict mode that exits `comp.exit_code` (1 on regression/0% activation) and ignores the skill gate. A no-op or alias would change exit codes, which the owner decision forbids. | Keep `--baseline` as the unchanged legacy strict mode (§4.6). Owner flag. |
| 3 | "every eval run" includes the baseline | Eval runs also happen through the UI (`run_registry.py:335`), MCP `check_start` (`run_worker.py:50`), and `compare models`. | CHOE-74 scope is the CLI `check`/`run` only. UI/MCP are a follow-up (owner flag). |
| 4 | "web UI if it renders the comparison" | It does not. The UI `baseline` is a pinned-run `BaselineRef`, and `api_payloads` returns `"baseline": None`. | No web change. New key `no_skill_baseline` avoids the `baseline` name clash. |
| 5 | "the extra arm counts toward any existing cost cap" | The only USD cap is `compare` `max_spend_usd` (`compare/core.py:16`, default $5). `afinar check` has **no** USD cap. Per-case **token** budgets apply per arm. | The control is surfaced as `extra_cost_usd_this_run`. Tests pin that compare is unaffected and that control budget fails don't move the gate. No new cap. |
| 6 | Caliper "caches the control" | Caliper has no hash-keyed cache. `--ablate` saves an ordinary run once and `caliper compare` reads it by path (ADR 0015, `docs/CONTEXT.md` "Ablation"). | Afinar adds an automatic content-keyed cache. This is stricter than Caliper and matches its "pay once, reuse" intent. |
| 7 | Caliper compares tokens and wall time | Caliper excludes the judge's tokens and has **no** USD (ADR 0006). Afinar's `usage_totals` is agent + judge. | Report agent+judge (labelled `cost (agent+judge)`) and keep a single source of truth. Splitting out the judge is a follow-up. |
| 8 | Content hash of "prompts, fixtures, criteria" | `pack_fingerprint` hashes case specs and criteria but **not** fixture or golden bytes. | Add `inputs_sha256` over `evals/fixtures/**` and `evals/goldens/**`. Limitation: input files referenced from **outside** those dirs are covered by path only (through `pack_fingerprint`), not by bytes. |
| 9 | "mypy pinned 2.4.1 in pyproject.toml" | `pyproject.toml` dev extra says `mypy>=1.10`. The **pin** `rev: v2.4.1` is in `.pre-commit-config.yaml`. | Treat v2.4.1 as authoritative. Change neither file's mypy entry. |
| 10 | No-skill arm is "comparison only" (implies today it is) | On main, the legacy `--baseline`/`delta`/`try` control arm persists a **normal history row** with `gate_moved` inferred True. `baseline_arm` is not saved (`report.config` is overwritten at `gate.py:285`), so it can become the newest gate-moving row and drive Deploy. | The new default path uses `comparison_only=True`. The legacy paths are left as-is (owner flag). |
| 11 | Timeouts "reported with correct exit code" | Any task timeout aborts the whole arm as `HarnessError` exit 2 (`engine/task.py:429-433`). There is no per-case partial result. | Skill-arm timeout → exit 2 (existing). Control timeout → `unavailable/timeout`, gate exit unchanged. |

---

## 14. OWNER FLAGS

> ### 🚩 Commands that ALREADY exit 1 on skill-worse-than-no-skill on `main` (unchanged by CHOE-74)
> - **`afinar delta <baseline-skill> <pack>`**: `cmd_delta._finish_baseline` → `typer.Exit(comp.exit_code)`. Exit **1** if any case regresses vs no skill **or** vs the baseline skill, **or** activation is 0%.
> - **`afinar check <pack> --baseline`** and **`--baseline-skill PATH`**: `cmd_gate._run_baseline_gate` → `typer.Exit(comp.exit_code)`. Same rule. The skill's own gate green/red is **not** consulted.
> - **`afinar try <skill>`**: `cmd_try.try_cmd` → `typer.Exit(comp.exit_code)`. Same rule.
> - **MCP `baseline_compare` / `version_compare`**: return `exit_code: 1` in the payload (no process exit).
>
> ### ✅ Commands that follow the WARNING-only owner decision after CHOE-74
> - **`afinar check <pack>`** (default, no `--baseline`) and **`afinar run <pack>`**. Exit = skill gate only. Skill below no-skill → `WARNING: skill scored below no-skill baseline by X pts …` in CLI, JSON (`no_skill_baseline.warning` + stderr), and the history row.
>
> ### Other decisions the owner should confirm
> 1. `--baseline` is kept as a **strict legacy mode**, not an alias or no-op (exit semantics differ). Should it be deprecated in favour of default + warning later?
> 2. `--expect-fail` and `--case` skip the default baseline. Should sabotage self-tests ever pay for a control?
> 3. The UI, MCP `check_start`, and `compare models` do not run the default baseline in CHOE-74. Is that a follow-up ticket?
> 4. Legacy `--baseline`/`delta`/`try` control rows still persist as gate-moving runs on main (Discrepancy #10). Should those paths also be fixed to use `comparison_only=True`? That is a gate-behavior change, not an exit-code change.
> 5. CI cost: `.github/workflows/gate.yml` and the Docker default CMD (`check /pack`) now run the control on a cache miss, and CI runners usually start with an empty cache. Should CI pass `--no-baseline`? This spec does **not** change `gate.yml` or the Dockerfile.
