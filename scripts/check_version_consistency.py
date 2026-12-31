#!/usr/bin/env python3
"""Cross-surface version consistency check for Afinar.

Verifies that published surfaces agree on the latest release version:
- PyPI `afinar`
- PyPI `skillgate-ai`
- Latest `v0.*.*` git tag (or GitHub tags API)
- GitHub Latest Release
- GHCR container image tag `v<version>` (best-effort if registry token available)
- Local repo surfaces (`pyproject.toml`, `src/afinar/__init__.py`,
  `shim/skillgate-ai/pyproject.toml`, `shim/skillgate-ai/README.md`,
  both plugin manifests, `uv.lock`)

Optionally checks whether an open `release/next` PR has sat unmerged > 48 hours.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

SEMVER_TAG_RE = re.compile(r"^v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
DEFAULT_REPO = "vigneshm1995personal/afinar"


@dataclass(frozen=True)
class SurfaceStatus:
    name: str
    version: str | None
    ok: bool
    detail: str


@dataclass(frozen=True)
class ConsistencyReport:
    expected_version: str | None
    all_consistent: bool
    surfaces: list[SurfaceStatus]
    stale_release_pr_hours: float | None
    stale_release_pr_url: str | None


def _semver_key(version: str) -> tuple[int, int, int]:
    parts = version.split(".")
    return int(parts[0]), int(parts[1]), int(parts[2])


def _http_json(url: str, headers: dict[str, str] | None = None, timeout: float = 15.0) -> object:
    if not url.startswith("https://"):
        raise ValueError(f"Refusing non-HTTPS URL: {url!r}")
    # S310: HTTPS scheme validated immediately above.
    req = urllib.request.Request(  # noqa: S310
        url,
        headers={"User-Agent": "afinar-version-consistency", **(headers or {})},
    )
    # S310: HTTPS scheme validated immediately above.
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        return json.loads(resp.read().decode("utf-8"))


def fetch_pypi_latest(package: str) -> str | None:
    try:
        data = _http_json(f"https://pypi.org/pypi/{package}/json", {"Accept": "application/json"})
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if not isinstance(data, dict):
        return None
    info = data.get("info")
    if isinstance(info, dict) and isinstance(info.get("version"), str):
        return info["version"]
    return None


def _gh_headers(token: str) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def fetch_latest_v0_tag(repo: str, token: str) -> str | None:
    data = _http_json(f"https://api.github.com/repos/{repo}/tags?per_page=100", _gh_headers(token))
    if not isinstance(data, list):
        return None
    versions: list[str] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        name = item.get("name", "")
        if isinstance(name, str) and name.startswith("v0."):
            m = SEMVER_TAG_RE.match(name)
            if m:
                versions.append(name[1:])
    if not versions:
        return None
    return max(versions, key=_semver_key)


def fetch_github_latest_release(repo: str, token: str) -> str | None:
    try:
        data = _http_json(
            f"https://api.github.com/repos/{repo}/releases/latest",
            _gh_headers(token),
        )
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if not isinstance(data, dict):
        return None
    tag = data.get("tag_name")
    if isinstance(tag, str):
        return tag.lstrip("v")
    return None


def fetch_ghcr_has_tag(repo: str, tag: str) -> tuple[bool | None, str]:
    """Check whether `ghcr.io/<repo>:<tag>` exists via anonymous OCI registry token."""
    image = repo.lower()
    scope = urllib.parse.quote(f"repository:{image}:pull", safe="")
    try:
        token_data = _http_json(f"https://ghcr.io/token?service=ghcr.io&scope={scope}")
        if not isinstance(token_data, dict) or not isinstance(token_data.get("token"), str):
            return None, "could not obtain GHCR pull token"
        reg_token = token_data["token"]
        tags_data = _http_json(
            f"https://ghcr.io/v2/{image}/tags/list",
            {"Authorization": f"Bearer {reg_token}"},
        )
        if not isinstance(tags_data, dict):
            return None, "unexpected GHCR tags response"
        tags = tags_data.get("tags") or []
        if not isinstance(tags, list):
            return None, "unexpected GHCR tags list"
        if tag in tags:
            return True, f"ghcr.io/{image}:{tag} present"
        v0_tags = sorted(
            [
                t[1:]
                for t in tags
                if isinstance(t, str) and t.startswith("v0.") and SEMVER_TAG_RE.match(t)
            ],
            key=_semver_key,
        )
        latest_ghcr = f"v{v0_tags[-1]}" if v0_tags else "none"
        return False, f"missing {tag} (latest v0 tag: {latest_ghcr})"
    except (urllib.error.URLError, urllib.error.HTTPError) as exc:
        return None, f"GHCR check unavailable ({exc})"


def check_stale_release_pr(
    repo: str,
    token: str,
    *,
    max_hours: float = 48.0,
    now: datetime | None = None,
) -> tuple[float | None, str | None]:
    """Return `(age_hours, html_url)` if an open `release/next` PR exceeds `max_hours`."""
    try:
        data = _http_json(
            f"https://api.github.com/repos/{repo}/pulls?state=open&head={repo.split('/')[0]}:release/next",
            _gh_headers(token),
        )
    except (urllib.error.URLError, urllib.error.HTTPError):
        return None, None
    if not isinstance(data, list) or not data:
        return None, None
    pr = data[0]
    if not isinstance(pr, dict):
        return None, None
    created_at = pr.get("created_at")
    url = pr.get("html_url")
    if not isinstance(created_at, str) or not isinstance(url, str):
        return None, None
    created_dt = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    ref_now = now or datetime.now(UTC)
    age_hours = (ref_now - created_dt).total_seconds() / 3600.0
    if age_hours > max_hours:
        return round(age_hours, 1), url
    return None, None


def inspect_local_repo_surfaces(repo_root: Path) -> list[SurfaceStatus]:
    """Verify all local repo version surfaces match root `pyproject.toml`."""
    root_toml = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    root_ver = root_toml["project"]["version"]
    major = int(root_ver.split(".", 1)[0])
    pin_range = f">={root_ver},<{major + 1}"
    expected_pin = f"afinar{pin_range}"
    results: list[SurfaceStatus] = [
        SurfaceStatus("repo:pyproject.toml", root_ver, True, "canonical local version")
    ]

    init_text = (repo_root / "src" / "afinar" / "__init__.py").read_text(encoding="utf-8")
    m = re.search(r'(?m)^__version__\s*=\s*"([^"]+)"$', init_text)
    init_ver = m.group(1) if m else None
    results.append(
        SurfaceStatus(
            "repo:src/afinar/__init__.py",
            init_ver,
            init_ver == root_ver,
            "matches" if init_ver == root_ver else f"expected {root_ver}",
        )
    )

    shim_toml = tomllib.loads(
        (repo_root / "shim" / "skillgate-ai" / "pyproject.toml").read_text(encoding="utf-8")
    )
    shim_ver = shim_toml["project"]["version"]
    root_extras = set(root_toml["project"].get("optional-dependencies", {})) - {"dev"}
    expected_shim_extras = {name: [f"afinar[{name}]{pin_range}"] for name in root_extras}
    shim_extras = shim_toml["project"].get("optional-dependencies", {})
    shim_ok = (
        shim_ver == root_ver
        and shim_toml["project"]["dependencies"] == [expected_pin]
        and shim_extras == expected_shim_extras
    )
    results.append(
        SurfaceStatus(
            "repo:shim/skillgate-ai/pyproject.toml",
            shim_ver,
            shim_ok,
            "matches" if shim_ok else f"expected {root_ver}, {expected_pin}, and synced extras",
        )
    )

    shim_readme = (repo_root / "shim" / "skillgate-ai" / "README.md").read_text(encoding="utf-8")
    readme_ok = expected_pin in shim_readme
    results.append(
        SurfaceStatus(
            "repo:shim/skillgate-ai/README.md",
            root_ver if readme_ok else None,
            readme_ok,
            "matches" if readme_ok else f"missing {expected_pin}",
        )
    )

    for rel in (".claude-plugin/plugin.json", ".cursor-plugin/plugin.json"):
        manifest = json.loads((repo_root / "plugin" / rel).read_text(encoding="utf-8"))
        m_ver = manifest.get("version")
        results.append(
            SurfaceStatus(
                f"repo:plugin/{rel}",
                m_ver if isinstance(m_ver, str) else None,
                m_ver == root_ver,
                "matches" if m_ver == root_ver else f"expected {root_ver}",
            )
        )

    uv_lock = tomllib.loads((repo_root / "uv.lock").read_text(encoding="utf-8"))
    afinar_pkgs = [p for p in uv_lock.get("package", []) if p.get("name") == "afinar"]
    lock_ver = afinar_pkgs[0].get("version") if len(afinar_pkgs) == 1 else None
    results.append(
        SurfaceStatus(
            "repo:uv.lock",
            lock_ver if isinstance(lock_ver, str) else None,
            lock_ver == root_ver,
            "matches" if lock_ver == root_ver else f"expected {root_ver}",
        )
    )
    return results


def evaluate_published_surfaces(
    *,
    pypi_afinar: str | None,
    pypi_shim: str | None,
    latest_tag: str | None,
    github_release: str | None,
    ghcr_ok: bool | None,
    ghcr_detail: str,
    local_surfaces: list[SurfaceStatus] | None = None,
    stale_pr: tuple[float | None, str | None] = (None, None),
) -> ConsistencyReport:
    """Evaluate agreement across all published and local surfaces."""
    expected = pypi_afinar or latest_tag
    surfaces: list[SurfaceStatus] = [
        SurfaceStatus(
            "pypi:afinar",
            pypi_afinar,
            pypi_afinar is not None and pypi_afinar == expected,
            "reference" if pypi_afinar == expected else f"expected {expected}",
        ),
        SurfaceStatus(
            "pypi:skillgate-ai",
            pypi_shim,
            pypi_shim == expected,
            "matches" if pypi_shim == expected else f"expected {expected}",
        ),
        SurfaceStatus(
            "git:latest-v0-tag",
            latest_tag,
            latest_tag == expected,
            "matches" if latest_tag == expected else f"expected {expected}",
        ),
        SurfaceStatus(
            "github:latest-release",
            github_release,
            github_release == expected,
            "matches" if github_release == expected else f"expected {expected}",
        ),
        SurfaceStatus(
            "ghcr:tag",
            f"v{expected}" if (ghcr_ok is True and expected) else None,
            ghcr_ok is not False,
            ghcr_detail,
        ),
    ]
    if local_surfaces:
        for surface in local_surfaces:
            if (
                surface.name == "repo:pyproject.toml"
                and surface.version is not None
                and expected is not None
                and _semver_key(surface.version) < _semver_key(expected)
            ):
                surfaces.append(
                    SurfaceStatus(
                        surface.name,
                        surface.version,
                        False,
                        f"local repo {surface.version} is behind published {expected}",
                    )
                )
            else:
                surfaces.append(surface)

    all_consistent = expected is not None and all(s.ok for s in surfaces)
    return ConsistencyReport(
        expected_version=expected,
        all_consistent=all_consistent,
        surfaces=surfaces,
        stale_release_pr_hours=stale_pr[0],
        stale_release_pr_url=stale_pr[1],
    )


def format_markdown(report: ConsistencyReport) -> str:
    lines = [
        f"## Cross-Surface Version Consistency (`{report.expected_version or 'unknown'}`)",
        "",
        "| Surface | Version | Status | Detail |",
        "| --- | --- | --- | --- |",
    ]
    for s in report.surfaces:
        badge = "OK" if s.ok else "MISMATCH"
        lines.append(f"| `{s.name}` | `{s.version or '-'}` | **{badge}** | {s.detail} |")
    if report.stale_release_pr_hours is not None and report.stale_release_pr_url:
        lines.append("")
        lines.append(
            f"> **Warning:** Open `release/next` PR has been waiting for "
            f"{report.stale_release_pr_hours}h: {report.stale_release_pr_url}"
        )
    return "\n".join(lines) + "\n"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Check cross-surface version consistency.")
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", DEFAULT_REPO))
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
    )
    parser.add_argument("--skip-local", action="store_true", help="Skip local repo surface checks")
    parser.add_argument(
        "--check-stale-pr", action="store_true", help="Warn if release/next PR > 48h"
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON report")
    parser.add_argument("--markdown", action="store_true", help="Emit Markdown summary table")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    token = os.environ.get("GITHUB_TOKEN", "")

    pypi_afinar = fetch_pypi_latest("afinar")
    pypi_shim = fetch_pypi_latest("skillgate-ai")
    latest_tag = fetch_latest_v0_tag(args.repo, token)
    github_release = fetch_github_latest_release(args.repo, token)
    expected = pypi_afinar or latest_tag
    if expected:
        ghcr_ok, ghcr_detail = fetch_ghcr_has_tag(args.repo, f"v{expected}")
    else:
        ghcr_ok, ghcr_detail = None, "no expected version to check"

    local_surfaces = (
        None if args.skip_local else inspect_local_repo_surfaces(args.repo_root.resolve())
    )
    stale_pr = check_stale_release_pr(args.repo, token) if args.check_stale_pr else (None, None)

    report = evaluate_published_surfaces(
        pypi_afinar=pypi_afinar,
        pypi_shim=pypi_shim,
        latest_tag=latest_tag,
        github_release=github_release,
        ghcr_ok=ghcr_ok,
        ghcr_detail=ghcr_detail,
        local_surfaces=local_surfaces,
        stale_pr=stale_pr,
    )

    if args.json:
        print(json.dumps(asdict(report), indent=2))
    else:
        print(format_markdown(report), end="")

    return 0 if report.all_consistent else 1


if __name__ == "__main__":
    raise SystemExit(main())
