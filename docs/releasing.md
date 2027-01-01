# Releasing afinar

The owner runs this. Agents only edit this file; they never tag, publish or push images.

> **Phase 1 release preparation:** `.github/workflows/release-pr.yml` maintains a rolling `release/next` PR using `scripts/bump_release.py` whenever `CHANGELOG.md` `## Unreleased` is non-empty and ahead of PyPI (`patch` by default; `minor` on `feat:` commits or `release:minor` label). You can also preview or run a bump locally with `python3 scripts/bump_release.py --bump patch --dry-run`. Notes: (1) enable **Settings → Actions → General → Allow GitHub Actions to create and approve pull requests**; (2) `release/next` is force-pushed from `main`, so do not add manual commits to it; (3) because `release-pr.yml` uses `GITHUB_TOKEN`, close/reopen the PR or push an empty commit to trigger `gate.yml` before merging. In Phase 1, the 3-harness live smoke and tagging `vX.Y.Z` stay manual; see [docs/plans/autonomous-release-design.md](plans/autonomous-release-design.md).

One `v0.*.*` tag runs `.github/workflows/release.yml`: `gate` → `build` → `pypi-afinar` → `pypi-shim` and `ghcr` → `github-release`. `pypi-shim` and `ghcr` need `pypi-afinar`, so a failed `afinar` publish never ships a `skillgate-ai` package that points at a missing `afinar`.

`github-release` runs `scripts/github_release.py`: it creates the GitHub Release from that version's `CHANGELOG.md` section then marks the newest `v0.x.y` release as Latest, whichever tag it ran for. So any run repairs a wrong Latest. Never leave Latest to GitHub's automatic choice: it goes by date and version, so `v1.0.0` (the GitHub Action, marked as a pre-release so that it cannot be Latest) would win. To add a missing release by hand: `python3 scripts/github_release.py --tag v0.X.Y --repo vigneshm1995personal/afinar`.

## 0. Sign-ins (once)

| Gate | What | Needed for |
| --- | --- | --- |
| G1 | GitHub org `afinar-ai` exists | repo transfer and `ghcr.io/afinar-ai/afinar` (section 5). Not needed for 0.8.0. |
| G2 | PyPI: logged in to the account that owns `skillgate-ai`; pending publisher for `afinar` registered | every publish |
| G3 | npm org and names | nothing in this repo: `web/package.json` is private and no workflow publishes to npm |

G2, pending publisher: pypi.org → Your account → Publishing → Add a new pending publisher → GitHub. PyPI Project Name `afinar`, Owner `vigneshm1995personal`, Repository name `afinar`, Workflow name `release.yml`, Environment name `pypi`. Then open https://pypi.org/manage/project/skillgate-ai/settings/publishing/ and confirm a publisher with the same Owner, Repository, Workflow and Environment exists there too. (0.8.0 was published while the repo was still named `skillgate`; see section 6.)

A pending publisher does not reserve the name. Tag soon after registering it.

## 0.5 Live smoke gate (every release)

In Phase 2, the Mac mini `launchd` pull worker (`scripts/live_smoke_worker.py`) automatically runs the 3-harness live smoke for the `release/next` PR head (and PRs labeled `live-smoke`) under the dedicated `afinar-smoke` macOS user and posts the `live-smoke/mac-mini` commit status. See [docs/live-smoke-worker.md](live-smoke-worker.md) for dedicated-user setup, least-privilege token configuration, and GitHub Ruleset settings.

To run the live smoke manually on the Mac Mini:

```bash
AFINAR_LIVE_SMOKE=1 AFINAR_LIVE_SMOKE_ROOT=/path/to/keyed-workspace \
  pytest -q -m integration tests/integration/test_live_smoke.py
```

All of `test_live_harness_end_to_end[cursor-agent]`, `[claude]` and `[codex]` must pass. Each one runs `check`, `delta`, `filing-ready`, `traces export` and a `traces import --dry-run`. The version bump goes in its own release PR after this passes; feature PRs never change `version`.

## 1. Pre-flight (on the PR 4 merge commit)

```bash
git switch main && git pull --ff-only
git log -1 --oneline                      # the PR 4 merge commit
uv lock --check
grep -n '^version = ' pyproject.toml shim/skillgate-ai/pyproject.toml   # both 0.8.0
curl -s -o /dev/null -w '%{http_code}\n' https://pypi.org/pypi/afinar/json   # 404 before the first publish
gh run list --workflow gate.yml --branch main --limit 1                 # green
```

## 2. Tag and publish

```bash
git tag -a v0.8.0 -m "afinar 0.8.0" <merge-sha>
git push origin v0.8.0
gh run watch "$(gh run list --workflow release.yml --limit 1 --json databaseId -q '.[0].databaseId')"
```

Expected order: `pypi-afinar` succeeds (creates the `afinar` project), then `pypi-shim` (uploads `skillgate-ai` 0.8.0) and `ghcr` (`ghcr.io/vigneshm1995personal/afinar:<tag>` and `:latest`; v0.8.0 and older were pushed to `ghcr.io/vigneshm1995personal/skillgate` before the rename). Last, `github-release` creates the GitHub Release.

A tag pushed before G2 fails at `pypi-afinar` with `invalid-publisher`; nothing is published. Register the publisher, then re-run: Actions → release → Run workflow, tag `v0.8.0`. `skip-existing` makes re-runs safe.

## 3. Verify on clean machines

```bash
python3 -m venv /tmp/af && /tmp/af/bin/pip install "afinar==0.8.0" && /tmp/af/bin/afinar version
uv tool install "afinar[mcp]==0.8.0" && afinar version && afinar mcp --help >/dev/null

python3 -m venv /tmp/sg && /tmp/sg/bin/pip install "skillgate-ai==0.7.21"
/tmp/sg/bin/pip install -U "skillgate-ai[mcp]"
/tmp/sg/bin/pip show skillgate-ai afinar | grep -E '^(Name|Version)'   # both 0.8.0
/tmp/sg/bin/skillgate version             # prints 0.8.0, one notice line on stderr
/tmp/sg/bin/afinar version                # 0.8.0, no notice
/tmp/sg/bin/skillgate mcp --help 2>&1 >/dev/null | grep -c Deprecated   # 0
/tmp/sg/bin/python -W error::DeprecationWarning -c "import afinar"

docker pull ghcr.io/vigneshm1995personal/afinar:vX.Y.Z   # the tag you just released (v0.8.0 is only under .../skillgate)
docker inspect ghcr.io/vigneshm1995personal/afinar:vX.Y.Z --format '{{json .Config.Entrypoint}}'   # ["afinar"]

afinar example pdf --dest /tmp/pdf-smoke
afinar check /tmp/pdf-smoke               # needs a key; exit 0 or 1
afinar traces export /tmp/pdf-smoke --out /tmp/pdf-traces.jsonl
test -s /tmp/pdf-traces.jsonl
```

## 4. If something fails

- `pypi-afinar` failed: nothing was published. Fix, then re-run the workflow for the same tag.
- `pypi-shim` failed after `afinar` published: `afinar` alone is fine; old users stay on `skillgate-ai` 0.7.21. Re-run the workflow (afinar is skipped as existing).
- A bad release: yank it on PyPI (Manage → Releases → Options → Yank). PyPI never lets you re-upload the same version, so fix forward with 0.8.1. Yank the `skillgate-ai` release of the same version too if it depends on the bad one.
- `github-release` failed: the packages are already published. Re-run that job, or run the script by hand. For a tag older than this job, start the workflow from `main`: the old tag's own `release.yml` does not have it.
- A bad image: push a fixed tag; re-point `:latest` with a new release.

## 5. After the repo transfer (Phase 6, needs G1)

- On PyPI, add a second trusted publisher to BOTH `afinar` and `skillgate-ai`: Owner `afinar-ai`, Repository `afinar`, Workflow `release.yml`, Environment `pypi`. Keep the old one until a release from the new repo succeeds.
- Re-create the `pypi` environment in the transferred repo if it did not move.
- `release.yml` needs no edit: its repo guard already accepts `afinar-ai/afinar`, and the image becomes `ghcr.io/afinar-ai/afinar`.
- The old image path stops receiving releases; decide on a final notice tag there (Phase 6).

## 6. In-place rename (vigneshm1995personal/skillgate → vigneshm1995personal/afinar, done)

- GitHub renamed the repo in place and redirects old URLs, including `uses: vigneshm1995personal/skillgate@v1`.
- PyPI: `afinar` and `skillgate-ai` both have a trusted publisher for Owner `vigneshm1995personal`, Repository `afinar`, Workflow `release.yml`, Environment `pypi`.
- `release.yml` accepts `vigneshm1995personal/afinar`, `vigneshm1995personal/skillgate` and `afinar-ai/afinar`.
- GHCR: releases from the renamed repo push `ghcr.io/vigneshm1995personal/afinar` (a new package). Images up to v0.8.0 stay in the `skillgate` package at `ghcr.io/vigneshm1995personal/skillgate`.

## 7. Patch release (0.8.1 and later)

Same workflow as sections 1-3, with the new version. Example for 0.8.1:

```bash
git switch main && git pull --ff-only
git log -1 --oneline                      # the merge commit of the release PR
uv lock --check
grep -n '^version = ' pyproject.toml shim/skillgate-ai/pyproject.toml   # both 0.8.1
gh run list --workflow gate.yml --branch main --limit 1                 # green

git tag -a v0.8.1 -m "afinar 0.8.1" <merge-sha>
git push origin v0.8.1
gh run watch "$(gh run list --workflow release.yml --limit 1 --json databaseId -q '.[0].databaseId')"
```

Expected: `pypi-afinar` → `pypi-shim` and `ghcr` → `github-release`. Then verify on clean machines as in section 3 with `0.8.1` (`afinar version` prints 0.8.1; `pip install -U skillgate-ai` gives `skillgate-ai` 0.8.1 and `afinar` 0.8.1). Check that the GHCR package `ghcr.io/vigneshm1995personal/afinar` exists, is public and is linked to this repo. After a release from `vigneshm1995personal/afinar` has published both dists, remove any PyPI trusted publisher that still names Repository `skillgate` on `afinar` and `skillgate-ai`.

### Move the floating Action tag `v1` (owner only, needs explicit confirmation)

`v1` never publishes to PyPI (release.yml only runs for `v0.*.*`). It must point at the released commit so `uses: vigneshm1995personal/afinar@v1` runs the current action:

```bash
git fetch origin --tags
git tag -fa v1 -m "Action v1 -> 0.8.1" v0.8.1^{}
git push --force origin refs/tags/v1
git ls-remote origin 'refs/tags/v1^{}' 'refs/tags/v0.8.1^{}'   # both lines show the same commit sha
git show v1:action.yml | head -1                                 # name: Afinar AI
```

Leave `v1.0.0` where it is. Then run a throwaway workflow in another repo with `uses: vigneshm1995personal/afinar@v1` and no key: the log says `Installing afinar==…`, the summary heading is `Afinar AI`, and the job ends with exit 2 (cannot run).
