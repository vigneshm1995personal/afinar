# 10-minute quickstart (no account)

Afinar AI’s public CLI is a **local gate**. You do not sign up and you do not need an Afinar AI account. Install the example datasets, then run one green check and one red check.

Requires **Python 3.11+**.

## Install

```bash
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install afinar==0.11.1
afinar version
```

(`pip install skillgate` is a different product.) Latest on PyPI is `afinar==0.11.1`. Releases up to 0.7.21 were published as `skillgate-ai` (do not use 0.7.13 or 0.7.14 — they regressed). To hack on this repo, clone it and `pip install -e .`.

| Install | Adds | Needed for |
| --- | --- | --- |
| `pip install 'afinar[ui]'` | FastAPI, uvicorn, python-multipart | `afinar ui` |
| `pip install 'afinar[docs]'` | pypdf, python-docx, openpyxl | PDF checks, document text for the decision model |
| `pip install 'afinar[mcp]'` | mcp | `afinar mcp` ([MCP guide](mcp.md)) |
| `pip install 'afinar[all]'` | ui, docs, mcp | standard extras (no `demo`) |
| `pip install 'afinar[demo]'` | reportlab | opt-in demo PDF generation (`write_pdf` / regenerating missing demo fixtures) |

Skill scripts run with that same Python — install the skill’s own packages there too. For Afinar AI PDF scoring, use `pip install 'afinar[docs]'` (or `[all]`). The bundled `pdf` example already ships its fixture PDFs; install `pip install 'afinar[demo]'` only if you need to regenerate or synthesize demo PDFs. Note: `afinar[demo]` pulls `reportlab` (and transitively `pillow`, which currently has an unpatched upstream advisory `CVE-2026-137940` in `PIL.ImageMath`, unused by Afinar AI), so it is opt-in and excluded from the default install, `[docs]`, and `[all]`.

## Example datasets

In an empty directory:

```bash
afinar examples list
afinar examples install
```

`afinar examples install` writes these folders under `skills/`:

| Skill | What the dataset checks |
| --- | --- |
| `credit-guard` | Judgment-only billing replies — broken vs fixed skill (see `afinar examples show`) |
| `json-response` | Flatten a JSON API body to `id`, `status`, and `total` |
| `json-response-sabotaged` | The same JSON cases, with instructions that ignore them |
| `readme-writer` | Turn a project brief into a README |
| `log-summarizer` | Count errors and warnings in a log |
| `sql-writer` | Write a SQL query from a table schema |
| `receipt-extractor` | Read merchant, date, and total from a fictional receipt |

Files already in the destination stay as they are. A second install prints `Left N existing file(s) in place.` Install one skill with `afinar examples install json-response`. Another folder: `afinar examples install --dest /path/to/skills`.

## Keys

Sign in with the agent CLI (subscription login) or set a key. `afinar login --status` labels them Editor agent, Code agent, and Terminal agent:

- Editor agent is Cursor. Deploy installs into `~/.cursor/skills`.
- Code agent is Claude Code. Deploy installs into `~/.claude/skills`.
- Terminal agent is Codex. Deploy installs into `~/.codex/skills`.

Afinar AI does not read `OPENAI_API_KEY` from the shell unless you pass `--key-env`. CI and Docker still use a key (vault, Settings, or the `AFINAR_*` prefix):

```bash
afinar login                  # cursor | claude | codex; omit to sign in missing agents
afinar login --status         # installed / logged in / API key / none
# Editor agent:
printf '%s\n' "$CURSOR_API_KEY" | afinar keys set CURSOR_API_KEY
# Code agent:
printf '%s\n' "$ANTHROPIC_API_KEY" | afinar keys set ANTHROPIC_API_KEY
# Terminal agent:
printf '%s\n' "$CODEX_API_KEY" | afinar keys set CODEX_API_KEY
# or paste in Settings (`afinar ui`)
afinar judge provider set <endpoint>   # CI / explicit judge only
```

On a **Mac with Claude Code signed in**, you can skip a separate judge key: `afinar check` uses your agent session when no decision model is selected. For CI, keep `afinar judge provider set` in the workflow.

### First with/without table (about five minutes)

```bash
afinar examples show credit-guard          # recorded red/green, no agent
afinar login claude                          # or cursor | codex
afinar examples install credit-guard
cd skills/credit-guard && afinar check . --baseline --skill versions/fixed
```

The table lists each case with pass rates for **no skill**, optional **baseline skill**, and **skill**. Exit **1** on regression or when the skill never changes outcomes (0% activation).

### No-skill baseline (default on `afinar check`)

Every `afinar check` / `afinar run <pack>` now runs a **cached no-skill control** after the skill arm (comparison only — it does not change the gate exit code). Results live in the CLI table, `--json` (`no_skill_baseline`), GitHub summary, and history. Cache file: `evals/history/no-skill-baseline.json` inside the pack.

- `--no-baseline` — skip the control (JSON: `"no_skill_baseline": null`).
- `--refresh-baseline` — ignore cache and rerun the control.
- If the skill scores below no-skill, you get a **WARNING**; exit code stays the skill gate.
- `--baseline`, `afinar delta`, and `afinar try` keep the **strict** legacy behavior (exit **1** on regression / 0% activation).

Compare two skill versions:

```bash
afinar delta versions/broken . --skill versions/fixed
```

Try your own skill from Claude Code or Cursor:

```bash
afinar try ~/.claude/skills/your-skill
```

`try` runs a preview (not a gate result) and offers to pin the drafts. In CI: `afinar try <skill> --pin --expect try-trigger="<text>"`.

Already picked a decision model in another project? Put it in `~/.afinar/judge` (and its key in `~/.afinar/keys`). Every project without its own pick uses it unless the agent session default applies. See [Where settings are read from](judge.md#where-settings-are-read-from).

Every check is a live agent run. Without `afinar login` or a key, `afinar check` exits 2 with install/login commands for each agent CLI checked.

## A pass and a fail

```bash
afinar check skills/json-response
echo $?    # 0 when the live run is green; 2 until an agent and a decision model are ready
afinar check skills/json-response-sabotaged
echo $?    # 1 when the JSON checks fail. The unrelated check can pass.
afinar check skills/json-response-sabotaged --expect-fail
echo $?    # 0 only when that live run is red; 2 when no agent is available
```

`json-response` has three pinned cases: flatten two orders, flatten an empty list, and an unrelated pytest prompt that should not trigger the skill. `json-response-sabotaged` keeps those cases and writes a snack list instead of the JSON, so the trigger cases fail.

One case:

```bash
afinar check skills/json-response --case flatten-orders
```

Confirm the files before a live run:

```bash
afinar ingest skills/json-response
afinar case list skills/json-response
```

## The same steps in the UI

```bash
afinar ui                 # http://127.0.0.1:8765 — no account
```

1. Click **Skills**. The page title is Skill Repository.
2. Click **Examples**, then **Install**. Existing files stay as they are.
3. Open `json-response`. Click **Evaluate this skill**.
4. Click **Run**. With the three cases loaded, the label is `Run 3 cases`. Until you sign in or add a key, the line above the button is `Next: sign in or add a key in Settings, then press Run.` A live check also needs a decision model. With none selected, the check exits 2.
5. Open `json-response-sabotaged` and press **Run** again. The JSON checks fail. The unrelated check can pass.

Same `run_check` engine as the CLI. See [ui.md](https://github.com/vigneshm1995personal/afinar/blob/main/docs/ui.md). The Docker image still runs `afinar check /pack`; do not treat the UI as `serve`.

## The pdf example

`afinar example pdf` still copies the PDF pack. It refuses to write when the destination folder already exists. The dataset command above does not replace it.

```bash
afinar example pdf
afinar check skills/pdf
echo $?    # 0 when the live run is green; 2 until an agent and a decision model are ready
```

The sabotaged PDF example has a meal-planner description, so PDF prompts never trigger it:

```bash
afinar example pdf-sabotaged
afinar check skills/pdf-sabotaged
echo $?    # 1 when the live run is red; 2 until an agent and a decision model are ready
```

Intentional-fail CI:

```bash
afinar check skills/pdf-sabotaged --expect-fail
echo $?    # 0 only when that live run is red
```

## Deploy (after a green check)

`afinar deploy` copies **only the skill files** (not `evals/`) into the signed-in agent's skills folder:

- Editor agent is Cursor. Deploy installs into `~/.cursor/skills`.
- Code agent is Claude Code. Deploy installs into `~/.claude/skills`.
- Terminal agent is Codex. Deploy installs into `~/.codex/skills`.

It refuses unless this pack already has a passing check **and an agent is available** (`afinar login`, vault, Settings, or `AFINAR_*`). It does not run check for you. Without an agent, Deploy stays blocked even after a green check; the pointer is `afinar login` or Settings / `afinar keys set`.

```bash
afinar check skills/pdf
afinar deploy skills/pdf
afinar deploy skills/pdf --target claude
afinar deploy skills/pdf --targets cursor,codex
```

## Docker (optional)

Multi-stage image, non-root UID 1001, `ENTRYPOINT ["afinar"]`, `CMD ["check", "/pack"]`. Keyless `check` exits 2. Clone this repo first (`compose.yaml` lives here):

```bash
git clone https://github.com/vigneshm1995personal/afinar.git
cd afinar
docker compose run --rm --no-TTY afinar example pdf --dest /tmp/pdf
```

## Copy-paste Action

```yaml
name: afinar
on: [push, pull_request]
jobs:
  gate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: vigneshm1995personal/afinar@v1
        with:
          path: skills/pdf
          version: "0.11.1"
          judge: jev
        env:
          AFINAR_JEV_API_KEY: ${{ secrets.AFINAR_JEV_API_KEY }}
```

Pin `version: "0.11.1"` on the action. Leave `version` unset only if you accept whatever PyPI lists as latest. Pass keys as `AFINAR_*` variables. Or set `AFINAR_OPENAI_API_KEY` instead of `--key-env`. The `AFINAR_*` key names are the documented CI/Docker path and are always read.

## Template lint (local)

`afinar lint` scans `SKILL.md` and text under `templates/`, `references/`, and `assets/` for patterns that invite invented facts (no LLM, no network):

| Rule | What it flags |
|------|----------------|
| TL01 | Placeholders or prose with example values (quotes, numbers, times) |
| TL02 | Example blocks that contain concrete values |
| TL03 | Unguarded “add/include chapters/quotes/stats…” steps |
| TL04 | Template field labels filled with sample values |

```bash
afinar lint path/to/skill          # exit 0 clean, 1 if findings, 2 on bad path/rule
afinar lint path/to/skill --json
afinar lint path/to/skill --draft-cases   # writes evals/drafts/cases.draft.yaml only
```

Review draft cases by hand before moving anything into `evals/cases.yaml`. Pack cases may include optional `tags` (for example `trap`, `missing-input`); empty tags are omitted when saving.

## Workspace isolation

If the agent reads, globs, or shells paths outside its run workspace, `afinar check` exits **2** (cannot run) and lists the paths. This applies even with `--expect-fail`; the run is not scored.

Run workspaces are created outside your project and skill pack folders. If your system temp directory lives inside the repo, Afinar AI picks another parent (or uses the user cache dir). Override the parent with `AFINAR_TMPDIR` pointing at a folder outside packs and the project.

**Known limitation (Codex):** Codex runs can still write outside the workspace through its temp folder, so Codex is excluded from proof runs.

**Codex on macOS:** codex sometimes freezes while writing a file ([openai/codex#53537](https://github.com/openai/codex/issues/53537)). Afinar wakes it, which takes about 20 seconds and adds an `infra:` line to the report. It never counts against the skill. If codex stays frozen, Afinar retries once and then exits 2: run the check again, or pick another agent with `--harness`. Details: [codex file helper freeze](live-smoke-worker.md#codex-file-helper-freeze-openaicodex53537).

Agents may write ad-hoc files directly under `/tmp` (for example `/tmp/status.txt`). Other `skillgate-*` workspace folders under temp are treated as escapes. Paths under protected project or pack folders are always flagged.

