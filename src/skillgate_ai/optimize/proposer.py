"""Single-shot optimizer proposer for skillgate optimize."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from skillgate_ai.optimize.cases import CaseRecord
from skillgate_ai.optimize.editable import EditPathError, apply_edits, changed_paths
from skillgate_ai.optimize.prices import optimizer_turn_usd
from skillgate_ai.optimize.read_failures import fit_read_failures
from skillgate_ai.optimize.scoring import CaseRun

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
    "Reply with your reasoning, then exactly one fenced ```json block: "
    '{"files": {"<editable path>": "<full new text>"}, '
    '"hypothesis": "...", "general_rule": "..."}.'
)


class ProposedEdit(BaseModel):
    model_config = ConfigDict(extra="ignore")
    files: dict[str, str] = Field(min_length=1, max_length=8)
    hypothesis: str = ""
    general_rule: str = ""


@dataclass(frozen=True)
class Proposal:
    files: dict[str, str] | None
    hypothesis: str
    general_rule: str
    error: str
    usd: float
    tokens: int
    estimated: bool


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


def extract_optimizer_reply(text: str, raw: str = "") -> str:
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


def parse_proposed_edit(reply: str) -> ProposedEdit:
    blocks = re.findall(r"```json\s*(\{.*?\})\s*```", reply, flags=re.S)
    raw = blocks[-1] if blocks else reply.strip()
    return ProposedEdit.model_validate(json.loads(raw))


def write_proposer_workspace(
    ws: Path, *, files: Mapping[str, str], train: Sequence[CaseRecord]
) -> str:
    ws.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        dest = ws / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
    train_payload = [
        {"id": r.id, "prompt": r.case.prompt, "pass_rubric": r.case.pass_rubric} for r in train
    ]
    (ws / "train").mkdir(exist_ok=True)
    ws_text = json.dumps(train_payload, indent=2)
    (ws / "train" / "cases.json").write_text(ws_text, encoding="utf-8")
    return ws_text


def assert_no_held_out_text(
    payload: str,
    held_out: Sequence[CaseRecord],
    *,
    train: Sequence[CaseRecord] = (),
    original_files: Mapping[str, str] | None = None,
) -> None:
    from skillgate_ai.optimize.leak_check import (
        HeldOutLeakError,
        find_held_out_hits,
        leak_message,
        protected_held_out_text,
    )

    protected = protected_held_out_text(held_out, train, original_files=original_files or {})
    hits = find_held_out_hits({"proposer": payload}, protected)
    if hits:
        raise HeldOutLeakError(leak_message(hits, preflight=False), exit_code=2)


def _failure_entries(
    failures: Sequence[CaseRun], train: Sequence[CaseRecord]
) -> list[dict[str, object]]:
    by_id = {r.id: r for r in train}
    out: list[dict[str, object]] = []
    for run in failures:
        rec = by_id.get(run.case_id)
        if rec is None:
            continue
        out.append(
            {
                "case_id": run.case_id,
                "run_index": run.run_index,
                "prompt": rec.case.prompt,
                "pass_rubric": rec.case.pass_rubric,
                "judge_reasons": list(run.judge_reasons),
                "failures": list(run.failures),
                "outputs": [dict(o) for o in run.outputs],
                "unscored_reason": run.unscored_reason,
            }
        )
    return out


def build_proposer_prompt(
    *,
    cfg: Any,
    base_files: Mapping[str, str],
    failures: Sequence[CaseRun],
    train: Sequence[CaseRecord],
    feedback: str,
    round_no: int,
) -> str:
    parts = [
        OPTIMIZER_SYSTEM,
        "Editable paths: " + ", ".join(sorted(base_files)),
    ]
    for path in sorted(base_files):
        parts.append(f"=== {path} ===\n{base_files[path]}")
    entries = _failure_entries(failures, train)
    fitted, _ = fit_read_failures(entries, 12000)
    parts.append("Train failures (JSON):\n" + json.dumps(fitted))
    if feedback:
        parts.append(f"Previous attempt rejected: {feedback}")
    parts.append(f"Round {round_no}.")
    return "\n".join(parts)


def propose(
    agent: Any,
    *,
    state: Any,
    base_files: Mapping[str, str],
    failures: Sequence[CaseRun],
    feedback: str,
    round_no: int,
) -> Proposal:
    cfg = state.cfg
    state.spend.check()
    ws_text = write_proposer_workspace(
        state.layout.agent_ws, files=base_files, train=state.split.train
    )
    prompt = build_proposer_prompt(
        cfg=cfg,
        base_files=base_files,
        failures=failures,
        train=state.split.train,
        feedback=feedback,
        round_no=round_no,
    )
    assert_no_held_out_text(
        prompt + "\n" + ws_text,
        state.split.held_out,
        train=state.split.train,
        original_files=state.editable.files,
    )
    try:
        text, raw = agent.turn(prompt)
    except (ValueError, OSError, RuntimeError) as exc:
        return Proposal(None, "", "", f"PROPOSER_ERROR: {type(exc).__name__}", 0.0, 0, False)
    cost_row = parse_optimizer_turn_cost(raw)
    if cost_row is None:
        usd = optimizer_turn_usd(cfg.optimizer.model)
        tokens = 5000
        estimated = True
    else:
        usd, tokens = cost_row
        estimated = False
    state.spend.charge_optimizer(usd, tokens)
    try:
        reply = extract_optimizer_reply(text, raw)
        edit = parse_proposed_edit(reply)
    except (ValueError, json.JSONDecodeError, ValidationError) as exc:
        return Proposal(None, "", "", f"INVALID_REPLY: {exc}"[:500], usd, tokens, estimated)
    try:
        merged = apply_edits(base_files, edit.files, state.editable, pack=cfg.pack)
    except EditPathError as exc:
        return Proposal(
            None,
            "",
            "",
            f"PATH_NOT_EDITABLE: {exc.path}",
            usd,
            tokens,
            estimated,
        )
    if not changed_paths(base_files, merged):
        return Proposal(None, "", "", "NO_CHANGE", usd, tokens, estimated)
    return Proposal(
        dict(merged),
        edit.hypothesis,
        edit.general_rule,
        "",
        usd,
        tokens,
        estimated,
    )
