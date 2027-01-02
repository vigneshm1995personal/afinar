"""Held-out text leak detection for the optimizer proposer (preflight + runtime)."""

from __future__ import annotations

import dataclasses
import json
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from afinar.errors import AfinarError
from afinar.optimize.fixture_text import (
    _WORD_RE,
    FIXTURE_NGRAM,
    GENERIC_MULTIPLIER,
    _l2_from_text,
    _line_has_literal,
    _line_has_number,
    build_fixture_index,
    build_leakage_index,
)
from afinar.optimize.models import CaseOutcome, CaseRecord
from afinar.optimize.names import capitalized_words

MIN_WHOLE_FIELD_CHARS = 12


class HeldOutLeakError(AfinarError):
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
    return {(rec.case.prompt or "").strip() for rec in train}


def _train_rubrics(train: Sequence[CaseRecord]) -> set[str]:
    return {(rec.case.pass_rubric or "").strip() for rec in train}


def _train_asks(train: Sequence[CaseRecord]) -> set[str]:
    asks: set[str] = set()
    for rec in train:
        if rec.case.judge is None:
            continue
        for jq in rec.case.judge.extra_questions:
            ask = (jq.ask or "").strip()
            if ask:
                asks.add(ask)
    return asks


def _authored_asks(rec: CaseRecord) -> list[tuple[str, str]]:
    if rec.case.judge is None:
        return []
    out: list[tuple[str, str]] = []
    for jq in rec.case.judge.extra_questions:
        qid = (jq.id or "").strip()
        ask = (jq.ask or "").strip()
        if qid and ask:
            out.append((qid, ask))
    return out


def _fixture_only_index(records: Sequence[CaseRecord]):
    proxies: list[CaseRecord] = []
    for rec in records:
        blank = rec.case.model_copy(update={"prompt": "", "pass_rubric": None, "judge": None})
        proxies.append(dataclasses.replace(rec, case=blank))
    return build_fixture_index(proxies, original_skill="")


def _exempt_fixture_text(
    train: Sequence[CaseRecord],
    original_files: Mapping[str, str],
) -> tuple[set[str], set[tuple[str, ...]]]:
    train_idx = _fixture_only_index(train)
    skill_blob = "\n".join(original_files.values())
    exempt_lits: set[str] = set(GENERIC_MULTIPLIER)
    exempt_lits.update(_l2_from_text(skill_blob))
    exempt_lits.update(capitalized_words(skill_blob))
    exempt_lits.update(build_leakage_index([], original_files=original_files).exempt)
    exempt_lits.update(train_idx.literals.keys())
    toks = _WORD_RE.findall(skill_blob.lower())
    exempt_ng = {
        tuple(toks[i : i + FIXTURE_NGRAM]) for i in range(max(0, len(toks) - FIXTURE_NGRAM + 1))
    }
    exempt_ng.update(train_idx.ngrams.keys())
    return exempt_lits, exempt_ng


def _id_token_pattern(case_id: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![A-Za-z0-9-]){re.escape(case_id)}(?![A-Za-z0-9-])")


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
            protected.append(ProtectedText(hid, "id", hid, "token"))
        prompt = (rec.case.prompt or "").strip()
        if len(prompt) >= MIN_WHOLE_FIELD_CHARS and prompt not in train_prompt_set:
            protected.append(ProtectedText(hid, "prompt", prompt, "substring"))
        rubric = (rec.case.pass_rubric or "").strip()
        if len(rubric) >= MIN_WHOLE_FIELD_CHARS and rubric not in train_rubric_set:
            protected.append(ProtectedText(hid, "pass_rubric", rubric, "substring"))
        for qid, ask in _authored_asks(rec):
            if len(ask) >= MIN_WHOLE_FIELD_CHARS and ask not in train_ask_set:
                protected.append(ProtectedText(hid, f"ask:{qid}", ask, "substring"))

        if not rec.files:
            continue
        held_idx = _fixture_only_index([rec])
        for lit, (kind, _split) in held_idx.literals.items():
            if kind == "case_id" or lit in exempt_lits:
                continue
            if kind == "quoted" and any(lit in text for text in original_files.values()):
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
            protected.append(ProtectedText(hid, f"fixture:{path or 'file'}", lit, "literal"))
        for ng in held_idx.ngrams:
            if ng not in exempt_ng:
                protected.append(ProtectedText(hid, "fixture:ngram", " ".join(ng), "ngram"))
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
    for where, text in sections.items():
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
                for line in text.splitlines():
                    if _line_has_literal(line, item.literal) or _line_has_number(
                        line, item.literal
                    ):
                        matched = True
                        break
            elif item.kind == "ngram":
                words = _WORD_RE.findall(text.lower())
                target = tuple(item.literal.split())
                ng_len = len(target)
                if ng_len >= FIXTURE_NGRAM:
                    for i in range(max(0, len(words) - ng_len + 1)):
                        if tuple(words[i : i + ng_len]) == target:
                            matched = True
                            break
            if matched:
                seen.add(key)
                hits.append(HeldOutHit(item.held_out_id, item.field, item.literal, where))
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


def assert_no_held_out_text(
    payload: str,
    held_out: Sequence[CaseRecord],
    *,
    train: Sequence[CaseRecord] = (),
    original_files: Mapping[str, str] | None = None,
) -> None:
    if not held_out:
        return
    protected = protected_held_out_text(held_out, train, original_files=original_files or {})
    hits = find_held_out_hits({"proposer": payload}, protected)
    if hits:
        raise HeldOutLeakError(leak_message(hits, preflight=False), exit_code=2)


def preflight_leak_check(
    *,
    train: Sequence[CaseRecord],
    held_out: Sequence[CaseRecord],
    editable_files: Mapping[str, str],
) -> None:
    if not held_out:
        return
    from afinar.optimize.proposer import (
        OPTIMIZER_SYSTEM,
        build_proposer_prompt,
        failure_entries,
        write_proposer_workspace,
    )

    synthetic = [
        CaseOutcome(
            case_id=rec.id,
            passed=False,
            errored=False,
            failures=("<runtime>",),
            judge_reasons=("<runtime>",),
            outputs=({"path": "<runtime>", "content": "<runtime>"},),
        )
        for rec in train
    ]
    sections: dict[str, str] = {"system": OPTIMIZER_SYSTEM}
    entries = failure_entries(synthetic, train)
    by_id = {r.id: r for r in train}
    for entry in entries:
        cid = str(entry.get("case_id", ""))
        rec = by_id.get(cid)
        if rec is None:
            continue
        sections[f"train:{cid}"] = (
            (rec.case.prompt or "") + "\n" + (rec.case.pass_rubric or "") + "\n" + json.dumps(entry)
        )
    with tempfile.TemporaryDirectory(prefix="afinar-leak-check-") as tmp:
        ws_text = write_proposer_workspace(Path(tmp), files=editable_files, train=train)
        sections["workspace:train/cases.json"] = ws_text
    sections["proposer"] = build_proposer_prompt(
        base_files=editable_files,
        failures=synthetic,
        train=train,
        feedback="",
        round_no=1,
    )
    protected = protected_held_out_text(held_out, train, original_files=editable_files)
    hits = find_held_out_hits(sections, protected)
    if hits:
        raise HeldOutLeakError(
            leak_message(hits, preflight=True),
            hint=(
                "Make the held-out case's id, prompt, rubric, judge questions and fixture "
                "text unique to it, or remove that text from the train cases."
            ),
            exit_code=2,
        )
