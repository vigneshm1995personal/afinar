"""Fixture literal index and held-out candidate leakage gate."""

from __future__ import annotations

import contextlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

import yaml

from afinar.optimize.diff_gate import added_lines_per_file
from afinar.optimize.editable import EditableSet
from afinar.optimize.models import CaseRecord, Split

FIXTURE_NGRAM = 8
RUBRIC_NGRAM = 6
GENERIC_MULTIPLIER = frozenset({"1.5", "2", "2.0", "1.50", "2.00"})
GENERIC_TIMESTAMPS = frozenset({"0:00", "00:00", "0:00:00"})
LEAK_PROTECTED_SPLITS: frozenset[Split] = frozenset({"held_out"})
_STATE_TOKENS = frozenset({"California", "Colorado", "Nevada", "Alaska", "Texas"})
_STOP = frozenset(
    {
        "the",
        "a",
        "an",
        "and",
        "or",
        "of",
        "to",
        "in",
        "is",
        "are",
        "for",
        "with",
        "on",
        "that",
        "it",
        "as",
        "by",
        "not",
    }
)

_CAP_WORD = re.compile(r"[A-Z][a-z]+")
_CAP_SEQ = re.compile(r"(?:[A-Z][a-z]+\s+){1,2}[A-Z][a-z]+")
_DOLLAR_RE = re.compile(r"\$[\d,]+(?:\.\d{2})")
_DECIMAL_RE = re.compile(r"\b\d+\.\d+\b")
_INT3_RE = re.compile(r"\b\d{3,}\b")
_TIME_RE = re.compile(r"\b\d{1,2}:\d{2}\b")
_DATE_RE = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}(?:/\d{2,4})?|"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2}\s*-\s*\d{1,2},?\s*\d{4})\b",
    re.I,
)
_FILE_RE = re.compile(r"\b[a-z0-9][a-z0-9._/-]*\.(?:csv|md|txt|yaml|yml|json|py)\b", re.I)
_WORD_RE = re.compile(r"[a-z0-9]+")
_ID_LEAK_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9_-]{5,}\b")


@dataclass(frozen=True)
class FixtureHit:
    kind: Literal["name", "number", "date", "file", "case_id", "ngram", "rubric", "golden"]
    literal: str
    split: Split
    path: str


@dataclass(frozen=True)
class FixtureIndex:
    literals: Mapping[str, tuple[Literal["name", "number", "date", "file", "case_id"], Split]]
    ngrams: Mapping[tuple[str, ...], Split]
    exempt: frozenset[str]


def golden_text(rec: CaseRecord) -> str:
    golden_rel: str | None = None
    if rec.case.golden is not None:
        golden_rel = rec.case.golden.path.replace("\\", "/")
    if golden_rel:
        blob = rec.files.get(golden_rel)
        if blob is not None:
            return blob.decode("utf-8", errors="ignore")
    for path, blob in rec.files.items():
        norm = path.replace("\\", "/")
        if "/evals/goldens/" in norm or norm.startswith("evals/goldens/"):
            return blob.decode("utf-8", errors="ignore")
    return ""


def _record_text(rec: CaseRecord) -> str:
    parts = [rec.case.prompt, rec.case.pass_rubric or ""]
    for blob in rec.files.values():
        parts.append(blob.decode("utf-8", errors="ignore"))
    if rec.case.judge:
        for jq in rec.case.judge.extra_questions:
            parts.append(jq.ask)
    return "\n".join(parts)


def _lower_words(text: str) -> set[str]:
    caps = {w.lower() for w in _CAP_WORD.findall(text)}
    common: set[str] = set()
    for match in re.finditer(r"(?<![A-Za-z])([a-z]{2,})(?![A-Za-z])", text):
        word = match.group(1)
        if word not in caps:
            common.add(word)
    return common


def _l1_names(record_text: str, prompt_rubric: str) -> set[str]:
    pr_common = _lower_words(prompt_rubric)
    names: set[str] = set()
    for match in re.finditer(r"^([A-Z][a-z]+(?: [A-Z][a-z]+)*)\s*:", record_text, flags=re.M):
        phrase = match.group(1)
        names.add(phrase)
        for part in phrase.split():
            if len(part) >= 2 and part not in _STATE_TOKENS:
                names.add(part)
    for seq in _CAP_SEQ.findall(prompt_rubric):
        parts = [p for p in seq.split() if p.lower() not in pr_common and p not in _STATE_TOKENS]
        if len(parts) >= 2:
            names.add(" ".join(parts))
            for part in parts:
                if len(part) >= 3:
                    names.add(part)
    for tok in _CAP_WORD.findall(prompt_rubric):
        if len(tok) < 3 or tok in _STATE_TOKENS or tok.lower() in pr_common:
            continue
        names.add(tok)
    for line in record_text.splitlines():
        if "," not in line:
            continue
        head = line.split(",", 1)[0].strip()
        if re.match(r"^[A-Z][a-z]+ [A-Z][a-z]+$", head):
            for part in head.split():
                if len(part) >= 3:
                    names.add(part)
    return names


def _l2_from_text(text: str) -> set[str]:
    nums: set[str] = set()
    for m in _DOLLAR_RE.findall(text):
        nums.add(m)
        nums.add(m.lstrip("$").replace(",", ""))
    for m in _DECIMAL_RE.findall(text):
        if m not in GENERIC_MULTIPLIER:
            nums.add(m)
    for m in _INT3_RE.findall(text):
        nums.add(m)
    for m in _TIME_RE.findall(text):
        nums.add(m)
    return nums


def _l3_from_text(text: str) -> set[str]:
    return set(_DATE_RE.findall(text))


def _l4_from_text(rec: CaseRecord, text: str) -> set[str]:
    files: set[str] = set()
    for inp in rec.case.input.files:
        files.add(inp.src.rsplit("/", 1)[-1].lower())
        files.add(inp.src.lower())
        if inp.dest:
            files.add(inp.dest.rsplit("/", 1)[-1].lower())
            files.add(inp.dest.lower())
    if rec.case.golden:
        files.add(rec.case.golden.path.lower())
        files.add(rec.case.golden.path.rsplit("/", 1)[-1].lower())
    for m in _FILE_RE.findall(text):
        files.add(m.lower())
    return files


def _exempt_ngrams(skill: str) -> set[tuple[str, ...]]:
    toks = _WORD_RE.findall(skill.lower())
    return {
        tuple(toks[i : i + FIXTURE_NGRAM]) for i in range(max(0, len(toks) - FIXTURE_NGRAM + 1))
    }


def build_fixture_index(records: Sequence[CaseRecord], *, original_skill: str) -> FixtureIndex:
    literals: dict[str, tuple[Literal["name", "number", "date", "file", "case_id"], Split]] = {}
    ngrams: dict[tuple[str, ...], Split] = {}

    def add_lit(
        lit: str,
        kind: Literal["name", "number", "date", "file", "case_id"],
        split: Split,
    ) -> None:
        if lit:
            literals.setdefault(lit, (kind, split))

    for rec in records:
        text = _record_text(rec)
        sp = rec.split
        prompt_rubric = rec.case.prompt + "\n" + (rec.case.pass_rubric or "")
        for name in _l1_names(text, prompt_rubric):
            add_lit(name, "name", sp)
        for num in _l2_from_text(text):
            add_lit(num, "number", sp)
        for dt in _l3_from_text(text):
            add_lit(dt, "date", sp)
        for fname in _l4_from_text(rec, text):
            add_lit(fname, "file", sp)
        add_lit(rec.id, "case_id", sp)
        words = _WORD_RE.findall(text.lower())
        for i in range(max(0, len(words) - FIXTURE_NGRAM + 1)):
            ngrams[tuple(words[i : i + FIXTURE_NGRAM])] = sp

    exempt: set[str] = set(GENERIC_MULTIPLIER) | GENERIC_TIMESTAMPS
    exempt.update(_l2_from_text(original_skill))
    exempt.update(_l1_names(original_skill, original_skill))
    exempt.update(_DOLLAR_RE.findall(original_skill))
    exempt.update(_DECIMAL_RE.findall(original_skill))
    return FixtureIndex(literals=literals, ngrams=ngrams, exempt=frozenset(exempt))


def build_leakage_index(
    records: Sequence[CaseRecord],
    *,
    original_files: Mapping[str, str],
) -> FixtureIndex:
    return build_fixture_index(records, original_skill=original_files.get("SKILL.md", ""))


def _line_has_number(line: str, lit: str) -> bool:
    if lit.startswith("$"):
        return lit in line
    digits = lit.replace(",", "")
    normalized = line.replace(",", "")
    return re.search(rf"(?<!\d){re.escape(digits)}(?!\d)", normalized) is not None


def _line_has_literal(line: str, lit: str) -> bool:
    if " " in lit:
        return lit in line
    return re.search(rf"\b{re.escape(lit)}\b", line) is not None


def _yaml_string_leaves(obj: object, out: set[str]) -> None:
    if isinstance(obj, dict):
        for v in obj.values():
            _yaml_string_leaves(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _yaml_string_leaves(v, out)
    elif isinstance(obj, str) and len(obj.split()) >= 3:
        out.add(obj)


def _id_leak_literals(text: str) -> set[str]:
    found: set[str] = set()
    for token in _ID_LEAK_RE.findall(text):
        inner_upper = any(ch.isupper() for ch in token[1:])
        if any(ch.isdigit() for ch in token) or "_" in token or inner_upper:
            found.add(token)
    return found


def scan_leakage(
    candidate: Mapping[str, str],
    original: EditableSet,
    records: Sequence[CaseRecord],
    *,
    protected_splits: frozenset[Split] = LEAK_PROTECTED_SPLITS,
) -> list[FixtureHit]:
    protected = [r for r in records if r.split in protected_splits]
    if not protected:
        return []
    index = build_leakage_index(protected, original_files=original.files)
    added = added_lines_per_file(original.files, candidate)
    if not added:
        return []

    orig_blob = "\n".join(original.files.values())
    orig_lower = orig_blob.lower()
    exempt_ng = _exempt_ngrams(orig_blob)
    hits: list[FixtureHit] = []

    for path, lines in added.items():
        joined = "\n".join(lines)
        joined_lower = joined.lower()
        for lit, (kind, split) in index.literals.items():
            if lit in index.exempt:
                continue
            if kind == "file":
                if lit in orig_lower:
                    continue
                if any(lit in line.lower() for line in lines):
                    hits.append(FixtureHit(kind=kind, literal=lit, split=split, path=path))
            elif kind == "number":
                if lit in orig_lower:
                    continue
                if any(_line_has_number(line, lit) for line in lines):
                    hits.append(FixtureHit(kind=kind, literal=lit, split=split, path=path))
            else:
                if lit in orig_blob:
                    continue
                if any(_line_has_literal(line, lit) for line in lines):
                    hits.append(FixtureHit(kind=kind, literal=lit, split=split, path=path))

        words = _WORD_RE.findall(joined_lower)
        for i in range(max(0, len(words) - FIXTURE_NGRAM + 1)):
            ng = tuple(words[i : i + FIXTURE_NGRAM])
            if ng in exempt_ng:
                continue
            if ng in index.ngrams:
                hits.append(
                    FixtureHit(
                        kind="ngram",
                        literal=" ".join(ng),
                        split=index.ngrams[ng],
                        path=path,
                    )
                )

    for rec in protected:
        rubric = (rec.case.pass_rubric or "").lower()
        words = _WORD_RE.findall(rubric)
        for i in range(max(0, len(words) - RUBRIC_NGRAM + 1)):
            ng = tuple(words[i : i + RUBRIC_NGRAM])
            if sum(1 for t in ng if t in _STOP) >= 3:
                continue
            phrase = " ".join(ng)
            if phrase in orig_lower:
                continue
            for path, lines in added.items():
                if phrase in " ".join(lines).lower():
                    hits.append(
                        FixtureHit(kind="rubric", literal=phrase, split=rec.split, path=path)
                    )

        gtext = golden_text(rec)
        if not gtext:
            continue
        exempt = set(GENERIC_MULTIPLIER) | GENERIC_TIMESTAMPS
        exempt.update(_l2_from_text(orig_blob))
        exempt.update(_l3_from_text(orig_blob))
        golden_lits: set[tuple[str, Literal["golden", "number"]]] = set()
        for num in _l2_from_text(gtext):
            if num not in exempt and not (num.isdigit() and len(num) < 3):
                golden_lits.add((num, "number"))
        for dt in _l3_from_text(gtext):
            if dt not in exempt and dt not in orig_blob:
                golden_lits.add((dt, "golden"))
        for ident in _id_leak_literals(gtext):
            if ident not in orig_blob:
                golden_lits.add((ident, "golden"))
        leaves: set[str] = set()
        with contextlib.suppress(yaml.YAMLError, TypeError, ValueError):
            _yaml_string_leaves(yaml.safe_load(gtext), leaves)
        for leaf in leaves:
            if leaf.lower() not in orig_lower:
                golden_lits.add((leaf, "golden"))
        for lit, gkind in golden_lits:
            if lit in orig_blob or (gkind == "number" and lit in orig_lower):
                continue
            ci = gkind == "golden" and " " in lit
            needle = lit.lower() if ci else lit
            for path, lines in added.items():
                blob = "\n".join(lines)
                if needle in (blob.lower() if ci else blob):
                    hits.append(FixtureHit(kind=gkind, literal=lit, split=rec.split, path=path))

    dedup: dict[tuple[str, str, str, str], FixtureHit] = {}
    for h in hits:
        dedup[(h.kind, h.literal, h.split, h.path)] = h
    return list(dedup.values())
