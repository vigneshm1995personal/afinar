"""Deterministic template lint for SKILL.md and related text files."""

from __future__ import annotations

import os
import re
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

RULE_IDS: tuple[str, ...] = ("TL01", "TL02", "TL03", "TL04")
TEXT_SUFFIXES = frozenset({".md", ".txt", ".html"})
SCAN_DIRS = ("templates", "references", "assets")
MAX_FILE_BYTES = 512 * 1024
EXCERPT_MAX = 200

_TIMESTAMP = r"\b\d{1,2}:\d{2}(?::\d{2})?\b"
_DATE = (
    r"\b\d{4}-\d{2}-\d{2}\b|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)"
    r"[a-z]*\.?\s+\d{1,2}\b"
)
_PERCENT = r"\b\d+(?:[.,]\d+)?\s?%"
_MONEY = r"[$€£]\s?\d"
_NUM_UNIT = (
    r"\b\d+(?:[.,]\d+)?\s?(?:ms|s|sec|secs|seconds?|mins?|minutes?|h|hrs?|hours?|days?|"
    r"weeks?|x|k|m|mb|gb|tb|users|requests|orders|errors|views|subscribers)\b"
)
_QUOTED = r"\"[^\"\n]{3,}\"|“[^”\n]{3,}”|'[^'\n]{6,}'"
CONCRETE = re.compile("|".join([_TIMESTAMP, _DATE, _PERCENT, _MONEY, _NUM_UNIT, _QUOTED]), re.I)
BARE_NUMBER = re.compile(r"(?<![\w.])\d+(?:\.\d+)?(?![\w.])")

_ANGLE = re.compile(r"<([^<>\n]{2,160})>")
_SQUARE = re.compile(r"\[([^\[\]\n]{2,160})\](?!\()")
_MUSTACHE = re.compile(r"\{\{\s*([^{}\n]{1,160}?)\s*\}\}")
_HTML_TAG = re.compile(r"^/?[A-Za-z][\w-]*(?:\s+[\w:-]+(?:=(?:\"[^\"]*\"|'[^']*'|\S+))?)*\s*/?$")
_EXAMPLE_MARKER = re.compile(
    r"^\s*(?:e\.g\.|eg\.?|example|ex\.|sample|such as|like)\b\s*:?\s*", re.I
)
_LABEL_PREFIX = re.compile(
    r"^\s*(?:[-*+]\s+|\d+[.)]\s+)?\**_?([A-Za-z][A-Za-z0-9 /&()'-]{0,39}?)_?\**\s*:"
)
_PLACEHOLDER_ONLY = re.compile(r"^\s*(?:\.{3}|…|_+|-+|x+|tbd|todo|n/?a)\s*$", re.I)
_INSTRUCTION_START = re.compile(
    r"^\s*(?:describe|explain|summari[sz]e|list|insert|add|write|enter|fill|paste|"
    r"your|the user'?s?|user[- ]provided|from the|todo|tbd|one[- ]line|short|brief)\b",
    re.I,
)

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")
_TL02_INTRO = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:\*\*|__)?(?:example|sample|for example)\b[^\n]{0,60}$",
    re.I,
)
_TL03 = re.compile(
    r"\b(?:add|include|insert|put|provide|give|list|cite|drop in)\s+"
    r"(?:(?:an?|the|some|a few|few|\d+|relevant|specific|real|concrete|supporting|key|"
    r"compelling|catchy|punchy)\s+)*"
    r"(?P<noun>examples?|numbers?|statistics?|stats|chapters?|quotes?|quotations?|timestamps?|"
    r"times|dates?|figures?|metrics?|percentages?|data points?|testimonials?)\b",
    re.I,
)
_TL03_GUARD = re.compile(
    r"\bonly if\b|\bif (?:the user|they|it is|available|provided|given|known)\b|"
    r"\bwhen (?:provided|given|available|known)\b|"
    r"\bfrom the (?:input|user|transcript|source|notes)\b|"
    r"\b(?:never|do not|don't) (?:invent|make up|fabricate|guess)\b|\bprovided by the user\b",
    re.I,
)
_TEMPLATE_SECTION = re.compile(r"\b(template|format|output|structure|skeleton|layout)\b", re.I)
_EG_CONCRETE = re.compile(r"\be\.g\.,?\s*", re.I)

_SINGULARIZE: dict[str, str] = {
    "times": "timestamp",
    "timestamps": "timestamp",
    "stats": "statistic",
    "statistics": "statistic",
    "quotations": "quote",
    "quotes": "quote",
    "chapters": "chapter",
    "numbers": "number",
    "examples": "example",
    "figures": "figure",
    "metrics": "metric",
    "percentages": "percentage",
    "dates": "date",
    "data points": "data point",
    "testimonials": "testimonial",
}


@dataclass(frozen=True)
class LintFinding:
    rule_id: str
    file: str
    line: int
    excerpt: str
    slot_name: str
    severity: Literal["warn"] = "warn"

    def to_dict(self) -> dict[str, object]:
        return {
            "rule_id": self.rule_id,
            "file": self.file,
            "line": self.line,
            "excerpt": self.excerpt,
            "slot_name": self.slot_name,
            "severity": self.severity,
        }


def _excerpt(line: str) -> str:
    stripped = line.strip()
    if len(stripped) <= EXCERPT_MAX:
        return stripped
    return stripped[: EXCERPT_MAX - 1] + "…"


def _normalize_slot(text: str) -> str:
    cleaned = " ".join(text.lower().split()).strip(" \t\n\r.,;:!?\"'")
    if len(cleaned) > 40:
        cleaned = cleaned[:40].rstrip()
    return cleaned or "slot"


def _is_example_label(label: str) -> bool:
    return bool(_EXAMPLE_MARKER.match(label.strip()))


def _singularize_noun(noun: str) -> str:
    low = noun.lower().strip()
    if low in _SINGULARIZE:
        return _SINGULARIZE[low]
    if low.endswith("s"):
        return low.rstrip("s")
    return low


def _placeholder_candidates(line: str) -> list[tuple[str, str, str]]:
    """Return (kind, inner, full_match) for angle, square, mustache."""
    out: list[tuple[str, str, str]] = []
    for m in _ANGLE.finditer(line):
        inner = m.group(1)
        if _HTML_TAG.match(inner.strip()):
            continue
        low = inner.strip().lower()
        if low.startswith(("http://", "https://", "!--", "mailto:")):
            continue
        out.append(("angle", inner, m.group(0)))
    for m in _SQUARE.finditer(line):
        inner = m.group(1)
        if inner in (" ", "x", "X"):
            continue
        if re.match(r"^\^?\d+$", inner.strip()):
            continue
        out.append(("square", inner, m.group(0)))
    for m in _MUSTACHE.finditer(line):
        out.append(("mustache", m.group(1), m.group(0)))
    return out


def _slot_from_placeholder_inner(inner: str) -> str | None:
    if ":" in inner:
        label, rest = inner.split(":", 1)
        label = label.strip()
        if label and not _is_example_label(label):
            return _normalize_slot(label)
    return None


def _slot_name(line: str, inner: str, heading: str, *, tl03_noun: str | None = None) -> str:
    from_ph = _slot_from_placeholder_inner(inner)
    if from_ph:
        return from_ph
    lm = _LABEL_PREFIX.match(line)
    if lm and not _is_example_label(lm.group(1)):
        return _normalize_slot(lm.group(1))
    if tl03_noun:
        return _normalize_slot(_singularize_noun(tl03_noun))
    head = heading.strip()
    head = re.sub(r"^(?:example|sample)\s+", "", head, flags=re.I).strip()
    if head:
        return _normalize_slot(head)
    return "slot"


def _iter_text_files(skill_root: Path) -> list[Path]:
    ordered: list[Path] = []
    skill_md = skill_root / "SKILL.md"
    if skill_md.is_file():
        ordered.append(skill_md)
    extra: list[Path] = []
    for dirname in SCAN_DIRS:
        base = skill_root / dirname
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames.sort()
            filenames.sort()
            for fname in filenames:
                p = Path(dirpath) / fname
                extra.append(p)
    extra.sort(key=lambda p: p.relative_to(skill_root).as_posix())
    return ordered + extra


def _read_text_file(path: Path, skill_root: Path) -> str | None:
    if path.is_symlink():
        return None
    if path.suffix.lower() not in TEXT_SUFFIXES:
        return None
    try:
        st = path.stat()
    except OSError:
        return None
    if st.st_size > MAX_FILE_BYTES:
        return None
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw:
        return None
    try:
        return raw.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError:
        return None


def _check_tl01(line: str, heading: str, line_no: int, rel: str) -> LintFinding | None:
    for _kind, inner, _full in _placeholder_candidates(line):
        inner_stripped = inner.strip()
        if _EXAMPLE_MARKER.match(inner_stripped):
            rest = _EXAMPLE_MARKER.sub("", inner_stripped).strip()
            if rest and not _PLACEHOLDER_ONLY.match(rest):
                sn = _slot_name(line, inner, heading)
                return LintFinding("TL01", rel, line_no, _excerpt(line), sn)
        if CONCRETE.search(inner):
            sn = _slot_name(line, inner, heading)
            return LintFinding("TL01", rel, line_no, _excerpt(line), sn)
        if _kind == "mustache" and re.match(r"^example\w*$", inner_stripped, re.I):
            sn = _slot_name(line, inner, heading)
            return LintFinding("TL01", rel, line_no, _excerpt(line), sn)

    for m in _EG_CONCRETE.finditer(line):
        tail = line[m.end() : m.end() + 40]
        if CONCRETE.search(tail):
            sn = _slot_name(line, "", heading)
            return LintFinding("TL01", rel, line_no, _excerpt(line), sn)
    return None


def _tl02_block_lines(
    lines: list[str], start: int, intro_line: str
) -> tuple[list[tuple[int, str]], int]:
    """Return ((line_no, text), ...) for block and index after block."""
    if start >= len(lines):
        return [], start
    blank_allow = 2
    i = start
    while i < len(lines) and not lines[i].strip():
        blank_allow -= 1
        i += 1
        if blank_allow < 0:
            break
    if i >= len(lines):
        return [], i

    first = lines[i]
    if _FENCE.match(first):

        def fence_kind(s: str) -> str:
            m = _FENCE.match(s)
            return m.group(1) if m else ""

        open_k = fence_kind(first)
        block: list[tuple[int, str]] = [(i + 1, first)]
        i += 1
        while i < len(lines):
            block.append((i + 1, lines[i]))
            if _FENCE.match(lines[i]) and fence_kind(lines[i]) == open_k and i > start:
                i += 1
                break
            i += 1
        return block, i

    if first.startswith(("    ", "\t")):
        block = []
        while i < len(lines):
            ln = lines[i]
            if ln.strip() and not ln.startswith(("    ", "\t")):
                break
            block.append((i + 1, ln))
            i += 1
        return block, i

    if first.lstrip().startswith(">"):
        block = []
        while i < len(lines):
            ln = lines[i]
            if ln.strip() and not ln.lstrip().startswith(">"):
                break
            block.append((i + 1, ln))
            i += 1
        return block, i

    hm = _HEADING.match(intro_line)
    if hm:
        intro_level = len(hm.group(1))
        block = []
        while i < len(lines):
            ln = lines[i]
            nh = _HEADING.match(ln)
            if nh and len(nh.group(1)) <= intro_level:
                break
            block.append((i + 1, ln))
            i += 1
        return block, i

    return [], start


def _check_tl02_blocks(lines: list[str], rel: str) -> tuple[list[LintFinding], set[int]]:
    findings: list[LintFinding] = []
    consumed: set[int] = set()
    heading_stack: list[tuple[int, str]] = []
    in_fm = rel == "SKILL.md" and lines and lines[0].strip() == "---"

    i = 0
    while i < len(lines):
        line = lines[i]
        line_no = i + 1
        if in_fm:
            if line.strip() == "---" and line_no > 1:
                in_fm = False
            i += 1
            continue
        if line.strip().startswith("<!--") and line.strip().endswith("-->"):
            i += 1
            continue
        _line_heading_update(line, heading_stack)
        if _TL02_INTRO.match(line):
            intro = line
            hm = _HEADING.match(intro)
            intro_heading = hm.group(2) if hm else intro.strip("*#:_ ")
            block, nxt = _tl02_block_lines(lines, i + 1, intro)
            for bline_no, bl in block:
                consumed.add(bline_no - 1)
                if CONCRETE.search(bl) or BARE_NUMBER.search(bl):
                    sn = _slot_name(bl, "", intro_heading)
                    lm = _LABEL_PREFIX.match(bl)
                    if lm and not _is_example_label(lm.group(1)):
                        sn = _normalize_slot(lm.group(1))
                    findings.append(LintFinding("TL02", rel, bline_no, _excerpt(bl), sn))
                    break
            i = nxt if block else i + 1
            continue
        i += 1
    return findings, consumed


def _check_tl03(line: str, heading: str, line_no: int, rel: str) -> LintFinding | None:
    m = _TL03.search(line)
    if not m or _TL03_GUARD.search(line):
        return None
    noun = m.group("noun")
    sn = _slot_name(line, "", heading, tl03_noun=noun)
    return LintFinding("TL03", rel, line_no, _excerpt(line), sn)


def _value_is_sample(value: str) -> bool:
    if re.search(_QUOTED, value):
        return True
    stripped = value
    for m in (
        list(_ANGLE.finditer(value))
        + list(_MUSTACHE.finditer(value))
        + list(_SQUARE.finditer(value))
    ):
        stripped = stripped.replace(m.group(0), "")
    if CONCRETE.search(stripped):
        return True
    for _k, inner, _f in _placeholder_candidates(value):
        words = [w for w in inner.split() if w]
        if (
            len(words) >= 4
            and not _PLACEHOLDER_ONLY.match(inner.strip())
            and not _INSTRUCTION_START.match(inner.strip())
        ):
            return True
    if "{" not in value:
        plain = value
        for pat in (_ANGLE, _SQUARE):
            for m in pat.finditer(value):
                plain = plain.replace(m.group(0), "")
        if "<" not in plain and "[" not in plain:
            words = [w for w in re.findall(r"[A-Za-z]\w*", plain)]
            if len(words) >= 3:
                return True
    return False


def _check_tl04(
    line: str,
    line_no: int,
    rel: str,
    *,
    in_template_section: bool,
) -> LintFinding | None:
    if not (rel.startswith("templates/") or in_template_section):
        return None
    m = _LABEL_PREFIX.match(line)
    if not m:
        return None
    label = m.group(1)
    if _is_example_label(label):
        return None
    value = line[m.end() :].strip()
    if not value or not _value_is_sample(value):
        return None
    sn = _normalize_slot(label)
    return LintFinding("TL04", rel, line_no, _excerpt(line), sn)


def _line_heading_update(line: str, stack: list[tuple[int, str]]) -> None:
    hm = _HEADING.match(line)
    if not hm:
        return
    level = len(hm.group(1))
    while stack and stack[-1][0] >= level:
        stack.pop()
    stack.append((level, hm.group(2).strip()))


def lint_text(
    text: str,
    *,
    rel_path: str,
    rules: Collection[str] | None = None,
) -> list[LintFinding]:
    active = set(RULE_IDS if rules is None else rules)
    for rid in active:
        if rid not in RULE_IDS:
            raise ValueError(f"Unknown rule: {rid}")

    lines = text.replace("\r\n", "\n").split("\n")
    findings: list[LintFinding] = []
    seen: set[tuple[str, str, int]] = set()

    def add(f: LintFinding) -> None:
        key = (f.rule_id, f.file, f.line)
        if key in seen:
            return
        seen.add(key)
        findings.append(f)

    heading_stack: list[tuple[int, str]] = []
    in_frontmatter = rel_path == "SKILL.md" and lines and lines[0].strip() == "---"
    template_section_level: int | None = None

    tl02_findings, _tl02_skip = _check_tl02_blocks(lines, rel_path)
    if "TL02" in active:
        for f in tl02_findings:
            add(f)

    for idx, line in enumerate(lines):
        line_no = idx + 1

        if in_frontmatter:
            if line.strip() == "---" and line_no > 1:
                in_frontmatter = False
            continue

        if line.strip().startswith("<!--") and line.strip().endswith("-->"):
            continue

        hm = _HEADING.match(line)
        if hm:
            level = len(hm.group(1))
            if template_section_level is not None and level <= template_section_level:
                template_section_level = None
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            text = hm.group(2).strip()
            heading_stack.append((level, text))
            if _TEMPLATE_SECTION.search(text):
                template_section_level = level

        current_heading = heading_stack[-1][1] if heading_stack else ""
        in_template = template_section_level is not None

        if "TL01" in active:
            f1 = _check_tl01(line, current_heading, line_no, rel_path)
            if f1:
                add(f1)

        if "TL03" in active:
            f3 = _check_tl03(line, current_heading, line_no, rel_path)
            if f3:
                add(f3)

        if "TL04" in active:
            f4 = _check_tl04(line, line_no, rel_path, in_template_section=in_template)
            if f4:
                add(f4)

    findings.sort(key=lambda f: (f.file != "SKILL.md", f.file, f.line, f.rule_id))
    return findings


def lint_skill(
    skill_root: Path,
    *,
    rules: Collection[str] | None = None,
) -> list[LintFinding]:
    skill_root = skill_root.resolve()
    if not (skill_root / "SKILL.md").is_file():
        raise FileNotFoundError(skill_root / "SKILL.md")

    all_findings: list[LintFinding] = []
    seen: set[tuple[str, str, int]] = set()

    for path in _iter_text_files(skill_root):
        rel = path.relative_to(skill_root).as_posix()
        text = _read_text_file(path, skill_root)
        if text is None:
            continue
        for f in lint_text(text, rel_path=rel, rules=rules):
            key = (f.rule_id, f.file, f.line)
            if key in seen:
                continue
            seen.add(key)
            all_findings.append(f)

    all_findings.sort(key=lambda f: (f.file != "SKILL.md", f.file, f.line, f.rule_id))
    return all_findings
