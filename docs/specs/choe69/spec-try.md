# CHOE-69 Bug 3: afinar try dead-ends

Implementation spec for **PR 3 of 3** in CHOE-69 (build order: guard → judge → **try**). Branch from `main` (verified at `ddf6861`). Builder: Composer 2.5. Reviewer: Grok 4.6 high. Brief option **A** (preview run).

> **Do NOT merge this PR.** Open it, get CI green, and stop. Merging needs Vignesh's explicit approval.

Every path, function, and constant below was checked against `main` at `ddf6861`. If a name here does not match the code, **stop and report it**. Do not guess, and do not create a look-alike.

---

## 0. Problem (from brief)

`afinar try` drafts 3 cases with status draft and no criteria, then exits 2.

### Root cause in the code

All of `try` lives in `src/afinar/cli/cmd_try.py` (118 lines). It is registered in `src/afinar/cli/tree.py:45,58` (`app.command("try")(try_cmd)`).

1. `_draft_cases_from_skill(skill_path)` (`cmd_try.py:17`) returns three dicts: `try-trigger`, `try-edge` (both `should_trigger: True`, `output_path: "output/reply.txt"`, `contains: []`), and `try-no-trigger` (`should_trigger: False`, `output_path: "output/hello.py"`, `contains: ["print"]`). None of them has a `status` key.
2. With `--write-cases`, `try_cmd` (`cmd_try.py:50`) dumps them straight to `evals/cases.yaml` with `yaml.safe_dump`. `PackCase.status` defaults to `"draft"` (`src/afinar/case_pack/models.py:91`), and `output_path` is not a `PackCase` field (it is silently dropped; the real field is `golden`). So every case is a draft with no criteria.
3. `try_cmd` then calls `run_baseline_comparison(skill_path, ...)` (`src/afinar/baseline.py:114`) with no `checks`, so each arm calls `run_check` → `expand_from_pack` → `suite_from_pack` (`src/afinar/case_pack/suites.py:119`), which finds no pinned cases and raises `_no_pinned_error` (`DRAFT_ONLY_MESSAGE`, exit 2). `run_baseline_comparison` returns `exit_code=2` and `try_cmd` exits 2.
4. Without `--write-cases`, on a skill that is not yet a pack (`is_skill_pack` false), `try_cmd` prints the drafts and exits 0 without running anything (the other dead end). If the folder **is** a pack, `try` runs the pack's existing cases, not the drafts.

Also relevant (existing machinery we reuse, do not rewrite):

- `run_check(..., checks=..., tryout=True)` (`src/afinar/gate.py:105`) builds a suite from in-memory check rows via `suite_from_checks(..., tryout=True, only_listed=True)` (`suites.py:269`), without reading pinned status. `_execute_check` sets `payload["tryout"] = True` and calls `persist_eval(..., tryout=True)`.
- A `should_trigger: True` case with no `output_path`, no `golden_path`, and no `contains` gets no golden and runs in `trigger_mode` (`suites.py:169-171`). `_case_from_check` (`src/afinar/case_pack/pins.py:154`) only calls `_persist_golden` (which writes files into the pack, or raises `PIN_NEEDS_EXPECTED`) when `should and (output_path or golden_path)`. So stripping `output_path` from the trigger drafts makes a preview that writes nothing into the pack.
- `afinar.deploy_gate.row_is_tryout(row, report)` (`deploy_gate.py:12`) and `infer_gate_moved(tryout=True, ...)` already treat tryout rows as non-official (gate not moved).
- **Gap:** `afinar.filing_gate.evaluate_filing_readiness` (`filing_gate.py:416`) does **not** look at `tryout`. A tryout row with an `arm` (or passed via `--before-run`/`--after-run`) is counted today. This PR closes that gap.
- Pinning: `afinar.case_pack.pin_checks(skill_path, checks)` (`pins.py:51`) upserts check rows into `evals/cases.yaml` as `status: pinned`, writes goldens under `evals/golden/` when `contains` is given, and raises `ValueError` (e.g. `PIN_NEEDS_EXPECTED`) or `SuiteError` on bad input.
- TTY detection: `afinar.cli.base._stdin_is_tty()` (`base.py:93`). Prompt idiom: `typer.prompt` / `typer.confirm` (see `cmd_agents.py:43-46`).

## 1. Target behavior

```
afinar try SKILL_DIR [existing flags] [--pin/--no-pin] [--expect ID=TEXT ...] [--no-run]
```

1. Validate `SKILL.md` exists (unchanged: exit 2 otherwise).
2. Draft 3 cases (`_draft_cases_from_skill`, unchanged).
3. Unless `--no-run`: run a **preview** = `run_baseline_comparison(skill_path, checks=<preview rows>, ...)` (with/without-skill arms, as today). It runs for loose skills and full packs alike; it never reads or requires `evals/cases.yaml` pinned status.
   - Every history row it writes is `tryout: true` (gate not moved, not an official gate result).
   - `afinar filing-ready` ignores those rows entirely (§2.3).
4. Show results, clearly labeled:
   - Text: first line `PREVIEW: drafted cases, not a gate result (not counted for filing-ready).` then `format_baseline_table(comp)`. If `comp.message` is set and `comp.exit_code == 1`, print it prefixed `Preview note: `.
   - JSON (`--json`): a single object (§2.2.6). No prompts in JSON mode.
5. Pin step (only if the preview did not hit a real error):
   - `--pin` (or legacy `--write-cases`): pin without prompting, using `--expect` for criteria.
   - `--no-pin`: never pin, never prompt.
   - Neither flag, stdin is a TTY, not `--json`: `typer.confirm("Pin these drafts to evals/cases.yaml?", default=False)`. If yes, for each `should_trigger` draft without an `--expect`, `typer.prompt(f"Expected text in output/reply.txt for {case_id} (blank = trigger-only)", default="", show_default=False)`.
   - Neither flag and not a TTY (CI) or `--json`: do not pin; print (text mode) `Not pinned. Re-run with --pin [--expect try-trigger=TEXT] to save these as pinned checks.`
   - Pinning writes all 3 drafts with `status: pinned`. A trigger draft with an expectation keeps `output_path` and gets `contains` (golden written). A trigger draft with no expectation is pinned **trigger-only** (no `output_path`, no golden). `try-no-trigger` is pinned as drafted. Then print `Pinned N check(s) in evals/cases.yaml. Run: afinar check <path>`.
6. Exit codes:
   - **0** after a completed preview, whether the preview table is green or red (regression / 0% activation), and whether or not anything was pinned.
   - **2** on a real error: no `SKILL.md`; preview `comp.exit_code == 2` (no harness/key, lock held, suite build error, workspace void, etc.; no pin step runs); bad `--expect` syntax or unknown id; `--expect` on `try-no-trigger`; `--pin` with `--no-pin`; pin write failure (`ValueError`/`AfinarError` from `pin_checks`).
   - Never 1. `try` no longer reports gate pass/fail.
7. `--no-run`: old dry-run behavior (print the drafts, no preview), then the pin step as above. Exit 0.

## 2. Design (exact)

### 2.1 `src/afinar/baseline.py::run_baseline_comparison` (313 lines → ~325)

Add one keyword parameter after `case_id`:

```python
checks: Sequence[Mapping[str, object]] | None = None,
```

(`from collections.abc import Mapping, Sequence`.) Behavior:

- If `case_id is not None and checks is not None`: `raise AfinarError("Pass case_id or checks, not both.", exit_code=2)`.
- If `checks is not None`: `if not checks: raise AfinarError("Need at least one check to run.", exit_code=2)`; set the local `checks = list(checks)` and `tryout = True`. Everything else (arms, `run_check(..., checks=checks, tryout=tryout)`, analysis) is unchanged.
- `case_id` path unchanged. Rename the existing local `checks = None` so it does not shadow the parameter (e.g. `run_checks`). Keep the docstring; add one line: "``checks`` runs these rows as a tryout (never a gate run)."

`run_check`'s `checks` parameter is `Sequence[Mapping[str, Any]]`; passing `list[Mapping[str, object]]` type-checks. Do **not** add `dict[str, Any]` anywhere.

### 2.2 `src/afinar/cli/cmd_try.py` (118 lines → ≤ 230)

Keep `_draft_cases_from_skill` exactly as is (same ids, prompts, keys). New module-level helpers (all typed, no `Any`, no `dict[str, Any]`):

1. `PREVIEW_LABEL = "PREVIEW: drafted cases, not a gate result (not counted for filing-ready)."`
2. `def _preview_checks(drafts: list[dict]) -> list[dict[str, object]]`: for each draft return `{"id", "prompt", "should_trigger", "files": []}` plus `"contains"` only when `should_trigger` is False and `contains` is non-empty. Never include `output_path` (keeps the preview side-effect-free; see §0).
3. `def _parse_expect(values: list[str] | None, drafts: list[dict]) -> dict[str, str]`: each value must be `ID=TEXT` with non-empty ID and TEXT after `.strip()` (split on the first `=`). ID must be a draft id with `should_trigger` True. Otherwise raise `AfinarError(..., exit_code=2)` with hint `Use --expect try-trigger=TEXT or --expect try-edge=TEXT.` Messages: `Bad --expect {value!r}: use ID=TEXT.`, `Unknown --expect id {id!r}.`, `--expect is only for trigger drafts; {id} should not trigger.`
4. `def _pin_rows(drafts: list[dict], expect: Mapping[str, str]) -> list[dict[str, object]]`: for trigger drafts: `{"id", "prompt", "should_trigger": True, "files": []}` plus, if `id in expect`, `"output_path": draft["output_path"]` and `"contains": expect[id]`. For `try-no-trigger`: `{"id", "prompt", "should_trigger": False, "files": [], "output_path": draft["output_path"], "contains": draft["contains"]}`.
5. `def _pin_drafts(skill_path: Path, rows: list[dict[str, object]]) -> int`: `from afinar.case_pack import pin_checks`; call `pin_checks(skill_path, [dict(r) for r in rows])`; on `ValueError as exc` raise `AfinarError(str(exc), hint="Pass --expect ID=TEXT for trigger drafts, or pin them trigger-only.", exit_code=2) from exc`. `AfinarError` (incl. `SuiteError`) propagates. Return `len(rows)`. **No `except Exception`.**
6. `def _decide_pin(pin: bool | None, *, machine: bool) -> bool | None`: return `pin` if not None; `None` if `machine` or not `base._stdin_is_tty()` (meaning "not pinned, print hint"); otherwise `typer.confirm("Pin these drafts to evals/cases.yaml?", default=False)`.

`try_cmd` signature: keep every existing parameter, name, and default. Add:

```python
pin: bool | None = typer.Option(
    None, "--pin/--no-pin",
    help="After the preview, save the drafts as pinned checks (CI: --pin). Default: ask on a TTY, skip otherwise.",
),
expect: list[str] | None = typer.Option(
    None, "--expect",
    help="Expected output text for a trigger draft, as ID=TEXT (repeatable). Used when pinning.",
),
no_run: bool = typer.Option(False, "--no-run", help="Only draft; skip the preview run."),
```

Change the `--write-cases` help to `Same as --pin (kept for older scripts).` Its param name and default stay. Effective pin flag: if `write_cases and pin is False` → `AfinarError("--write-cases conflicts with --no-pin.", exit_code=2)`; else `pin = True if write_cases else pin`.

Flow of `try_cmd` (replace the body after `_bind_key_env`/root/skill_path/`SKILL.md` check, which stay):

1. `drafts = _draft_cases_from_skill(skill_path)`; `expect = _parse_expect(expect, drafts)` inside a `try/except AfinarError as exc: _exit_with_error(exc, machine=machine)`. Do this **before** the preview so bad flags fail fast with exit 2.
2. If `no_run`: text mode prints `Draft cases (dry run, nothing ran):` and the existing `  {id}: {prompt[:80]}…` lines; JSON mode collects `comparison = None`.
3. Else `comp = run_baseline_comparison(skill_path, harness=..., sandbox=..., model=..., timeout=..., no_judge=..., source="cli", checks=_preview_checks(drafts))`, wrapped in `try/except AfinarError` → `_exit_with_error`.
   - If `comp.exit_code == 2`: text mode prints `PREVIEW_LABEL`, then `comp.message` (markup=False); JSON emits the §2.2.6 object with `"exit_code": 2`, `"pinned": []`. `raise typer.Exit(2)`. No pin step.
   - Else text mode prints `PREVIEW_LABEL`, `format_baseline_table(comp)`, and, if `comp.exit_code == 1 and comp.message`, `f"Preview note: {comp.message}"`. Note `format_baseline_table` already appends `comp.message`; to avoid printing it twice, print the table built from `dataclasses.replace(comp, message=None)`.
4. `decision = _decide_pin(pin, machine=machine)`. If `True`: `count = _pin_drafts(skill_path, _pin_rows(drafts, expect))` (wrapped in `try/except AfinarError` → `_exit_with_error`), then text: `Pinned {count} check(s) in evals/cases.yaml. Run: afinar check {skill_path}`. Interactive prompts for missing expectations happen **only** when `pin is None` and the user confirmed (i.e. via `_decide_pin`'s confirm), never with `--pin`. If `None`: text prints the "Not pinned. Re-run with --pin ..." hint. If `False`: print nothing.
5. JSON mode emits once at the end (§2.2.6) then `raise typer.Exit(0)`. Text mode `raise typer.Exit(0)`.

6. JSON shape (build as `dict[str, object]`):

```json
{
  "preview": true,
  "gate": null,
  "counts_for_filing": false,
  "drafts": [ ...the 3 draft dicts... ],
  "comparison": <comp.to_dict()> | null,
  "pinned": ["try-trigger", "try-edge", "try-no-trigger"] | [],
  "exit_code": 0
}
```

Remove the now-unused `is_skill_pack` import only if nothing else uses it in the file; the existing test `test_try_cmd_loose_skill_dry_run` monkeypatches `cmd_try.is_skill_pack`, so **keep the import** (`monkeypatch.setattr` on a missing attribute fails). Also keep the `project_root`, `resolve_user_path`, and `run_baseline_comparison` names imported at module level (tests patch them there).

Module docstring: `"""CLI: afinar try — draft eval cases from SKILL.md, preview them, optionally pin."""`. Docstring of `try_cmd`: `"""Draft three eval cases, run a with/without preview (not a gate), then offer to pin them."""`

### 2.3 `src/afinar/filing_gate.py::evaluate_filing_readiness` (586 lines; must stay ≤ 600)

- `from afinar.deploy_gate import row_is_tryout` (check for an import cycle: `deploy_gate` must not import `filing_gate`; on `main` it does not).
- Replace `raw_run_rows = [r for r in rows if r.get("kind", "run") == "run"]` with two lists: `all_runs = [...same filter...]`, `raw_run_rows = [r for r in all_runs if not row_is_tryout(r)]`, `skipped_previews = len(all_runs) - len(raw_run_rows)`.
- `all_run_ids` is built from `raw_run_rows` (tryout excluded), so `--before-run <preview id>` / `--after-run <preview id>` fails `_validate_inputs` with the existing "Unknown run id" error (exit 2). Do not change that message.
- After `warnings` is built, if `skipped_previews`: append `f"Ignored {skipped_previews} preview/tryout run(s); they never count toward filing."`.
- Do not change `FilingReportDict`, `_resolve_arm`, `_bucket_for`, or `human_verdict` handling. Net growth ≤ 8 lines. If the file would exceed 600 lines, **stop and report**; do not split the module in this PR.

### 2.4 Nothing else in `src/`

No change to `gate.py`, `history.py`, `deploy_gate.py`, `case_pack/*`, `pack_edit.py`, `engine/*`. Tryout persistence already exists.

## 3. Files to change (exact)

| File | Change |
|------|--------|
| `src/afinar/cli/cmd_try.py` | §2.2 |
| `src/afinar/baseline.py` | §2.1 |
| `src/afinar/filing_gate.py` | §2.3 |
| `tests/test_delta_try_cli.py` | §5.1, §5.2 |
| `tests/test_baseline.py` | §5.3 |
| `tests/test_filing_gate.py` | §5.4 |
| `docs/quickstart.md` | line 95: replace `afinar try ~/.claude/skills/your-skill --write-cases` with `afinar try ~/.claude/skills/your-skill` and add one line: `In CI: afinar try <skill> --pin --expect try-trigger="<text>"`. One sentence: "`try` runs a preview (not a gate result) and offers to pin the drafts." |
| `CHANGELOG.md` | Unreleased → Fixed: "`afinar try` no longer dead-ends with exit 2: it previews the drafted cases (labeled preview, never a gate pass/fail, ignored by `filing-ready`), then offers to pin them (`--pin/--no-pin`, `--expect ID=TEXT`). `--write-cases` is now the same as `--pin`. (CHOE-69)" |

## 4. Implementation order (run the listed tests after each step)

1. **Tests first** (test-driven-vibe): write §5.3, §5.4, and §5.2 tests; confirm they fail for the right reason. `pytest -q tests/test_baseline.py tests/test_filing_gate.py tests/test_delta_try_cli.py`.
2. `baseline.py` (§2.1). Run `pytest -q tests/test_baseline.py tests/test_baseline_cli.py tests/test_delta_try_cli.py`.
3. `filing_gate.py` (§2.3). Run `pytest -q tests/test_filing_gate.py tests/test_filing_ready_cli.py tests/test_filing_is_read_only.py`.
4. `cmd_try.py` (§2.2) and the §5.1 edits. Run `pytest -q tests/test_delta_try_cli.py tests/test_public_imports.py tests/test_docs.py`.
5. Docs + CHANGELOG. Run `pytest -q tests/test_docs.py`.
6. Full gate:
   ```bash
   ruff check && ruff format --check
   mypy src shim/skillgate-ai/src
   pytest -q
   pytest -q -m "not integration" --cov
   afinar check skills/pdf
   afinar check skills/pdf-sabotaged --expect-fail
   ```
7. Manual smoke (record the output in the PR body): copy `skills/pdf/SKILL.md` into a temp dir `/tmp/try-smoke/demo/`; run `afinar try /tmp/try-smoke/demo --no-pin` (expect `PREVIEW:` line, exit 0, or exit 2 with a clear message if no harness/key, which is acceptable for the smoke), then `afinar try /tmp/try-smoke/demo --no-run --pin --expect try-trigger=hello`, then `afinar check /tmp/try-smoke/demo` must **not** print `No checks to run: ... status: draft`.

## 5. Tests (exact names)

Existing try tests (from `grep -n "def test_" tests/test_delta_try_cli.py`): `test_finish_baseline_json_exits_with_code`, `test_delta_rejects_non_pack`, `test_draft_cases_from_skill_md`, `test_try_requires_skill_md`, `test_try_cmd_loose_skill_dry_run`, `test_try_cmd_write_cases`, `test_delta_rejects_baseline_without_skill_md`. Also `tests/test_public_imports.py::test_cli_command_order` (`"try"` in `TOP_COMMANDS`) and `::test_entry_points_unchanged`.

New CLI tests use `runner.invoke(app, ["try", str(skill), ...])` with `monkeypatch.setattr(cmd_try, "project_root", lambda: tmp_path)` and `monkeypatch.setattr(cmd_try, "run_baseline_comparison", fake)` where `fake(*a, **k)` records `k` and returns a `BaselineComparison` (same construction as the existing tests). Skill fixture: `tmp_path / "demo"` with `SKILL.md` = `"---\nname: demo\ndescription: d\n---\n# Demo\n- First rule\n"`. TTY: `monkeypatch.setattr(base, "_stdin_is_tty", lambda: <bool>)` with `import afinar.cli.base as base`.

### 5.1 Existing tests: required edits (only these two)

Both call `cmd_try.try_cmd(...)` directly, so the new Typer params would receive `OptionInfo` objects (truthy). Add explicit kwargs only; change no assertion.

- `test_try_cmd_loose_skill_dry_run`: add `pin=False, expect=None, no_run=True`. Still exits 0.
- `test_try_cmd_write_cases`: add `pin=None, expect=None, no_run=False`. Still exits 0 and `evals/cases.yaml` exists. (It now goes through `pin_checks`.) If `pin_checks` rejects the `loose-skill` fixture (SKILL.md is `# Title\n` with no frontmatter), **stop and report**; do not change the fixture without saying so in the PR.

All other existing tests must pass **unchanged**.

### 5.2 New tests in `tests/test_delta_try_cli.py`

1. `test_try_preview_passes_draft_checks_without_output_path`: `--no-pin`. `k["checks"]` ids are `["try-trigger", "try-edge", "try-no-trigger"]`; no row has `output_path`; `try-no-trigger` row has `contains == ["print"]`; exit 0; stdout starts with / contains `PREVIEW:`; `not (skill / "evals" / "cases.yaml").exists()`; `not (skill / "evals" / "golden").exists()`.
2. `test_try_preview_exit_0_when_comparison_red`: fake returns `exit_code=1, regression=True, message="Regression: x"`; `--no-pin`. Exit 0; `"Preview note: Regression: x"` in stdout; the message appears exactly once.
3. `test_try_preview_exit_2_on_real_error_skips_pin`: fake returns `exit_code=2, message="No harness"`; `--pin`. Exit 2; `"No harness"` in output; `cases.yaml` not written.
4. `test_try_non_tty_without_flag_does_not_pin`: `_stdin_is_tty` → False, no pin flag. Exit 0; `"--pin"` in stdout; no `cases.yaml`.
5. `test_try_pin_writes_pinned_cases_with_expect`: `--pin --expect try-trigger=hello`. Exit 0. `load_case_pack(skill)` (from `afinar.case_pack`): all 3 cases `status == "pinned"`; `try-trigger.contains == ["hello"]` and `golden is not None`; `try-edge.golden is None` and `contains == []`; `try-no-trigger.should_trigger is False`.
6. `test_try_pinned_drafts_build_a_suite`: after test 5's setup, `suite_from_pack(load_case_pack(skill), str(skill))` does not raise and has 3 tasks (proves the `DRAFT_ONLY` dead end is gone).
7. `test_try_write_cases_is_pin`: `--write-cases` (no other pin flag) writes pinned cases, exit 0.
8. `test_try_write_cases_with_no_pin_exits_2`.
9. `test_try_expect_without_equals_exits_2`: `--expect hello`; exit 2; fake **not** called.
10. `test_try_expect_unknown_id_exits_2`: `--expect nope=x`; exit 2.
11. `test_try_expect_on_no_trigger_draft_exits_2`: `--expect try-no-trigger=x`; exit 2.
12. `test_try_interactive_confirm_pins`: TTY → True; `input="y\nhello\n\n"`. Exit 0; `try-trigger.contains == ["hello"]`, `try-edge` trigger-only, all pinned.
13. `test_try_interactive_decline_writes_nothing`: TTY → True; `input="n\n"`. Exit 0; no `cases.yaml`.
14. `test_try_json_is_preview_and_never_prompts`: TTY → True, `--json`, no pin flag, `input=""`. Exit 0; parsed JSON has `preview is True`, `gate is None`, `counts_for_filing is False`, `pinned == []`, `comparison["exit_code"]` equals the fake's code; no prompt text in stdout.
15. `test_try_no_run_skips_preview`: `--no-run --no-pin`; fake not called; exit 0; `try-trigger` in stdout.

### 5.3 New tests in `tests/test_baseline.py`

16. `test_run_baseline_comparison_checks_run_as_tryout`: monkeypatch `afinar.baseline.run_check` with a fake that records kwargs and returns `CheckResult(report=None, exit_code=0)`. Call with `checks=[{"id": "a", "prompt": "p", "should_trigger": True, "files": []}]`. Each recorded call has `tryout is True` and `checks == [that row]`; 2 calls (none + skill).
17. `test_run_baseline_comparison_rejects_case_id_and_checks`: `pytest.raises(AfinarError)` with `exit_code == 2`.
18. `test_run_baseline_comparison_rejects_empty_checks`: `checks=[]` → `AfinarError`, exit 2.

### 5.4 New tests in `tests/test_filing_gate.py` (reuse `_pack`, `_task`, `_run`, `_write`, `_ready_rows`)

19. `test_filing_ignores_tryout_rows`: start from `_ready_rows()` (ready); append three `_run(..., arm="after")` rows with `[_task("g", passed=False)]` and set `row["tryout"] = True` on each. `report.ready is True`; `report.arms["after"]["g"].counted == 3` (unchanged); one warning contains `"Ignored 3 preview/tryout run(s)"`.
20. `test_filing_ignores_tryout_flag_in_report`: same, but the flag is `row["report"]["tryout"] = True` (how `gate._execute_check` writes it). Same assertions.
21. `test_filing_before_run_rejects_tryout_run_id`: a tryout row `p1`; `evaluate_filing_readiness(root, before_runs=["p1"])` raises `AfinarError` with `exit_code == 2`.

### 5.5 Existing tests that must pass **unchanged**

All of `tests/test_filing_gate.py`, `tests/test_filing_ready_cli.py`, `tests/test_filing_is_read_only.py`, `tests/test_deploy_gate.py`, `tests/test_baseline.py`, `tests/test_baseline_cli.py`, `tests/test_public_imports.py` (incl. `test_entry_points_unchanged`, `test_cli_command_order`), `tests/test_rename_shim.py`, `tests/test_rename_allowlist.py`, `tests/test_docs.py`, `tests/test_audit_ratchets.py`. If one fails, **stop and report. Do not edit it.**

## 6. Hard constraints (ratchets and caps). **Never raise a cap.**

- `tests/test_audit_ratchets.py::test_broad_excepts_are_documented_boundaries`: cap **15**; `main` is at **exactly 15**. Add **zero** `except Exception` lines in `src/afinar/`. Catch `AfinarError` and `ValueError` only.
- `tests/test_audit_ratchets.py::test_dict_any_line_budget`: cap **500**; `main` is at **exactly 500**. Add **zero** lines containing `dict[str, Any]` in `src/afinar/`. Use `dict[str, object]`, `Mapping[str, object]`, or the existing bare `list[dict]` of `_draft_cases_from_skill`. Do not move existing `dict[str, Any]` lines around to make room.
- `test_no_source_module_over_600_lines`: `filing_gate.py` is at 586; stay ≤ 600.
- **Never edit the numbers** `15`, `500`, `600` (or any other cap) in `tests/test_audit_ratchets.py`, and never skip/xfail a ratchet test.
- `tests/test_rename_allowlist.py`: changed/new code must not contain `skillgate` (any case); never add entries to `tests/rename_allowlist.txt`.
- `mypy src shim/skillgate-ai/src` passes with no new `# type: ignore`. `ruff check` and `ruff format --check` clean.

## 7. DO NOT TOUCH

- `pyproject.toml` `[project.scripts]` and everything under `shim/skillgate-ai/` (no alias changes, see §9).
- `src/afinar/gate.py`, `src/afinar/history.py`, `src/afinar/deploy_gate.py`, `src/afinar/case_pack/` (all files), `src/afinar/pack_edit.py`, `src/afinar/engine/`, `src/afinar/judge*/`, `src/afinar/workspace_guard*.py` (PRs 1 and 2 own those).
- `src/afinar/cli/tree.py` (command name and order stay `"try"`), `src/afinar/cli/cmd_delta.py`, `src/afinar/cli/cmd_filing.py`.
- `_draft_cases_from_skill` behavior and draft ids/prompts.
- `FilingReportDict` / `FilingReport` fields and the `filing-ready` exit codes.
- `src/afinar/mcp/`, `src/afinar/web_static/`, `web/`.
- `tests/test_audit_ratchets.py`, `tests/rename_allowlist.txt`, `tests/test_rename_allowlist.py`, `tests/test_public_imports.py`.
- Do **not** merge the PR. Do not push to `main`.

## 8. Acceptance criteria

- [ ] `afinar try <skill>` on a skill with only `SKILL.md` runs a preview of the 3 drafts (with/without arms) without requiring or writing `evals/cases.yaml` or `evals/golden/`.
- [ ] Output is labeled `PREVIEW: ... not a gate result (not counted for filing-ready).`; JSON has `preview: true`, `gate: null`, `counts_for_filing: false`.
- [ ] History rows from the preview are `tryout: true` (gate not moved).
- [ ] `afinar filing-ready` ignores tryout rows (not counted, not listed as unassigned, not accepted via `--before-run/--after-run`), with a warning that says how many were ignored.
- [ ] Exit 0 after a completed preview, red or green; exit 2 only on real errors (§1.6); never 1.
- [ ] TTY: confirm + per-trigger-draft expected-text prompts. CI: `--pin` / `--no-pin` + `--expect ID=TEXT`; no prompts when not a TTY or `--json`.
- [ ] Pinned drafts are `status: pinned`; `afinar check <skill>` afterwards no longer fails with `No checks to run: ... status: draft`.
- [ ] `--write-cases` still works (now = `--pin`).
- [ ] `except Exception` count still 15; `dict[str, Any]` count still 500; no cap edited; `filing_gate.py` ≤ 600 lines.
- [ ] All §5 tests pass; full gate in §4 step 6 green; smoke output in the PR body.
- [ ] PR title `CHOE-69 Bug 3: afinar try previews drafts and offers to pin (PR 3 of 3)`; body links the brief and lists §10 for Vignesh. **Not merged.**

## 9. Entry point / `skillgate` alias (brief "Also")

- `pyproject.toml` `[project.scripts]` defines **only** `afinar = "afinar.cli:app"`; `tests/test_public_imports.py::test_entry_points_unchanged` pins that. The `try` command is exercised by tests through `afinar.cli.tree.app` (`tests/test_delta_try_cli.py`), i.e. the `afinar` entry point.
- The legacy `skillgate` and `skillgate-ai` commands exist **only** in the compat shim: `shim/skillgate-ai/pyproject.toml:41-42` (`_skillgate_ai_cli:main`), which delegates to `afinar`. Troy's `skillgate try` runs went through the shim, so they hit the same `cmd_try.try_cmd`.
- **Do not add or remove any alias or entry point** in this PR.

## 10. Brief vs code

- **T1: "drafts 3 cases with status draft and no criteria, then exits 2."** Accurate, but only on the `--write-cases` path (or when the folder already is a pack whose cases are all drafts). The drafts have no `status` key (default `draft`), and their `output_path` key is not a `PackCase` field, so it is dropped on load. Without `--write-cases` on a loose skill, `try` exits 0 having run nothing; on an existing pack it runs the pack's cases, not the drafts. Option A fixes all three paths by always previewing the drafts themselves via `checks=`.
- **T2: "never written as a counted history arm for filing-ready."** Today `filing_gate` does not look at `tryout`, so a tryout row with an `arm` (or named via `--before-run/--after-run`) **is** counted. This spec excludes **all** tryout rows from filing-ready, which also covers single-check tryouts started from the local UI (`api_runs.py` `tryout` flag). That matches `deploy_gate`, which already treats tryouts as non-official. **Vignesh: confirm.** The narrower alternative (mark only `try` previews with a new history field) would need changes to `gate.py`/`history.py`, which this spec keeps out of scope.
- **T3: "run the drafted cases."** The trigger drafts have no criteria, so the preview scores them trigger-only (did the skill activate, with vs without). `try-no-trigger` is scored on not triggering. The `--expect` criteria are applied when pinning, not in the preview, so the preview never writes goldens into the user's skill folder. It does append tryout rows to `<skill>/evals/history/`, as every run does.
- **T4: "prompt the user to pin the drafts (add criteria and set status)."** "Criteria" here is the expected output text (`contains` + golden) for trigger drafts. A trigger draft pinned with no expectation becomes a trigger-only pinned case (valid today; `suite_from_pack` scores it in `trigger_mode`). Judge questions or tool checks are not prompted; users add those with the existing `afinar` case/judge commands.
- **T5: `--write-cases`.** Kept for older scripts and `docs/quickstart.md`, redefined as `--pin` because its old output (unpinned drafts) is the dead end itself.
- **T6: exit codes.** Today `try` can exit 1 (regression or 0% activation from `run_baseline_comparison`). Per the brief, a preview is never a gate result, so 1 becomes 0 with a `Preview note:` line. Users who want a gating with/without comparison still have `afinar check --baseline` and `afinar delta` (unchanged).
