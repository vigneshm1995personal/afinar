"""Run an eval suite through a harness and score every task."""

from __future__ import annotations

import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from afinar.advice import FixAdvice, advise_task
from afinar.compat_env import env_str
from afinar.compat_paths import WORKSPACE_STATE_DIRNAME
from afinar.engine.adherence import stabilize_adherence_review
from afinar.engine.models import KILL_FAILURE, SKIP_FAILURE, TaskReport
from afinar.engine.verdict import (
    _apply_tool_failures,
    _live_verdict,
    _maybe_explain_fail,
    _no_trigger_skipped_judge,
    _resolve_task_spec,
    _run_outcome_judge,
    _why_expected_output,
)
from afinar.errors import HarnessError, SuiteError, timeout_harness_error
from afinar.harness import (
    Harness,
    HarnessResult,
    _write_selection,
    cannot_run_message,
    is_live_harness,
    usage_limit_message,
)
from afinar.harness.messages import raise_if_never_started
from afinar.ingest import Skill
from afinar.judge import Judge
from afinar.live import KILL, CheckAborted, RunControl
from afinar.pack import resolve_input_file
from afinar.sandbox import Sandbox, prepare_workspace
from afinar.scorers import RunArtifacts, Score, score_task
from afinar.suite import SuiteSpec, TaskSpec
from afinar.tool_checks import score_tool_checks, tool_check_failures
from afinar.workspace_guard import guard_harness_run, protected_roots_for


def task_timeout_sec(
    task: TaskSpec,
    spec: SuiteSpec,
    timeout_override: int | None = None,
) -> int:
    if timeout_override is not None:
        return timeout_override
    env_override = env_task_timeout_sec()
    if env_override is not None:
        return env_override
    return task.timeout_sec or spec.timeout_sec


def env_task_timeout_sec() -> int | None:
    raw = env_str("TASK_TIMEOUT_SEC")
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    if value <= 0:
        return None
    return value


def _seed_skill_selection(workspace: Path, expect_skill: str | None) -> None:
    """Pin a skill for trigger checks. Leave the catalog open for no-trigger."""
    if expect_skill is None:
        target = workspace / WORKSPACE_STATE_DIRNAME / "selected.json"
        if target.is_file():
            target.unlink()
        return
    _write_selection(workspace, expect_skill)


def _missing_golden_report(task: TaskSpec, skill_root: Path | None) -> TaskReport | None:
    from afinar.case_pack import MISSING_GOLDEN_REASON, task_missing_golden

    if skill_root is None or not task_missing_golden(skill_root, task.id):
        return None
    return TaskReport(
        task_id=task.id,
        prompt=task.prompt,
        expect_skill=task.expect_skill,
        passed=False,
        scores=[],
        selected_skill=None,
        failures=[MISSING_GOLDEN_REASON],
    )


def _skill_arm_from_config(run_config: Mapping[str, Any] | None) -> str:
    if not run_config:
        return "with"
    arm = str(run_config.get("skill_arm") or "with").strip().lower()
    return arm if arm in {"with", "none"} else "with"


def _stage_workspace(
    task: TaskSpec,
    skills: list[Skill],
    harness: Harness,
    sandbox: Sandbox,
    *,
    root: Path,
    suite_dir: Path,
    skill_root: Path | None,
    pack_root: Path | None = None,
    run_config: Mapping[str, Any] | None = None,
) -> tuple[list[tuple[Path, str]], Any]:
    copies: list[tuple[Path, str]] = []
    for item in task.files:
        rel = str(item.src).replace(chr(92), "/").lstrip("/")
        if rel.startswith("evals/goldens/"):
            continue
        src = resolve_input_file(
            item.src,
            skill_root=skill_root,
            root=root,
            suite_dir=suite_dir,
            pack_root=pack_root,
        )
        if src is None or not src.is_file():
            raise SuiteError(
                f"Couldn't find {item.src} (listed as an input file for {task.id}).",
                hint="Add the file under evals/fixtures/, or remove it from this check.",
            )
        copies.append((src, item.dest))
    skill_arm = _skill_arm_from_config(run_config)
    staged = [] if (skill_arm == "none" or task.expect_skill is None) else skills
    from afinar.harness import claude_native_skills_enabled
    from afinar.workspace_outputs import snapshot_workspace

    prepare_workspace(
        sandbox.workspace,
        staged,
        copies,
        stage_claude_native=harness.name == "claude" and claude_native_skills_enabled(),
    )
    state_dir = sandbox.workspace / WORKSPACE_STATE_DIRNAME
    mode = state_dir / "mode"
    if skill_arm == "none":
        mode.unlink(missing_ok=True)
        _write_selection(sandbox.workspace, None)
    elif task.trigger_mode:
        state_dir.mkdir(parents=True, exist_ok=True)
        mode.write_text("trigger\n", encoding="utf-8")
        (state_dir / "selected.json").unlink(missing_ok=True)
    else:
        _seed_skill_selection(sandbox.workspace, task.expect_skill)
    return copies, snapshot_workspace(sandbox.workspace)


def _raise_if_run_blocked(result: HarnessResult, *, timeout: int) -> HarnessResult:
    run_block_msg = cannot_run_message(
        result.stdout or "", result.stderr or "", result.transcript or ""
    )
    if run_block_msg:
        stdout, stderr, transcript = (
            result.stdout or "",
            result.stderr or "",
            result.transcript or "",
        )
        from afinar.harness.messages import auth_failure_message

        if auth_failure_message(stdout, stderr, transcript):
            hint = "Run `afinar login`."
        elif usage_limit_message(stdout, stderr, transcript):
            hint = "Wait until the agent quota resets, then retry."
        else:
            hint = "Pick an available model, then retry."
        diagnostics = None
        if auth_failure_message(stdout, stderr, transcript):
            from afinar.harness.diagnostics import AuthFailureCapture, build_auth_diagnostics
            from afinar.sandbox import _sandbox_env

            capture = AuthFailureCapture(
                harness="unknown",
                returncode=result.returncode,
                command=[],
                child_env=_sandbox_env(None),
                prompt="",
                stdout=stdout,
                stderr=stderr,
                transcript=transcript,
            )
            diagnostics = build_auth_diagnostics(capture)
        raise HarnessError(
            run_block_msg,
            hint=hint,
            exit_code=2,
            diagnostics=diagnostics,
        )
    return result


def _task_usage(control: RunControl | None, result: HarnessResult) -> dict[str, Any] | None:
    if control is not None:
        if result.usage is not None:
            control.note_usage(result.usage)
        return control.usage_dict()
    if result.usage is not None and result.usage.known:
        return result.usage.to_dict()
    return None


def _judge_task(
    task: TaskSpec,
    *,
    artifacts: RunArtifacts,
    result: HarnessResult,
    scores: list[Score],
    skills: list[Skill],
    harness: Harness,
    judge: Judge | None,
    skill_root: Path | None,
    spans: Any,
    steps: Any,
    errors: Any,
    had_path: Any,
    file_baseline: Any,
    run_config: Mapping[str, Any] | None = None,
) -> tuple[bool | None, list[str], Any, bool]:
    tool_failures = tool_check_failures(scores)
    skill_arm = _skill_arm_from_config(run_config)
    if skill_arm == "none":
        trigger_passed = True
        det_scores = [s for s in scores if s.scorer != "skill_trigger"]
    else:
        trigger_passed = all(s.passed for s in scores if s.scorer == "skill_trigger")
        det_scores = scores
    det_passed = all(s.passed for s in det_scores)
    det_failures = [s.headline or s.detail for s in det_scores if not s.passed]
    review = False
    passed: bool | None
    if task.expect_skill is None:
        judged = _no_trigger_skipped_judge(judge) if is_live_harness(harness.name) else None
        passed, failures = det_passed, det_failures
        passed, failures, judged = _apply_tool_failures(passed, failures, judged, tool_failures)
    elif is_live_harness(harness.name):
        judged, mismatch, golden_payload, actual_payload = _run_outcome_judge(
            task,
            artifacts,
            result,
            scores,
            harness.name,
            skill_root=skill_root,
            path={"steps": steps, "errors": errors, "had_path": had_path},
            judge=judge,
            spans=spans,
            skill_instructions=skills[0].body if skills else None,
            file_baseline=file_baseline,
        )
        if isinstance(judged, dict):
            judged = stabilize_adherence_review(judged, scores)
            from afinar.case_pack import case_for_task, load_case_pack
            from afinar.tool_evidence import reconcile_tool_covered_extras

            spec = None
            if skill_root is not None:
                pack = load_case_pack(skill_root)
                case = case_for_task(pack, task.id)
                spec = _resolve_task_spec(skill_root, pack, case)
            judged = reconcile_tool_covered_extras(
                judged,
                scores,
                tool_checks=task.tool_checks,
                extras=spec.extras if spec is not None else None,
            )
        passed, failures, judged = _live_verdict(
            judged,
            task.expect_skill,
            det_passed=det_passed,
            det_failures=det_failures,
            mismatch=mismatch,
            trigger_passed=trigger_passed,
        )
        passed, failures, judged = _apply_tool_failures(passed, failures, judged, tool_failures)
        review = bool(passed) and bool(isinstance(judged, dict) and judged.get("review"))
        judged = _maybe_explain_fail(
            judge,
            passed is True,
            failures,
            judged,
            check=task.prompt,
            transcript_tail=result.transcript,
            expected_output=_why_expected_output(
                task,
                golden_payload,
                skill_name=skills[0].name if skills else None,
            ),
            actual_output=actual_payload,
        )
    else:
        judged = None
        passed, failures = det_passed, det_failures
        passed, failures, judged = _apply_tool_failures(passed, failures, judged, tool_failures)
    return passed, failures, judged, review


def _combined_usage(
    task_usage: Mapping[str, Any] | None,
    judged: Any,
    result: HarnessResult,
    run_config: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    from afinar.usage import combine_task_usage

    cfg_model = (run_config or {}).get("model") if isinstance(run_config, dict) else None
    judge_block = (run_config or {}).get("judge") if isinstance(run_config, dict) else None
    judge_model = (
        str(judge_block.get("model")).strip()
        if isinstance(judge_block, dict) and judge_block.get("model")
        else None
    )
    from afinar.harness import AUTH_CLI_LOGIN

    used_model = (result.model or "").strip() or None
    agent_model = used_model or (str(cfg_model).strip() if cfg_model else None)
    return combine_task_usage(
        task_usage,
        judged,
        agent_model=agent_model,
        judge_model=judge_model,
        agent_subscription=getattr(result, "auth_mode", None) == AUTH_CLI_LOGIN,
    )


def _task_advice(
    task: TaskSpec,
    scores: list[Score],
    skills: list[Skill],
    result: HarnessResult,
    *,
    reference: Skill | None,
    sibling_prompts: list[str] | None,
    judged: Any,
) -> FixAdvice | None:
    primary = skills[0] if skills else None
    if not primary:
        return None
    return advise_task(
        task,
        scores,
        primary,
        result.trigger.selected_skill,
        reference=reference,
        sibling_prompts=sibling_prompts,
        returncode=result.returncode,
        stderr=result.stderr or "",
        judge=judged,
    )


def _score_and_judge_task(
    task: TaskSpec,
    *,
    sandbox: Sandbox,
    result: HarnessResult,
    skills: list[Skill],
    harness: Harness,
    judge: Judge | None,
    skill_root: Path | None,
    file_baseline: Any,
    run_config: Mapping[str, Any] | None = None,
) -> tuple[list[Score], Any, bool | None, list[str], Any, bool, Any]:
    from afinar.workspace_outputs import persist_harness_answer

    persist_harness_answer(sandbox.workspace, result.stdout or "")
    artifacts = RunArtifacts(
        workspace=sandbox.workspace,
        trigger=result.trigger,
        stdout=result.stdout,
        stderr=result.stderr,
    )
    scores = score_task(task, artifacts, skills=skills)
    spans = getattr(result, "spans", None) or _spans_from_transcript(result.transcript)
    scores = [
        *scores,
        *score_tool_checks(task, sandbox.workspace, spans=spans, transcript=result.transcript),
    ]
    from afinar.metrics import count_path_steps

    steps, errors, had_path = count_path_steps(spans, result.transcript)
    passed, failures, judged, review = _judge_task(
        task,
        artifacts=artifacts,
        result=result,
        scores=scores,
        skills=skills,
        harness=harness,
        judge=judge,
        skill_root=skill_root,
        spans=spans,
        steps=steps,
        errors=errors,
        had_path=had_path,
        file_baseline=file_baseline,
        run_config=run_config,
    )
    return scores, spans, passed, failures, judged, review, file_baseline


def _harness_result_or_skip(
    task: TaskSpec,
    harness: Harness,
    sandbox: Sandbox,
    skills: list[Skill],
    timeout: int,
    control: RunControl | None,
    *,
    protected_roots: Sequence[Path] = (),
) -> tuple[HarnessResult | None, TaskReport | None]:
    try:
        result: HarnessResult = harness.run(sandbox, task.prompt, skills, timeout)
    except CheckAborted as exc:
        return None, _skipped_report(task, KILL_FAILURE if exc.reason == KILL else SKIP_FAILURE)
    except HarnessError:
        if control is None or (stop := control.user_stop) is None:
            raise
        return None, _skipped_report(task, KILL_FAILURE if stop == KILL else SKIP_FAILURE)
    except subprocess.TimeoutExpired as exc:
        blocked = timeout_harness_error(exc, timeout_sec=timeout)
        if blocked is not None:
            raise blocked from None
        raise
    _raise_if_run_blocked(result, timeout=timeout)
    guard_harness_run(harness, result, sandbox, protected_roots=protected_roots)
    if control is not None and control.kill_requested:
        return None, _skipped_report(task, KILL_FAILURE)
    if control is not None and control.skip_requested:
        return None, _skipped_report(task, SKIP_FAILURE)
    raise_if_never_started(result.stdout or "", result.returncode)
    return result, None


def _build_task_report(
    task: TaskSpec,
    *,
    sandbox: Sandbox,
    result: HarnessResult,
    passed: bool | None,
    scores: list[Score],
    failures: list[str],
    spans: Any,
    task_usage: dict[str, Any] | None,
    judged: Any,
    advice: FixAdvice | None,
    review: bool,
    file_baseline: Any,
) -> TaskReport:
    from afinar.metrics import evaluate_task_metrics
    from afinar.workspace_outputs import collect_workspace_outputs

    metrics = evaluate_task_metrics(
        task_usage,
        spans,
        result.transcript,
        getattr(task, "budgets", None),
    )
    return TaskReport(
        task_id=task.id,
        prompt=task.prompt,
        expect_skill=task.expect_skill,
        passed=passed,
        scores=scores,
        selected_skill=result.trigger.selected_skill,
        failures=failures,
        transcript=result.transcript,
        spans=spans,
        stderr=result.stderr,
        returncode=result.returncode,
        files=[{"src": item.src, "dest": item.dest} for item in task.files],
        outputs=collect_workspace_outputs(task, sandbox.workspace, baseline=file_baseline),
        advice=advice,
        usage=task_usage,
        judge=judged,
        metrics=metrics,
        model=result.model,
        review=review,
        workspace_access=result.workspace_access,
        infra_events=result.infra_events,
    )


def _run_task(
    *,
    task: TaskSpec,
    spec: SuiteSpec,
    skills: list[Skill],
    harness: Harness,
    sandbox: Sandbox,
    root: Path,
    suite_dir: Path,
    reference: Skill | None = None,
    sibling_prompts: list[str] | None = None,
    timeout_override: int | None = None,
    control: RunControl | None = None,
    judge: Judge | None = None,
    run_config: dict[str, Any] | None = None,
    protected_roots: Sequence[Path] | None = None,
    pack_root: Path | None = None,
) -> TaskReport:
    if protected_roots is None:
        guard_skills = [*skills, *([reference] if reference is not None else [])]
        protected_roots = protected_roots_for(root, suite_dir, guard_skills)
    timeout = task_timeout_sec(task, spec, timeout_override=timeout_override)
    if control is not None:
        sandbox.output_sink = control
        control.begin_task(task.id, task.prompt)
    try:
        skill_root = skills[0].path if skills else None
        eval_root = pack_root or skill_root
        missing = _missing_golden_report(task, eval_root) if eval_root is not None else None
        if missing is not None:
            return missing
        _, file_baseline = _stage_workspace(
            task,
            skills,
            harness,
            sandbox,
            root=root,
            suite_dir=suite_dir,
            skill_root=skill_root,
            pack_root=pack_root,
            run_config=run_config,
        )
        result, skipped = _harness_result_or_skip(
            task, harness, sandbox, skills, timeout, control, protected_roots=protected_roots
        )
        if skipped is not None:
            return skipped
        assert result is not None  # noqa: S101 - type-narrowing invariant guaranteed by the branch above
        task_usage = _task_usage(control, result)
        scores, spans, passed, failures, judged, review, file_baseline = _score_and_judge_task(
            task,
            sandbox=sandbox,
            result=result,
            skills=skills,
            harness=harness,
            judge=judge,
            skill_root=eval_root,
            file_baseline=file_baseline,
            run_config=run_config,
        )
        task_usage = _combined_usage(task_usage, judged, result, run_config)
        advice = _task_advice(
            task,
            scores,
            skills,
            result,
            reference=reference,
            sibling_prompts=sibling_prompts,
            judged=judged,
        )
        return _build_task_report(
            task,
            sandbox=sandbox,
            result=result,
            passed=passed,
            scores=scores,
            failures=failures,
            spans=spans,
            task_usage=task_usage,
            judged=judged,
            advice=advice,
            review=review,
            file_baseline=file_baseline,
        )
    finally:
        if control is not None:
            sandbox.output_sink = None
            control.end_task()


def _skipped_report(task: TaskSpec, reason: str) -> TaskReport:
    from afinar.metrics import evaluate_task_metrics

    return TaskReport(
        task_id=task.id,
        prompt=task.prompt,
        expect_skill=task.expect_skill,
        passed=False,
        scores=[],
        selected_skill=None,
        failures=[reason],
        skipped=True,
        metrics=evaluate_task_metrics(None, None, "", getattr(task, "budgets", None)),
    )


def _spans_from_transcript(transcript: str) -> list[Any] | None:
    from afinar.spans import spans_from_jsonl

    spans = spans_from_jsonl(transcript or "")
    return spans or None
