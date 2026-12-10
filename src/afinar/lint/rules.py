"""Per-rule template lint checks (TL01–TL04)."""

from __future__ import annotations

import re

from afinar.lint.finding import (
    LintFinding,
    excerpt,
    is_example_label,
    line_heading_update,
    normalize_slot,
    placeholder_candidates,
    slot_name,
)
from afinar.lint.patterns import (
    ANGLE,
    BARE_NUMBER,
    CONCRETE,
    EG_CONCRETE,
    EXAMPLE_MARKER,
    FENCE,
    HEADING,
    INSTRUCTION_START,
    LABEL_PREFIX,
    MUSTACHE,
    PLACEHOLDER_ONLY,
    QUOTED_PATTERN,
    SQUARE,
    TL02_INTRO,
    TL03,
    TL03_GUARD,
)


def check_tl01(line: str, heading: str, line_no: int, rel: str) -> LintFinding | None:
    for kind, inner, _full in placeholder_candidates(line):
        inner_stripped = inner.strip()
        if EXAMPLE_MARKER.match(inner_stripped):
            rest = EXAMPLE_MARKER.sub("", inner_stripped).strip()
            if rest and not PLACEHOLDER_ONLY.match(rest):
                sn = slot_name(line, inner, heading)
                return LintFinding("TL01", rel, line_no, excerpt(line), sn)
        if CONCRETE.search(inner):
            sn = slot_name(line, inner, heading)
            return LintFinding("TL01", rel, line_no, excerpt(line), sn)
        if kind == "mustache" and re.match(r"^example\w*$", inner_stripped, re.I):
            sn = slot_name(line, inner, heading)
            return LintFinding("TL01", rel, line_no, excerpt(line), sn)

    for m in EG_CONCRETE.finditer(line):
        tail = line[m.end() : m.end() + 40]
        if CONCRETE.search(tail):
            sn = slot_name(line, "", heading)
            return LintFinding("TL01", rel, line_no, excerpt(line), sn)
    return None


def tl02_block_lines(
    lines: list[str], start: int, intro_line: str
) -> tuple[list[tuple[int, str]], int]:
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
    if FENCE.match(first):

        def fence_kind(s: str) -> str:
            m = FENCE.match(s)
            return m.group(1) if m else ""

        open_k = fence_kind(first)
        block: list[tuple[int, str]] = [(i + 1, first)]
        i += 1
        while i < len(lines):
            block.append((i + 1, lines[i]))
            if FENCE.match(lines[i]) and fence_kind(lines[i]) == open_k and i > start:
                i += 1
                break
            i += 1
        return block, i

    if first.startswith(("    ", "\t")):
        block: list[tuple[int, str]] = []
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

    hm = HEADING.match(intro_line)
    if hm:
        intro_level = len(hm.group(1))
        block = []
        while i < len(lines):
            ln = lines[i]
            nh = HEADING.match(ln)
            if nh and len(nh.group(1)) <= intro_level:
                break
            block.append((i + 1, ln))
            i += 1
        return block, i

    return [], start


def check_tl02_blocks(lines: list[str], rel: str) -> tuple[list[LintFinding], set[int]]:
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
        line_heading_update(line, heading_stack)
        if TL02_INTRO.match(line):
            intro = line
            hm = HEADING.match(intro)
            intro_heading = hm.group(2) if hm else intro.strip("*#:_ ")
            block, nxt = tl02_block_lines(lines, i + 1, intro)
            for bline_no, bl in block:
                consumed.add(bline_no - 1)
                if CONCRETE.search(bl) or BARE_NUMBER.search(bl):
                    sn = slot_name(bl, "", intro_heading)
                    lm = LABEL_PREFIX.match(bl)
                    if lm and not is_example_label(lm.group(1)):
                        sn = normalize_slot(lm.group(1))
                    findings.append(LintFinding("TL02", rel, bline_no, excerpt(bl), sn))
                    break
            i = nxt if block else i + 1
            continue
        i += 1
    return findings, consumed


def check_tl03(line: str, heading: str, line_no: int, rel: str) -> LintFinding | None:
    m = TL03.search(line)
    if not m or TL03_GUARD.search(line):
        return None
    noun = m.group("noun")
    sn = slot_name(line, "", heading, tl03_noun=noun)
    return LintFinding("TL03", rel, line_no, excerpt(line), sn)


def value_is_sample(value: str) -> bool:
    if re.search(QUOTED_PATTERN, value):
        return True
    if CONCRETE.search(value):
        return True
    stripped = value
    for m in (
        list(ANGLE.finditer(value)) + list(MUSTACHE.finditer(value)) + list(SQUARE.finditer(value))
    ):
        stripped = stripped.replace(m.group(0), "")
    if CONCRETE.search(stripped):
        return True
    for _k, inner, _f in placeholder_candidates(value):
        inner_s = inner.strip()
        if (
            CONCRETE.search(inner)
            and not INSTRUCTION_START.match(inner_s)
            and not PLACEHOLDER_ONLY.match(inner_s)
        ):
            return True
        words = [w for w in inner.split() if w]
        if (
            len(words) >= 4
            and not PLACEHOLDER_ONLY.match(inner_s)
            and not INSTRUCTION_START.match(inner_s)
        ):
            return True
    if "{" not in value:
        plain = value
        for pat in (ANGLE, SQUARE):
            for m in pat.finditer(value):
                plain = plain.replace(m.group(0), "")
        if "<" not in plain and "[" not in plain:
            words = [w for w in re.findall(r"[A-Za-z]\w*", plain)]
            if len(words) >= 3:
                return True
    return False


def check_tl04(
    line: str,
    line_no: int,
    rel: str,
    *,
    in_template_section: bool,
) -> LintFinding | None:
    if not (rel.startswith("templates/") or in_template_section):
        return None
    m = LABEL_PREFIX.match(line)
    if not m:
        return None
    label = m.group(1)
    if is_example_label(label):
        return None
    value = line[m.end() :].strip()
    if not value or not value_is_sample(value):
        return None
    sn = normalize_slot(label)
    return LintFinding("TL04", rel, line_no, excerpt(line), sn)
