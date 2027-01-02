"""Which held-out words are names, identifiers or quoted literals (evidence, not capitals)."""

from __future__ import annotations

import re

# Whole words only: "Fast" in "FastAPI" is part of an identifier, not a name.
_CAP_WORD = re.compile(r"(?<![A-Za-z])[A-Z][a-z]+(?![A-Za-z])")
_CAP_SEQ = re.compile(r"(?<![A-Za-z])(?:[A-Z][a-z]+\s+){1,2}[A-Z][a-z]+(?![A-Za-z])")
_LABEL_RE = re.compile(r"^([A-Z][a-z]+(?: [A-Z][a-z]+)*)\s*:", re.M)
_CSV_NAME_RE = re.compile(r"^[A-Z][a-z]+ [A-Z][a-z]+$")
_STATE_TOKENS = frozenset({"California", "Colorado", "Nevada", "Alaska", "Texas"})
# A standalone prose word: "acme" inside "billing@acme.com" or "acme_id" is not one.
_PROSE_LOWER = re.compile(r"(?<![\w.@/\\-])[a-z]{2,}(?![\w@/\\-]|\.\w)")
# Before a word that is capitalised only because it opens a sentence or list item.
_LIST_MARKER = re.compile(r"[ \t]*[-*#>]+")
_NUMBERED = re.compile(r"\(\w{1,2}\)\Z")
_OPENING_QUOTE = re.compile(r"(?:\A|[\s(\[])[\"'“‘]\Z")
# The period of "Mr." or "e.g." does not end a sentence.
_ABBREVIATION = re.compile(r"\b(?:[A-Z][a-z]|[a-z])\.\Z")
_ID_LEAK_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9_-]{5,}\b")
_QUOTED_RE = re.compile(r"`([^`\n]{6,})`")


def lower_words(text: str) -> set[str]:
    return set(_PROSE_LOWER.findall(text))


def _opens_sentence(text: str, start: int) -> bool:
    if _OPENING_QUOTE.search(text[max(0, start - 2) : start]):
        return True
    head = text[:start].rstrip(" \t\"'`*_([")
    if _ABBREVIATION.search(head[-4:]):
        return False
    if not head or head[-1] in ".!?:;\n":
        return True
    if _NUMBERED.search(head[-5:]):
        return True
    return _LIST_MARKER.fullmatch(head[head.rfind("\n") + 1 :]) is not None


def _mid_sentence_words(text: str) -> set[str]:
    return {m.group() for m in _CAP_WORD.finditer(text) if not _opens_sentence(text, m.start())}


def proper_names(record_text: str, prompt_rubric: str, context: str = "") -> set[str]:
    """Names in a case. A word written in lowercase anywhere is not one, and a single word
    must also be capitalised mid-sentence, where the capital carries information."""
    common = lower_words(f"{record_text}\n{prompt_rubric}\n{context}")

    def rare(word: str) -> bool:
        return len(word) >= 3 and word not in _STATE_TOKENS and word.lower() not in common

    names: set[str] = set()
    in_prompt = {m.group(1) for m in _LABEL_RE.finditer(prompt_rubric)}
    for match in _LABEL_RE.finditer(record_text):
        phrase = match.group(1)
        parts = [p for p in phrase.split() if rare(p)]
        # "Pass:" in a rubric is a heading; "Vance:" in a fixture is data.
        if parts and (" " in phrase or phrase not in in_prompt):
            names.add(phrase)
            names.update(parts)
    for match in _CAP_SEQ.finditer(prompt_rubric):
        parts = [p for p in match.group().split() if rare(p)]
        if len(parts) >= 2:
            names.add(" ".join(parts))
        if len(parts) >= 3 and _opens_sentence(prompt_rubric, match.start()):
            names.add(" ".join(parts[1:]))
    names.update(w for w in _mid_sentence_words(prompt_rubric) if rare(w))
    for line in record_text.splitlines():
        head = line.split(",", 1)[0].strip()
        if "," in line and _CSV_NAME_RE.match(head):
            names.update(p for p in head.split() if rare(p))
    return names


def opening_words(prompt_rubric: str, context: str = "") -> set[str]:
    """Words capitalised only where any word would be, so the held-out text cannot say
    whether they are names. The candidate can: see `used_as_name`."""
    common = lower_words(f"{prompt_rubric}\n{context}")
    words = capitalized_words(prompt_rubric) - _mid_sentence_words(prompt_rubric)
    return {w for w in words if len(w) >= 3 and w.lower() not in common} - _STATE_TOKENS


def used_as_name(added_lines: list[str]) -> set[str]:
    """Words the candidate capitalises mid-sentence and never writes in lowercase."""
    text = "\n".join(line for line in added_lines if not line.lstrip().startswith("#"))
    common = lower_words(text)
    return {w for w in _mid_sentence_words(text) if w.lower() not in common}


def capitalized_words(text: str) -> set[str]:
    return set(_CAP_WORD.findall(text))


def identifiers(text: str) -> set[str]:
    """Tokens with digits, underscores or inner capitals."""
    found: set[str] = set()
    for token in _ID_LEAK_RE.findall(text):
        inner_upper = any(ch.isupper() for ch in token[1:])
        if any(ch.isdigit() for ch in token) or "_" in token or inner_upper:
            found.add(token)
    return found


def quoted_literals(text: str) -> set[str]:
    """Backticked test strings; a single plain word such as `status` is not distinguishing."""
    return {q for q in (m.strip() for m in _QUOTED_RE.findall(text)) if not q.isalpha()}


def contains_token(text: str, literal: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(literal)}(?!\w)", text) is not None
