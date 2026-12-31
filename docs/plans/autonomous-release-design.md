# Autonomous Release Design for Afinar (`vigneshm1995personal/afinar`)

**Status:** Approved — Phase 1 in progress (Phases 2–4 planned)  
**Target:** End-to-end release detection, preparation, verification, and publication with **one human approval** (Vignesh merging one rolling Release PR) — zero manual version bumps, tagging, GitHub Releases, or post-release checks.  
**Contributors synthesized:** Gemini Neon (draft + synthesis), Claude Opus 5.5, and Grok 4.7 (independent proposals and adversarial critiques in fresh threads).

---

## 1. Current State & Gaps (Verified in Repo)

| Surface | Today | Concrete Gap |
| --- | --- | --- |
| **Repo & branches** | Public repo, squash-merge enabled, `allow_auto_merge: false` | **No branch protection or rulesets** on `main` or `v*` tags. |
| **Distributions** | `afinar` (root `pyproject.toml`, bundles React UI + examples) + `skillgate-ai` compat shim (`shim/skillgate-ai/pyproject.toml`, pins `afinar>=X.Y.Z,<1`; sunset after 2027-03) + GHCR image + floating `@v1` Action tag | **14 files touched per release PR** (`pyproject.toml`, `__init__.py`, shim `pyproject.toml` + `README.md`, 2 plugin JSONs, `uv.lock`, `release.yml`, `CHANGELOG.md`, `README.md`, `docs/quickstart.md`, `docs/judge.md`, and hardcoded literal version checks in `tests/test_docs.py` & `tests/test_dist_metadata.py`). |
| **PyPI publishing** | `.github/workflows/release.yml` via **OIDC Trusted Publishing** (`pypi` env, no API tokens): `gate` → `build` → `pypi-afinar` → `pypi-shim` + `ghcr` | `pypi` environment has **`protection_rules: []`**. No automated GitHub Release (`v0.10.0` is on PyPI, but GitHub Latest is still **`v0.9.1`**). Floating `v1` Action tag is stale at **`v0.8.1`**. |
| **Gates (`AGENTS.md`)** | `gate.yml` (ruff, mypy, import-linter, Py 3.11–3.13 unit/integration, web vitest, `pip-audit --strict --require-hashes`, `web-build`, `docker`, `codeql`) + mandatory Mac mini 3-harness live smoke (`cursor-agent`, `claude`, `codex`) | Live smoke is 100% manual (`docs/releasing.md`). No drift detection between `main` and PyPI (4 PRs merged post-`v0.10.0` with no release triggered). No post-release PyPI/GHCR check or website docs sync (`afinar-ai.app/docs` in private `skillgate-ai`). |

**Key blast-radius fact:** `action.yml` defaults `version` to `latest`, so **every PyPI publish immediately reaches all `@v1` users' CI** (with their agent keys). Conversely, `uv.lock` only governs the Docker image (`uv sync --locked`), not PyPI wheels (which declare version ranges).

---

## 2. Recommended Target Architecture (One-Click Release PR)

```text
PRs merge to main (with ## Unreleased bullet or skip-changelog)
  │
  ▼ [release-pr.yml on push to main]
Bot updates rolling PR on fixed branch `release/next` via `scripts/bump_release.py`
  │  ├─ GitHub CI runs `gate.yml` (lint, 3.11–3.13 tests, pip-audit, web-build, docker, codeql)
  │  └─ Mac mini `launchd` worker (dedicated macOS user) polls `release/next`,
  │     runs 3-harness live smoke (or reuses cached pass if src/shim/web/deps hash unchanged),
  │     posts `live-smoke/mac-mini` status + per-harness table on PR head SHA
  │
  ▼ [Cal webhook: ready_for_approval (CHANGELOG excerpt + smoke table + PR URL)]
ONE HUMAN APPROVAL: Vignesh squash-merges `release/next` into `main`
  │
  ▼ [release.yml triggered on push to main touching pyproject.toml — NO App key needed]
1. `tag` job verifies version bumped + `merge^{tree} == smoked_pr_head^{tree}` → tags `vX.Y.Z` via `GITHUB_TOKEN`
2. `gate` → `build` (includes clean-venv install of built wheels + shim) → `pypi-afinar` → `pypi-shim` + `ghcr`
3. `post-verify`: poll PyPI JSON → clean-venv `pip install --no-cache-dir` both dists + `docker pull` entrypoint
4. Create GitHub Release (Latest) from `CHANGELOG.md` → ping Cal (`done`)
5. Downstream (non-blocking):
   - Private `skillgate-ai` repo polls public PyPI/GitHub Releases APIs → opens website docs PR
   - Scheduled `v1` soak job moves `v1` only if `action.yml`/`scripts/skillgate_action.py` changed & 48h soak is clean
```

### 2.1 Triggers & Version/Changelog/Docs Automation
- **Why custom `scripts/bump_release.py` over `release-please` / Changesets:** Stock `release-please` cannot regenerate `uv.lock`, update 5 shim dependency pins, or preserve Afinar's hand-curated `## Unreleased` changelog style.
- **Shrink the bump surface first (14 → ~6 files):** Refactor `tests/test_docs.py` and `tests/test_dist_metadata.py` to read the canonical version from `pyproject.toml` dynamically (checking cross-file consistency instead of hardcoded `"0.10.0"`), and drop exact patch pins from docs prose where unpinned `pip install afinar` or `>=0.10` suffices. Keep `src/afinar/__init__.py:__version__` as a string synced by `bump_release.py` (avoids `PackageNotFoundError` in non-editable test setups).
- **Rolling Release PR (`release/next`):** Fixed branch name lets the version evolve (e.g., `0.10.1` → `0.11.0`) without churning PRs. Opened/updated automatically on push to `main` whenever `main` has releasable commits ahead of PyPI and `## Unreleased` is non-empty.
- **Version bump rule (honest to repo history):** Squash titles in this repo aren't strictly Conventional Commits (`CHOE-76: ...`). Add a gentle PR check requiring an `## Unreleased` bullet (or `skip-changelog` label) on code PRs. Default bump on `0.x` is **patch**; bump **minor** on a `release:minor` label or `feat:`/`feat!:` PR title (overridable via `release:patch` / `release:minor` label on the Release PR).
- **Release notes & website docs:** `bump_release.py` promotes `## Unreleased` → `## [X.Y.Z] - YYYY-MM-DD`; GitHub Release uses that section verbatim (no LLM hallucination). Website docs (`afinar-ai.app/docs` in private `skillgate-ai`) use **pull, not push**: a scheduled workflow in the private repo polls public PyPI + GitHub Releases APIs and opens a docs-update PR—requiring **zero cross-repo secrets** in the public repo.
- **Drift/consistency monitor:** Weekly scheduled workflow checks that PyPI `afinar`, PyPI `skillgate-ai`, latest `v0.*.*` tag, GitHub Latest release, and GHCR tag all agree (and alerts Cal if a ready Release PR sits unmerged > 48h).

### 2.2 Gates That Stay & Automated Mac Mini Live Smoke
- **Keep every existing gate:** Full `gate.yml` (including `pip-audit --strict --require-hashes`, `web-build`, `docker`, `codeql`) and the Mac mini 3-harness live smoke (`cursor-agent`, `claude`, `codex`) on the **exact release tree**.
- **Never attach a GitHub self-hosted runner to this public repo:** Fork PRs / workflow tampering on a public repo risk RCE on the Mac mini holding live agent logins and personal files.
- **Recommended smoke worker — `launchd` pull agent under a dedicated macOS user:**
  - Runs as a separate macOS account (e.g., `afinar-smoke`) holding *only* the keyed workspace and the three agent CLI logins—isolating Vignesh's personal files and other repos (`~/oss/blog-series`, `~/Developer/kwizzy-ai`, `~/skillgate-proof`).
  - Independent of T3 Code being open (`launchd` every 10 min, optionally nudged by webhook; global lockfile prevents collisions with other Mac mini workloads).
  - Polls the open `release/next` PR; runs only when `gate.yml` is green and the PR head author is the release workflow/Vignesh. Checks out the PR head in a fresh temp worktree and retries each harness **once** on transient LLM flake.
  - **Cost/churn control:** Caches passing results by a content hash of `src/`, `shim/`, `web/`, and `pyproject.toml` dependency blocks—so docs-only or version-bump rebases reuse the green smoke instead of re-burning paid 3-harness runs on every `main` merge.
  - Posts commit status `live-smoke/mac-mini` + per-harness pass/fail table via a single-repo GitHub App token (`statuses:write`, `pull_requests:write`). If the Mac mini is offline/stale > 6h, alerts Cal (`smoke_stale`).
- **Closing the squash-merge SHA gap:** Squash-merging creates a new commit SHA on `main`. `release.yml`'s `tag` job verifies `git rev-parse HEAD^{tree}` equals the tree of the `release/next` head commit that holds a green `live-smoke/mac-mini` status, then tags `vX.Y.Z` with `GITHUB_TOKEN` and runs `gate → build → publish` **in the same workflow run** (sidestepping `GITHUB_TOKEN`'s non-recursion limit without storing a GitHub App private key in the public repo).

### 2.3 Post-Release Verification, TestPyPI, `v1` Tag, and Rollback
- **No standing TestPyPI gate:** TestPyPI is flaky, immutable, and name-squatted. Instead, add a **pre-publish clean-venv wheel install check** inside `release.yml`'s `build` job (`--find-links dist/`, installing `afinar[mcp,ui]` and `skillgate-ai`), keeping TestPyPI only for one-off `release.yml` changes.
- **Automated post-release verification:** Poll `https://pypi.org/pypi/{afinar,skillgate-ai}/json` until `X.Y.Z` appears (handling PyPI CDN lag) → install both into clean venvs with `pip install --no-cache-dir` → verify `afinar version`, `skillgate version`, `-W error::DeprecationWarning -c "import afinar"`, `afinar mcp --help`, and `docker pull ghcr.io/.../afinar:vX.Y.Z` entrypoint → create GitHub Release (Latest) → ping Cal (`done`).
- **Floating `v1` Action tag:** Catch up `v1` once from `v0.8.1`, then move `v1` via a scheduled **48h soak** job *only* when `action.yml` or `scripts/skillgate_action.py` changed since `v1` (checking no PyPI yank, no open `regression` issue, and a throwaway `uses: ./` check passes).
- **Rollback / yank:** PyPI OIDC cannot yank programmatically and never allows re-uploading a version. On post-verify failure, `release.yml` skips creating Latest GitHub Release and moving `v1`, pings Cal `blocked` with direct PyPI yank URLs for both `afinar` and `skillgate-ai`, and exposes a `workflow_dispatch` rollback helper that repoints GHCR `:latest` to the prior tag and opens a fix-forward patch PR.

### 2.4 Cal Notifications & Stance on Zero-Approval Releases
- **Cal (`GROK_BOT_WEBHOOK_URL_AFINAR`) is notify-only** (never approves or tags): pings on `ready_for_approval` (changelog + smoke table + PR URL), `smoke_failed`/`smoke_stale`, `done` (PyPI + GHCR + GitHub Release links), `blocked` (post-verify failure + yank links), and weekly drift mismatch.
- **Stance on zero-approval PyPI releases: NO.** Because `@v1` installs `latest` by default and PyPI wheels are immutable, every publish is a live supply-chain update into users' CI. Better yet, the truly low-risk changes don't need PyPI at all:
  - **Docs-only changes** live on `main` and `afinar-ai.app/docs` without a PyPI bump.
  - **`uv.lock`-only CVE fixes** trigger an **automatic, zero-approval GHCR image rebuild** (no version bump, no PyPI publish).

---

## 3. Where the Frontier Models Disagreed

| Topic | Gemini Neon (Initial Draft) | Claude Opus 5.5 | Grok 4.7 | Synthesized Decision |
| --- | --- | --- | --- | --- |
| **Tagging after PR merge** | GitHub App secret pushes `vX.Y.Z` to trigger `release.yml` | Trigger `release.yml` on `main` push (`pyproject.toml`), tag via `GITHUB_TOKEN`, publish in same run | GitHub App secret pushes tag (no env approval rights) | **Adopt Opus 5.5:** in-run tagging via `GITHUB_TOKEN` eliminates an App private key secret in the public repo. |
| **Bump trigger signal** | Conventional Commit PR titles + daily PyPI drift check | Conventional Commit PR titles + weekly cross-surface check | Default patch when `## Unreleased` non-empty; `release:minor` label only (squash history is messy) | **Hybrid:** `## Unreleased` required + default patch; `release:minor` label *or* `feat:` triggers minor; weekly cross-surface check. |
| **Smoke target & runner** | T3 scheduled job on PR's `main` base commit + diff allowlist | `launchd` under dedicated macOS user on PR head + `src/`/deps cache key + 1x flake retry | `launchd` pull worker on PR head + merge tree-equality check | **Adopt Opus 5.5 + Grok 4.7:** `launchd` + dedicated macOS user + PR-head smoke + content-hash cache + merge tree-equality check. |
| **Website docs sync** | `repository_dispatch` push from public → private repo | Pull-based polling workflow in private `skillgate-ai` repo | Non-blocking sync PR after PyPI verify | **Adopt Opus 5.5:** pull from private repo = zero cross-repo secrets in public repo. |
| **Zero-approval patches** | Optional Phase 3 opt-in for narrow non-runtime patches | Hard NO on PyPI (because `@v1` = `latest`); auto GHCR rebuild for `uv.lock` CVEs | Hard NO (immutable wheels + `0.8.1` "docs only" still shipped bundles) | **Adopt Opus 5.5 + Grok 4.7:** 1 click for all PyPI releases; zero-approval GHCR-only rebuilds for lockfile CVEs. |
| **Floating `v1` tag** | Move immediately after post-verify if action files clean | 48h soak + only when wrapper changed + throwaway run | Move after verify under same approval unless breaking | **Adopt Opus 5.5:** 48h soak + only when `action.yml`/`skillgate_action.py` changed. |
| **`__version__` source** | `importlib.metadata` or synced literal | `importlib.metadata` | Keep literal string synced by `bump_release.py` | **Adopt Grok 4.7:** synced literal avoids non-editable import edge cases with zero manual effort. |

---

## 4. Security Hardening & Phased Rollout

**Security invariants:** (1) GitHub Rulesets on `main` (require PR, `all-gates`, `web-build`, `docker`, `live-smoke/mac-mini`, up-to-date branch, no bypass for smoke) and `v*` tags (admin + Actions only); (2) `pypi` environment deployment policy locked to `main` + `v0.*.*` tags, **no** required reviewers (keeps single click); (3) zero PyPI tokens (OIDC only), zero cross-repo tokens in public repo, zero self-hosted runners on public repo; (4) dedicated macOS user for live smoke; (5) SHA-pinned GitHub Actions throughout.

| Phase | Effort | Scope (safe ordering — never auto-tag before smoke is enforced) |
| --- | --- | --- |
| **Phase 1: Harden & close gaps** | **S** (1–2d) | Dynamic version tests (`test_docs.py`, `test_dist_metadata.py`), `scripts/bump_release.py`, `main` + `v*` rulesets, `pypi` env policy, pre-publish wheel install check in `build`, post-release PyPI (`--no-cache-dir` + JSON poll) & GHCR verify + auto GitHub Release + Cal webhook pings in `release.yml`. *(Smoke & tag stay manual.)* |
| **Phase 2: Rolling Release PR** | **M** (2–3d) | `release/next` rolling PR workflow, `Unreleased` PR lint check, weekly cross-surface consistency check, plus tiny `scripts/record_smoke.py` helper so manual smoke posts `live-smoke/mac-mini` status. *(Tag stays manual until Phase 3.)* |
| **Phase 3: Autonomous smoke + 1-click release** | **M–L** (3–5d) | Dedicated macOS user `launchd` worker (lockfile, content-hash cache, 1x flake retry, 6h stale alert, narrow `statuses:write` App), enforce `live-smoke/mac-mini` required check, enable in-run `tag` + publish in `release.yml` with `merge^{tree} == smoked_head^{tree}`. **Unlocks 1-click releases.** |
| **Phase 4: Downstream & recovery** | **S** (1–2d) | Pull-based website docs sync in private `skillgate-ai`, 48h-soak `v1` Action tag workflow, zero-approval GHCR-only rebuild for `uv.lock` CVEs, and `workflow_dispatch` rollback helper (repoint `:latest` + fix-forward PR). |

> **Implementation note:** The initial Phase 1 PR delivers dynamic version tests, `scripts/bump_release.py`, the rolling `release/next` PR workflow (`.github/workflows/release-pr.yml` + `scripts/release_plan.py`), and the weekly cross-surface consistency check (`.github/workflows/version-consistency.yml` + `scripts/check_version_consistency.py`), while leaving `.github/workflows/release.yml` and the manual 3-harness live smoke unchanged. Rulesets, `pypi` environment policy, `release.yml` verification enhancements, and the Mac mini smoke worker follow in subsequent phases.
