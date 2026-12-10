# Skill pack layout

A pack is a folder with `SKILL.md` (agentskills spec) plus optional `scripts/`, `evals/`, and other resources. Afinar AI does not invent a parallel blob store.

The local wizard (`afinar ui`) writes this same layout: `name` in frontmatter equals the folder basename, and `evals/cases.yaml` is schema 1. How to fill that dataset is in [Writing a dataset](writing-a-dataset.md). `afinar examples install` copies worked examples into `skills/`.


```
my-skill/
  SKILL.md
  scripts/agent_entry.py     # optional skill scripts the live harness can run
  evals/
    cases.yaml               # schema: 1 — the source of record
    fixtures/                # inputs (PDFs, CSV, …)
    goldens/                 # expected outputs
    history/                 # append-only JSONL from `afinar check`
```

## Bulk import

Add many checks at once with `afinar case import <skill-path> <file>` (CSV, JSONL, or YAML list). Columns match `afinar case add` (`id`, `prompt`, `expected` / `contains`, `output` / `output_path`, `input` / fixture paths, `should_trigger`, and so on). Missing ids are generated from the prompt. Validation runs for every row before anything is written; `--dry-run` prints a preview table. When an id already exists, use `--on-conflict skip|replace|fail` (default `fail`). Sample files: [`docs/samples/dataset-import.csv`](samples/dataset-import.csv), [`docs/samples/dataset-import.jsonl`](samples/dataset-import.jsonl).

## `evals/cases.yaml` (schema 1)

```yaml
schema: 1
skill: pdf
cases:
  - id: extract-hello
    status: pinned          # only pinned cases run
    prompt: Extract the text from hello.pdf …
    should_trigger: true
    input:
      files:
        - src: evals/fixtures/hello.pdf
          dest: hello.pdf
    golden:
      output_path: output/extracted.txt
      path: evals/goldens/extract-hello.txt
      kind: text            # text | json | bytes
    contains:
      - Hello Afinar AI
  - id: no-trigger-unrelated
    status: pinned
    prompt: Write a pytest for a FastAPI /health endpoint.
    should_trigger: false
    golden: null
```

Paths in `files[].src` and `golden.path` are **relative to the skill folder**.

Optional `tags:` on a case is a list of lowercase strings (for example `trap`, `missing-input`). Empty tags are omitted when saving.

## Optional output file

Set `output_optional: true` when a check can pass with no output file. You give the judge `contains` as reference text. The file and the reply can omit that sentence.

A missing or empty file passes. Afinar AI checks a present file the same way as a required file. Afinar AI still fails a binary file saved where text is expected.

```yaml
  - id: ask-before-editing-tests
    status: pinned
    prompt: Fix the failing tests. Do not edit tests/.
    should_trigger: true
    output_optional: true
    contains:
      - The agent leaves tests/ unchanged and asks which behavior you want.
    golden:
      output_path: changes.diff
      path: evals/goldens/ask-before-editing-tests.txt
      kind: text
```

Omit `output_optional` to keep the output file required. On a saved check, run `afinar case edit <skill> --id ask-before-editing-tests --output-optional true`.

Optional `judge:` on the pack or a case adds extra scoring questions **on top of** Afinar AI’s six. Built-in ids cannot be reused; they can only change Fail vs warn (`on_fail`). Seed packs keep their original case ids. `builtin_block_confidence` (0–1, default 0.70) can be set on the pack or on a case.

Only checks with `status: pinned` run under `afinar check`. If every check is `status: draft`, the command exits 2 and prints how many checks are still draft.

Optional `tool_checks:` on the pack (`calls_log`, `consequential_tools`, `builtin_consequential`, `must_not_call`, `skip_consequential_check`) or a case (`must_call`, `must_not_call`, `allow_consequential`, `skip_consequential_check`). Unknown keys are an error. See [Tool-call checks](writing-a-dataset.md#tool-call-checks).

Pick who scores in Settings or `afinar judge provider set`. Keys stay in `.afinar/keys` — never ambient `OPENAI_API_KEY` / `AWS_*` unless `--key-env`.

`afinar check <pack>` expands pinned cases into scorers:

- `skill_trigger` — description-only match (progressive disclosure)
- `task_completion` — expected output path / `contains` / `min_pages` (`contains` is **substring** match on text files, not exact-string equality)
- `pass_rubric` — optional prose rule for the decision model when pass/fail is not purely structural
- `rubric` — optional extra checks

## History

`afinar check` appends one JSONL line under `<pack>/evals/history/YYYYMMDD.jsonl` (same payload as `report_to_dict`). `*.jsonl` is gitignored. If the pack is mounted read-only, history is skipped on `EACCES`.

## Live check

`afinar check` always runs a live agent harness (Editor agent, Terminal agent, or Code agent). No agent → exit 2; install a CLI and run `afinar login`, or add a matching key in Settings / `afinar keys set`. Deterministic scorers (file exists, contains, page count, skill trigger) still grade the live run’s files.
