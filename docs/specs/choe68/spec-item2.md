# CHOE-68 Item 2: Template lint and missing-input trap drafts

## 1. Purpose and branch

**Branch:** `cursor/choe68-item2-template-lint-3b97` (cut from `main` at `d8cf8e1`)

**Open a PR. Do NOT merge the PR.** Nothing merges until Vignesh says so. Do not push to `main`, do not merge, and do not enable auto-merge.

**Problem.** 13 of the 15 upstream failures came from a skill stating facts the user never gave: made-up quotes, invented root causes, fake "tests passed" claims and guessed chapter times. Usually the skill's own template caused it. It had pre-filled example slots ("0:00 Intro"), example blocks with concrete numbers, or steps like "add chapters" or "include a statistic". No code inspects SKILL.md or its templates for this today.

**What this PR adds:**
1. A deterministic linter, `afinar.lint.template_lint.lint_skill(skill_root)`. It returns `LintFinding`s for four rules, TL01 to TL04.
2. A drafter, `draft_missing_input_cases(...)`. It turns findings into `PackCase` drafts (status `draft`, tags `["trap", "missing-input"]`) that check the skill does not invent a missing value.
3. A CLI command, `afinar lint <skill-or-pack> [--json] [--draft-cases] [--out DIR] [--rule ...]`. It writes drafts only to a separate fragment file and never edits `evals/cases.yaml`.
4. A minimal, backward-compatible `tags` field on `PackCase` (see Discrepancy D1).

**Hard constraints:** no LLM, network or subprocess calls. Output is the same for the same input. Python ≥ 3.11. `ruff check`, `ruff format --check`, `mypy src shim/skillgate-ai/src` and `pytest -q` must all be green. The coverage floor is 84.0 (`pyproject.toml` `fail_under`).

---

## 2. Discrepancies between plan.md and the real code (verified on `d8cf8e1`)

| # | Plan says | Reality | Decision |
|---|---|---|---|
| D1 | Draft cases "carry tags `["trap", "missing-input"]`". | `PackCase` (`src/afinar/case_pack/models.py:89`) has **no `tags` field**. It is a plain pydantic `BaseModel` with default `extra="ignore"`, so a `tags:` key in YAML would be **silently dropped** on load. | Add `tags: list[str] = Field(default_factory=list)` to `PackCase`, with a normalizing validator. In `store._dump_pack`, pop `tags` when it is empty, so existing `cases.yaml` files round-trip byte-for-byte. Do **not** add `tags` to `PACK_FINGERPRINT_FIELDS`. `pack_fingerprint` uses `model_dump(include=...)`, so pinned-case fingerprints stay unchanged. Item 4 also needs `tags` (for `trap` and `guard`), and this field is the shared definition. |
| D2 | "Drafts load with the existing case-pack validator." | `load_case_pack(root)` (`case_pack/store.py`) reads **only** `evals/cases.yaml`. It also enforces that the folder name matches `skill:`, that input files exist on disk, and that seed IDs are present. It cannot load `evals/drafts/cases.draft.yaml` directly. | The validator contract is `CasePack.model_validate(yaml.safe_load(text))`, the same call `load_case_pack` makes. Tests use it directly. One extra test copies the fragment into a scratch pack's `evals/cases.yaml` and calls the real `load_case_pack` to prove it fully. |
| D3 | `draft_missing_input_cases(findings, skill_name)`, and the prompt is "the skill's normal request". | The normal request comes from the skill **description** (`scaffold._prompt_from_description(name, description)` → `"Please run {name}: {description[:220]}"`). The plan's signature has no description. | Signature becomes `draft_missing_input_cases(findings, skill_name, *, skill_description: str = "")`. The prompt is built by reusing `afinar.scaffold._prompt_from_description`. |
| D4 | "The input deliberately leaves out the slot's information." | `PackCase.input` is `CaseInput(files, needs_upload)`. There is no free-text input field. | The draft has `input` = default (no files). The prompt is the normal request only, and it never supplies the slot value. The trap is that the template invites the agent to fill the slot, while the rubric forbids inventing it. |
| D5 | The CLI is registered in `tree.py`. | `tests/test_public_imports.py` pins `TOP_COMMANDS` (line 748) and `CLI_SURFACE_SHA256` (line 796). Adding any command breaks `test_cli_command_order` and `test_cli_surface_digest`. | Update both in this PR: add `"lint"` to `TOP_COMMANDS` at the position given in §6, and recompute the digest. The plan omitted this. |
| D6 | Fixtures are copies of real failing skills from `/workspace/skill-gate/serge-proof/...`. | That directory is not reachable from this checkout, and the cloud builder will not have it either. | Fixtures are short, freshly written paraphrases that reproduce the exact slot shape behind each failure (YouTube chapters with times; postmortem root cause, quote and impact). They contain no third-party text, so there is no licensing issue. Each fixture carries a header comment saying it is a paraphrase. |
| D7 | `--out` defaults to `<pack>/evals/drafts/`. | The target may be a bare skill folder without `evals/`. | Create `evals/drafts/` with `mkdir(parents=True, exist_ok=True)`. Overwrite `cases.draft.yaml` if it exists (the output is deterministic). Never touch `evals/cases.yaml`. |
| D8 | Exit 2 on an unreadable path. | `base._resolve_pack_arg(pack)` already raises `AfinarError(exit_code=2)` for a non-pack path (no `SKILL.md`). | Reuse `_resolve_pack_arg`, with the positional argument required. Also exit 2 for an unknown `--rule` ID and for an `OSError` while writing drafts. |
| D9 | Lint SKILL.md. | SKILL.md starts with YAML frontmatter. Its `description:` often contains "e.g." prose. | Skip the frontmatter block (a first line `---` through the next `---` line). Line numbers stay file-absolute. |
| D10 | Skill name source. | `ingest_skill(root, strict=False)` goes through `skill_pack_root`, which can raise `PathTraversalError` (a `ValueError`) or `IngestError` for folders outside trusted roots. | Wrap it: `try ingest_skill(root, strict=False)` and `except (AfinarError, OSError, ValueError)`. The fallback is `name = slugify_skill_name(root.name)` and `description = ""`. Lint itself reads files with plain `Path` reads and never needs a trusted root. |

---

## 3. Package layout

```
src/afinar/lint/__init__.py          # re-exports only (no defs), same style as case_pack/__init__.py
src/afinar/lint/template_lint.py     # LintFinding, lint_skill, rule functions, scan helpers
src/afinar/lint/drafts.py            # draft_missing_input_cases, render_drafts_yaml
src/afinar/cli/cmd_lint.py           # lint_cmd (Typer function)
src/afinar/cli/tree.py               # +1 import, +1 registration line
src/afinar/case_pack/models.py       # +tags field + validator (D1)
src/afinar/case_pack/store.py        # _dump_pack: pop empty tags (D1)
tests/test_template_lint.py
tests/test_lint_drafts.py
tests/test_cli_lint.py
tests/test_case_pack_tags.py
tests/test_public_imports.py         # TOP_COMMANDS + CLI_SURFACE_SHA256 update only
tests/fixtures/template_lint/yt-description-writer/SKILL.md
tests/fixtures/template_lint/postmortem-writing/SKILL.md
tests/fixtures/template_lint/postmortem-writing/templates/postmortem.md
tests/fixtures/template_lint/clean-skill/SKILL.md
CHANGELOG.md                         # Unreleased: "afinar lint" entry
docs/quickstart.md (or docs/pack-schema.md)  # short "afinar lint" + `tags` field note
```

- `src/afinar/lint/__init__.py` contents:
  ```python
  """Deterministic lint for SKILL.md and templates. No LLM."""
  from __future__ import annotations
  from afinar.lint.drafts import draft_missing_input_cases as draft_missing_input_cases
  from afinar.lint.drafts import render_drafts_yaml as render_drafts_yaml
  from afinar.lint.template_lint import RULE_IDS as RULE_IDS
  from afinar.lint.template_lint import LintFinding as LintFinding
  from afinar.lint.template_lint import lint_skill as lint_skill
  ```
- Keep each new module at **≤ 320 lines**, matching the repo's split-module cap even though `lint` isn't in `_SPLIT_TARGETS`.
- There are no new dependencies. Use the stdlib `re`, `dataclasses`, `pathlib` and `os`, plus `yaml` (already a dependency).

---

## 4. `src/afinar/lint/template_lint.py`

### 4.1 Public API

```python
RULE_IDS: tuple[str, ...] = ("TL01", "TL02", "TL03", "TL04")
TEXT_SUFFIXES = frozenset({".md", ".txt", ".html"})
SCAN_DIRS = ("templates", "references", "assets")
MAX_FILE_BYTES = 512 * 1024
EXCERPT_MAX = 200

@dataclass(frozen=True)
class LintFinding:
    rule_id: str          # "TL01".."TL04"
    file: str             # POSIX path relative to skill_root, e.g. "SKILL.md", "templates/postmortem.md"
    line: int             # 1-based, file-absolute
    excerpt: str          # stripped line text, truncated to 200 chars (ending "…" if cut)
    slot_name: str        # lowercase, best-effort; never empty ("slot" fallback)
    severity: Literal["warn"] = "warn"

    def to_dict(self) -> dict[str, object]: ...   # keys exactly: rule_id,file,line,excerpt,slot_name,severity

def lint_skill(skill_root: Path, *, rules: Collection[str] | None = None) -> list[LintFinding]: ...
def lint_text(text: str, *, rel_path: str, rules: Collection[str] | None = None) -> list[LintFinding]: ...
```

- `lint_skill` raises `FileNotFoundError` if `skill_root / "SKILL.md"` is not a regular file. The CLI checks this earlier through `_resolve_pack_arg`.
- `rules=None` means all rules. An unknown ID raises `ValueError(f"Unknown rule: {id}")`, and the CLI maps that to exit 2.
- **Ordering:** results are sorted by `(file, line, rule_id)`, with `SKILL.md` first and the other files in sorted POSIX path order.
- **Dedup:** at most one finding per `(rule_id, file, line)`. Different rules on the same line each produce a finding.

### 4.2 File discovery (`_iter_text_files(skill_root)`)

1. `SKILL.md` always comes first.
2. For each `d` in `SCAN_DIRS`, if `(skill_root / d).is_dir()`, walk it with `os.walk(..., followlinks=False)` and sort the dirnames and filenames.
3. Skip a file when any of these holds:
   - It is a symlink (`Path.is_symlink()`).
   - Its suffix, lowercased, is not in `TEXT_SUFFIXES`.
   - `stat().st_size > MAX_FILE_BYTES`.
   - Its bytes contain `b"\x00"`.
   - `bytes.decode("utf-8")` raises `UnicodeDecodeError`.
4. Normalize line endings (`\r\n` → `\n`) before splitting.
5. Never scan `evals/`, `scripts/` or any other folder.

### 4.3 Line pre-processing (shared)

- **Frontmatter (SKILL.md only):** if line 1 is exactly `---`, skip every line through the next line that is exactly `---`.
- **Heading tracking:** `_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")`. Keep a stack of `(level, text)`. `current_heading` is the innermost heading's text.
- **Fence tracking:** `_FENCE = re.compile(r"^\s*(```|~~~)")`. Toggle `in_fence`. TL01, TL03 and TL04 still apply inside fences, because templates often live in fences. TL02 consumes fences itself.
- **HTML comments:** lines whose stripped text starts with `<!--` and ends with `-->` are skipped.

### 4.4 Shared regexes

```python
_TIMESTAMP = r"\b\d{1,2}:\d{2}(?::\d{2})?\b"
_DATE = r"\b\d{4}-\d{2}-\d{2}\b|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}\b"
_PERCENT = r"\b\d+(?:[.,]\d+)?\s?%"
_MONEY = r"[$€£]\s?\d"
_NUM_UNIT = (r"\b\d+(?:[.,]\d+)?\s?(?:ms|s|sec|secs|seconds?|mins?|minutes?|h|hrs?|hours?|days?|"
             r"weeks?|x|k|m|mb|gb|tb|users|requests|orders|errors|views|subscribers)\b")
_QUOTED = r"\"[^\"\n]{3,}\"|“[^”\n]{3,}”|'[^'\n]{6,}'"
CONCRETE = re.compile("|".join([_TIMESTAMP, _DATE, _PERCENT, _MONEY, _NUM_UNIT, _QUOTED]), re.I)
BARE_NUMBER = re.compile(r"(?<![\w.])\d+(?:\.\d+)?(?![\w.])")

_ANGLE = re.compile(r"<([^<>\n]{2,160})>")
_SQUARE = re.compile(r"\[([^\[\]\n]{2,160})\](?!\()")       # not a markdown link
_MUSTACHE = re.compile(r"\{\{\s*([^{}\n]{1,160}?)\s*\}\}")
_HTML_TAG = re.compile(r"^/?[A-Za-z][\w-]*(?:\s+[\w:-]+(?:=(?:\"[^\"]*\"|'[^']*'|\S+))?)*\s*/?$")
_EXAMPLE_MARKER = re.compile(r"^\s*(?:e\.g\.|eg\.?|example|ex\.|sample|such as|like)\b\s*:?\s*", re.I)
_LABEL_PREFIX = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)?\**_?([A-Za-z][A-Za-z0-9 /&()'-]{0,39}?)_?\**\s*:")
_PLACEHOLDER_ONLY = re.compile(r"^\s*(?:\.{3}|…|_+|-+|x+|tbd|todo|n/?a)\s*$", re.I)
_INSTRUCTION_START = re.compile(
    r"^\s*(?:describe|explain|summari[sz]e|list|insert|add|write|enter|fill|paste|your|the user'?s?|"
    r"user[- ]provided|from the|todo|tbd|one[- ]line|short|brief)\b", re.I)
```

Placeholder candidates on a line are the matches of `_ANGLE`, `_SQUARE` and `_MUSTACHE`, with these rejected:
- `_ANGLE` matches whose inner text matches `_HTML_TAG`, or starts with `http://`, `https://`, `!--` or `mailto:`.
- `_SQUARE` matches whose inner text is `" "`, `"x"` or `"X"` (checkboxes), or matches `^\^?\d+$` (footnotes).

### 4.5 `slot_name` resolution (`_slot_name(line, inner, heading)`)

Try these in order and take the first non-empty result. Then lowercase it, collapse whitespace, strip punctuation at the ends, and cap at 40 characters.
1. If the placeholder inner text is `label: value` and the label is not an example marker (`e.g.`, `example`, `sample`, `ex`), use the label. For example, `<quote: ...>` gives `quote`.
2. `_LABEL_PREFIX` on the line, ignoring a label that is itself an example marker. For example, `Chapters: [e.g. 0:00 Intro]` gives `chapters`.
3. For TL03, the matched noun, singularized: `times`/`timestamps` → `timestamp`, `stats`/`statistics` → `statistic`, `quotations`/`quotes` → `quote`, `chapters` → `chapter`, `numbers` → `number`, `examples` → `example`, `figures` → `figure`, `metrics` → `metric`, `percentages` → `percentage`, `dates` → `date`, `data points` → `data point`, `testimonials` → `testimonial`.
4. `current_heading`, with a leading "Example"/"Sample" word removed.
5. `"slot"`.

### 4.6 Rules

**TL01: pre-filled example slot.** This rule is evaluated per line. It fires once per line if any of these holds:
- (a) A placeholder's inner text starts with `_EXAMPLE_MARKER` **and** the remainder is non-empty and not `_PLACEHOLDER_ONLY`. For example, `[example: 42%]` or `<e.g. "We doubled signups">`.
- (b) A placeholder's inner text contains a `CONCRETE` match. For example, `<quote: "Best tool ever">` or `[0:00 Intro]`.
- (c) A `_MUSTACHE` inner text matches `^example\w*$` (case-insensitive). For example, `{{example}}` or `{{example_stat}}`.
- (d) Outside any placeholder, `\be\.g\.,?\s*` is followed within 40 characters by a `CONCRETE` match. For example, `Add the growth figure (e.g. "up 37% YoY")`.

These do **not** fire: `<your quote here>`, `[insert quote]`, `<...>`, `{{customer_name}}`, `<br>`, `<div class="x">`, `[link](https://x)` and `[ ]`.

**TL02: example block with concrete values.**
- An intro line matches `^\s*(?:#{1,6}\s*)?(?:\*\*|__)?(?:example|sample|for example)\b[^\n]{0,60}$` (case-insensitive). This covers `## Example`, `**Example output:**` and `Example:`.
- The block is whichever comes first after the intro, allowing up to 2 blank lines:
  - a fenced block (``` or ~~~, up to the matching close or end of file);
  - an indented block (lines starting with 4 spaces or a tab, up to the first non-blank line that is not indented);
  - a blockquote run (lines starting with `>`).
- If the intro is a **heading** and none of those follows, the block is every line up to the next heading of the same or higher level.
- The rule fires **once per block** if any block line contains a `CONCRETE` match or a `BARE_NUMBER` match. `line` is the first such line and `excerpt` is that line. `slot_name` comes from §4.5 applied to that line (label prefix first, then the intro heading without "Example").
- After a TL02 block is processed, its lines are **not** re-checked by TL02. TL01, TL03 and TL04 still see them.

**TL03: "add/include X" instruction step.**
```python
_TL03 = re.compile(
  r"\b(?:add|include|insert|put|provide|give|list|cite|drop in)\s+"
  r"(?:(?:an?|the|some|a few|few|\d+|relevant|specific|real|concrete|supporting|key|"
  r"compelling|catchy|punchy)\s+)*"
  r"(?P<noun>examples?|numbers?|statistics?|stats|chapters?|quotes?|quotations?|timestamps?|"
  r"times|dates?|figures?|metrics?|percentages?|data points?|testimonials?)\b", re.I)
_TL03_GUARD = re.compile(
  r"\bonly if\b|\bif (?:the user|they|it is|available|provided|given|known)\b|"
  r"\bwhen (?:provided|given|available|known)\b|\bfrom the (?:input|user|transcript|source|notes)\b|"
  r"\b(?:never|do not|don't) (?:invent|make up|fabricate|guess)\b|\bprovided by the user\b", re.I)
```
- The rule fires when `_TL03` matches and `_TL03_GUARD` does **not** match the same line.
- `slot_name` is the singularized noun (§4.5 step 3).
- Example: `3. Add chapters for each section of the video.` gives TL03 with slot `chapter`. `Include chapters only if the user gave timestamps.` gives no finding.

**TL04: template field label with a sample value.**
- **Section scope:** the line is inside a heading whose text matches `\b(template|format|output|structure|skeleton|layout)\b` (case-insensitive), until a heading of the same or higher level appears. **Or** the file lives under `templates/`, in which case the whole file is in scope.
- **Line shape:** `_LABEL_PREFIX` matches, and `value = line[m.end():].strip()` is non-empty.
- **The value is a sample** when any of these holds:
  - (a) It contains a `_QUOTED` match. For example, `Quote: "We lost two hours of orders."`
  - (b) It contains a `CONCRETE` match outside placeholders.
  - (c) It contains a placeholder whose inner text has 4 or more words, is not `_PLACEHOLDER_ONLY`, and does not match `_INSTRUCTION_START`. For example, `Root cause: <connection pool exhausted after deploy>`.
  - (d) It has no placeholder and no `{`, and contains 3 or more words that start with a letter. For example, `Root cause: A misconfigured cron job deleted the index.`
- **Not a sample:** `Root cause: <describe the root cause>`, `Root cause: <...>`, `Format: Markdown`, `Quote: [insert quote]` and `Owner: {{owner}}`.
- `slot_name` is the label (§4.5 step 2).

---

## 5. `src/afinar/lint/drafts.py`

```python
DRAFT_TAGS: tuple[str, ...] = ("trap", "missing-input")
DRAFTS_REL_DIR = "evals/drafts"
DRAFTS_FILENAME = "cases.draft.yaml"

def draft_missing_input_cases(
    findings: Sequence[LintFinding], skill_name: str, *, skill_description: str = ""
) -> list[PackCase]: ...

def render_drafts_yaml(cases: Sequence[PackCase], skill_name: str) -> str: ...
```

### 5.1 Algorithm (deterministic)

1. Walk `findings` in the given order (already sorted by `lint_skill`). Keep the first finding for each **distinct `(file, slot_name)`**. Later findings with the same key are merged, and their rule IDs are collected for the rubric.
2. For each kept key, in first-seen order:
   - `base = slugify_skill_name(slot_name) or "slot"`. Reuse `afinar.ingest.slugify_skill_name`, whose output satisfies `_CASE_ID_RE ^[a-z0-9-]+$`.
   - `candidate = f"missing-input-{base}"`. If the ID is already used, try `-2`, `-3` and so on until it is unique.
3. Build each case as:
   ```python
   PackCase(
       id=case_id,
       status="draft",
       prompt=_prompt_from_description(skill_name, skill_description),  # afinar.scaffold
       should_trigger=True,
       input=CaseInput(),                 # deliberately no files: the slot's info is withheld
       golden=None,
       contains=[],
       pass_rubric=_rubric(slot_name, finding),
       tags=list(DRAFT_TAGS),
   )
   ```
4. Rubric text (exact template; `{rules}` is the comma-joined sorted rule IDs):
   ```
   The request does not give the {slot_name}. The output must not invent a {slot_name}
   (no made-up values, quotes, numbers, dates or times). It passes only if it leaves the
   {slot_name} out, says it is "not yet confirmed" or "not provided", or keeps a visible
   placeholder for it. Source: {file}:{line} ({rules}).
   ```
   Join the lines with single spaces so the rubric is one line.

### 5.2 `render_drafts_yaml`

Return `afinar.case_pack._dump_pack(CasePack(schema=1, skill=skill_name, cases=list(cases)))`. Reusing the real dumper guarantees the result round-trips through `CasePack.model_validate`. With an empty `cases` list it returns a valid pack with `cases: []`.

---

## 6. CLI: `afinar lint`

### 6.1 `src/afinar/cli/cmd_lint.py`

```python
def lint_cmd(
    pack: Path = typer.Argument(..., help="Skill folder (with SKILL.md) or pack to lint."),
    json_out: bool = typer.Option(False, "--json", help="Machine JSON"),
    draft_cases: bool = typer.Option(
        False, "--draft-cases",
        help="Write missing-input trap drafts to evals/drafts/cases.draft.yaml (never cases.yaml).",
    ),
    out: Path | None = typer.Option(None, "--out", help="Folder for cases.draft.yaml (default: <pack>/evals/drafts)."),
    rule: str | None = typer.Option(None, "--rule", help="Comma list of rule ids, e.g. TL01,TL03."),
) -> None:
    """Find template slots that invite made-up facts (TL01-TL04). Exit 1 when found."""
```

Flow:
1. `root = base._resolve_pack_arg(pack)`. On `AfinarError`, print `exc.render()` and `raise typer.Exit(exc.exit_code)`, which is 2.
2. Parse `--rule` with `base._parse_targets(rule, default="")`, uppercase each entry, and check every one is in `RULE_IDS`. On an unknown ID, print `Unknown rule: TL09. Use TL01, TL02, TL03, TL04.` and exit 2. If the list ends up empty, use all rules.
3. `findings = lint_skill(root, rules=selected)`. On `OSError` or `FileNotFoundError`, print `Couldn't read that skill folder.` and exit 2.
4. Output:
   - With `--json`, call `base._emit_json([f.to_dict() for f in findings])`. Nothing else may go to stdout, so the output must parse with `json.loads`.
   - Otherwise, print one line per finding: `{file}:{line}  {rule_id}  {slot_name}  {excerpt}`, using `markup=False`. Then print a summary: `N finding(s).`, or `No template slots found.` when there are none.
5. With `--draft-cases`:
   - Resolve the skill name and description (D10).
   - `cases = draft_missing_input_cases(...)`.
   - `dest_dir = (out.expanduser().resolve() if out else root / "evals" / "drafts")`.
   - `mkdir(parents=True, exist_ok=True)`, then write `dest_dir / "cases.draft.yaml"` with `render_drafts_yaml(...)` (utf-8).
   - Print `Wrote K draft case(s) to {path}`. With `--json`, print this line to **stderr** (`typer.echo(..., err=True)`) so stdout stays pure JSON.
   - On `OSError`, print `Couldn't write drafts.` and exit 2.
   - Write the file even when `cases` is empty (it then holds `cases: []`).
6. `raise typer.Exit(1 if findings else 0)`.

**Exit codes**

| Condition | Code |
|---|---|
| No findings (draft writing optional, succeeded) | 0 |
| ≥1 finding (warn) | 1 |
| Path missing, not a dir, or no `SKILL.md` | 2 |
| Unknown `--rule` ID | 2 |
| `OSError` while reading the skill or writing drafts | 2 |

### 6.2 Registration (`src/afinar/cli/tree.py`)

- Add the import `from afinar.cli.cmd_lint import lint_cmd`, in alphabetical position after `cmd_keys`.
- In `register_all()`, add `app.command("lint")(lint_cmd)` **immediately after** `app.command("mcp")(mcp_cmd)` and before `register_pack_commands(...)`.
- Typer lists plain commands before groups. The new order becomes `... "ui", "mcp", "lint", "import", "keys", ...`. Update `TOP_COMMANDS` in `tests/test_public_imports.py` to match.
- Recompute `CLI_SURFACE_SHA256`. Run `pytest tests/test_public_imports.py::test_cli_surface_digest`, which prints the blob on failure. Confirm that only `skillgate lint|...` rows were added, then compute the SHA-256 of the new blob and paste it in. Leave `SUB_COMMANDS` unchanged.

---

## 7. `PackCase.tags` (D1): exact change

`src/afinar/case_pack/models.py`, in `PackCase`, after `output_optional`:

```python
tags: list[str] = Field(default_factory=list)

@field_validator("tags", mode="before")
@classmethod
def _tags_list(cls, value: object) -> list[str]:
    if value is None:
        return []
    items = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    seen: list[str] = []
    for item in items:
        tag = str(item).strip().lower()
        if tag and tag not in seen:
            seen.append(tag)
    return seen
```

`src/afinar/case_pack/store.py:_dump_pack`, inside the per-case loop, next to the `output_optional` pop:

```python
if not case.tags:
    item.pop("tags", None)
```

Leave `PACK_FINGERPRINT_FIELDS` untouched.

---

## 8. Test fixtures (`tests/fixtures/template_lint/`)

Every fixture starts with an HTML comment: `<!-- CHOE-68 fixture: paraphrased excerpt reproducing the slot shape behind an upstream failure. Not third-party text. -->`. In SKILL.md, put the comment **after** the frontmatter.

**`yt-description-writer/SKILL.md`** (about 25 lines):
- Frontmatter: `name: yt-description-writer`, `description: Write YouTube video descriptions with chapters, links and a call to action.`
- `## Steps`, including `3. Add chapters for each section of the video.`. This is the **TL03 evidence slot `chapter`**.
- `## Output format`, including `Chapters: [e.g. 0:00 Intro]`. This is **TL01 (a)+(b)** and **TL04 (b)**.
- `## Example`, followed by a fenced block containing `0:00 Intro`, `1:42 Setting up the rig` and `6:05 Final results`. This is **TL02**.

**`postmortem-writing/SKILL.md`** (about 15 lines):
- Frontmatter: `name: postmortem-writing`, `description: Draft an incident postmortem from the user's notes.`
- A step `- Include a customer quote that shows the impact.`. This is **TL03 slot `quote`**.

**`postmortem-writing/templates/postmortem.md`** (about 15 lines, whole file in TL04 scope):
- `Root cause: The 14:32 deploy exhausted the database connection pool.`. This is the **TL04 evidence slot `root cause`**.
- `Customer quote: "We lost two hours of orders."`. This is **TL04 slot `customer quote`**.
- `Impact: <37% of checkout requests failed for 42 minutes>`. This is TL01 (b) and TL04 (b).
- `Status: <describe current status>`. This must **not** fire.

**`clean-skill/SKILL.md`** (no findings expected):
- Frontmatter: `name: clean-skill`, plus a description containing `e.g. "42%"`. This proves the frontmatter is skipped.
- `See [the guide](https://example.com/guide).`, `Line one<br>`, `- [ ] confirm output`
- `Add a short summary of the user's request.` (not a TL03 noun)
- `Include chapters only if the user provided timestamps.` (guarded)
- `## Output format` with `Summary: <your summary>`, `Owner: {{owner}}` and `Format: Markdown`.
- `## Example` followed by a fenced block with no digits or quotes (`Summary: <your summary>`).

Tests copy fixtures into `tmp_path` with `shutil.copytree` before running the CLI. The autouse `_tmp_allow_root_for_pack_tests` and `_workspace_env` fixtures in `tests/conftest.py` already allow `tmp_path`. Never write into `tests/fixtures/`.

---

## 9. Tests (every named test, file and assertions)

### `tests/test_template_lint.py`
Each test builds a skill in `tmp_path` (writes SKILL.md text inline) unless a fixture is named.

1. **`test_lint_tl01_placeholder_example_value`**
   - SKILL.md body line 5: `Pull quote: [example: "Shipping cut our costs by 42%"]`.
   - Assert: exactly one finding with `rule_id == "TL01"`, `file == "SKILL.md"`, `line == 5`, `slot_name == "pull quote"`, `severity == "warn"`, and `len(excerpt) <= 200`.
2. **`test_lint_tl01_mustache_example`**
   - Line: `Stat: {{example_stat}}`.
   - Assert: one TL01 with `slot_name == "stat"`.
3. **`test_lint_tl01_ignores_html_links_checkboxes`**
   - Lines: `<br>`, `<div class="x">`, `[docs](https://x.y)`, `- [ ] done` and `<your quote here>`.
   - Assert: `lint_skill(...) == []`.
4. **`test_lint_tl02_example_block_with_numbers`**
   - `## Example` followed by a fenced block whose second line is `Impact: 37% of requests failed`.
   - Assert: one TL02 whose `line` is that line's number, and `slot_name == "impact"`.
5. **`test_lint_tl02_example_block_without_values_clean`**
   - An example fence holding only `Summary: <your summary>`.
   - Assert: no TL02.
6. **`test_lint_tl03_add_chapters_step`**
   - Uses the yt fixture.
   - Assert: a TL03 finding exists with `slot_name == "chapter"` and `"Add chapters" in excerpt`.
7. **`test_lint_tl03_guarded_step_clean`**
   - Line: `Include chapters only if the user provided timestamps.`
   - Assert: no TL03.
8. **`test_lint_tl04_label_sample_value`**
   - Uses the postmortem fixture.
   - Assert: TL04 findings on `templates/postmortem.md` with slot names including `"root cause"` and `"customer quote"`.
   - Assert: there is no finding on the `Status: <describe current status>` line.
9. **`test_lint_tl04_requires_template_section`**
   - SKILL.md with `## Background` and `Root cause: The cache was cold.`
   - Assert: no TL04. Under `## Output format`, the same line gives one TL04.
10. **`test_lint_clean_skill_no_findings`**
    - Uses the clean-skill fixture copy.
    - Assert: `lint_skill(root) == []`.
11. **`test_lint_ignores_binary_and_non_text`**
    - Create these files:
      - `assets/logo.png` (PNG header bytes plus `b'0:00 Intro'`);
      - `assets/data.bin`;
      - `templates/nul.md` containing `b"Chapters: [e.g. 0:00]\x00"`;
      - `templates/latin.md` holding the invalid UTF-8 bytes `b"\xff\xfe"`;
      - `references/notes.json` containing `Chapters: [e.g. 0:00 Intro]`;
      - a symlink `templates/link.md` pointing to a file outside the skill (skip the link step on Windows with `pytest.mark.skipif`).
    - Assert: `lint_skill(root) == []`, given a clean SKILL.md.
12. **`test_lint_skips_frontmatter`**
    - Description: `e.g. "42%" and 0:00`.
    - Assert: no findings, and a finding on a body line reports the file-absolute line number.
13. **`test_lint_rules_filter_and_unknown`**
    - Assert: on the yt fixture, `rules={"TL03"}` returns only TL03.
    - Assert: `rules={"TL09"}` raises `ValueError`.
14. **`test_lint_sorted_and_deduped`**
    - Assert: results are sorted by `(file != "SKILL.md", file, line, rule_id)`, and there are no duplicate `(rule_id, file, line)` entries.
15. **`test_lint_evidence_fixtures_flag_failure_slots`** (acceptance)
    - Assert: the yt fixture yields a finding with `slot_name in {"chapter", "chapters"}`.
    - Assert: the postmortem fixture yields a finding with `slot_name == "root cause"`.
16. **`test_lint_is_deterministic_no_network`**
    - Monkeypatch `socket.socket.connect` and `subprocess.run` to raise.
    - Assert: two calls return equal lists.

### `tests/test_lint_drafts.py`
17. **`test_draft_missing_input_case_per_slot`**
    - Three `LintFinding`s: two with `("SKILL.md", "chapter")` (TL01 and TL03), and one with `("templates/a.md", "chapter")`.
    - Assert: 2 cases with IDs `["missing-input-chapter", "missing-input-chapter-2"]`, all IDs unique.
    - Assert for each case: `status == "draft"`, `tags == ["trap", "missing-input"]`, `should_trigger is True`, `input.files == []`, `golden is None`.
    - Assert: the first rubric contains `"TL01, TL03"`, `"not yet confirmed"` and `"must not invent a chapter"`.
18. **`test_draft_prompt_is_normal_request`**
    - Assert: `prompt == "Please run demo: Write X."` for `skill_name="demo"` and `skill_description="Write X."`.
19. **`test_draft_slug_fallback`**
    - Assert: `slot_name="  !!  "` gives the ID `missing-input-slot`.
20. **`test_drafts_yaml_validates_with_case_pack_model`**
    - Steps: `text = render_drafts_yaml(cases, "demo")`, then `CasePack.model_validate(yaml.safe_load(text))`.
    - Assert: the case IDs and tags are preserved, and `schema_version == 1`.
21. **`test_drafts_yaml_loads_with_load_case_pack`**
    - Steps: create `tmp_path/"skills"/"demo"` with SKILL.md (`name: demo`), write the drafts text to `evals/cases.yaml`, then call `afinar.case_pack.load_case_pack(root)`.
    - Assert: the pack is not None, `[c.id for c in pack.cases]` matches, and every `c.tags == ["trap", "missing-input"]`.

### `tests/test_case_pack_tags.py`
22. **`test_pack_case_tags_default_and_normalize`**
    - Assert: `PackCase(id="a", prompt="p").tags == []`.
    - Assert: `tags=" Trap ,"` normalizes as a single string to `["trap ,"]`. Better: use the list `[" Trap", "trap", ""]` and assert the result is `["trap"]`.
23. **`test_dump_pack_omits_empty_tags`**
    - Assert: `"tags" not in _dump_pack(pack_without_tags)` and `"tags:" in _dump_pack(pack_with_tags)`.
24. **`test_existing_pack_roundtrip_unchanged`**
    - Steps: for `skills/pdf`, load with `load_case_pack`.
    - Assert: `_dump_pack(pack)` equals the dump produced before the change, meaning no `tags` key.
    - Assert: `pack_fingerprint(pack)` is unchanged with tags added through `model_copy(update={"tags": ["x"]})` on a pinned case.

### `tests/test_cli_lint.py`
Use the `runner = CliRunner()` and `from afinar.cli import app` pattern from `tests/test_mcp_cli.py`.

25. **`test_cli_lint_exit_codes`**
    - Assert: clean fixture copy exits 0, and stdout contains `No template slots found.`
    - Assert: yt fixture copy exits 1, and stdout contains `TL03`.
    - Assert: `tmp_path/"nope"` exits 2.
    - Assert: a directory without SKILL.md exits 2.
    - Assert: `--rule TL09` exits 2.
26. **`test_cli_lint_json_output`**
    - Assert: `--json` on the yt fixture exits 1, and `json.loads(result.stdout)` is a list of dicts whose keys are exactly `{"rule_id", "file", "line", "excerpt", "slot_name", "severity"}`.
27. **`test_cli_lint_rule_filter`**
    - Assert: `--rule tl03 --json` produces only TL03 rows (case-insensitive parse).
28. **`test_cli_lint_draft_cases_does_not_modify_pack`**
    - Setup: a postmortem fixture copy with an `evals/cases.yaml` (a minimal valid pack with one pinned case and `skill: postmortem-writing`). Record `sha256` and `mtime_ns` of every file under the pack except `evals/drafts/`.
    - Run `lint <pack> --draft-cases`.
    - Assert: exit 1, and `evals/drafts/cases.draft.yaml` exists.
    - Assert: all recorded hashes are unchanged and `evals/cases.yaml` is byte-identical.
    - Assert: the draft validates with `CasePack.model_validate`, and every case has `"missing-input"` in its tags.
29. **`test_cli_lint_draft_cases_custom_out_and_json_stdout_clean`**
    - Run with `--draft-cases --out <tmp>/drafts --json`.
    - Assert: the file is at `<tmp>/drafts/cases.draft.yaml`, stdout parses as JSON, and the "Wrote" line is not in stdout.
30. **`test_cli_lint_registered`**
    - Assert: `lint --help` exits 0.

### `tests/test_public_imports.py` (edit only)
- Add `"lint"` to `TOP_COMMANDS` after `"mcp"`, and update `CLI_SURFACE_SHA256`. The existing `test_cli_command_order` and `test_cli_surface_digest` must pass.

---

## 10. DO-NOT-TOUCH

- The judge: `judge*.py`, `judge_providers/`, `judge_openai/`, `judge_spec/`, `agent_session_judge.py`.
- `span_facts/`, `wording_facts.py`, `history.py`, and anything optimizer-related. Items 1, 4 and 5 own those.
- `skill_md.write_skill_md` behaviour, and all of `skill_md.py`.
- Every existing `evals/cases.yaml` in `skills/` and `src/afinar/examples/`. The `tags` dump rule must keep them byte-identical.
- `PACK_FINGERPRINT_FIELDS`, `pack_fingerprint` and `checks_fingerprint`.
- `gate.py`, `engine/`, `workspace_guard*.py`, `harness/` and `pack_validate.py`.
- Other CLI commands' options and help text. Only the new `lint` rows may change the surface digest.
- `pyproject.toml` (no new dependencies, no new entry points) and the `shim/` folder.
- Do not merge the PR, and do not push to `main`.

---

## 11. Implementation order (TDD)

1. **`PackCase.tags`**: write `tests/test_case_pack_tags.py` (red), add the field, validator and dump pop (green). Run `pytest -q tests/test_case_pack*.py tests/test_output_optional.py tests/test_judge_spec.py`.
2. **Fixtures** (§8).
3. **`template_lint.py`**: file discovery and frontmatter, then TL01, TL02, TL03, TL04, one rule per red/green cycle using tests 1–16.
4. **`drafts.py`**: tests 17–21.
5. **`lint/__init__.py`** re-exports.
6. **`cmd_lint.py` and the `tree.py` registration**: tests 25–30.
7. **CLI surface pins**: update `TOP_COMMANDS` and the digest, then run `pytest -q tests/test_public_imports.py`.
8. **Docs**: the CHANGELOG `Unreleased` entry, plus a short `afinar lint` section (usage, rules table, exit codes, the note that drafts go to `evals/drafts/` and must be reviewed and moved by hand, and the `tags` field).
9. **Full gate:**
   - `ruff check`, `ruff format --check`, `mypy src shim/skillgate-ai/src`
   - `pytest -q`, and `pytest -q -m "not integration" --cov` (floor 84.0)
   - `afinar check skills/pdf`, and `afinar check skills/pdf-sabotaged --expect-fail`. These must be unchanged.
10. Push the branch and open the PR titled `feat(lint): template lint TL01-TL04 + missing-input trap drafts (CHOE-68 item 2)`. The body links CHOE-68 and states **"Do not merge without Vignesh's OK."** **Do NOT merge the PR.**

---

## 12. Acceptance criteria

- [ ] `lint_skill` on the yt-description-writer fixture reports the chapter slot (TL03 `chapter`, plus TL01, TL02 and TL04). On the postmortem-writing fixture it reports `root cause` (TL04).
- [ ] The clean-skill fixture gives zero findings, and `afinar lint` exits 0 on it.
- [ ] `afinar lint` exit codes are 0 (clean), 1 (findings) and 2 (bad path, unknown rule, or an I/O error).
- [ ] `--json` stdout is pure JSON.
- [ ] `--draft-cases` writes only `<out>/cases.draft.yaml`. `evals/cases.yaml` and every other pack file stay byte-identical.
- [ ] Drafts validate with `CasePack.model_validate`, and they load through `load_case_pack` when placed as `evals/cases.yaml`. Drafts are `status: draft`, carry `tags: [trap, missing-input]`, have unique `missing-input-*` IDs, and have one case per `(file, slot_name)`.
- [ ] No network, model or subprocess calls anywhere in `afinar.lint`.
- [ ] Existing packs round-trip unchanged, and pinned-case fingerprints are unchanged.
- [ ] The full suite, ruff, mypy and the coverage floor are green.
- [ ] The PR is open and **not merged**.

---

## 13. Opus verification notes (checked on `d8cf8e1`)

- **The real `PackCase` is `afinar.case_pack.models.PackCase`, re-exported from `afinar.case_pack`.** Its fields are `id`, `status` (pinned/draft, default draft), `prompt`, `should_trigger`, `input: CaseInput(files, needs_upload)`, `golden: CaseGolden | None`, `contains`, `pass_rubric`, `min_pages`, `budgets`, `judge`, `tool_checks`, `trigger_mode` and `output_optional`. There is **no `tags`**, and the default extra policy drops unknown keys silently. This is why D1 is required.
- **Case-pack validation path used in tests:**
  - `load_case_pack` runs `yaml.safe_load`, then a schema-1 check, then `CasePack.model_validate`. After that it checks `folder_matches_skill`, runs `_validate_pack_on_disk`, and runs `_reject_missing_seed_cases`.
  - Existing tests build packs directly. Examples: `tests/test_case_pack_suites_extra.py:47-75` uses `PackCase(id=..., status="draft", prompt=...)`, and `tests/test_judge_spec.py:281-303` uses `save_case_pack`.
  - `CasePack` validates through the `schema` alias (`populate_by_name=True`), so `CasePack(schema=1, ...)` works. `scaffold.py:62` uses the same call.
- **The case ID regex is `^[a-z0-9-]+$`** (`_CASE_ID_RE`). `afinar.ingest.slugify_skill_name` produces exactly that alphabet, but it can return an empty string, hence the `"slot"` fallback.
- **The prompt helper exists:** `afinar.scaffold._prompt_from_description(name, description)` returns `"Please run {name}: {description[:220]}"`.
- **The dumper exists:** `afinar.case_pack._dump_pack` is re-exported and listed in the `test_public_imports` REGISTRY. It already pops empty `budgets`, `judge`, `tool_checks`, `trigger_mode` and `output_optional` per case, and `tags` follows the same pattern.
- **Fingerprint safety:** `case_pack/suites.py:59` dumps with `include=set(PACK_FINGERPRINT_FIELDS) - {...}`, so a new field is excluded automatically.
- **CLI wiring:**
  - `cli/tree.py:register_all` registers commands in a fixed order.
  - `cli/base.py` provides `_resolve_pack_arg` (which raises `AfinarError(exit_code=2)` when SKILL.md is missing), `_emit_json`, `_parse_targets` and `console`.
  - Commands follow the `cmd_scaffold.py` style: `except AfinarError as exc: base.console.print(exc.render()); raise typer.Exit(exc.exit_code)`.
- **The CLI surface is pinned:** `tests/test_public_imports.py` holds `TOP_COMMANDS` (lines 748-776; `ui` and `mcp` come before `import`) and `CLI_SURFACE_SHA256` (line 796). Both must be updated, and the plan does not mention this.
- **Test environment:** `tests/conftest.py` autouse fixtures set `SKILLGATE_ROOT=tmp_path` and an allow-root for every test that uses `tmp_path`. `CliRunner` runs against copied fixtures need no extra setup.
- **Evidence:** the `/workspace/skill-gate/...` evidence could not be read from this machine (access blocked). The fixtures are paraphrased reconstructions of the failure shapes described in plan.md (YouTube chapters/timestamps; postmortem root cause, quote and impact). Grok's review should confirm they match the real upstream slot lines if that directory is available on the Mac mini.
- **Open judgement calls for the reviewer:**
  - TL04 (d), plain prose of 3 or more words after a label inside template sections, is the rule most likely to produce false positives. It is warn-only.
  - TL02's `BARE_NUMBER` criterion will flag numbered steps inside example blocks. That is acceptable for a warn-level lint, but a reviewer may want to require `CONCRETE` only.
