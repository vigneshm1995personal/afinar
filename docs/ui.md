# Local UI (`afinar ui`)

Optional loopback UI next to the CLI. **No Afinar AI account.** The gate is still `afinar check` exiting 0 or 1.

From PyPI: `pip install 'skillgate-ai[ui]'`. Dev checkout: `pip install -e ".[dev]"` already includes the UI extra.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cd web && pnpm install && pnpm build && cd ..
afinar ui              # http://127.0.0.1:8765
afinar ui --root . --open
```

During UI development, leave the API running and use Vite’s proxy:

```bash
afinar ui              # API + built UI on 8765
# in another terminal:
pnpm --dir web dev        # http://127.0.0.1:5173  (proxies /api → 8765)
```

This is a **local process**, not hosted `serve`. Default bind is `127.0.0.1:8765` (not 8477). There is no login.

**Compare** (sidebar tab) has CLI equivalents: `afinar compare models` (arms via `--arm 'Label:codex'`, spend cap via `--max-spend-usd`), `afinar compare versions --run …`, `afinar compare list`, `afinar compare show`, and `afinar compare cancel` while a job is running.

The React app in `web/` is the only Afinar AI UI (`@skillgate/ui`). `afinar ui` serves that build. Home is the first screen. Paid screens (cloud sign-in, billing, shared history, hosted judge, sandboxes) are slots: off here, supplied by the hosted app. Import from `~/.cursor/skills`, `~/.codex/skills`, and `~/.claude/skills`, or use packs under `skills/`. Evaluate lists skills that already live in those folders (**Pick a skill**). Paste and zip are not on that screen; `afinar skill paste` and `afinar import` still do them. Checks is split into agent setup (Editor agent, Terminal agent, or Code agent, with sign-in status, then the model), test cases, built-in checks, your checks, and the judge. One **Run** sits at the bottom. Its label names the case count and the agent, for example “Run 4 cases on Code agent”. Nothing evaluates until you press it. Run is disabled until `afinar login` (Settings → Sign in). Open a check to read the prompt the judge uses (`afinar checks show`). On Checks, Judge lists decision models the engine accepts. Chat and reasoning models are not offered. A live check with none selected fails and asks you to pick one. Settings and Checks show only the fields that decision model uses. Test uses the same call as `afinar judge test`. Results use the same drawn mark, Result | Check | What happened, and the built-in checks.

**Deploy** copies a green-gated skill (skill files only, not `evals/`) into those same agent folders. Install stays disabled without an agent (`afinar login` or Settings → Sign in), even after a passing check. The decision-model key lives in this project’s `.afinar/keys`, or CI/Docker can set `AFINAR_*` (always read). A live check with no decision model fails and asks you to pick one. `afinar check` still exits 0, 1, or 2 with no account.

The result panel names who scored the run in plain words (`Scored by the judge` when a decision model scored the run, or `Checks scored this run.` when scoring is off). A historical other stamp says `Scored by your judge`. Checking → slide → drawn Passed / Needs review / Failed. A low-confidence verdict after majority voting is Needs review, not Failed, and does not unlock Deploy.

## Intentional red path

1. On the picker, open the muted **See a failing check** card (`skills/pdf-sabotaged`).
2. Press Run (needs `afinar login` or a key) → Failed, exit 1, description paste (PDF-shaped, not grocery/dinner).
3. Apply the paste on **this same pack**, then re-run → Passed, exit 0.

CI still uses `afinar check`; the UI calls the same `run_check` engine.

## Docker stays the CLI gate

The UI is **not** in the image default argv. Do not `EXPOSE` a port.

```bash
# UI (host Python)
afinar ui

# Gate (unchanged)
docker compose run --rm --no-TTY skillgate
PACK=./skills/pdf-sabotaged docker compose run --rm --no-TTY skillgate   # exit 1
```

Image `ENTRYPOINT` is `skillgate`; `CMD` is `check /pack`.

## UI / CLI parity

Everything the local UI can do has a CLI command. New API writes must update this table and `WRITE_ROUTE_CLI` in `cli_parity.py`.

| UI action | API | CLI |
| --- | --- | --- |
| Save a decision-model key | `PUT /api/settings/keys/{name}` | `afinar keys set` |
| Clear a judge key | `DELETE /api/settings/keys/{name}` | `afinar keys clear` |
| List keys | `GET /api/settings/keys` | `afinar keys list` |
| Save the scoring provider | `PUT /api/settings/judge` | `afinar judge provider set` |
| Test the judge | `POST /api/judge/ping` | `afinar judge test` |
| Show the judge | `GET /api/settings/judge` | `afinar judge provider show` |
| List example datasets | `GET /api/examples` | `afinar examples list` |
| Install example datasets | `POST /api/examples/install` | `afinar examples install` |
| Import from agent folders | `POST /api/skills/import` | `afinar import --only` |
| Paste SKILL.md or import a zip (CLI only; Evaluate does not show this) | `POST /api/skills/paste`, `POST /api/skills/upload` | `afinar skill paste` / `afinar new` |
| Edit SKILL.md or pack files | `POST /api/skills/pack-file`, `POST /api/skills/pack-upload`, `POST /api/skills/apply-fix`, `POST /api/evals/generate` | `afinar skill write` |
| List skills | `GET /api/skills` | `afinar list` |
| Add a check | `POST /api/evals/pin` | `afinar case add` |
| Import dataset (CSV / JSONL / YAML) | `POST /api/evals/import-dataset` | `afinar case import` |
| Edit a check | `POST /api/evals/pin` | `afinar case edit` |
| Remove a check | `POST /api/evals/pin` | `afinar case remove` |
| List checks | `GET /api/evals/dataset` | `afinar case list` |
| Show a check's judge prompt | `GET /api/checks/{check_id}` | `afinar checks show` |
| Preview a custom check's judge prompt | `POST /api/checks/preview` | `afinar checks show` |
| Use this skill’s sample files | `POST /api/evals/fixture-bind` | `afinar case bind` |
| Add a question for every test case | Checks editor → pin | `afinar judge add-question` (`--choices` for pick one) |
| Edit Fail vs warn | Checks editor → pin | `afinar judge set-question` |
| Remove an extra question | Checks editor → pin | `afinar judge remove-question` |
| Run | `POST /api/runs` | `afinar check` |
| Run one check / try-out | `POST /api/runs` (`checks`, `tryout`) | `afinar check --case` |
| Skip / stop a run | `POST /api/runs/{run_id}/skip`, `POST /api/runs/{run_id}/kill` | `afinar check` (Ctrl+C) |
| History | `GET /api/history` | `afinar history` |
| One run | `GET /api/runs/{run_id}` | `afinar history show` |
| Compare list | `GET /api/compare` | `afinar compare list` |
| Compare detail | `GET /api/compare/{compare_id}` | `afinar compare show` |
| Compare models | `POST /api/compare/models` | `afinar compare models` |
| Compare versions | `POST /api/compare/versions` | `afinar compare versions` |
| Cancel compare | `POST /api/compare/{compare_id}/cancel` | `afinar compare cancel` |
| Deploy | `POST /api/deploy` | `afinar deploy` |
| Sign in | `POST /api/login/{agent}` | `afinar login` (`cursor` / `codex` / `claude`) |
| Agent status | `GET /api/login/status` | `afinar login --status` |
