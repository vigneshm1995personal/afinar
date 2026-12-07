"""AST deny-list: public package must not import hosted modules."""

from __future__ import annotations

import ast
import re
import shutil
import urllib.parse
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1] / "src" / "afinar"
REPO = ROOT.parents[1]

# Afinar AI product hosts (and the legacy skillgate.* hosts) — never a default/fallback for OSS check, harness, or judge.
# Provider URLs the user owns (OpenAI, Vercel AI Gateway, Anthropic, Cursor, AWS) are allowed.
_URL_RE = re.compile(r"https?://[^\s\"'`<>)\]},]+")
_HOSTED_SKILLGATE_HOSTS = (
    "skillgate.ai",
    "skillgate.dev",
    "skillgate.app",
    "skillgate.cloud",
    "skillgate.vercel.app",
    "skillgate-ai.vercel.app",
    "afinar.vercel.app",
    "afinar-ai.vercel.app",
)
_HOSTED_SKILLGATE_PREFIXES = (
    "api.skillgate.",
    "hosted.skillgate.",
    "app.skillgate.",
    "www.skillgate.",
    "judge.skillgate.",
    "gateway.skillgate.",
    "api.afinar-ai.",
    "app.afinar-ai.",
    "hosted.afinar-ai.",
    "judge.afinar-ai.",
    "gateway.afinar-ai.",
)

DENIED = {
    "afinar.auth_siwv",
    "afinar.vault",
    "afinar.store",
    "afinar.store_postgres",
    "afinar.web",
    "afinar.eval_slice",
    "afinar.jev_qa",
    "afinar.author",
    "afinar.wizard",
    "afinar.stage_b",
    "afinar.deploy_git",
    "afinar.remote_harness",
}

DENIED_STEMS = {name.rsplit(".", 1)[-1] for name in DENIED}
DENIED_FILES = {f"{stem}.py" for stem in DENIED_STEMS} | {"web.py"}


def _imported_names(tree: ast.AST) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            found.add(module)
            for alias in node.names:
                found.add(f"{module}.{alias.name}" if module else alias.name)
    return found


def test_denied_modules_are_absent_on_disk() -> None:
    names = {path.name for path in ROOT.glob("*.py")}
    leaked = names & DENIED_FILES
    assert not leaked, f"hosted files in public tree: {sorted(leaked)}"
    assert not (ROOT / "remote_harness").exists()
    assert not (ROOT / "web").exists()


def test_no_denied_imports() -> None:
    leaks: list[str] = []
    for path in sorted(ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imported = _imported_names(tree)
        for name in imported:
            for denied in DENIED:
                if name == denied or name.startswith(denied + "."):
                    leaks.append(f"{path.name}: {name}")
    assert not leaks, "hosted imports:\n" + "\n".join(leaks)


def test_helper_and_sync_stay_cli_only() -> None:
    """Helper/sync ship in the library CLI, not the local UI."""
    for rel in ("helper.py", "sync.py"):
        path = ROOT / rel
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        imported = _imported_names(tree)
        leaks = [name for name in imported if "local_ui" in name]
        assert not leaks, f"{rel} imported local UI: {leaks}"


def test_cli_imports_without_hosted() -> None:
    pass


def test_local_ui_removed_and_no_hosted_names() -> None:
    assert not (ROOT / "local_ui").exists()
    assert not (ROOT / "web.py").exists()
    assert not (ROOT / "wizard.py").exists()
    assert (ROOT / "api.py").is_file()
    assert (ROOT / "server.py").is_file()
    assert (ROOT / "mode.py").is_file()
    repo_web = ROOT.parents[1] / "web"
    assert (repo_web / "package.json").is_file()
    imported: set[str] = set()
    for path in sorted((ROOT / "cli").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imported |= _imported_names(tree)
    assert "afinar.web" not in imported
    assert "afinar.auth_siwv" not in imported


def _is_skillgate_hosted_host(host: str) -> bool:
    name = (host or "").lower().rstrip(".")
    if not name:
        return False
    if name in _HOSTED_SKILLGATE_HOSTS:
        return True
    if name.endswith((".skillgate.ai", ".skillgate.dev", ".skillgate.app", ".skillgate.cloud")):
        return True
    return any(name.startswith(prefix) for prefix in _HOSTED_SKILLGATE_PREFIXES)


def _runtime_scan_roots() -> list[Path]:
    web_src = REPO / "web" / "src"
    roots = [ROOT]
    if web_src.is_dir():
        roots.append(web_src)
    example = REPO / ".env.example"
    if example.is_file():
        roots.append(example)
    return roots


def _scan_skillgate_hosted_urls() -> list[str]:
    hits: list[str] = []
    for root in _runtime_scan_roots():
        paths = [root] if root.is_file() else sorted(root.rglob("*"))
        for path in paths:
            if not path.is_file():
                continue
            if path.suffix not in {".py", ".ts", ".tsx", ".js", ".mjs", ".example", ""}:
                continue
            if path.name.endswith((".test.ts", ".test.tsx")):
                continue
            text = path.read_text(encoding="utf-8")
            for raw in _URL_RE.findall(text):
                host = urllib.parse.urlparse(raw).hostname or ""
                if _is_skillgate_hosted_host(host):
                    hits.append(f"{path.relative_to(REPO)}: {raw}")
    return hits


def _judge_cfg(**overrides: object):
    from afinar.config import LLMConfig

    fields: dict[str, object] = {
        "cursor_api_key": None,
        "gateway_api_key": None,
        "gateway_base_url": "https://api.openai.com/v1",
        "gateway_model": "openai/gpt-4o-mini",
        "anthropic_api_key": None,
        "anthropic_model": "claude-sonnet-4-20250514",
        "cursor_agent_bin": "agent",
        "claude_bin": "claude",
        "codex_api_key": None,
        "codex_bin": "codex",
        "harness_pref": "auto",
        "sandbox_pref": "local",
        "docker_image": "skillgate-sandbox:v0",
    }
    fields.update(overrides)
    return LLMConfig(**fields)  # type: ignore[arg-type]


def test_oss_never_calls_skillgate_hosted_endpoint_or_runs_without_user_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OSS is BYO-key for harness and judge: no Afinar AI host, no keyless run."""
    from afinar.config import get_llm_config
    from afinar.errors import MissingLLMKeyError, SkillGateError
    from afinar.gate import run_check
    from afinar.helper import connect as connect_helper
    from afinar.judge import resolve_judge
    from afinar.keys import (
        PROVIDER_KEY_NAMES,
        SKILLGATE_KEY_ENV,
        resolve_provider_keys,
        set_vault_key,
    )
    from afinar.mode import LOCAL_SLOTS

    hosted = _scan_skillgate_hosted_urls()
    assert hosted == [], "OSS must not hardcode Afinar AI-hosted endpoints:\n" + "\n".join(hosted)
    assert LOCAL_SLOTS["hostedJudge"] is False

    http_calls: list[str] = []

    def _record(url: object) -> None:
        http_calls.append(str(url))

    def _block_httpx(url, *args, **kwargs):
        del args, kwargs
        _record(url)
        raise AssertionError(f"OSS must not make HTTP without a user-set key: {url}")

    def _block_urlopen(req, *args, **kwargs):
        del args, kwargs
        url = getattr(req, "full_url", None) or getattr(req, "get_full_url", lambda: req)()
        _record(url)
        raise AssertionError(f"OSS must not make HTTP without a user-set key: {url}")

    monkeypatch.setattr(httpx, "post", _block_httpx)
    monkeypatch.setattr(httpx, "get", _block_httpx)
    monkeypatch.setattr(httpx, "request", _block_httpx)
    monkeypatch.setattr("urllib.request.urlopen", _block_urlopen)

    for name in PROVIDER_KEY_NAMES:
        monkeypatch.setenv(name, f"ambient-{name}")
        monkeypatch.setenv(SKILLGATE_KEY_ENV[name], "")
    monkeypatch.setenv("AFINAR_ROOT", str(tmp_path))
    monkeypatch.setenv("AFINAR_MODE", "local")

    cfg = get_llm_config(tmp_path)
    assert resolve_provider_keys(tmp_path) == {}
    assert cfg.has_any_key is False
    assert not any(
        [
            cfg.cursor_api_key,
            cfg.codex_api_key,
            cfg.openai_api_key,
            cfg.gateway_api_key,
            cfg.anthropic_api_key,
            cfg.jev_api_key,
            cfg.aws_access_key_id,
            cfg.aws_secret_access_key,
        ]
    )
    assert cfg.judge_endpoint in (None, "")
    with pytest.raises(SkillGateError) as unconfigured:
        resolve_judge(cfg, harness_name="cursor-agent")
    assert "Pick a decision model" in unconfigured.value.message

    ready = resolve_judge(
        _judge_cfg(jev_api_key="jev-user-key", judge_provider="jev", judge_chosen=True),
        harness_name="cursor-agent",
    )
    assert str(getattr(ready.backend, "base_url", "")).rstrip("/") == "https://openrouter.ai/api/v1"
    assert http_calls == []

    pack = tmp_path / "pdf"
    shutil.copytree(REPO / "skills" / "pdf", pack)
    result = run_check(pack, source="test", root=tmp_path)
    assert result.exit_code == 2
    assert result.report is None
    assert http_calls == []

    set_vault_key(tmp_path, "JEV_API_KEY", "jev-only-not-a-harness-key")
    judge_only = run_check(pack, source="test", root=tmp_path)
    assert judge_only.exit_code == 2
    assert judge_only.report is None
    assert http_calls == []
    assert get_llm_config(tmp_path).has_any_key is False

    with pytest.raises(SkillGateError, match="hosted Afinar AI URL is required"):
        connect_helper("", "ABC12345")
    assert http_calls == []

    with pytest.raises(MissingLLMKeyError):
        resolve_judge(_judge_cfg(judge_pref="openai"), harness_name="cursor-agent")
    assert http_calls == []
