"""Single-shot skill-fix proposer backed by Afinar's current agent harnesses."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from afinar.config import LLMConfig, get_llm_config, load_env
from afinar.engine.task import _raise_if_run_blocked
from afinar.errors import AfinarError
from afinar.eval_config import apply_eval_config, resolve_eval_config
from afinar.harness import Harness, live_harness_or_error
from afinar.harness.messages import raise_if_never_started
from afinar.harness.selection import _write_selection
from afinar.optimize.editable import EditableSet, EditPathError, apply_edits, changed_paths
from afinar.optimize.leak_check import HeldOutLeakError, assert_no_held_out_text
from afinar.optimize.models import CaseOutcome, CaseRecord
from afinar.optimize.read_failures import fit_read_failures
from afinar.sandbox import LocalSandbox
from afinar.workspace_guard import WorkspaceEscapeError, guard_harness_run, protected_roots_for

OPTIMIZER_SYSTEM = (
    "You improve one agent skill: SKILL.md (its body instructions, not just the YAML description) "
    "and any text files under reference/. "
    "Write general, reusable behavioral rules that help any user, not just these examples. "
    "Never copy names, numbers, dates, file names, function names, or case-specific phrases "
    "from the failing cases. "
    "You may edit SKILL.md and existing reference/ text files only; "
    "do not create, delete, or rename files, or touch evals/, versions/, or scripts/. "
    "Preserve the SKILL.md YAML frontmatter `name:` field unchanged, and make substantive "
    "improvements to the SKILL.md body instructions. "
    "Do not edit files on disk; reply with your brief reasoning, then exactly one fenced "
    '```json block: {"files": {"SKILL.md": "<full new file text>"}, '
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
    model: str | None = None
    tokens: int = 0


class OptimizerAgent(Protocol):
    def turn(self, prompt: str, *, workspace: Path) -> tuple[str, str, str | None, int]:
        """Return (reply_text, raw_stdout, used_model, tokens_total)."""
        ...


class HarnessOptimizerAgent:
    """Runs the proposer prompt through Afinar's resolved agent harness in a LocalSandbox."""

    def __init__(
        self,
        *,
        project_root: Path,
        pack_root: Path | None = None,
        harness_name: str | None = None,
        model: str | None = None,
        timeout_sec: int = 300,
        protected_roots: tuple[Path, ...] = (),
        harness_override: Harness | None = None,
    ) -> None:
        self.project_root = project_root
        self.pack_root = pack_root or project_root
        self.harness_name = harness_name
        self.model = model
        self.timeout_sec = timeout_sec
        self.protected_roots = protected_roots
        self._harness_override = harness_override

    def _resolve_harness(self) -> tuple[Harness, LLMConfig]:
        load_env(self.project_root)
        cfg = get_llm_config(self.project_root)
        pref = (self.harness_name or cfg.harness_pref or "auto").strip()
        run_cfg = resolve_eval_config(
            harness_pref=pref,
            incoming={"model": self.model, "timeout_sec": self.timeout_sec},
            cfg=cfg,
            source="cli",
        )
        cfg = apply_eval_config(cfg, run_cfg)
        harness = self._harness_override or live_harness_or_error(pref, cfg)
        return harness, cfg

    def turn(self, prompt: str, *, workspace: Path) -> tuple[str, str, str | None, int]:
        harness, _cfg = self._resolve_harness()
        resolved_ws = workspace.resolve()
        resolved_ws.mkdir(parents=True, exist_ok=True)
        _write_selection(resolved_ws, None)
        protected = tuple(
            dict.fromkeys(
                (
                    *protected_roots_for(self.project_root, self.pack_root, ()),
                    *self.protected_roots,
                )
            )
        )
        sandbox = LocalSandbox(resolved_ws, protected_roots=protected)
        result = harness.run(sandbox, prompt, [], self.timeout_sec)
        _raise_if_run_blocked(result, timeout=self.timeout_sec)
        guard_harness_run(harness, result, sandbox, protected_roots=protected)
        raise_if_never_started(result.stdout or "", result.returncode)
        tokens = int(result.usage.tokens_total or 0) if result.usage else 0
        return result.transcript or "", result.stdout or "", result.model, tokens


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
    body = (text or "").strip()
    if "```json" in body:
        return body
    from_stream = _assistant_text_from_stream(f"{text or ''}\n{raw or ''}")
    if "```json" in from_stream:
        return from_stream
    if body:
        return body
    if from_stream.strip():
        return from_stream
    return (raw or "").strip()


def parse_proposed_edit(reply: str) -> ProposedEdit:
    blocks = re.findall(r"```json\s*(\{.*?\})\s*```", reply, flags=re.S)
    if blocks:
        raw = blocks[-1]
    else:
        start = reply.find("{")
        end = reply.rfind("}")
        raw = reply[start : end + 1] if 0 <= start < end else reply.strip()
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


def failure_entries(
    failures: Sequence[CaseOutcome], train: Sequence[CaseRecord]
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
                "prompt": rec.case.prompt,
                "pass_rubric": rec.case.pass_rubric,
                "judge_reasons": list(run.judge_reasons),
                "failures": list(run.failures),
                "outputs": [dict(o) for o in run.outputs],
            }
        )
    return out


def build_proposer_prompt(
    *,
    base_files: Mapping[str, str],
    failures: Sequence[CaseOutcome],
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
    entries = failure_entries(failures, train)
    fitted, _ = fit_read_failures(entries, 12000)
    parts.append("Train failures (JSON):\n" + json.dumps(fitted))
    if feedback:
        parts.append(f"Previous attempt rejected: {feedback}")
    parts.append(f"Round {round_no}.")
    return "\n\n".join(parts)


def propose(
    agent: OptimizerAgent,
    *,
    workspace: Path,
    pack: Path,
    editable: EditableSet,
    base_files: Mapping[str, str],
    failures: Sequence[CaseOutcome],
    train: Sequence[CaseRecord],
    held_out: Sequence[CaseRecord],
    feedback: str,
    round_no: int,
) -> Proposal:
    ws_text = write_proposer_workspace(workspace, files=base_files, train=train)
    prompt = build_proposer_prompt(
        base_files=base_files,
        failures=failures,
        train=train,
        feedback=feedback,
        round_no=round_no,
    )
    try:
        assert_no_held_out_text(
            prompt + "\n" + ws_text,
            held_out,
            train=train,
            original_files=editable.files,
        )
    except HeldOutLeakError as exc:
        return Proposal(None, "", "", f"HELD_OUT_LEAK: {exc.message}"[:500])
    try:
        text, raw, used_model, tokens = agent.turn(prompt, workspace=workspace)
    except WorkspaceEscapeError as exc:
        return Proposal(None, "", "", f"PROPOSER_ESCAPE: {exc.message}"[:500])
    except AfinarError as exc:
        if exc.exit_code == 2:
            raise
        return Proposal(None, "", "", f"PROPOSER_ERROR: {exc}"[:500])
    except (ValueError, OSError, RuntimeError) as exc:
        return Proposal(None, "", "", f"PROPOSER_ERROR: {exc}"[:500])
    try:
        reply = extract_optimizer_reply(text, raw)
        edit = parse_proposed_edit(reply)
    except (ValueError, json.JSONDecodeError, ValidationError) as exc:
        return Proposal(
            None, "", "", f"INVALID_REPLY: {exc}"[:500], model=used_model, tokens=tokens
        )
    try:
        merged = apply_edits(base_files, edit.files, editable, pack=pack)
    except EditPathError as exc:
        return Proposal(
            None,
            "",
            "",
            f"PATH_NOT_EDITABLE: {exc.path}",
            model=used_model,
            tokens=tokens,
        )
    if not changed_paths(base_files, merged):
        return Proposal(None, "", "", "NO_CHANGE", model=used_model, tokens=tokens)
    return Proposal(
        dict(merged),
        edit.hypothesis,
        edit.general_rule,
        "",
        model=used_model,
        tokens=tokens,
    )
