"""Case-supplied inputs (prompt + bound fixtures) for the judge, and the grounded-fact check."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict, cast

from afinar.document_text import extract_document_text
from afinar.judge_bank import (
    CHECK_CELL_LABELS,
    CHECK_CELL_ORDER,
    PASS_LOCK,
    canonical_choice,
    extract_choice,
    extract_reason,
)
from afinar.judge_spec import JudgeSpec, extra_question_passed
from afinar.pack import resolve_input_file
from afinar.pack_files import read_capped_text
from afinar.paths import project_root

if TYPE_CHECKING:
    from afinar.suite import TaskSpec

SUPPLIED_FILE_READ_CAP = 262_144
SUPPLIED_FILE_JUDGE_CAP = 6_000
SUPPLIED_TOTAL_JUDGE_CAP = 24_000
GROUNDED_FACTS_CAP = 40
GROUNDED_FACT_MAX_CHARS = 120
SUPPLIED_OVERRIDE_PREFIX = "Judge called supplied values invented"
SUPPLIED_INPUTS_NOTE = (
    "supplied_inputs holds what the user gave this check: the prompt and the files it "
    "bound. A number, date, name, or quoted text that appears in supplied_inputs is "
    "given, not invented or unsupported. grounded_in_inputs lists output values already "
    "found in supplied_inputs."
)

_QUOTE_SPAN_RE = re.compile(r'"([^"]{2,120})"|“([^”]{2,120})”|`([^`]{2,120})`')
_NUMBER_RE = re.compile(r"-?\d[\d,]*(?:\.\d+)?%?")
_NUMERIC_NEEDLE_RE = re.compile(r"^-?\d+(?:\.\d+)?%?$")
_THOUSANDS_COMMA_RE = re.compile(r"(?<=\d),(?=\d{3}\b)")
_CURRENCY_BEFORE_DIGIT_RE = re.compile(r"[$€£¥](?=\d)")
_TRAILING_ZERO_DEC_RE = re.compile(r"(\d)\.0+\b")
_BUILTIN_FLOOR = {
    "task_completion": "Fully completed",
    "correctness": "Mostly correct",
    "instruction_adherence": "Minor deviation",
    "evidence_action_validity": "Partially supported",
    "result_quality": "Mostly good",
}


class SuppliedFile(TypedDict):
    path: str
    text: str
    truncated: bool


class SuppliedInputs(TypedDict):
    prompt: str
    files: list[SuppliedFile]


def _coerce_supplied_inputs(raw: Mapping[object, object]) -> SuppliedInputs | None:
    prompt = raw.get("prompt")
    file_rows = raw.get("files")
    if not isinstance(prompt, str) or not isinstance(file_rows, list):
        return None
    files: list[SuppliedFile] = []
    for row in file_rows:
        if not isinstance(row, Mapping):
            continue
        path, text = row.get("path"), row.get("text")
        trunc = row.get("truncated")
        if isinstance(path, str) and isinstance(text, str):
            files.append(
                SuppliedFile(
                    path=path,
                    text=text,
                    truncated=isinstance(trunc, bool) and trunc,
                )
            )
    return SuppliedInputs(prompt=prompt, files=files)


def collect_supplied_inputs(
    task: TaskSpec,
    workspace: Path,
    *,
    baseline: Mapping[str, tuple[int, int]] | None,
    skill_root: Path | None,
) -> SuppliedInputs:
    files: list[SuppliedFile] = []
    for item in task.files:
        rel = str(item.src).replace("\\", "/").lstrip("/")
        if rel.startswith("evals/goldens/"):
            continue
        dest = workspace / item.dest
        key = Path(item.dest).as_posix()
        text = ""
        try:
            use_dest = (
                baseline is not None
                and key in baseline
                and dest.is_file()
                and (dest.stat().st_size, dest.stat().st_mtime_ns) == baseline[key]
            )
            if use_dest:
                path = dest
            else:
                resolved = resolve_input_file(
                    item.src, skill_root=skill_root, root=project_root()
                )
                path = resolved if resolved is not None else dest
            if path.is_file():
                text = read_capped_text(path, limit=SUPPLIED_FILE_READ_CAP) or ""
                if not text:
                    text = extract_document_text(path, limit=SUPPLIED_FILE_READ_CAP) or ""
        except OSError:
            pass
        files.append(SuppliedFile(path=item.dest, text=text, truncated=False))
    return SuppliedInputs(prompt=task.prompt or "", files=files)


def supplied_inputs_for_judge(supplied: SuppliedInputs | None) -> SuppliedInputs | None:
    if supplied is None:
        return None
    if not supplied["prompt"].strip() and not any(r["text"].strip() for r in supplied["files"]):
        return None
    total, out_files = 0, []
    for row in supplied["files"]:
        if total >= SUPPLIED_TOTAL_JUDGE_CAP:
            out_files.append(SuppliedFile(path=row["path"], text="", truncated=True))
            continue
        cap = min(SUPPLIED_FILE_JUDGE_CAP, SUPPLIED_TOTAL_JUDGE_CAP - total)
        chunk = row["text"][:cap]
        total += len(chunk)
        trunc = len(row["text"]) > cap or row["truncated"]
        out_files.append(SuppliedFile(path=row["path"], text=chunk, truncated=trunc))
    return SuppliedInputs(prompt=supplied["prompt"], files=out_files)


def normalize_fact(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text or "")
    quotes = (("“", '"'), ("”", '"'), ("‘", "'"), ("’", "'"), ("–", "-"), ("—", "-"), ("−", "-"))
    for old, new in quotes:
        folded = folded.replace(old, new)
    folded = _TRAILING_ZERO_DEC_RE.sub(r"\1", folded)
    folded = _CURRENCY_BEFORE_DIGIT_RE.sub("", folded)
    folded = _THOUSANDS_COMMA_RE.sub("", folded)
    folded = re.sub(r"\s+", " ", folded.casefold()).strip()
    return folded.strip(".,;:!?\"'`")


def extract_cited_facts(text: str) -> list[str]:
    spans, facts, seen = [], [], set()
    raw = text or ""
    for match in _QUOTE_SPAN_RE.finditer(raw):
        chunk = next(g for g in match.groups() if g is not None)
        if 2 <= len(chunk) <= GROUNDED_FACT_MAX_CHARS:
            spans.append((match.start(), match.end()))
            norm = normalize_fact(chunk)
            if norm and norm not in seen:
                seen.add(norm)
                facts.append(chunk)
    masked = list(raw)
    for start, end in spans:
        masked[start:end] = [" "] * (end - start)
    for match in _NUMBER_RE.finditer("".join(masked)):
        chunk = match.group(0)
        norm = normalize_fact(chunk)
        if norm and norm not in seen:
            seen.add(norm)
            facts.append(chunk)
    return facts


def _in_haystack(needle: str, haystack: str) -> bool:
    if not needle or not haystack:
        return False
    if _NUMERIC_NEEDLE_RE.fullmatch(needle):
        return re.search(rf"(?<![\d.]){re.escape(needle)}(?![\d])", haystack) is not None
    return needle in haystack


def fact_matched_in(fact: str, supplied: SuppliedInputs | None) -> str | None:
    if supplied is None or not (needle := normalize_fact(fact)):
        return None
    if _in_haystack(needle, normalize_fact(supplied["prompt"])):
        return "prompt"
    for row in supplied["files"]:
        if _in_haystack(needle, normalize_fact(row["text"])):
            return row["path"]
    return None


def fact_in_supplied(fact: str, supplied: SuppliedInputs | None) -> bool:
    return fact_matched_in(fact, supplied) is not None


def grounded_output_facts(
    outputs: Sequence[Mapping[str, object]] | None,
    supplied: SuppliedInputs | None,
) -> list[str]:
    if supplied is None:
        return []
    seen, out = set(), []
    for row in outputs or []:
        body = ""
        for key in ("content", "body", "extracted_text"):
            val = row.get(key)
            if isinstance(val, str) and val.strip():
                body = val
                break
        if not body:
            continue
        for fact in extract_cited_facts(body):
            if len(fact) > GROUNDED_FACT_MAX_CHARS:
                continue
            norm = normalize_fact(fact)
            if norm and norm not in seen and fact_in_supplied(fact, supplied):
                seen.add(norm)
                out.append(fact)
                if len(out) >= GROUNDED_FACTS_CAP:
                    return out
    return out


def supplied_state(raw: object, files: Sequence[Mapping[str, object]]) -> dict[str, object]:
    if not isinstance(raw, Mapping):
        return {}
    supplied = _coerce_supplied_inputs(cast(Mapping[object, object], raw))
    if supplied is None:
        return {}
    result: dict[str, object] = {"grounded_in_inputs": grounded_output_facts(files, supplied)}
    if (judge_view := supplied_inputs_for_judge(supplied)) is not None:
        result["supplied_inputs"] = judge_view
    return result


def attach_supplied_input_note(
    questions: Sequence[Mapping[str, object]],
    state: Mapping[str, object] | None,
) -> list[dict[str, object]]:
    if not questions or not isinstance(state, Mapping):
        return [dict(q) for q in questions]
    if not isinstance(state.get("supplied_inputs"), Mapping):
        return [dict(q) for q in questions]
    grounded = state.get("grounded_in_inputs")
    extra = (
        " Grounded values: " + ", ".join(str(i) for i in grounded[:20])
        if isinstance(grounded, list) and grounded
        else ""
    )
    out: list[dict[str, object]] = []
    for question in questions:
        item = dict(question)
        instructions = str(item.get("instructions") or "").strip()
        if not instructions:
            out.append(item)
            continue
        suffix, base = "", instructions
        if base.endswith("Pick exactly one."):
            suffix, base = "Pick exactly one.", base[: -len("Pick exactly one.")].rstrip()
        note = f"{base}\n\n{SUPPLIED_INPUTS_NOTE}{extra}"
        item["instructions"] = f"{note} {suffix}" if suffix else note
        out.append(item)
    return out


def _rescind_row(
    cited: list[str],
    supplied: SuppliedInputs,
    criterion: str,
    warnings: list[str],
    withdrawals: list[dict[str, str]],
    label: str,
) -> dict[str, object]:
    reason = (
        f"{SUPPLIED_OVERRIDE_PREFIX}: {', '.join(cited)}. "
        "They appear in this check's supplied inputs."
    )
    warnings.append(f"{label}: {reason}")
    for value in cited:
        if matched := fact_matched_in(value, supplied):
            withdrawals.append(
                {"criterion": criterion, "cited_value": value, "matched_in": matched}
            )
    return {"reason": reason, "source": "supplied_inputs"}


def rescind_grounded_invention(
    evaluated: Mapping[str, object],
    spec: JudgeSpec,
    state: Mapping[str, object],
) -> dict[str, object]:
    if evaluated.get("status") != "completed":
        return dict(evaluated)
    supplied = None
    for key in ("supplied_raw", "supplied_inputs"):
        raw = state.get(key)
        if isinstance(raw, Mapping):
            supplied = _coerce_supplied_inputs(cast(Mapping[object, object], raw))
            break
    if supplied is None or (
        not supplied["prompt"].strip() and not any(r["text"].strip() for r in supplied["files"])
    ):
        return dict(evaluated)
    raw_answers = evaluated.get("answers")
    if not isinstance(raw_answers, Mapping):
        return dict(evaluated)
    answers: dict[str, object] = dict(raw_answers)
    raw_warnings = evaluated.get("warnings")
    warnings = (
        [str(w) for w in raw_warnings if str(w).strip()]
        if isinstance(raw_warnings, list)
        else []
    )
    withdrawals: list[dict[str, str]] = []

    for key in CHECK_CELL_ORDER:
        ans = answers.get(key)
        canonical = canonical_choice(key, extract_choice(ans))
        if canonical is None or canonical.strip().lower() in PASS_LOCK[key]:
            continue
        cited = extract_cited_facts(extract_reason(ans) or "")
        if not cited or not all(fact_in_supplied(c, supplied) for c in cited):
            continue
        base = dict(ans) if isinstance(ans, Mapping) else {}
        meta = _rescind_row(cited, supplied, key, warnings, withdrawals, CHECK_CELL_LABELS[key])
        row = {**base, **meta}
        row["choice"] = _BUILTIN_FLOOR[key]
        row.pop("confidence", None)
        row.pop("probabilities", None)
        answers[key] = row

    for question in spec.extras:
        if question.type != "predicate":
            continue
        ans = answers.get(question.id)
        ok, _ = extra_question_passed(question, ans)
        if ok or ans is None:
            continue
        if isinstance(ans, Mapping) and ans.get("source") not in (None, "judge"):
            continue
        cited = extract_cited_facts(extract_reason(ans) or "")
        if not cited or not all(fact_in_supplied(c, supplied) for c in cited):
            continue
        meta = _rescind_row(cited, supplied, question.id, warnings, withdrawals, question.ask)
        answers[question.id] = {"probability": 1.0, "choice": "Yes", **meta}

    result = {**evaluated, "answers": answers, "warnings": warnings}
    if withdrawals:
        result["supplied_input_withdrawals"] = withdrawals
    return result
