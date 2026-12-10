"""Shared regexes and constants for template lint."""

from __future__ import annotations

import re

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
QUOTED_PATTERN = r"\"[^\"\n]{3,}\"|“[^”\n]{3,}”|'[^'\n]{6,}'"
CONCRETE = re.compile(
    "|".join([_TIMESTAMP, _DATE, _PERCENT, _MONEY, _NUM_UNIT, QUOTED_PATTERN]),
    re.I,
)
BARE_NUMBER = re.compile(r"(?<![\w.])\d+(?:\.\d+)?(?![\w.])")

ANGLE = re.compile(r"<([^<>\n]{2,160})>")
SQUARE = re.compile(r"\[([^\[\]\n]{2,160})\](?!\()")
MUSTACHE = re.compile(r"\{\{\s*([^{}\n]{1,160}?)\s*\}\}")
_ATTR = r"[\w:-]+(?:=\"[^\"]{0,160}\"|'[^']{0,160}'|=\S{1,120})"
HTML_TAG = re.compile(rf"^/?[A-Za-z][\w-]*(?:\s+{_ATTR}){{0,12}}\s*/?$")
# No trailing \\b after dotted abbreviations (`.` is non-word).
EXAMPLE_MARKER = re.compile(
    r"^\s*(?:e\.g\.|eg\.?|example|ex\.|sample|such as|like)(?:\s|:|$)",
    re.I,
)
LABEL_PREFIX = re.compile(
    r"^\s*(?:[-*+]\s+|\d+[.)]\s+)?\**_?([A-Za-z][A-Za-z0-9 /&()'-]{0,39}?)_?\**\s*:"
)
PLACEHOLDER_ONLY = re.compile(r"^\s*(?:\.{3}|…|_+|-+|x+|tbd|todo|n/?a)\s*$", re.I)
INSTRUCTION_START = re.compile(
    r"^\s*(?:describe|explain|summari[sz]e|list|insert|add|write|enter|fill|paste|"
    r"your|the user'?s?|user[- ]provided|from the|todo|tbd|one[- ]line|short|brief)\b",
    re.I,
)

HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")
TL02_INTRO = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:\*\*|__)?(?:example|sample|for example)\b[^\n]{0,60}$",
    re.I,
)
TL03 = re.compile(
    r"\b(?:add|include|insert|put|provide|give|list|cite|drop in)\s+"
    r"(?:(?:an?|the|some|a few|few|\d+|relevant|specific|real|concrete|supporting|key|"
    r"compelling|catchy|punchy|customer|user)\s+){0,16}"
    r"(?P<noun>examples?|numbers?|statistics?|stats|chapters?|quotes?|quotations?|timestamps?|"
    r"times|dates?|figures?|metrics?|percentages?|data points?|testimonials?)\b",
    re.I,
)
TL03_GUARD = re.compile(
    r"\bonly if\b|\bif (?:the user|they|it is|available|provided|given|known)\b|"
    r"\bwhen (?:provided|given|available|known)\b|"
    r"\bfrom the (?:input|user|transcript|source|notes)\b|"
    r"\b(?:never|do not|don't) (?:invent|make up|fabricate|guess)\b|\bprovided by the user\b",
    re.I,
)
TEMPLATE_SECTION = re.compile(r"\b(template|format|output|structure|skeleton|layout)\b", re.I)
EG_CONCRETE = re.compile(r"\be\.g\.,?\s*", re.I)

SINGULARIZE: dict[str, str] = {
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
