"""Held-out text leak detection for the optimizer proposer."""

from __future__ import annotations

import dataclasses
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.cases import CaseRecord
from skillgate_ai.optimize.fixture_text import (
    _WORD_RE,
    FIXTURE_NGRAM,
    _line_has_literal,
    _line_has_number,
    build_fixture_index,
    build_leakage_index,
)

MIN_WHOLE_FIELD_CHARS = 12


class HeldOutLeakError(SkillGateError):
    """Held-out distinguishing text would reach the proposer."""


@dataclass(frozen=True)
class ProtectedText:
    held_out_id: str
    field: str
    literal: str
    kind: Literal["token", "substring", "literal", "ngram"]


@dataclass(frozen=True)
class HeldOutHit:
    held_out_id: str
    field: str
    literal: str
    where: str


def _train_prompts(train: Sequence[CaseRecord]) -> set[str]:
    return {(getattr(rec.case, "prompt", None) or "").strip() for rec in train}


def _train_rubrics(train: Sequence[CaseRecord]) -> set[str]:
    return {(getattr(rec.case, "pass_rubric", None) or "").strip() for rec in train}


def _train_asks(train: Sequence[CaseRecord]) -> set[str]:
    asks: set[str] = set()
    for rec in train:
        judge = getattr(rec.case, "judge", None)
        if judge is None:
            continue
        for jq in getattr(judge, "extra_questions", ()) or ():
            ask = str(getattr(jq, "ask", "") or "").strip()
            if ask:
                asks.add(ask)
    return asks


def _authored_asks(rec: CaseRecord) -> list[tuple[str, str]]:
    from skillgate_ai.optimize.reasoning import is_default_reasoning_question

    out: list[tuple[str, str]] = []
    judge = getattr(rec.case, "judge", None)
    if judge is None:
        return out
    for jq in getattr(judge, "extra_questions", ()) or ():
        if is_default_reasoning_question(jq):
            continue
        qid = str(getattr(jq, "id", "") or "")
        ask = str(getattr(jq, "ask", "") or "").strip()
        if qid and ask:
            out.append((qid, ask))
    return out


def _fixture_only_index(records: Sequence[CaseRecord]):
    proxies: list[CaseRecord] = []
    for rec in records:
        case = rec.case
        if hasattr(case, "model_copy"):
            blank = case.model_copy(update={"prompt": "", "pass_rubric": None, "judge": None})
        else:
            blank = case
        proxies.append(dataclasses.replace(rec, case=blank))
    return build_fixture_index(proxies, original_skill="", name_pool=())


def _exempt_fixture_text(
    train: Sequence[CaseRecord],
    original_files: Mapping[str, str],
) -> tuple[set[str], set[tuple[str, ...]]]:
    from skillgate_ai.optimize.fixture_text import (
        GENERIC_MULTIPLIER,
        _l1_names,
        _l2_from_text,
    )

    train_idx = _fixture_only_index(train)
    skill_blob = "\n".join(original_files.values())
    exempt_lits: set[str] = set(GENERIC_MULTIPLIER)
    exempt_lits.update(_l2_from_text(skill_blob))
    exempt_lits.update(_l1_names(skill_blob, skill_blob))
    exempt_lits.update(build_leakage_index([], original_files=original_files).exempt)
    exempt_lits.update(train_idx.literals.keys())
    skill_blob_lower = skill_blob.lower()
    toks = _WORD_RE.findall(skill_blob_lower)
    exempt_ng: set[tuple[str, ...]] = set()
    for i in range(max(0, len(toks) - FIXTURE_NGRAM + 1)):
        exempt_ng.add(tuple(toks[i : i + FIXTURE_NGRAM]))
    exempt_ng.update(train_idx.ngrams.keys())
    return exempt_lits, exempt_ng


def _id_token_pattern(case_id: str) -> re.Pattern[str]:
    return re.compile(
        rf"(?<![A-Za-z0-9-]){re.escape(case_id)}(?![A-Za-z0-9-])",
    )


def protected_held_out_text(
    held_out: Sequence[CaseRecord],
    train: Sequence[CaseRecord],
    *,
    original_files: Mapping[str, str],
) -> list[ProtectedText]:
    train_prompt_set = _train_prompts(train)
    train_rubric_set = _train_rubrics(train)
    train_ask_set = _train_asks(train)
    exempt_lits, exempt_ng = _exempt_fixture_text(train, original_files)
    protected: list[ProtectedText] = []

    for rec in held_out:
        hid = rec.id
        if hid:
            protected.append(
                ProtectedText(hid, "id", hid, "token"),
            )
        prompt = (getattr(rec.case, "prompt", None) or "").strip()
        if len(prompt) >= MIN_WHOLE_FIELD_CHARS and prompt not in train_prompt_set:
            protected.append(ProtectedText(hid, "prompt", prompt, "substring"))
        rubric = (getattr(rec.case, "pass_rubric", None) or "").strip()
        if len(rubric) >= MIN_WHOLE_FIELD_CHARS and rubric not in train_rubric_set:
            protected.append(ProtectedText(hid, "pass_rubric", rubric, "substring"))
        for qid, ask in _authored_asks(rec):
            if len(ask) >= MIN_WHOLE_FIELD_CHARS and ask not in train_ask_set:
                protected.append(ProtectedText(hid, f"ask:{qid}", ask, "substring"))

        if not rec.files:
            continue
        held_idx = _fixture_only_index([rec])
        for lit, (kind, _split) in held_idx.literals.items():
            if kind == "case_id":
                continue
            if lit in exempt_lits:
                continue
            path = ""
            for fp, blob in rec.files.items():
                text = blob.decode("utf-8", errors="ignore")
                if (
                    lit in text
                    or (kind == "number" and _line_has_number(text, lit))
                    or _line_has_literal(text, lit)
                ):
                    path = fp
                    break
            protected.append(
                ProtectedText(hid, f"fixture:{path or 'file'}", lit, "literal"),
            )
        for ng, _split in held_idx.ngrams.items():
            if ng in exempt_ng:
                continue
            protected.append(
                ProtectedText(hid, "fixture:ngram", " ".join(ng), "ngram"),
            )
    return protected


def _substring_in(text: str, literal: str) -> bool:
    if literal in text:
        return True
    escaped = json.dumps(literal)
    if len(escaped) >= 2:
        inner = escaped[1:-1]
        if inner and inner in text:
            return True
    return False


def find_held_out_hits(
    sections: Mapping[str, str],
    protected: Sequence[ProtectedText],
) -> list[HeldOutHit]:
    hits: list[HeldOutHit] = []
    seen: set[tuple[str, str, str]] = set()
    section_order = list(sections.keys())
    for where in section_order:
        text = sections[where]
        for item in protected:
            key = (item.held_out_id, item.field, item.literal)
            if key in seen:
                continue
            matched = False
            if item.kind == "token":
                matched = _id_token_pattern(item.literal).search(text) is not None
            elif item.kind == "substring":
                matched = _substring_in(text, item.literal)
            elif item.kind == "literal":
                kind_lit = item.literal
                for line in text.splitlines():
                    if _line_has_literal(line, kind_lit) or _line_has_number(line, kind_lit):
                        matched = True
                        break
            elif item.kind == "ngram":
                words = _WORD_RE.findall(text.lower())
                ng_len = len(item.literal.split())
                if ng_len >= FIXTURE_NGRAM:
                    target = tuple(item.literal.split())
                    for i in range(max(0, len(words) - ng_len + 1)):
                        if tuple(words[i : i + ng_len]) == target:
                            matched = True
                            break
            if matched:
                seen.add(key)
                hits.append(
                    HeldOutHit(
                        item.held_out_id,
                        item.field,
                        item.literal,
                        where,
                    ),
                )
    return hits


def leak_message(hits: Sequence[HeldOutHit], *, preflight: bool) -> str:
    prefix = (
        "Held-out case text would reach the proposer prompt: "
        if preflight
        else "Held-out case text reached the proposer prompt: "
    )
    if not hits:
        return prefix.rstrip(": ")
    parts = [
        f"{h.where} contains held-out '{h.held_out_id}' {h.field} ({h.literal[:60]!r})"
        for h in hits[:3]
    ]
    msg = prefix + "; ".join(parts)
    extra = len(hits) - 3
    if extra > 0:
        msg += f" (+{extra} more)"
    return msg


def worst_case_sections(
    train: Sequence[CaseRecord],
    editable_files: Mapping[str, str],
) -> dict[str, str]:
    import tempfile
    from pathlib import Path

    from skillgate_ai.optimize.proposer import (
        OPTIMIZER_SYSTEM,
        _failure_entries,
        build_proposer_prompt,
        write_proposer_workspace,
    )
    from skillgate_ai.optimize.scoring import CaseRun

    synthetic: list[CaseRun] = []
    for rec in train:
        synthetic.append(
            CaseRun(
                case_id=rec.id,
                run_index=0,
                passed=False,
                det_passed=False,
                errored=False,
                failures=("<runtime>",),
                judge_reasons=("<runtime>",),
                outputs=({"path": "<runtime>", "content": "<runtime>"},),
                transcript_tail="",
                tokens_in=0,
                tokens_out=0,
                tokens_total=0,
                agent_cost_usd=0.0,
                judge_cost_usd=0.0,
                latency_sec=0.0,
                model=None,
                unscored_reason="",
            ),
        )
    sections: dict[str, str] = {"system": OPTIMIZER_SYSTEM}
    for path, body in editable_files.items():
        sections[f"editable:{path}"] = body
    entries = _failure_entries(synthetic, train)
    for entry in entries:
        cid = str(entry.get("case_id", ""))
        train_rec = next((r for r in train if r.id == cid), None)
        if train_rec is None:
            continue
        prompt = getattr(train_rec.case, "prompt", "") or ""
        rubric = getattr(train_rec.case, "pass_rubric", "") or ""
        sections[f"train:{cid}"] = prompt + "\n" + rubric + "\n" + json.dumps(entry)
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        ws_text = write_proposer_workspace(ws, files=editable_files, train=train)
        sections["workspace:train/cases.json"] = ws_text
    sections["proposer"] = build_proposer_prompt(
        cfg=None,
        base_files=editable_files,
        failures=synthetic,
        train=train,
        feedback="",
        round_no=1,
    )
    return sections


def preflight_leak_check(
    *,
    train: Sequence[CaseRecord],
    held_out: Sequence[CaseRecord],
    editable_files: Mapping[str, str],
) -> None:
    if not held_out:
        return
    protected = protected_held_out_text(held_out, train, original_files=editable_files)
    sections = worst_case_sections(train, editable_files)
    # Editable file bodies are not proposer input; scan only train/proposer surfaces.
    proposer_sections = {
        key: text
        for key, text in sections.items()
        if key in {"system", "proposer", "workspace:train/cases.json"} or key.startswith("train:")
    }
    hits = find_held_out_hits(proposer_sections, protected)
    if hits:
        raise HeldOutLeakError(
            leak_message(hits, preflight=True),
            hint=(
                "Make the held-out case's id, rubric, judge questions and fixture "
                "text unique to it, or remove that text from the train case or skill files."
            ),
            exit_code=2,
        )
