<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/vigneshm1995personal/afinar/main/web/public/sg-mark-dark.svg">
    <img alt="Afinar AI" src="https://raw.githubusercontent.com/vigneshm1995personal/afinar/main/web/public/sg-mark-light.svg" width="96" height="96">
  </picture>
</p>

# Afinar AI

Afinar AI (formerly Skill Gate)

Evaluate agent skills before you ship them. Local LLM evals that catch regressions, compare models on cost vs quality, and deploy to Claude Code, Cursor, and Codex.

<p align="center">
  <a href="https://pypi.org/project/afinar/"><img alt="PyPI version" src="https://img.shields.io/pypi/v/afinar"></a>
  <a href="https://pypi.org/project/afinar/"><img alt="Python versions" src="https://img.shields.io/pypi/pyversions/afinar"></a>
  <a href="https://github.com/vigneshm1995personal/afinar/actions/workflows/gate.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/vigneshm1995personal/afinar/gate.yml?branch=main&label=CI"></a>
  <a href="https://github.com/vigneshm1995personal/afinar/blob/main/LICENSE"><img alt="License" src="https://img.shields.io/github/license/vigneshm1995personal/afinar"></a>
</p>

```bash
pip install afinar
```

Site: [afinar-ai.app](https://www.afinar-ai.app/) · Docs: [Documentation](https://www.afinar-ai.app/docs) · Source: [GitHub](https://github.com/vigneshm1995personal/afinar)

Afinar AI checks an agent skill that lives in a folder on your machine. A pack is `SKILL.md` plus `evals/`. `afinar check` exits 0 when the run passes, 1 when it fails, and 2 when it cannot run. Live checks are scored only by a decision model you select. Requires Python 3.11+. The package name is `afinar` (`pip install skillgate` is a different project).

<p align="center">
  <img alt="Local UI on the pdf example, before a live check" src="https://raw.githubusercontent.com/vigneshm1995personal/afinar/main/docs/screenshots/readme-hero-light.png" width="880">
</p>

## Why Afinar AI

- **Evaluate agent skills locally.** One pack on disk, checked with `afinar check`. No Afinar AI account.
- **Catch regressions.** Pin cases in `evals/`, run them in CI, and compare two versions of the same dataset.
- **Pick a model on cost vs quality.** `afinar compare models` runs the same pack on more than one agent arm and records spend.
- **Deploy to Claude Code, Cursor, and Codex.** After a passing check, `afinar deploy` copies skill files into the matching agent folder.

## Quickstart

Python 3.11+. On Debian, Ubuntu, and Homebrew Python, `pip install` needs a virtualenv or pipx (PEP 668). Longer walkthrough: [10-minute quickstart](https://github.com/vigneshm1995personal/afinar/blob/main/docs/quickstart.md).

```bash
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install afinar==0.11.0
# or: pipx install afinar==0.11.0
afinar examples install
afinar check skills/json-response
afinar check skills/json-response-sabotaged
afinar check skills/json-response --baseline --case flatten-orders
```

To check a pack **outside** your project workspace (not under `skills/` or agent install dirs), opt in explicitly: `afinar check /path/to/pack --allow-root /path/to/pack` (or a parent directory), or put one absolute path on the first line of `~/.afinar/allow-root`. A pack cannot grant itself access via repo `.env` or `.skillgate/` files.

`afinar examples install` writes seven skills under `skills/`. Files already in that folder stay as they are. `skills/json-response` exits 0 when the live run is green. `skills/json-response-sabotaged` exits 1: the JSON checks fail, and the unrelated check can pass. Both checks exit 2 until an agent is available and a decision model is selected. Use `afinar login` or `afinar keys set` for the agent ([Sign in an agent](#sign-in-an-agent)), and `afinar judge provider set` for the decision model. This repo tracks 0.11.0 (`pip install afinar==0.11.0`). Releases up to 0.7.21 were published as `skillgate-ai`; do not use 0.7.13 or 0.7.14. Clone and `pip install -e .` when hacking on the tool itself. A check that never starts is saved as not scored. `afinar import` of a skill already in this project stops and leaves the files alone. A decision-model key is not an agent login.

### Optional extras

| Install | Adds | Needed for |
| --- | --- | --- |
| `pip install 'afinar[ui]'` | FastAPI, uvicorn, python-multipart | `afinar ui` |
| `pip install 'afinar[docs]'` | pypdf, python-docx, openpyxl | PDF checks, document text for the decision model |
| `pip install 'afinar[mcp]'` | mcp | `afinar mcp` (stdio MCP tools; [MCP setup](https://github.com/vigneshm1995personal/afinar/blob/main/docs/mcp.md)) |
| `pip install 'afinar[all]'` | ui, docs, mcp | standard extras (no `demo`) |
| `pip install 'afinar[demo]'` | reportlab | opt-in demo PDF generation (`write_pdf` / regenerating missing demo fixtures) |

> **Advisory (`afinar[demo]`):** `afinar[demo]` is opt-in and excluded from the default install, `[docs]`, and `[all]`. `reportlab` transitively installs `pillow`, which currently has an unpatched upstream advisory (`CVE-2026-137940` in `PIL.ImageMath`, not called by Afinar AI). Install `[demo]` only if you need to synthesize new demo PDFs.

**MCP for agents:** install `[mcp]`, run `afinar mcp`, wire your editor — full tool reference and client snippets in [MCP setup](https://github.com/vigneshm1995personal/afinar/blob/main/docs/mcp.md) ([plugin install](https://github.com/vigneshm1995personal/afinar/blob/main/docs/plugin.md)).

When a feature needs an extra that is not installed, Afinar AI exits **2** with:

`Missing optional dependency for {feature}. Install with: pip install 'afinar[{extra}]'`

The same steps in the local UI:

```bash
pip install 'afinar[ui]'
afinar ui
```

Open http://127.0.0.1:8765. Click **Skills**. On Skill Repository, click **Examples**, then **Install**. The toast reads `Installed 7 examples (57 files).` Open `json-response`, click **Evaluate this skill**, then **Run**. The button reads `Run 3 cases`. Until you sign in or add a key, the line above it is `Next: sign in or add a key in Settings, then press Run.` Repeat for `json-response-sabotaged` to see the failing checks.

## Sign in an agent

A live check needs a signed-in agent. `afinar login --status` and `afinar deploy` use these labels:

- Editor agent is Cursor. Deploy installs into `~/.cursor/skills`.
- Code agent is Claude Code. Deploy installs into `~/.claude/skills`.
- Terminal agent is Codex. Deploy installs into `~/.codex/skills`.

Save one of these keys, or run `afinar login`:

```bash
printf '%s\n' "$CURSOR_API_KEY" | afinar keys set CURSOR_API_KEY
# or: printf '%s\n' "$ANTHROPIC_API_KEY" | afinar keys set ANTHROPIC_API_KEY
# or: printf '%s\n' "$CODEX_API_KEY" | afinar keys set CODEX_API_KEY
```

`afinar keys set` prompts, or reads the value from stdin. Do not put the key on the command line.

## Set up a decision model

A decision model scores each live check, and one is required. Each option below takes one key and only the fields listed. `afinar keys set` prompts, or reads the value from stdin. Do not put the key on the command line.

Afinar AI reads `.afinar/judge` in this project first, then `~/.afinar/judge` when the project has no model picked. Keys use the project vault first, then `AFINAR_*` (legacy `SKILLGATE_*`) / `--key-env`, with `~/.afinar/keys` filling gaps only. Writes go to the project by default; add `--global` on `afinar judge provider set` to save judge settings under `~/.afinar/judge` instead. See [Where settings are read from](https://github.com/vigneshm1995personal/afinar/blob/main/docs/judge.md#where-settings-are-read-from).

### OpenRouter

An OpenRouter key from <https://openrouter.ai/keys>. Afinar AI stores it as `JEV_API_KEY` because Jev is the OpenRouter decision model that scores the check.

Fields: base URL `https://openrouter.ai/api/v1`, model `typesafe/jev-1.14`, API key.

```bash
printf '%s\n' "$OPENROUTER_API_KEY" | afinar keys set JEV_API_KEY
afinar judge provider set jev --base-url https://openrouter.ai/api/v1 --model typesafe/jev-1.14
```

`afinar judge provider set jev` fills that URL and model when you leave the flags off.

UI: `afinar ui`, open Settings, choose OpenRouter, confirm Advanced shows that URL and model, paste the key, Save, then Test.

### OpenAI

An OpenAI key from <https://platform.openai.com/api-keys>. `afinar judge provider set openai` uses model `gpt-6-luna`.

Field: API key.

```bash
printf '%s\n' "$OPENAI_API_KEY" | afinar keys set OPENAI_API_KEY
afinar judge provider set openai
```

UI: `afinar ui`, open Settings, choose OpenAI, paste the key, Save, then Test.

### Cloudflare

A Cloudflare token from <https://dash.cloudflare.com/profile/api-tokens>. The account id is the id in the account URL. Replace `accountid` with that id. Letters and digits only.

Fields: account id, model (`clef` or `clef-flash`), token.

```bash
printf '%s\n' "$CLOUDFLARE_API_TOKEN" | afinar keys set CLOUDFLARE_API_TOKEN
afinar judge provider set clef --account-id accountid --model clef
```

UI: `afinar ui`, open Settings, choose Cloudflare, enter the account id, pick `clef` or `clef-flash`, paste the token, Save, then Test.

### Custom endpoint

A key for the URL you enter.

Fields: base URL, model, API key. There is no fixed model list. Replace `MODEL` with the model name.

```bash
printf '%s\n' "$CUSTOM_DECISION_API_KEY" | afinar keys set CUSTOM_DECISION_API_KEY
afinar judge provider set custom --base-url https://example.com/v1 --model MODEL
```

UI: `afinar ui`, open Settings, choose Custom endpoint, enter the base URL and model, paste the key, Save, then Test.

```bash
afinar judge test
```

`afinar judge provider test` runs the same check.

### Troubleshooting

- `This API key was rejected.` The key is wrong for this option, or it was revoked. Create a new key from the same page and run `afinar keys set` for that option again.
- `This key is for a different endpoint.` The URL is not a scoring URL. OpenRouter uses `https://openrouter.ai/api/v1`.
- `This account is out of credits.` Add credits on that account, then run `afinar judge test`.
- This looks like an OpenRouter key. Switch to OpenRouter with `afinar judge provider set jev`. Run that command, or press Switch.
- `OpenAI does not use a base URL. It only needs an API key.` Run `afinar judge provider set openai`.
- `Cloudflare scores only with clef or clef-flash. Choose OpenRouter for typesafe/jev-1.14.` That option does not score `typesafe/jev-1.14`. Use `--model clef` or `--model clef-flash`, or switch to OpenRouter.
- `OpenRouter scores only with typesafe/jev-1.14. Choose Cloudflare for clef or clef-flash.` Use `--model typesafe/jev-1.14`, or switch to Cloudflare and pick `clef` or `clef-flash`.
- This decision model needs an API key. Add it in Settings, or with `afinar keys set`. Save the key named above.
- `This decision model needs a base URL.` Pass `--base-url`. OpenRouter's is `https://openrouter.ai/api/v1`.
- This decision model needs an account id. Set it with `afinar judge provider set` and `--account-id`. Cloudflare needs that flag.
- `An account id uses letters and digits only.` A hyphen is not a missing account id.
- `That account id wasn't found.` The account id in the URL does not exist.
- `gpt-4o isn't a decision model.` A chat model on a custom endpoint is refused. Scoring errors do not include HTTP codes.
- `This decision model needs a model.` Pass `--model`, or pick one from the list.
- `Pick a decision model before running a live check.` Run one `afinar judge provider set` command above.
- `afinar judge provider show` prints the option id, its model, and its base URL. With none selected **in this project or in `~/.afinar/judge`**, it prints `Pick a decision model before running a live check.` and exits 2.
- A scoring outage is **not scored** in `--json` and history, not a red or fail, and still exits 2. `afinar judge test --verbose` (or `afinar check --verbose`) prints the sanitized upstream reason. The message never includes HTTP codes, keys, or a provider name. Unstarted or timed-out checks are saved as **not scored**.

## Features

- One pack on disk, checked with `afinar check`
- Exit 0 (pass), 1 (fail), or 2 (not ready)
- Live checks scored only by a decision model
- Custom scoring questions on top of the built-in questions
- `--expect-fail` for a pack that should fail
- Deploy copies skill files after a passing check
- Local UI with `afinar ui`
- Automated skill improvement with `afinar optimize` and MCP `optimize_skill`: proposes general `SKILL.md` body fixes from failing train cases, verifies before/after on train and held-out cases with leak checks, and emits `afinar delta` / `afinar filing-ready` artifacts ([optimize guide](https://github.com/vigneshm1995personal/afinar/blob/main/docs/optimize.md))
- Compare two versions of the same dataset
- Default **cached no-skill baseline** on every `afinar check` / `afinar run` pack (`--no-baseline` / `--refresh-baseline`; see [quickstart](https://github.com/vigneshm1995personal/afinar/blob/main/docs/quickstart.md#no-skill-baseline-default-on-afinar-check)). Legacy strict compares: `afinar check PACK --baseline`, `afinar delta`, MCP `baseline_compare` / `version_compare` (see [MCP setup](https://github.com/vigneshm1995personal/afinar/blob/main/docs/mcp.md))
- Dataset `contains` checks are **substring** matches (not whole-file exact); optional per-case `pass_rubric` is included in judge scoring text when set

## Usage

From the quickstart directory:

```bash
afinar examples list
afinar examples install json-response
afinar check skills/json-response --case flatten-orders
afinar check skills/json-response-sabotaged --expect-fail
afinar example pdf
afinar check skills/pdf
afinar ingest skills/pdf
afinar example pdf-sabotaged
afinar check skills/pdf-sabotaged --expect-fail
afinar deploy skills/pdf
afinar judge provider show
afinar judge add-question skills/pdf --ask "Did the answer follow the requested format?"
afinar compare versions skills/pdf --dry-run
afinar optimize skills/pdf --dry-run
afinar ui
```

`--expect-fail` exits 0 only when the live run is red. `afinar deploy` copies the skill files after this pack already has a passing check. It does not run check for you. Deploy stays blocked until an agent is available, even after a green check. The folder for each agent is listed under [Sign in an agent](#sign-in-an-agent). `afinar ui` serves the local UI at http://127.0.0.1:8765. `afinar mcp` serves tools over MCP ([docs](https://github.com/vigneshm1995personal/afinar/blob/main/docs/mcp.md)). A version compare takes two `--run` ids or two `--git` refs. `afinar example NAME` writes `skills/NAME`. `afinar judge add-question` needs a skill pack. `afinar case remove` keeps the original checks of the bundled examples.

Create a workspace and a skill:

```bash
afinar init
afinar new notes-helper
```

## Writing a dataset

A dataset is `evals/cases.yaml` plus small files in `evals/fixtures/` and expected files in `evals/goldens/`. The folder name, the `name` in `SKILL.md`, and `skill` in `cases.yaml` are the same string. Start with 3 to 6 pinned cases: one behavior, one edge, and one unrelated prompt (`should_trigger: false`). Keep the expected sentence out of the prompt. If the right answer is an escalation or refusal, put that in the golden: built-in checks grade against that expected outcome, so doing it is Fully completed. The examples do this: `json-response` flattens an API body, `readme-writer` turns a brief into a README, `log-summarizer` counts errors, `sql-writer` writes a query from a schema (and refuses a missing column), and `receipt-extractor` reads a fictional receipt. `json-response-sabotaged` uses the same JSON cases and fails them.

A red names the failing check and includes the judge's reason (`Got the job done? …`). When a blocking answer's confidence is below 0.5, the judge is re-asked up to 3 times and the majority wins. Blocking checks are **Got the job done?**, **Got it right?**, **Followed the rules?**, **Used the right evidence/actions?**, and **Delivered a good result?** (`How it ran` is warn-only). Individual votes are in `tasks[].judge.votes` (`afinar check --json` or `afinar history show RUN --json`). `--no-judge` still needs a signed-in agent. List run ids with `afinar history --pack skills/json-response`, then `afinar history show RUN --pack skills/json-response` reprints a saved named red offline. Details: [Bring your own judge](https://github.com/vigneshm1995personal/afinar/blob/main/docs/judge.md).

Check a dataset on disk, then run it:

```bash
afinar ingest skills/json-response
afinar case list skills/json-response
afinar check skills/json-response
```

In the UI, open the skill from Skill Repository and click **Evaluate this skill**, then **Run**.

The full guide, with a copy-paste pack and the mistakes that reject a dataset, is [Writing a dataset](https://github.com/vigneshm1995personal/afinar/blob/main/docs/writing-a-dataset.md). The same page is on the docs site: [Writing a dataset](https://www.afinar-ai.app/docs/writing-a-dataset).

## Docker

Clone this repo first (`compose.yaml` lives here), then:

```bash
git clone https://github.com/vigneshm1995personal/afinar.git
cd afinar
docker compose run --rm --no-TTY afinar
```

The image entrypoint is `afinar`. The default command is `check /pack`. With no pack mounted, that path is missing and the command exits 2.

## GitHub Action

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
          judge: jev
        env:
          AFINAR_JEV_API_KEY: ${{ secrets.AFINAR_JEV_API_KEY }}
```

`path` is a skill pack or a suite file. The default is `skills`. `version` is the `afinar` release to install (a 0.7.x pin installs `skillgate-ai`). Pin `version: "0.11.0"`. Leave `version` unset only if you accept whatever PyPI lists as latest. `judge` is the decision model id. `model`, `base-url`, and `account-id` are optional. `harness` is optional. `args` holds extra flags, such as `--no-judge` or `--expect-fail`. `--no-judge` skips scoring and still needs a signed-in agent.

Pass keys as `AFINAR_*` environment variables from the caller secrets (for example `AFINAR_JEV_API_KEY`). Legacy `SKILLGATE_*` names are still read; `AFINAR_*` wins when both are set. The action does not print those values. It does not switch to another decision model when `judge` is set.

Exit 0 passes, exit 1 fails, and exit 2 means the check cannot run. The job summary records that result.

**Repository moved:** this repo is now `vigneshm1995personal/afinar`. Change `uses: vigneshm1995personal/skillgate@v1` to `uses: vigneshm1995personal/afinar@v1` in your workflows; the old path still redirects for now.

## Renamed from Skill Gate

Skill Gate is now Afinar AI. Existing setups keep working:

- The command is `afinar`. `skillgate` and `skillgate-ai` still work and print a one-line notice until the sunset date in that notice.
- Releases up to 0.7.21 only ship `skillgate`; with those, run `skillgate` wherever these docs say `afinar`.
- Environment variables are `AFINAR_*`. `SKILLGATE_*` names are still read; `AFINAR_*` wins when both are set.
- Existing `.skillgate/` folders, `skillgate.yaml` and `~/.skillgate` are still read and written. New projects get `.afinar/`, `afinar.yaml` and `~/.afinar`.
- The MCP server key and the plugin id are now `afinar`. Rename `mcp__skillgate__*` tool permissions to `mcp__afinar__*` and re-add the plugin ([plugin install](https://github.com/vigneshm1995personal/afinar/blob/main/docs/plugin.md)).
- The PyPI package is now `afinar`: use `pip install afinar`. `pip install -U skillgate-ai` still works: from 0.8.0 it installs a compat package that depends on `afinar` and keeps the `skillgate` and `skillgate-ai` commands and the old import name until the sunset date.


## Documentation

[Documentation](https://www.afinar-ai.app/docs) · [Plugin install (skills + MCP)](https://github.com/vigneshm1995personal/afinar/blob/main/docs/plugin.md)

## Contributing

Issues and pull requests are welcome.

## License

Apache License 2.0. See [LICENSE](https://github.com/vigneshm1995personal/afinar/blob/main/LICENSE).
