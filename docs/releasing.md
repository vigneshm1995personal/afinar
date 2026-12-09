# Releasing afinar

The owner runs this. Agents only edit this file; they never tag, publish or push images.

One `v0.*.*` tag runs `.github/workflows/release.yml`: `gate` → `build` → `pypi-afinar` → `pypi-shim` and `ghcr`. `pypi-shim` and `ghcr` need `pypi-afinar`, so a failed `afinar` publish never ships a `skillgate-ai` package that points at a missing `afinar`.

## 0. Sign-ins (once)

| Gate | What | Needed for |
| --- | --- | --- |
| G1 | GitHub org `afinar-ai` exists | repo transfer and `ghcr.io/afinar-ai/afinar` (section 5). Not needed for 0.8.0. |
| G2 | PyPI: logged in to the account that owns `skillgate-ai`; pending publisher for `afinar` registered | every publish |
| G3 | npm org and names | nothing in this repo: `web/package.json` is private and no workflow publishes to npm |

G2, pending publisher: pypi.org → Your account → Publishing → Add a new pending publisher → GitHub. PyPI Project Name `afinar`, Owner `vigneshm1995personal`, Repository name `afinar`, Workflow name `release.yml`, Environment name `pypi`. Then open https://pypi.org/manage/project/skillgate-ai/settings/publishing/ and confirm a publisher with the same Owner, Repository, Workflow and Environment exists there too. (0.8.0 was published while the repo was still named `skillgate`; see section 6.)

A pending publisher does not reserve the name. Tag soon after registering it.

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

Expected order: `pypi-afinar` succeeds (creates the `afinar` project), then `pypi-shim` (uploads `skillgate-ai` 0.8.0) and `ghcr` (`ghcr.io/vigneshm1995personal/afinar:<tag>` and `:latest`; v0.8.0 and older were pushed to `ghcr.io/vigneshm1995personal/skillgate` before the rename).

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
```

## 4. If something fails

- `pypi-afinar` failed: nothing was published. Fix, then re-run the workflow for the same tag.
- `pypi-shim` failed after `afinar` published: `afinar` alone is fine; old users stay on `skillgate-ai` 0.7.21. Re-run the workflow (afinar is skipped as existing).
- A bad release: yank it on PyPI (Manage → Releases → Options → Yank). PyPI never lets you re-upload the same version, so fix forward with 0.8.1. Yank the `skillgate-ai` release of the same version too if it depends on the bad one.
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
