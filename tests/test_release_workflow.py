"""release.yml: afinar is published first, then the skillgate-ai shim; GHCR follows the repo."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / ".github" / "workflows" / "release.yml"
REPOS = ("vigneshm1995personal/afinar", "vigneshm1995personal/skillgate", "afinar-ai/afinar")
PYPI_JOBS = ("pypi-afinar", "pypi-shim")
PINS = (
    "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
    "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0",
    "astral-sh/setup-uv@36300bab3f61b84e19f32b6bd26b7897f3c7e951",
    "pnpm/action-setup@73e46992e05b19abd31f2f3c20e0e7370d762115",
    "actions/setup-node@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce",
    "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9",
    "actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333",
    "pypa/gh-action-pypi-publish@7245906fb61fa33a13554f9d5fb856fe61758086",
    "docker/login-action@8aa5831fb8d48d8f76594c7ddde61ae58019f550",
)


def _text() -> str:
    return RELEASE.read_text(encoding="utf-8")


def _workflow() -> dict:
    return yaml.safe_load(_text())


def _jobs() -> dict:
    return _workflow()["jobs"]


def _needs(job: dict) -> list[str]:
    needs = job.get("needs", [])
    return [needs] if isinstance(needs, str) else list(needs)


def _step(job: dict, prefix: str) -> dict:
    return next(s for s in job["steps"] if s.get("uses", "").startswith(prefix))


def _runs(job: dict) -> str:
    return "\n".join(s.get("run", "") for s in job.get("steps", []))


def test_tag_filter_unchanged() -> None:
    wf = _workflow()
    on = wf.get("on", wf.get(True))  # PyYAML reads the bare `on` key as True
    assert on["push"]["tags"] == ["v0.*.*"]
    assert on["workflow_dispatch"]["inputs"]["tag"]["required"] is True


def test_jobs_and_needs() -> None:
    jobs = _jobs()
    assert set(jobs) == {"gate", "build", "pypi-afinar", "pypi-shim", "ghcr", "github-release"}
    assert jobs["gate"]["uses"] == "./.github/workflows/gate.yml"
    assert _needs(jobs["build"]) == ["gate"]
    assert _needs(jobs["pypi-afinar"]) == ["build"]
    assert _needs(jobs["pypi-shim"]) == ["build", "pypi-afinar"]
    assert _needs(jobs["ghcr"]) == ["build", "pypi-afinar"]
    assert _needs(jobs["github-release"]) == ["pypi-afinar", "pypi-shim", "ghcr"]


def test_github_release_runs_the_script_from_the_workflow_commit() -> None:
    """A re-run of an old tag must not check that tag out: it may predate the script."""
    job = _jobs()["github-release"]
    assert job["permissions"] == {"contents": "write"}
    # One at a time across all tags, or two releases could each think they are the newest.
    assert job["concurrency"] == {"group": "github-release", "cancel-in-progress": False}
    assert "ref" not in _step(job, "actions/checkout@").get("with", {})
    assert "python3 scripts/github_release.py" in _runs(job)
    assert "${{" not in _runs(job), "the tag reaches the shell through env only"
    others = {n: j.get("permissions", {}) for n, j in _jobs().items() if n != "github-release"}
    assert all(perms.get("contents") != "write" for perms in others.values())


def test_id_token_only_on_pypi_jobs() -> None:
    assert _workflow()["permissions"] == {}
    for name, job in _jobs().items():
        perms = job.get("permissions", {})
        if name in PYPI_JOBS:
            assert perms == {"id-token": "write"}, name
        else:
            assert "id-token" not in perms, name


def test_pypi_jobs_publish_one_dist_each() -> None:
    expected = {
        "pypi-afinar": ("dist-afinar", "dist/afinar/", "https://pypi.org/p/afinar"),
        "pypi-shim": ("dist-skillgate-ai", "dist/skillgate-ai/", "https://pypi.org/p/skillgate-ai"),
    }
    for name, (artifact, directory, url) in expected.items():
        job = _jobs()[name]
        assert job["environment"] == {"name": "pypi", "url": url}
        download = _step(job, "actions/download-artifact@")
        assert download["with"] == {"name": artifact, "path": directory}
        publish = _step(job, "pypa/gh-action-pypi-publish@")
        assert publish["with"] == {"packages-dir": directory, "skip-existing": True}


def test_build_makes_and_uploads_both_dists() -> None:
    build = _jobs()["build"]
    run = _runs(build)
    assert "uv build --out-dir dist/afinar" in run
    assert "uv build shim/skillgate-ai --out-dir dist/skillgate-ai" in run
    assert "python tests/assert_wheel_ui.py dist/afinar dist/skillgate-ai" in run
    uploads = {
        s["with"]["name"]: s["with"]["path"]
        for s in build["steps"]
        if s.get("uses", "").startswith("actions/upload-artifact@")
    }
    assert uploads == {"dist-afinar": "dist/afinar/", "dist-skillgate-ai": "dist/skillgate-ai/"}


def test_publish_jobs_accept_both_repository_names() -> None:
    for name in ("pypi-afinar", "pypi-shim", "ghcr", "github-release"):
        cond = _jobs()[name]["if"]
        assert "github.repository)" in cond, name
        for repo in REPOS:
            assert f'"{repo}"' in cond, (name, repo)
        assert "startsWith(github.ref_name, 'v0.')" in cond, name
    assert "github.repository ==" not in _text()


def test_publish_jobs_accept_renamed_repository() -> None:
    for name in ("pypi-afinar", "pypi-shim", "ghcr", "github-release"):
        cond = _jobs()[name]["if"]
        match = re.search(r"fromJSON\('(\[[^']*\])'\)", cond)
        assert match, name
        assert json.loads(match.group(1)) == list(REPOS), name
    text = _text()
    assert "vigneshm1995personal/afinar@v1" in text
    assert "vigneshm1995personal/skillgate@v1" not in text


def test_ghcr_image_derives_from_repository() -> None:
    ghcr = _jobs()["ghcr"]
    assert 'IMAGE="ghcr.io/${GITHUB_REPOSITORY,,}"' in _runs(ghcr)
    assert "IMAGE" not in ghcr.get("env", {})
    assert "ghcr.io/vigneshm1995personal" not in _text()


def test_no_secrets_or_tokens() -> None:
    text = _text()
    assert "PYPI_API_TOKEN" not in text
    assert "secrets." not in text.replace("secrets.GITHUB_TOKEN", "")
    for name, job in _jobs().items():
        for step in job.get("steps", []):
            with_ = step.get("with") or {}
            if "password" in with_:
                assert name == "ghcr"
                assert step["uses"].startswith("docker/login-action@")
                assert with_["password"] == "${{ secrets.GITHUB_TOKEN }}"


def test_action_pins_unchanged_and_sha_only() -> None:
    text = _text()
    for pin in PINS:
        assert pin in text, pin
    for ref in re.findall(r"uses:\s*([^\s#]+)", text):
        if ref.startswith("./"):
            continue
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", ref), ref


def test_releasing_doc_orders_afinar_before_shim() -> None:
    doc = (ROOT / "docs" / "releasing.md").read_text(encoding="utf-8")
    assert doc.index("pypi-afinar") < doc.index("pypi-shim")
    for needle in (
        "G1",
        "G2",
        "G3",
        "git tag -a v0.8.0",
        "release.yml",
        "pending publisher",
        "yank",
    ):
        assert needle in doc, needle


def test_releasing_doc_has_patch_release_and_v1_move() -> None:
    doc = (ROOT / "docs" / "releasing.md").read_text(encoding="utf-8")
    start = doc.find("## 7. Patch release (0.8.1 and later)")
    assert start >= 0
    section = doc[start:]
    for needle in (
        "git tag -a v0.8.1",
        "git push origin v0.8.1",
        "git tag -fa v1",
        "v0.8.1^{}",
        "git push --force origin refs/tags/v1",
        "refs/tags/v1",
        "explicit confirmation",
    ):
        assert needle in section, needle
    assert "git tag -a v0.8.0" in doc[:start]
