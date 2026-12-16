"""Normalized fact extraction and supplied-input matching for judge withdrawal.

A cited value counts as grounded only when it is *significant* and appears in the
haystack with token or digit boundaries (substring matches inside longer words do
not count).

Significance rule:
- bare numbers (after normalization) always count;
- otherwise at least two non-stopword tokens, or one token that is ≥4 characters
  or contains a digit.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from pathlib import Path

from afinar.pack_files import _OUTPUT_MAGICS

_QUOTE_SPAN_RE = re.compile(r'"([^"]{2,120})"|“([^”]{2,120})”|`([^`]{2,120})`')
_NUMBER_RE = re.compile(r"-?\d[\d,]*(?:\.\d+)?%?")
_NUMERIC_NEEDLE_RE = re.compile(r"^-?\d+(?:\.\d+)?%?$")
_THOUSANDS_COMMA_RE = re.compile(r"(?<=\d),(?=\d{3}\b)")
_CURRENCY_BEFORE_DIGIT_RE = re.compile(r"[$€£¥](?=\d)")
_TRAILING_ZERO_DEC_RE = re.compile(r"(\d)\.0+\b")
_TOKEN_GAP_RE = re.compile(r"[\W_]+", re.UNICODE)

GROUNDED_FACT_MAX_CHARS = 120
GROUNDED_FACTS_CAP = 40

_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "ch",
        "file",
        "files",
        "for",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "the",
        "this",
        "to",
        "was",
        "were",
    }
)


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


def cited_fact_is_significant(normalized: str) -> bool:
    if not normalized:
        return False
    if _NUMERIC_NEEDLE_RE.fullmatch(normalized):
        return True
    tokens = [t for t in _TOKEN_GAP_RE.split(normalized) if t]
    significant = [
        t for t in tokens if t not in _STOPWORDS and (len(t) > 2 or any(ch.isdigit() for ch in t))
    ]
    if len(significant) >= 2:
        return True
    if len(significant) == 1:
        token = significant[0]
        return len(token) >= 4 or any(ch.isdigit() for ch in token)
    return False


def _in_haystack(needle: str, haystack: str) -> bool:
    if not needle or not haystack:
        return False
    if _NUMERIC_NEEDLE_RE.fullmatch(needle):
        return re.search(rf"(?<![\d.]){re.escape(needle)}(?![\d])", haystack) is not None
    tokens = [t for t in _TOKEN_GAP_RE.split(needle) if t]
    if not tokens:
        return False
    parts = [rf"(?<![\w\d]){re.escape(t)}(?![\w\d])" for t in tokens]
    pattern = parts[0]
    for part in parts[1:]:
        pattern += r"[\W_]+" + part
    return re.search(pattern, haystack) is not None


def fact_matched_in(
    fact: str,
    supplied: Mapping[str, object] | None,
) -> str | None:
    if supplied is None or not (needle := normalize_fact(fact)):
        return None
    if not cited_fact_is_significant(needle):
        return None
    prompt = supplied.get("prompt")
    if isinstance(prompt, str) and _in_haystack(needle, normalize_fact(prompt)):
        return "prompt"
    file_rows = supplied.get("files")
    if not isinstance(file_rows, list):
        return None
    for row in file_rows:
        if not isinstance(row, Mapping):
            continue
        path, text = row.get("path"), row.get("text")
        if (
            isinstance(path, str)
            and isinstance(text, str)
            and _in_haystack(needle, normalize_fact(text))
        ):
            return path
    return None


def fact_in_supplied(fact: str, supplied: Mapping[str, object] | None) -> bool:
    return fact_matched_in(fact, supplied) is not None


def grounded_output_facts(
    outputs: Sequence[Mapping[str, object]] | None,
    supplied: Mapping[str, object] | None,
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


def fixture_path_is_document(path: Path) -> bool:
    try:
        head = path.read_bytes()[:8]
    except OSError:
        return False
    if head.startswith(b"%PDF"):
        return True
    suffix = path.suffix.lower()
    return suffix in {".pdf", ".docx", ".xlsx", ".xlsm"}


def read_supplied_fixture_text(path: Path, *, limit: int) -> str:
    """Read text for supplied-input haystack (document extract or UTF-8 head)."""
    from afinar.document_text import extract_document_text

    if not path.is_file():
        return ""
    if fixture_path_is_document(path):
        extracted = extract_document_text(path, limit=limit)
        if not extracted:
            return ""
        return extracted[:limit] if limit > 0 else extracted
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    for magic, _, _ in _OUTPUT_MAGICS:
        if data.startswith(magic):
            return ""
    if b"\0" in data[:1024]:
        return ""
    text = data.decode("utf-8", errors="replace")
    if limit > 0 and len(text) > limit:
        return text[:limit]
    return text
