from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
QUICKSTART = ROOT / "docs" / "quickstart.md"
RELEASE = ROOT / ".github" / "workflows" / "release.yml"
INTERNAL = ("SIWV", "Neon", "BYOLLM", "BYO LLM")


def test_readme_leads_with_pypi_install() -> None:
    text = README.read_text(encoding="utf-8")
    lead = text.split("## 10 minutes")[0]
    assert "pip install afinar" in lead
    idx_pypi = lead.index("pip install afinar")
    if "pip install -e ." in lead:
        assert lead.index("pip install -e .") > idx_pypi
    assert "Until the first PyPI release" not in text
    assert "Python 3.11" in text


def test_quickstart_leads_with_pypi_install() -> None:
    text = QUICKSTART.read_text(encoding="utf-8")
    install = text.split("## Keys")[0]
    assert "pip install afinar" in install
    assert "Python 3.11" in text
    if "pip install -e ." in install:
        assert install.index("pip install afinar") < install.index("pip install -e .")


def test_public_docs_drop_internal_words() -> None:
    blob = README.read_text(encoding="utf-8") + "\n" + QUICKSTART.read_text(encoding="utf-8")
    for word in INTERNAL:
        assert word not in blob, word


def _strip_heading_section(text: str, heading: str) -> str:
    start = text.find(heading)
    if start < 0:
        return text
    rest = text[start:]
    end_rel = rest.find("\n## ", 1)
    end = len(text) if end_rel < 0 else start + end_rel
    return text[:start] + text[end:]


def _readme_outside_decision_setup(text: str) -> str:
    """Vendor names belong in the pitch, Why Afinar AI, and agent/judge setup."""
    out = text
    for heading in (
        "## Why Afinar AI",
        "## Sign in an agent",
        "## Set up a decision model",
    ):
        out = _strip_heading_section(out, heading)
    first = out.find("\n## ")
    if first >= 0:
        out = out[first:]
    return out


def test_readme_points_at_docs() -> None:
    text = README.read_text(encoding="utf-8")
    assert "https://www.afinar-ai.app/docs" in text
    assert "docs/openai-judge.md" not in text
    assert "agentskills.io" not in text
    assert "decision model" in text.lower()
    assert "custom" in text.lower()
    assert "## Set up a decision model" in text
    lowered = _readme_outside_decision_setup(text).lower()
    for needle in (
        "promptfoo",
        "agentskills.io",
        "openai",
        "anthropic",
        "claude",
        "cursor",
        "codex",
        "dashboard",
        "hosted",
        "cloud",
    ):
        assert needle not in lowered, needle


def test_release_yml_example_tag_is_current() -> None:
    text = RELEASE.read_text(encoding="utf-8")
    assert "v0.3.0" not in text
    assert re.search(r"v0\.\d+\.\d+", text)


def test_package_and_docs_pin_081() -> None:
    pyproject_text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    version = tomllib.loads(pyproject_text)["project"]["version"]
    init = (ROOT / "src" / "afinar" / "__init__.py").read_text(encoding="utf-8")
    readme = README.read_text(encoding="utf-8")
    quickstart = QUICKSTART.read_text(encoding="utf-8")
    judge = (ROOT / "docs" / "judge.md").read_text(encoding="utf-8")
    assert f'version = "{version}"' in pyproject_text
    assert f'__version__ = "{version}"' in init
    assert "pip install afinar" in readme
    assert re.search(r"0\.\d+\.\d+", readme)
    assert "0.7.13 or 0.7.14" in readme
    assert "Until 0.7.12 is published" not in quickstart
    assert "Until 0.7.12 is published" not in judge
    assert re.search(r"afinar==0\.\d+\.\d+", quickstart)
    assert re.search(r"afinar==0\.\d+\.\d+", judge)
    assert re.search(r'version:\s*"?0\.\d+\.\d+"?', quickstart)
    assert re.search(r'version:\s*"?0\.\d+\.\d+"?', judge)
    assert "# 10-minute" in quickstart


def test_deploy_docs_require_a_check_first() -> None:
    blob = README.read_text(encoding="utf-8") + "\n" + QUICKSTART.read_text(encoding="utf-8")
    assert "already has a passing check" in blob or "Run the checks first" in blob
    assert "does not run check" in blob.lower() or "does not run check for you" in blob
    readme = README.read_text(encoding="utf-8")
    # `skillgate example pdf` writes skills/<name>, so check and deploy take that path.
    assert "afinar check skills/pdf" in readme
    assert "afinar deploy skills/pdf" in readme
    lines = readme.splitlines()
    assert "afinar check pdf" not in lines
    assert "afinar deploy pdf" not in lines


def test_quickstart_installs_dataset_examples_and_shows_pass_and_fail() -> None:
    text = QUICKSTART.read_text(encoding="utf-8")
    readme = README.read_text(encoding="utf-8")
    for blob in (text, readme):
        assert "afinar examples install" in blob
        assert "afinar check skills/json-response" in blob
        assert "afinar check skills/json-response-sabotaged" in blob
    assert "afinar examples list" in text
    assert "afinar examples show" in text
    assert "afinar check" in text and "--baseline" in text
    assert "afinar login claude" in text
    assert "Run 3 cases" in text
    assert "Examples" in text
    guide = (ROOT / "docs" / "writing-a-dataset.md").read_text(encoding="utf-8")
    assert "docs/writing-a-dataset.md" in readme
    assert "https://www.afinar-ai.app/docs/writing-a-dataset" in readme
    for phrase in (
        "schema: 1",
        "should_trigger: false",
        "not specified",
        "3 to 6",
        "afinar case list skills/json-response",
        "afinar ingest skills/json-response",
        "Left N existing file(s) in place.",
        "json-response-sabotaged",
        "readme-writer",
        "log-summarizer",
        "sql-writer",
        "receipt-extractor",
    ):
        assert phrase in guide, phrase


def test_quickstart_uses_example_and_keys() -> None:
    text = QUICKSTART.read_text(encoding="utf-8")
    assert "afinar example pdf" in text
    assert "afinar keys set" in text
    assert "--key-env" in text
    assert "AFINAR_OPENAI_API_KEY" in text
    assert "CI/Docker" in text or "CI and Docker" in README.read_text(encoding="utf-8")
    blob = README.read_text(encoding="utf-8") + "\n" + text
    assert "even after a green check" in blob
    assert "AFINAR_*" in blob
    assert "always read" in blob
    assert "documented CI/Docker path" in blob or "documented job path" in blob
    ui = (ROOT / "docs" / "ui.md").read_text(encoding="utf-8")
    assert "even after a passing check" in ui
    assert "AFINAR_*" in ui
    assert "afinar keys set" in ui


def test_docs_keys_set_never_puts_value_on_the_command_line() -> None:
    blob = README.read_text(encoding="utf-8") + "\n" + QUICKSTART.read_text(encoding="utf-8")
    assert 'keys set OPENAI_API_KEY "$OPENAI_API_KEY"' not in blob
    assert "keys set OPENAI_API_KEY $OPENAI_API_KEY" not in blob
    assert "keys set OPENAI_API_KEY sk-" not in blob
    assert "afinar keys set OPENAI_API_KEY" in blob


def test_quickstart_does_not_require_codex_api_key() -> None:
    text = QUICKSTART.read_text(encoding="utf-8")
    assert "isolated `CODEX_HOME`" not in text
    assert "authenticates the isolated run" not in text


def test_quickstart_does_not_promise_fixture_checks_without_a_key() -> None:
    text = QUICKSTART.read_text(encoding="utf-8").lower()
    assert "without that key, fixture checks" not in text
    assert "fixture checks (file exists, contains, page count) still decide pass/fail" not in text


def test_openai_judge_docs_do_not_say_fixture_checks_decide_pass_fail() -> None:
    text = (ROOT / "docs" / "judge.md").read_text(encoding="utf-8").lower()
    assert "fixture checks decide pass/fail" not in text
    assert "otherwise fixture checks" not in text
    assert "fixture checks decide the result" not in text


def test_pack_docs_drop_demo_harness() -> None:
    text = (ROOT / "docs" / "pack.md").read_text(encoding="utf-8").lower()
    assert "demo harness" not in text
    assert "openai-compatible" not in text
    assert "llm harness" not in text


def test_readme_installs_with_venv_or_pipx_and_links_quickstart() -> None:
    text = README.read_text(encoding="utf-8")
    assert "python3 -m venv .venv" in text
    assert "pipx install afinar" in text
    assert "docs/quickstart.md" in text


def test_readme_lists_agent_key_names_and_set_command() -> None:
    text = README.read_text(encoding="utf-8")
    for name in ("CURSOR_API_KEY", "ANTHROPIC_API_KEY", "CODEX_API_KEY"):
        assert name in text
    assert "printf '%s\\n' \"$CURSOR_API_KEY\" | afinar keys set CURSOR_API_KEY" in text


def test_readme_maps_cli_labels_to_tools_and_deploy_folders() -> None:
    text = README.read_text(encoding="utf-8")
    start = text.find("## Sign in an agent")
    end = text.find("\n## ", start + 1)
    section = text[start:end]
    assert "Editor agent is Cursor" in section
    assert "`~/.cursor/skills`" in section
    assert "Code agent is Claude Code" in section
    assert "`~/.claude/skills`" in section
    assert "Terminal agent is Codex" in section
    assert "`~/.codex/skills`" in section


def test_readme_examples_toast_matches_install_count() -> None:
    from afinar.examples import DATASET_EXAMPLES, _example_files

    # The wheel's package-data glob skips dotfiles (evals/history/.gitkeep), so a
    # pip install copies 57 files, not the 63 in this checkout.
    total = sum(
        1
        for name in DATASET_EXAMPLES
        for rel, _path in _example_files(ROOT / "skills" / name)
        if not any(part.startswith(".") for part in rel.parts)
    )
    text = README.read_text(encoding="utf-8")
    count = len(DATASET_EXAMPLES)
    assert (count, total) == (7, 57)
    assert f"Installed {count} examples ({total} files)." in text
    assert "writes seven skills under `skills/`" in text


def test_openrouter_docs_pipe_openrouter_key_and_explain_jev() -> None:
    for path in (README, ROOT / "docs" / "judge.md"):
        text = path.read_text(encoding="utf-8")
        start = text.find("### OpenRouter")
        end = text.find("### OpenAI")
        section = text[start:end]
        assert start >= 0, path.name
        assert "printf '%s\\n' \"$OPENROUTER_API_KEY\" | afinar keys set JEV_API_KEY" in section
        assert "$JEV_API_KEY" not in section
        assert "Jev" in section


def test_docs_cover_escalation_majority_named_reds_and_no_judge() -> None:
    readme = README.read_text(encoding="utf-8")
    guide = (ROOT / "docs" / "writing-a-dataset.md").read_text(encoding="utf-8")
    judge = (ROOT / "docs" / "judge.md").read_text(encoding="utf-8")
    blob = readme + "\n" + guide + "\n" + judge
    assert "escalation" in blob.lower() or "escalate" in blob.lower()
    assert "refusal" in blob.lower()
    assert "majority" in blob.lower()
    assert "tasks[].judge.votes" in blob
    assert "Got the job done?" in blob
    assert "--no-judge" in judge
    assert "still needs" in judge.lower() and "agent" in judge.lower()
    assert "history show" in blob.lower()
    assert "history --pack" in blob
    assert "Followed the rules?" in judge
    assert "Fail the check" in judge
    assert "exit 2" in judge.lower()
    assert "Scoring failed." not in judge
    assert "--verbose" in judge
    assert "not scored" in judge.lower()
    assert "--verbose" in readme
    assert "not scored" in readme.lower()


def test_judge_docs_require_a_decision_model() -> None:
    judge = (ROOT / "docs" / "judge.md").read_text(encoding="utf-8")
    head = "\n".join(judge.splitlines()[:8])
    assert "Optional." not in head
    assert "one is required" in judge
    readme = README.read_text(encoding="utf-8")
    assert "one is required" in readme


def test_deploy_docs_use_cli_agent_labels() -> None:
    quickstart = QUICKSTART.read_text(encoding="utf-8")
    assert "Editor agent" in quickstart
    assert "Code agent" in quickstart
    assert "Terminal agent" in quickstart
    deploy = quickstart.split("## Deploy", 1)[-1]
    assert "into Cursor, Claude, or Codex" not in deploy


def test_quickstart_maps_cli_labels_to_tools_and_deploy_folders() -> None:
    text = QUICKSTART.read_text(encoding="utf-8")
    keys = text.split("## Keys", 1)[-1].split("## ", 1)[0]
    deploy = text.split("## Deploy", 1)[-1]
    for section in (keys, deploy):
        assert "Editor agent is Cursor" in section
        assert "`~/.cursor/skills`" in section
        assert "Code agent is Claude Code" in section
        assert "`~/.claude/skills`" in section
        assert "Terminal agent is Codex" in section
        assert "`~/.codex/skills`" in section


def test_docker_docs_clone_before_compose() -> None:
    for path in (README, QUICKSTART):
        text = path.read_text(encoding="utf-8")
        clone_at = text.find("git clone")
        compose_at = text.find("docker compose run")
        assert clone_at >= 0, path.name
        assert compose_at >= 0, path.name
        assert clone_at < compose_at, path.name


def test_openai_judge_docs_name_default_model() -> None:
    blob = (
        README.read_text(encoding="utf-8")
        + "\n"
        + (ROOT / "docs" / "judge.md").read_text(encoding="utf-8")
    )
    openai = blob[blob.find("### OpenAI") : blob.find("### Cloudflare")]
    assert "gpt-6-luna" in openai


def test_oct_extract_plans_are_marked_historical() -> None:
    for name in (
        "2026-10-03-skillgate-oss-extract.md",
        "2026-10-04-local-ui-setup-wizard.md",
    ):
        text = (ROOT / "docs" / "plans" / name).read_text(encoding="utf-8")
        head = "\n".join(text.splitlines()[:8]).lower()
        assert "historical" in head, name


def test_pyproject_pypi_metadata() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    description = project["description"].lower()
    assert "evaluate agent skills" in description
    assert "cursor" in description and "claude" in description and "codex" in description
    keywords = set(project["keywords"])
    for word in (
        "agent-skills",
        "ai-agents",
        "llm-evaluation",
        "evals",
        "claude-code",
        "cursor",
        "codex",
        "cli",
        "ci",
    ):
        assert word in keywords, word
    classifiers = set(project["classifiers"])
    for item in (
        "Development Status :: 4 - Beta",
        "Intended Audience :: Developers",
        "License :: OSI Approved :: Apache Software License",
        "Programming Language :: Python :: 3.11",
        "Programming Language :: Python :: 3.12",
        "Topic :: Software Development :: Testing",
    ):
        assert item in classifiers, item
    urls = project["urls"]
    assert urls["Homepage"] == "https://www.afinar-ai.app/"
    assert urls["Documentation"] == "https://www.afinar-ai.app/docs"
    assert urls["Source"] == "https://github.com/vigneshm1995personal/afinar"
    assert urls["Issues"] == "https://github.com/vigneshm1995personal/afinar/issues"
    assert urls["Changelog"] == (
        "https://github.com/vigneshm1995personal/afinar/blob/main/CHANGELOG.md"
    )


def test_readme_seo_lead_and_why() -> None:
    text = README.read_text(encoding="utf-8")
    lead = text.split("## Quickstart")[0]
    assert re.search(r"^# Afinar AI", text, re.MULTILINE)
    lowered = lead.lower()
    assert "evaluate agent skills" in lowered
    assert "llm eval" in lowered
    assert "claude code" in lowered
    assert "cursor" in lowered
    assert "codex" in lowered
    assert "pip install afinar" in lead
    assert "https://www.afinar-ai.app/" in lead
    assert "https://www.afinar-ai.app/docs" in lead
    assert "pypi/v/afinar" in lead
    assert "pypi/pyversions/afinar" in lead
    assert "gate.yml" in lead and "label=CI" in lead
    assert "github/license/vigneshm1995personal/afinar" in lead
    assert "## Why Afinar AI" in text
    why_start = text.find("## Why Afinar AI")
    why = text[why_start : text.find("\n## ", why_start + 1)]
    why_lower = why.lower()
    assert "regress" in why_lower
    assert "compare" in why_lower
    assert "deploy" in why_lower


def test_readme_links_are_absolute() -> None:
    text = README.read_text(encoding="utf-8")

    def _ok(url: str) -> bool:
        target = url.strip()
        if target.startswith(("#", "mailto:")):
            return True
        return target.startswith(("https://", "http://"))

    for match in re.finditer(r"\[[^\]]+\]\(([^)]+)\)", text):
        assert _ok(match.group(1)), match.group(1)
    for match in re.finditer(r'(?:href|src)="([^"]+)"', text):
        assert _ok(match.group(1)), match.group(1)
    for match in re.finditer(r'srcset="([^"]+)"', text):
        for part in match.group(1).split(","):
            url = part.strip().split()[0]
            assert _ok(url), url


def test_mcp_docs_explain_ui_extra() -> None:
    text = (ROOT / "docs" / "mcp.md").read_text(encoding="utf-8")
    assert "afinar[mcp,ui]" in text
    assert "afinar[all]" in text
    assert "afinar ui" in text
    assert "[mcp]" in text


MCP_DOC_TOOLS = (
    "validate_skill",
    "dataset_scaffold",
    "dataset_get",
    "case_get",
    "case_add",
    "case_edit",
    "case_remove",
    "case_import",
    "pack_tool_checks_set",
    "check_start",
    "check_poll",
    "check_cancel",
    "report_latest",
    "report_get",
    "doctor",
    "baseline_compare",
    "version_compare",
    "trace_import",
    "trace_export",
)


def test_mcp_docs_list_all_tools() -> None:
    text = (ROOT / "docs" / "mcp.md").read_text(encoding="utf-8")
    for name in MCP_DOC_TOOLS:
        assert f"`{name}`" in text


def test_mcp_doc_tools_match_registered_server() -> None:
    pytest = __import__("pytest")
    pytest.importorskip("mcp")
    from afinar.mcp.context import McpContext
    from afinar.mcp.server import build_server

    ctx = McpContext.for_root(ROOT)
    registered = {tool.name for tool in build_server(ctx)._tool_manager.list_tools()}
    assert set(MCP_DOC_TOOLS) == registered


def test_mcp_docs_explain_tryout_vs_official() -> None:
    text = (ROOT / "docs" / "mcp.md").read_text(encoding="utf-8")
    assert "## Official runs vs tryouts" in text
    assert "run_gate" in text
    assert "tryout_reason" in text


def test_mcp_and_plugin_docs_have_migration_note() -> None:
    paths = (
        ROOT / "docs" / "mcp.md",
        ROOT / "docs" / "plugin.md",
        ROOT / "plugin" / "README.md",
    )
    for path in paths:
        text = path.read_text(encoding="utf-8")
        assert "mcp__afinar__" in text
        assert "mcp__skillgate__" in text
        assert "`afinar` (was `skillgate`)" in text


def test_readme_has_rename_note() -> None:
    text = README.read_text(encoding="utf-8")
    assert "Afinar AI (formerly Skill Gate)" in text
    section_start = text.find("## Renamed from Skill Gate")
    assert section_start >= 0
    section = text[section_start : text.find("\n## ", section_start + 1)]
    for needle in (
        "`afinar`",
        "SKILLGATE_*",
        "`.skillgate/`",
        "skillgate.yaml",
        "~/.skillgate",
        "mcp__afinar__",
        "pip install -U skillgate-ai",
        "pip install afinar",
    ):
        assert needle in section, needle
    assert "skill-gate-ai.app" not in text


OLD_REPO = "vigneshm1995personal/skillgate"
NEW_REPO = "vigneshm1995personal/afinar"
RENAMED_REPO_FILES = (
    "pyproject.toml",
    "docs/judge.md",
    "docs/quickstart.md",
    "plugin/README.md",
    "plugin/.claude-plugin/plugin.json",
    "plugin/.cursor-plugin/plugin.json",
    "shim/skillgate-ai/pyproject.toml",
    "shim/skillgate-ai/README.md",
    "Dockerfile",
    "web/src/components/marketing/marketing-footer.tsx",
    "web/src/components/marketing/terms-page.tsx",
)


def test_current_files_use_renamed_repo_path() -> None:
    for rel in RENAMED_REPO_FILES:
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert OLD_REPO not in text, rel
        assert NEW_REPO in text, rel


def test_action_docs_use_renamed_repo() -> None:
    for path in (QUICKSTART, ROOT / "docs" / "judge.md"):
        text = path.read_text(encoding="utf-8")
        assert f"uses: {NEW_REPO}@v1" in text, path.name
        assert f"uses: {OLD_REPO}@v1" not in text, path.name


def test_readme_action_points_at_renamed_repo() -> None:
    text = README.read_text(encoding="utf-8")
    start = text.index("## GitHub Action")
    end = text.index("## Renamed from Skill Gate")
    section = text[start:end]
    block = section.split("```yaml", 1)[1].split("```", 1)[0]
    assert f"- uses: {NEW_REPO}@v1" in block
    assert OLD_REPO not in block
    after_block = section.split("```yaml", 1)[1].split("```", 1)[1]
    tick = chr(96)
    assert (
        f"Change {tick}uses: {OLD_REPO}@v1{tick} to {tick}uses: {NEW_REPO}@v1{tick}" in after_block
    )
    assert "still redirects" in after_block
    assert text.count(OLD_REPO) == 1


def test_docker_clone_enters_afinar_folder() -> None:
    for path in (README, QUICKSTART):
        text = path.read_text(encoding="utf-8")
        assert f"git clone https://github.com/{NEW_REPO}.git\ncd afinar\n" in text, path.name
        assert "cd skillgate" not in text, path.name
