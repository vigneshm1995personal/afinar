from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field

from skillgate_ai.optimize.cases import CaseRecord
from skillgate_ai.optimize.diff_gate import check_candidate_shape, combined_diff
from skillgate_ai.optimize.editable import (
    EditPathError,
    apply_edits,
    candidate_sha,
    changed_paths,
)
from skillgate_ai.optimize.fixture_text import check_fixture_text
from skillgate_ai.optimize.read_failures import fit_read_failures
from skillgate_ai.optimize.run import Candidate


class Thought(BaseModel):
    """Optimizer metadata; extra keys (step, why, risk, …) are allowed."""

    model_config = ConfigDict(extra="allow")
    observation: str = ""
    hypothesis: str = ""
    plan: str = ""
    decision: Literal["keep", "revise", "drop", "submit", ""] = ""


class RunCheckAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["run_check"]
    candidate: str
    case_ids: list[str] | None = None
    model: str | None = None
    thought: Thought | None = None


class ReadFailuresAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["read_failures"]
    candidate: str
    case_ids: list[str] | None = None
    max_chars: int = 4000
    thought: Thought | None = None


class ProposeEditAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["propose_edit"]
    base: str
    files: dict[str, str] = Field(min_length=1, max_length=8)
    hypothesis: str
    general_rule: str
    thought: Thought


class MakeVariantsAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["make_variants"]
    count: int = Field(1, ge=1, le=3)
    thought: Thought | None = None


class SubmitAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["submit_candidate"]
    candidate: str
    thought: Thought | None = None


class StopAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["stop"]
    reason: str
    thought: Thought | None = None


Action = Annotated[
    RunCheckAction
    | ReadFailuresAction
    | ProposeEditAction
    | MakeVariantsAction
    | SubmitAction
    | StopAction,
    Field(discriminator="action"),
]


OPTIMIZER_SYSTEM = (
    "You improve one skill: SKILL.md and the text files under reference/. "
    "Write general rules that would help any user, not just these examples. "
    "Never copy names, numbers, dates, file names or phrases from the cases. "
    "Write multipliers in words (time and a half, double time). "
    "You may edit SKILL.md and existing reference/ text files only; "
    "do not create, delete, or rename files, or touch evals/, versions/, or scripts/. "
    "When two files disagree, fix both. "
    "Leave existing example lines that name people unchanged. "
    "Each step: read failures, form a hypothesis, propose a general edit, "
    "test it, keep/revise/drop. "
    "Reply with your reasoning, then exactly one fenced ```json action."
)

_ACTION_PROTOCOL_LINES = (
    "Actions (reply with reasoning then one ```json block):",
    "",
    'run_check: {"action":"run_check","candidate":"original"|"cN",'
    '"case_ids":null|["id",...],"model":null|"<agent-model>","thought":{...}}',
    '  -> {"passed", "total", "runs": N_eff, "cases": [...]}',
    "",
    'read_failures: {"action":"read_failures","candidate":"original"|"cN",'
    '"case_ids":null|["id",...],"max_chars":4000,"thought":{...}}',
    '  -> {"failures":[{"case_id","judge_reasons","failures","outputs",'
    '"reference_read"}], "truncated": bool}',
    "",
    'propose_edit: {"action":"propose_edit","base":"original"|"cN",'
    '"files":{"SKILL.md":"<full>","reference/...":"<full>"},'
    '"hypothesis","general_rule","thought":{...}}',
    '  -> {"candidate":"cN","sha","changed_files","changed_lines",'
    '"diff_ratio","shape":"OK"|code,"fixture_hits":[...]}',
    '     or {"error":"PATH_NOT_EDITABLE"|"NO_CHANGE", ...}',
    "",
    'make_variants: {"action":"make_variants","count":1-3,"thought":{...}} '
    '-> {"variants": n, "status":"ok"}',
    "",
    'submit_candidate: {"action":"submit_candidate","candidate":"cN","thought":{...}}',
    '  -> {"accepted", "reason", "budget_left_usd"}',
    "",
    'stop: {"action":"stop","reason":"...","thought":{...}} -> {"stopped": reason}',
    "",
    "Three invalid actions in a row ends the run.",
)
_ACTION_PROTOCOL = "\n".join(_ACTION_PROTOCOL_LINES)


@dataclass(frozen=True)
class TrainView:
    skill_name: str
    train: tuple[CaseRecord, ...]
    round_variants: tuple[CaseRecord, ...]


def _coerce_action_payload(data: Mapping[str, object]) -> dict[str, object]:
    out = dict(data)
    thought = out.get("thought")
    if thought is not None and not isinstance(thought, dict):
        out["thought"] = {}
    return out


def _assistant_text_from_stream(stdout: str) -> str:
    chunks: list[str] = []
    for raw in (stdout or "").splitlines():
        line = raw.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        kind = str(obj.get("type") or "")
        if kind == "assistant":
            msg = obj.get("message")
            if isinstance(msg, dict):
                parts = msg.get("content")
                if isinstance(parts, list):
                    for part in parts:
                        if isinstance(part, dict) and part.get("type") == "text":
                            text = str(part.get("text") or "").strip()
                            if text:
                                chunks.append(text)
        elif kind == "result":
            inner = obj.get("result")
            if isinstance(inner, str) and inner.strip():
                chunks.append(inner.strip())
    return "\n".join(chunks)


def extract_optimizer_reply(text: str, raw: str = "") -> str:
    """Normalize optimizer CLI stdout to assistant reply text for ``parse_action``."""
    body = (text or "").strip()
    combined = f"{text or ''}\n{raw or ''}"
    from_stream = _assistant_text_from_stream(combined)
    if from_stream.strip():
        return from_stream
    nested = _unwrap_envelope_text(body) or _unwrap_envelope_text(raw or text)
    if nested:
        return nested
    if "```json" in body:
        return body
    if body:
        return body
    return (raw or text or "").strip()


def _unwrap_envelope_text(stdout: str) -> str:
    text = (stdout or "").strip()
    if not text.startswith("{"):
        return ""
    try:
        blob = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            return ""
        try:
            blob = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            return ""
    if not isinstance(blob, dict):
        return ""
    inner = blob.get("result")
    if isinstance(inner, str) and inner.strip():
        return inner.strip()
    msg = blob.get("message")
    if isinstance(msg, dict) and msg.get("role") == "assistant":
        parts = msg.get("content")
        if isinstance(parts, list):
            lines = [
                str(p.get("text") or "")
                for p in parts
                if isinstance(p, dict) and p.get("type") == "text"
            ]
            joined = "\n".join(x for x in lines if x.strip())
            if joined.strip():
                return joined
    return ""


def parse_action(final_text: str) -> Action:
    reply = extract_optimizer_reply(final_text, "")
    blocks = re.findall(r"```json\s*({.*?})\s*```", reply, flags=re.S)
    raw = blocks[-1] if blocks else reply.strip()
    data = _coerce_action_payload(json.loads(raw))
    action = str(data.get("action") or "")
    mapping = {
        "run_check": RunCheckAction,
        "read_failures": ReadFailuresAction,
        "propose_edit": ProposeEditAction,
        "make_variants": MakeVariantsAction,
        "submit_candidate": SubmitAction,
        "stop": StopAction,
    }
    cls = mapping.get(action)
    if cls is None:
        raise ValueError("unknown action")
    return cast(Action, cls.model_validate(data))  # type: ignore[attr-defined]  # pydantic action class


def _turn_cost_from_envelope(obj: dict[str, object]) -> tuple[float, int] | None:
    usd = obj.get("total_cost_usd") or obj.get("totalCostUSD")
    if not isinstance(usd, (int, float)):
        return None
    tokens = 0
    usage = obj.get("usage")
    if isinstance(usage, dict):
        for key in ("input_tokens", "output_tokens", "inputTokens", "outputTokens"):
            val = usage.get(key)
            if isinstance(val, (int, float)):
                tokens += int(val)
    return float(usd), tokens


def parse_optimizer_turn_cost(raw: str) -> tuple[float, int] | None:
    """USD and tokens from Claude stream-json cost-state / single-json result."""
    best: tuple[float, int] | None = None
    for line in (raw or "").splitlines():
        text = line.strip()
        if not text.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        kind = str(obj.get("type") or "")
        if kind == "cost-state":
            usd = obj.get("totalCostUSD")
            if isinstance(usd, (int, float)):
                tokens = 0
                usage = obj.get("modelUsage")
                if isinstance(usage, dict):
                    for stats in usage.values():
                        if not isinstance(stats, dict):
                            continue
                        for key in ("inputTokens", "outputTokens", "thinkingTokens"):
                            val = stats.get(key)
                            if isinstance(val, (int, float)):
                                tokens += int(val)
                best = (float(usd), tokens)
        elif kind == "result":
            row = _turn_cost_from_envelope(obj)
            if row is not None:
                best = row
    if best is None:
        text = (raw or "").strip()
        if text.startswith("{"):
            try:
                blob = json.loads(text)
            except json.JSONDecodeError:
                blob = None
            if isinstance(blob, dict):
                row = _turn_cost_from_envelope(blob)
                if row is not None:
                    best = row
    return best


def build_vault_index(held_out, vault_only):
    return tuple(r.id for r in held_out) + tuple(r.id for r in vault_only)


def assert_no_vault_text(payload: str, vault_index) -> None:
    for item in vault_index:
        if item and item in payload:
            raise RuntimeError("vault leak")


def write_agent_workspace(ws: Path, view: TrainView, *, files, extra_pack_files) -> None:
    import json as _json

    ws.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        dest = ws / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
    train_payload = [
        {
            "id": r.id,
            "role": r.role,
            "prompt": r.case.prompt,
            "pass_rubric": r.case.pass_rubric,
        }
        for r in view.train
        if r.origin == "authored"
    ]
    (ws / "train").mkdir(exist_ok=True)
    (ws / "train" / "cases.json").write_text(_json.dumps(train_payload, indent=2), encoding="utf-8")
    (ws / "STATE.md").write_text(
        f"# state\nskill: {view.skill_name}\nround_variants: {len(view.round_variants)}\n",
        encoding="utf-8",
    )
    for rel, blob in (extra_pack_files or {}).items():
        dest = ws / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(blob)


@dataclass
class LoopContext:
    state: Any
    scorer: Any
    judge2: Any
    base_files: Mapping[str, str]
    candidates: dict[str, Mapping[str, str]]
    train_index: Any
    invalid_streak: int = 0
    next_id: int = 1
    on_submit: Callable[[Candidate], Any] | None = None
    conversation: list[Any] = field(default_factory=list)
    last_tool_response: dict[str, object] | None = None


def _base_files(ctx: LoopContext, base: str) -> Mapping[str, str]:
    if base == "original":
        return ctx.base_files
    return ctx.candidates[base]


def build_agent_prompt(ctx: LoopContext, *, round_no: int, system: str) -> str:
    cfg = ctx.state.cfg
    parts = [
        system,
        _ACTION_PROTOCOL,
        "Workspace: your cwd contains SKILL.md, reference/ text files, and train/cases.json "
        "(pinned train prompts and rubrics only; no held-out or vault material).",
        f"Goal: {cfg.goal}. Skill folder name: {cfg.pack.name}.",
    ]
    if cfg.budget_usd is not None:
        left = max(0.0, cfg.budget_usd - ctx.state.ledger.spent_usd)
        parts.append(f"Budget remaining (USD): {left:.2f} of {cfg.budget_usd:.2f}.")
    elif cfg.budget_tokens is not None:
        left_t = max(0, cfg.budget_tokens - ctx.state.ledger.spent_tokens)
        parts.append(f"Budget remaining (tokens): {left_t} of {cfg.budget_tokens}.")
    parts.append(
        "Editable paths: SKILL.md and reference/*.txt or .md under reference/. "
        "Max changed lines and ratio are enforced on propose_edit."
    )
    if cfg.goal == "ladder" and getattr(ctx.state, "confidence_targets", None):
        from skillgate_ai.optimize.confidence import TOP_TARGETS

        train_ids = {
            r.id for r in ctx.state.all_records if r.split == "train" and r.origin == "authored"
        }
        bits = []
        for t in ctx.state.confidence_targets[:TOP_TARGETS]:
            if t.case_id not in train_ids:
                continue
            st = t.conf.stats
            bits.append(
                f"{t.case_id} [{t.kind}] min={st.min:.2f} mean={st.mean:.2f} "
                f"max={st.max:.2f} range={st.range:.2f}"
            )
        if bits:
            parts.append("Targets (train; lowest floor, widest range first): " + "; ".join(bits))
    parts.append(f"Round {round_no}.")
    if ctx.last_tool_response is not None:
        parts.append("Last tool response:\n" + json.dumps(ctx.last_tool_response))
    payload = "\n".join(parts)
    assert_no_vault_text(payload, ctx.state.vault_index)
    return payload


def dispatch(action: Action, ctx: LoopContext) -> dict[str, object]:
    try:
        return _dispatch_action(action, ctx)
    except (json.JSONDecodeError, ValueError) as exc:
        ctx.invalid_streak += 1
        return {"error": str(exc)}


def _dispatch_action(action: Action, ctx: LoopContext) -> dict[str, object]:
    cfg = ctx.state.cfg
    pack = cfg.pack
    editable = ctx.state.editable

    if isinstance(action, ProposeEditAction):
        try:
            for rel in action.files:
                from skillgate_ai.optimize.editable import check_edit_path

                check_edit_path(rel, editable, pack=pack)
        except EditPathError as exc:
            ctx.invalid_streak += 1
            return {"error": "PATH_NOT_EDITABLE", "path": exc.path, "why": exc.code}
        try:
            merged = apply_edits(_base_files(ctx, action.base), action.files, editable, pack=pack)
        except EditPathError as exc:
            ctx.invalid_streak += 1
            return {"error": "PATH_NOT_EDITABLE", "path": exc.path, "why": exc.code}
        changed = changed_paths(_base_files(ctx, action.base), merged)
        if not changed:
            ctx.invalid_streak += 1
            return {"error": "NO_CHANGE"}
        shape = check_candidate_shape(
            editable,
            merged,
            max_lines=cfg.max_diff_lines,
            max_ratio=cfg.max_diff_ratio,
            skill_name=pack.name,
            skillgate_root=ctx.state.layout.eval_root,
        )
        hits, _ = check_fixture_text(
            merged,
            ctx.train_index,
            original=editable,
            base=ctx.base_files,
        )
        cid = f"c{ctx.next_id}"
        ctx.next_id += 1
        ctx.candidates[cid] = merged
        cand_dir = ctx.state.layout.run_root / "candidates" / cid
        for rel in changed:
            dest = cand_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(merged[rel], encoding="utf-8")
        diff = combined_diff(ctx.base_files, merged)
        ctx.invalid_streak = 0
        return {
            "candidate": cid,
            "sha": candidate_sha(merged),
            "changed_files": list(changed),
            "changed_lines": diff.changed_lines,
            "diff_ratio": diff.ratio,
            "shape": "OK" if shape is None else str(shape),
            "fixture_hits": [{"path": h.path, "kind": h.kind, "literal": h.literal} for h in hits],
        }

    if isinstance(action, RunCheckAction):
        files = ctx.candidates.get(action.candidate, ctx.base_files)
        ids = action.case_ids
        cases = [r for r in ctx.state.all_records if r.split == "train"]
        if ids:
            cases = [r for r in cases if r.id in ids]
        if cfg.goal != "model" and action.model:
            return {"error": "MODEL_PARAM_NOT_ALLOWED"}
        harness = None
        model = action.model
        if ctx.state.phase_rung is not None:
            harness = ctx.state.phase_rung.harness
            model = ctx.state.phase_rung.model
        runs = ctx.scorer.score(files, cases, model=model, harness=harness)
        from skillgate_ai.optimize.scoring import append_train_failure_runs

        append_train_failure_runs(ctx.state, runs)
        passed = sum(1 for r in runs if r.passed)
        return {
            "passed": passed,
            "total": len(runs),
            "runs": ctx.state.runs.effective,
            "cases": [r.case_id for r in runs],
        }

    if isinstance(action, ReadFailuresAction):
        failures: list[dict[str, object]] = []
        train_ids = {r.id for r in ctx.state.all_records if r.split == "train"}
        if cfg.goal == "ladder" and getattr(ctx.state, "confidence_targets", None):
            from skillgate_ai.optimize.ladder import ladder_failure_entries

            failures = ladder_failure_entries(ctx.state, case_ids=action.case_ids)
            fitted, truncated = fit_read_failures(failures, action.max_chars)
            return {"failures": fitted, "truncated": truncated}
        for run in getattr(ctx.state, "failure_runs", []) or []:
            if run.case_id not in train_ids:
                continue
            if action.case_ids and run.case_id not in action.case_ids:
                continue
            failures.append(
                {
                    "case_id": run.case_id,
                    "judge_reasons": list(run.judge_reasons),
                    "failures": list(run.failures),
                    "outputs": [dict(o) for o in run.outputs],
                    "reference_read": list(run.read_paths),
                }
            )
        fitted, truncated = fit_read_failures(failures, action.max_chars)
        return {"failures": fitted, "truncated": truncated}

    if isinstance(action, MakeVariantsAction):
        from skillgate_ai.optimize.vault_cases import build_round_variants

        train_recs = [
            r for r in ctx.state.all_records if r.split == "train" and r.origin == "authored"
        ]
        rn = max(1, ctx.state.round_no or 1)
        made = build_round_variants(train_recs, cfg, round_no=rn)[: action.count]
        ctx.state.all_records = [r for r in ctx.state.all_records if r.origin != "round"] + made
        return {"variants": len(made), "status": "ok"}

    if isinstance(action, SubmitAction):
        files_opt = ctx.candidates.get(action.candidate)
        if files_opt is None:
            ctx.invalid_streak += 1
            return {"error": "UNKNOWN_CANDIDATE"}
        files = files_opt
        model = None
        harness = None
        if ctx.state.phase_rung is not None:
            model = ctx.state.phase_rung.model
            harness = ctx.state.phase_rung.harness
        cand = Candidate(
            action.candidate,
            files,
            candidate_sha(files),
            "original",
            tuple(changed_paths(ctx.base_files, files)),
            "",
            "",
            model=model,
            harness=harness,
        )
        if ctx.on_submit:
            outcome = ctx.on_submit(cand)
            accepted = outcome.accepted
            reason = str(outcome.reason)
        else:
            accepted, reason = False, "NOT_SUBMITTED"
        budget_left = None
        if cfg.budget_usd is not None:
            budget_left = max(0.0, cfg.budget_usd - ctx.state.ledger.spent_usd)
        ctx.invalid_streak = 0
        out = {"accepted": accepted, "reason": reason, "budget_left_usd": budget_left}
        return {k: out[k] for k in ("accepted", "reason", "budget_left_usd")}

    if isinstance(action, StopAction):
        ctx.state.stopped_reason = action.reason
        return {"stopped": action.reason}

    ctx.invalid_streak += 1
    return {"error": "UNKNOWN"}
