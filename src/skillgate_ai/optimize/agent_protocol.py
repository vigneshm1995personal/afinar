from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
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
from skillgate_ai.optimize.run import Candidate


class Thought(BaseModel):
    model_config = ConfigDict(extra="forbid")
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


@dataclass(frozen=True)
class TrainView:
    skill_name: str
    train: tuple[CaseRecord, ...]
    round_variants: tuple[CaseRecord, ...]


def parse_action(final_text: str) -> Action:
    blocks = re.findall(r"```json\s*({.*?})\s*```", final_text, flags=re.S)
    raw = blocks[-1] if blocks else final_text.strip()
    data = json.loads(raw)
    action = data.get("action")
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


def build_vault_index(held_out, vault_only):
    return tuple(r.id for r in held_out) + tuple(r.id for r in vault_only)


def assert_no_vault_text(payload: str, vault_index) -> None:
    for item in vault_index:
        if item and item in payload:
            raise RuntimeError("vault leak")


def write_agent_workspace(ws: Path, view: TrainView, *, files, extra_pack_files) -> None:
    del view, extra_pack_files
    ws.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        dest = ws / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")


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


def _base_files(ctx: LoopContext, base: str) -> Mapping[str, str]:
    if base == "original":
        return ctx.base_files
    return ctx.candidates[base]


def dispatch(action: Action, ctx: LoopContext) -> dict[str, object]:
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
        runs = ctx.scorer.score(files, cases, model=action.model)
        passed = sum(1 for r in runs if r.passed)
        return {
            "passed": passed,
            "total": len(runs),
            "runs": ctx.state.runs.effective,
            "cases": [r.case_id for r in runs],
        }

    if isinstance(action, ReadFailuresAction):
        del action
        return {"failures": [], "truncated": False}

    if isinstance(action, MakeVariantsAction):
        return {"variants": action.count, "status": "ok"}

    if isinstance(action, SubmitAction):
        files_opt = ctx.candidates.get(action.candidate)
        if files_opt is None:
            ctx.invalid_streak += 1
            return {"error": "UNKNOWN_CANDIDATE"}
        files = files_opt
        cand = Candidate(
            action.candidate,
            files,
            candidate_sha(files),
            "original",
            tuple(changed_paths(ctx.base_files, files)),
            "",
            "",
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
        return {"accepted": accepted, "reason": reason, "budget_left_usd": budget_left}

    if isinstance(action, StopAction):
        ctx.state.stopped_reason = action.reason
        return {"stopped": action.reason}

    ctx.invalid_streak += 1
    return {"error": "UNKNOWN"}
