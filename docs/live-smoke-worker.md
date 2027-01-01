# Mac Mini Live Smoke Worker (Phase 2)

Pull-based `launchd` worker that automatically runs the 3-harness live smoke (`cursor-agent`, `claude`, `codex`) on the Mac mini for `release/next` (and optionally PRs labeled `live-smoke`) and posts the `live-smoke/mac-mini` GitHub commit status—without attaching a self-hosted GitHub Actions runner to this public repository.

Design context: [docs/plans/autonomous-release-design.md](plans/autonomous-release-design.md).

## Why pull-based + dedicated macOS user?

- **No self-hosted GitHub runner on a public repo:** Fork PRs or workflow edits cannot trigger arbitrary code execution on the Mac mini.
- **Dedicated macOS user (`afinar-smoke`):** Hidden, standard (non-admin) macOS account isolated from personal files and other local repositories. Note: checked-out PR code and build backends execute as `afinar-smoke`, so isolation protects your personal home/repos, while the real code-execution trust boundary is same-repo + allowed authors below.
- **Strict trust boundary:** The worker only checks out commits from same-repo PRs (`head.repo.full_name == vigneshm1995personal/afinar`) targeting `main`, authored by `github-actions[bot]` or `vigneshm1995personal`, after the latest GitHub Actions `all-gates` check passes (falling back to `main`'s `all-gates` check for bot-authored `release/next` PRs where `GITHUB_TOKEN` does not trigger workflows).
- **Cost & concurrency control:**
  - Global non-blocking `flock` lockfile (`worker.lock`) prevents overlapping runs.
  - Content-hash cache over `src/`, `shim/`, `web/`, `skills/`, `tests/{conftest.py,integration/{test_live_smoke.py,_live.py,_support.py}}`, and normalized `pyproject.toml` dependency/entrypoint/pytest blocks (excluding docs, `CHANGELOG.md`, and version-only bumps) so docs-only or version-only rebases reuse green smoke results (7-day TTL by default; note `uv pip install -e ".[dev]"` resolves unpinned ranges, bounded by the 7-day TTL).
  - One automatic retry per harness (`--max-retries 1`) absorbs transient LLM/API flakes.
  - Public PR failure snippets are scrubbed for API keys, tokens, and local paths before posting.

## 1. Create the dedicated user and install the LaunchDaemon

Run the idempotent setup script once with `sudo` on the Mac mini:

```bash
sudo bash ops/mac-mini/setup_smoke_user.sh
```

This creates:
- Dedicated standard user `afinar-smoke` (`/Users/afinar-smoke`, mode `0700`, `IsHidden=1`, `Password="*"`)
- `/Users/afinar-smoke/bin/live_smoke_worker.py` *(copied from the repo; re-run `sudo bash ops/mac-mini/setup_smoke_user.sh` after updating the worker script)*
- `/Users/afinar-smoke/.config/afinar-live-smoke` (`0700`)
- `/Users/afinar-smoke/.local/state/afinar-live-smoke` (`0700`, holds `worker.lock`, `cache.json`, `repo.git`, and per-run `work/`). Keep `--state-dir` out of `/tmp` and `$TMPDIR`: macOS deletes files there that were not accessed for 3 days (daily at 03:35), and `uv` installs packages with their old cached access times, so a purge can remove parts of the venv mid-run.
- `/Users/afinar-smoke/keyed-workspace` (`0700`, `AFINAR_LIVE_SMOKE_ROOT`)
- `/Users/afinar-smoke/logs` (`0750`)
- `/Library/LaunchDaemons/com.afinar.live-smoke.plist` (polls every 600s, `Nice=10`, `LowPriorityIO=true`)

## 2. Sign in agent CLIs & configure keys (as `afinar-smoke`)

```bash
sudo -u afinar-smoke -H /bin/zsh -l
```

Inside that isolated shell:

1. Install `uv` (with Python 3.12), `afinar` (`uv tool install afinar`), and the three agent CLIs (`cursor-agent`, `claude`, `codex`) under `/Users/afinar-smoke/.local/bin`, then sign into each:
   ```bash
   cursor-agent login
   claude login
   codex login
   ```
   > **Note on headless LaunchDaemon & Keychain:** A `LaunchDaemon` running as `UserName: afinar-smoke` does not have an unlocked macOS login keychain. Use the `0600` token file below for the GitHub token, and if any agent CLI relies on the login keychain instead of file-based auth, configure API keys in `/Users/afinar-smoke/keyed-workspace` (`afinar keys set`) or run as a logged-in `LaunchAgent`.
2. Configure the keyed workspace:
   ```bash
   cd /Users/afinar-smoke/keyed-workspace
   afinar keys set
   afinar judge provider set
   ```

## 3. Create and store the least-privilege GitHub token

Create a **Fine-grained personal access token** (or single-repo GitHub App installation token) scoped to:
- **Repository access:** Only select repositories → `vigneshm1995personal/afinar`
- **Repository permissions:**
  - **Commit statuses:** `Read and write` *(required)*
  - **Pull requests:** `Read and write` *(optional — enables updating the per-harness pass/fail table comment on the PR; if omitted, the worker gracefully posts the commit status only)*
  - **Metadata:** `Read-only` *(auto-selected)*
  - All other permissions: `No access`

Store the token in **either** a `0600` file (the worker refuses to read files with group/other permissions) **or** `afinar-smoke`'s macOS Keychain:

```bash
# Option A: 0600 file (recommended for headless LaunchDaemon)
umask 077 && cat > /Users/afinar-smoke/.config/afinar-live-smoke/github_token <<'TOKEN'
github_pat_...
TOKEN
chmod 600 /Users/afinar-smoke/.config/afinar-live-smoke/github_token

# Option B: afinar-smoke macOS Keychain
security add-generic-password \
  -a afinar-smoke \
  -s afinar-live-smoke-github-token \
  -w 'github_pat_...'
```

Never commit the token to git or echo it in shell history/logs.

## 4. Verify & start the LaunchDaemon

Dry-run once as `afinar-smoke`:

```bash
sudo -u afinar-smoke -H /opt/homebrew/bin/python3 /Users/afinar-smoke/bin/live_smoke_worker.py \
  --keyed-root /Users/afinar-smoke/keyed-workspace \
  --dry-run
```

Enable and trigger the LaunchDaemon:

```bash
sudo launchctl bootstrap system /Library/LaunchDaemons/com.afinar.live-smoke.plist
sudo launchctl kickstart -k system/com.afinar.live-smoke
```

Inspect logs or disable:

```bash
tail -f /Users/afinar-smoke/logs/live-smoke.out.log /Users/afinar-smoke/logs/live-smoke.err.log
sudo launchctl bootout system /Library/LaunchDaemons/com.afinar.live-smoke.plist
```

### One-off run against a specific SHA

```bash
python3 scripts/live_smoke_worker.py \
  --sha <COMMIT_SHA> \
  --keyed-root /Users/afinar-smoke/keyed-workspace \
  --no-require-check
```

### Environment self-check

Before each harness attempt the worker confirms that every file it installed for the run still exists, that the venv can start `pytest`, and that `afinar` imports. If not, it rebuilds the checkout and venv once and carries on. If files vanish while an attempt is running, that attempt is redone on a rebuilt environment and does not use up a retry.

It also runs `--version` on each agent CLI first and lists the versions in the PR comment. When the environment cannot be repaired, the status is `error` with `ERROR: environment not ready: …`, never `failure`, because nothing was learned about the PR. Fix the cause, then run the SHA again with `--force`.

### codex file helper freeze (openai/codex#53537)

On macOS, codex sometimes hangs for good while writing a file. It starts a sandboxed helper (`codex --codex-run-as-fs-helper`) and waits for it with no timeout.

**Cause.** codex's sandbox denies two system lookups that the helper makes while starting (`com.apple.system.notification_center` and `com.apple.logd`). macOS can leave the process suspended after such a denial: its Mach suspend count is 1. `SIGCONT` resumes it, but in every real run examined the helper was suspended a second time and needed a second signal. It comes in phases. In real codex runs on 2027-01-01, all 10 froze in one stretch and 5 of 10 in a later one. Started on their own, without codex, helpers froze far less often: 5 of 4,000 with codex's sandbox profile, and 0 of 4,000 with those two lookups allowed. Which macOS component suspends the process is not known. The lasting fix belongs in codex: allow the two lookups, and put a timeout on the wait.

- **No codex release fixes this as of 0.180.0.** Seen here on 0.154.0, 0.179.0 and 0.180.0, so pinning a version does not help. The smoke was last run on 0.180.0 (`TESTED_CODEX_VERSION`), and the PR comment notes when the installed version differs.
- **Afinar wakes the helper.** When a helper has received its request and then used no CPU for 15 seconds, `afinar` sends it `SIGCONT` every 5 seconds until it finishes, and the run carries on unchanged. A rescue costs about 20 seconds.
- **If that does not help**, and the helper has done no real work for 45 seconds, `afinar` kills the codex process tree, restores the workspace and retries once. If the retry freezes too, the check exits 2 (cannot run).

Each fault appears under `infra_events` on the task in `--json` (`"action": "resumed"` or `"voided"`) and as an `infra:` line in the text report. It never counts as a skill failure, and its time is left out of wall-time comparisons. codex does not report token use for a voided attempt, so its cost is missing from the totals. There is no retry, and the check exits 2, if a process of a frozen run may still be alive or if the agent replaced the workspace folder itself.

To free a hung codex outside Afinar, run `pkill -CONT -f codex-run-as-fs-helper`, and again a few seconds later if it is still stuck. This signals every such helper you own, which does nothing to healthy ones.

## 5. Making `live-smoke/mac-mini` a required check (GitHub Rulesets)

Do not enable this until the worker has posted at least one `live-smoke/mac-mini` status on the repo so GitHub recognizes the status context.

Recommended GitHub Repository Ruleset (**Settings → Rules → Rulesets → New branch ruleset**):

- **Ruleset name:** `Protect main & release gate`
- **Enforcement status:** `Active`
- **Target branches:** Include default branch (`main`)
- **Rules:**
  1. **Require a pull request before merging** (squash-merge only).
  2. **Require status checks to pass** (and **Require branches to be up to date before merging**):
     - `all-gates`
     - `web-build`
     - `docker`
     - `live-smoke/mac-mini` *(for `release/next` enforcement; if you want regular feature PRs to merge without waiting on the Mac mini while still requiring live smoke on release PRs, create a second ruleset or enforce `live-smoke/mac-mini` on `release/next` PRs and in Phase 3's `release.yml` tree-equality gate before tagging)*

> **Tip for non-release PRs:** Because regular feature PRs don't always touch harness/sandbox code, you can either (a) add `live-smoke` label to PRs that touch `src/afinar/harness/`, `src/afinar/sandbox.py`, `src/afinar/workspace_guard*.py`, or `src/afinar/cli/`, or (b) keep `live-smoke/mac-mini` required specifically before merging `release/next` (and verified by `release.yml` in Phase 3).
