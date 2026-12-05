# 10-minute quickstart (no account)

Skill Gate’s public CLI is a **local gate**. You do not sign up and you do not need a Skill Gate account. Install the example datasets, then run one green check and one red check.

Requires **Python 3.11+**.

## Install

```bash
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install skillgate-ai==0.7.20
skillgate version
```

(`pip install skillgate` is a different product.) Latest on PyPI is `skillgate-ai==0.7.20` (same behavior as 0.7.12; do not use 0.7.13 or 0.7.14 — they regressed). To hack on this repo, clone it and `pip install -e .`.

| Install | Adds | Needed for |
| --- | --- | --- |
| `pip install 'skillgate-ai[ui]'` | FastAPI, uvicorn, python-multipart | `skillgate ui` |
| `pip install 'skillgate-ai[docs]'` | pypdf, python-docx, openpyxl, reportlab | PDF checks, demo PDFs, document text for the decision model |
| `pip install 'skillgate-ai[mcp]'` | mcp | `skillgate mcp` ([MCP guide](mcp.md)) |
| `pip install 'skillgate-ai[all]'` | ui, docs, mcp | everything |

Skill scripts run with that same Python — install the skill’s own packages there too. For Skill Gate PDF scoring and the pdf example fixtures, use `pip install 'skillgate-ai[docs]'` (or `[all]`).

## Example datasets

In an empty directory:

```bash
skillgate examples list
skillgate examples install
```

`skillgate examples install` writes these folders under `skills/`:

| Skill | What the dataset checks |
| --- | --- |
| `credit-guard` | Judgment-only billing replies — broken vs fixed skill (see `skillgate examples show`) |
| `json-response` | Flatten a JSON API body to `id`, `status`, and `total` |
| `json-response-sabotaged` | The same JSON cases, with instructions that ignore them |
| `readme-writer` | Turn a project brief into a README |
| `log-summarizer` | Count errors and warnings in a log |
| `sql-writer` | Write a SQL query from a table schema |
| `receipt-extractor` | Read merchant, date, and total from a fictional receipt |

Files already in the destination stay as they are. A second install prints `Left N existing file(s) in place.` Install one skill with `skillgate examples install json-response`. Another folder: `skillgate examples install --dest /path/to/skills`.

## Keys

Sign in with the agent CLI (subscription login) or set a key. `skillgate login --status` labels them Editor agent, Code agent, and Terminal agent:

- Editor agent is Cursor. Deploy installs into `~/.cursor/skills`.
- Code agent is Claude Code. Deploy installs into `~/.claude/skills`.
- Terminal agent is Codex. Deploy installs into `~/.codex/skills`.

Skill Gate does not read `OPENAI_API_KEY` from the shell unless you pass `--key-env`. CI and Docker still use a key (vault, Settings, or the `SKILLGATE_*` prefix):

```bash
skillgate login                  # cursor | claude | codex; omit to sign in missing agents
skillgate login --status         # installed / logged in / API key / none
# Editor agent:
printf '%s\n' "$CURSOR_API_KEY" | skillgate keys set CURSOR_API_KEY
# Code agent:
printf '%s\n' "$ANTHROPIC_API_KEY" | skillgate keys set ANTHROPIC_API_KEY
# Terminal agent:
printf '%s\n' "$CODEX_API_KEY" | skillgate keys set CODEX_API_KEY
# or paste in Settings (`skillgate ui`)
skillgate judge provider set <endpoint>   # CI / explicit judge only
```

On a **Mac with Claude Code signed in**, you can skip a separate judge key: `skillgate check` uses your agent session when no decision model is selected. For CI, keep `skillgate judge provider set` in the workflow.

### First with/without table (about five minutes)

```bash
skillgate examples show credit-guard          # recorded red/green, no agent
skillgate login claude                          # or cursor | codex
skillgate examples install credit-guard
cd skills/credit-guard && skillgate check --baseline --skill versions/fixed
```

The table lists each case with pass rates for **no skill**, optional **baseline skill**, and **skill**. Exit **1** on regression or when the skill never changes outcomes (0% activation).

Compare two skill versions:

```bash
skillgate delta versions/broken .. --skill versions/fixed
```

Try your own skill from Claude Code or Cursor:

```bash
skillgate try ~/.claude/skills/your-skill --write-cases
```

Already picked a decision model in another project? Put it in `~/.skillgate/judge` (and its key in `~/.skillgate/keys`). Every project without its own pick uses it unless the agent session default applies. See [Where settings are read from](judge.md#where-settings-are-read-from).

Every check is a live agent run. Without `skillgate login` or a key, `skillgate check` exits 2 with install/login commands for each agent CLI checked.

## A pass and a fail

```bash
skillgate check skills/json-response
echo $?    # 0 when the live run is green; 2 until an agent and a decision model are ready
skillgate check skills/json-response-sabotaged
echo $?    # 1 when the JSON checks fail. The unrelated check can pass.
skillgate check skills/json-response-sabotaged --expect-fail
echo $?    # 0 only when that live run is red; 2 when no agent is available
```

`json-response` has three pinned cases: flatten two orders, flatten an empty list, and an unrelated pytest prompt that should not trigger the skill. `json-response-sabotaged` keeps those cases and writes a snack list instead of the JSON, so the trigger cases fail.

One case:

```bash
skillgate check skills/json-response --case flatten-orders
```

Confirm the files before a live run:

```bash
skillgate ingest skills/json-response
skillgate case list skills/json-response
```

## The same steps in the UI

```bash
skillgate ui                 # http://127.0.0.1:8765 — no account
```

1. Click **Skills**. The page title is Skill Repository.
2. Click **Examples**, then **Install**. Existing files stay as they are.
3. Open `json-response`. Click **Evaluate this skill**.
4. Click **Run**. With the three cases loaded, the label is `Run 3 cases`. Until you sign in or add a key, the line above the button is `Next: sign in or add a key in Settings, then press Run.` A live check also needs a decision model. With none selected, the check exits 2.
5. Open `json-response-sabotaged` and press **Run** again. The JSON checks fail. The unrelated check can pass.

Same `run_check` engine as the CLI. See [ui.md](https://github.com/vigneshm1995personal/skillgate/blob/main/docs/ui.md). The Docker image still runs `skillgate check /pack`; do not treat the UI as `serve`.

## The pdf example

`skillgate example pdf` still copies the PDF pack. It refuses to write when the destination folder already exists. The dataset command above does not replace it.

```bash
skillgate example pdf
skillgate check skills/pdf
echo $?    # 0 when the live run is green; 2 until an agent and a decision model are ready
```

The sabotaged PDF example has a meal-planner description, so PDF prompts never trigger it:

```bash
skillgate example pdf-sabotaged
skillgate check skills/pdf-sabotaged
echo $?    # 1 when the live run is red; 2 until an agent and a decision model are ready
```

Intentional-fail CI:

```bash
skillgate check skills/pdf-sabotaged --expect-fail
echo $?    # 0 only when that live run is red
```

## Deploy (after a green check)

`skillgate deploy` copies **only the skill files** (not `evals/`) into the signed-in agent's skills folder:

- Editor agent is Cursor. Deploy installs into `~/.cursor/skills`.
- Code agent is Claude Code. Deploy installs into `~/.claude/skills`.
- Terminal agent is Codex. Deploy installs into `~/.codex/skills`.

It refuses unless this pack already has a passing check **and an agent is available** (`skillgate login`, vault, Settings, or `SKILLGATE_*`). It does not run check for you. Without an agent, Deploy stays blocked even after a green check; the pointer is `skillgate login` or Settings / `skillgate keys set`.

```bash
skillgate check skills/pdf
skillgate deploy skills/pdf
skillgate deploy skills/pdf --target claude
skillgate deploy skills/pdf --targets cursor,codex
```

## Docker (optional)

Multi-stage image, non-root UID 1001, `ENTRYPOINT ["skillgate"]`, `CMD ["check", "/pack"]`. Keyless `check` exits 2. Clone this repo first (`compose.yaml` lives here):

```bash
git clone https://github.com/vigneshm1995personal/skillgate.git
cd skillgate
docker compose run --rm --no-TTY skillgate example pdf --dest /tmp/pdf
```

## Copy-paste Action

```yaml
name: skillgate
on: [push, pull_request]
jobs:
  gate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: vigneshm1995personal/skillgate@v1
        with:
          path: skills/pdf
          version: "0.7.20"
          judge: jev
        env:
          SKILLGATE_JEV_API_KEY: ${{ secrets.SKILLGATE_JEV_API_KEY }}
```

Pin `version: "0.7.20"` on the action (same behavior as 0.7.12; do not use 0.7.13 or 0.7.14). Leave `version` unset only if you accept whatever PyPI lists as latest. Pass keys as `SKILLGATE_*` variables. Or set `SKILLGATE_OPENAI_API_KEY` instead of `--key-env`. The `SKILLGATE_*` key names are the documented CI/Docker path and are always read.

## Workspace isolation

If the agent reads, globs, or shells paths outside its run workspace, `skillgate check` exits **2** (cannot run) and lists the paths. This applies even with `--expect-fail`; the run is not scored.

Run workspaces are created outside your project and skill pack folders. If your system temp directory lives inside the repo, Skill Gate picks another parent (or uses the user cache dir). Override the parent with `SKILLGATE_TMPDIR` pointing at a folder outside packs and the project.

Agents may write ad-hoc files directly under `/tmp` (for example `/tmp/status.txt`). Other `skillgate-*` workspace folders under temp are treated as escapes. Paths under protected project or pack folders are always flagged.

## Local models (Ollama)

Run a local model as the agent (no Anthropic key; agent cost is labeled **local (not metered)**):

```bash
brew install ollama
OLLAMA_CONTEXT_LENGTH=32768 ollama serve      # keep context modest on 16 GB Macs
ollama pull qwen3.5:9b
skillgate doctor                               # shows "Local agent  status local (not metered)"
skillgate check <pack> --harness ollama --model qwen3.5:9b
```

The `claude` CLI is required (it drives the agent). Skill Gate sets a placeholder token and isolates Claude config under the workspace so host `~/.claude` OAuth, hooks, and MCP are not used.

- **Endpoint:** `SKILLGATE_LOCAL_ENDPOINT` (default `http://127.0.0.1:11434`, loopback only).
- **Model:** `--model` / `--agent-model`, or env `SKILLGATE_LOCAL_MODEL` (no default model).
- **Timeout:** per-task floor **900 s** unless you pass `--timeout` or `SKILLGATE_TASK_TIMEOUT_SEC`.
- **Judge:** still uses your configured decision model; only the agent is free.

**Re-pull note:** some machines delete Ollama models during disk cleanup. If `doctor` says the model is missing, run `ollama pull <model>` again. Add `~/.ollama/models` to your cleanup tool exclusion list when possible.

