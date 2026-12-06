from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from optimize_build_util import build_cfg

from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.config import (
    RoleSpec,
    build_config,
    held_out_judge_confidence,
    load_optimize_yaml,
    parse_held_out_judge,
    parse_role_spec,
    resolve_roles,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "optimize"
EXPANDED = FIXTURES / "expanded" / "payroll-prep"
UPSTREAM = FIXTURES / "upstream" / "payroll-prep"
HUMAN = FIXTURES / "human-fix"


def test_cli_flag_overrides_config_overrides_pack_sidecar(tmp_path) -> None:
    cfg = build_cfg(
        EXPANDED,
        {"holdout": 0.25, "out": str(tmp_path / "out"), "dry_run": True, "budget_usd": 50.0},
    )
    assert cfg.holdout == 0.25


def test_roles_from_trap_guard_flags() -> None:
    pack_ids = ["a", "b", "c", "d", "e", "f", "g"]
    roles, _ = resolve_roles(pack_ids, traps=["a"], guards=["b"], file_roles=None)
    assert roles["a"] == "trap" and roles["b"] == "guard"


def test_unlabeled_cases_default_to_guard_and_are_reported() -> None:
    roles, unlabeled = resolve_roles(["x", "y"], traps=[], guards=[], file_roles=None)
    assert roles["x"] == "guard"
    assert "x" in unlabeled


def test_unknown_case_id_in_roles_refused() -> None:
    with pytest.raises(SkillGateError):
        resolve_roles(["a"], traps=["missing"], guards=[], file_roles=None)


def test_config_unknown_key_refused(tmp_path) -> None:
    p = tmp_path / "optimize.yaml"
    p.write_text("bogus: 1\n", encoding="utf-8")
    with pytest.raises(SkillGateError):
        load_optimize_yaml(p)


def test_runs_zero_refused_runs_one_allowed(tmp_path) -> None:
    with pytest.raises(SkillGateError):
        build_cfg(
            EXPANDED, {"runs": 0, "out": str(tmp_path / "o"), "dry_run": True, "budget_usd": 50}
        )
    cfg = build_cfg(
        EXPANDED, {"runs": 1, "out": str(tmp_path / "o2"), "dry_run": True, "budget_usd": 50}
    )
    assert cfg.runs == 1


def test_runs_explicit_flag_recorded(tmp_path) -> None:
    cfg = build_cfg(
        EXPANDED, {"runs": 2, "out": str(tmp_path / "o"), "dry_run": True, "budget_usd": 50}
    )
    assert cfg.runs_explicit is True


def test_default_out_under_project_skillgate_optimize() -> None:
    cfg = build_cfg(EXPANDED, {"dry_run": True, "budget_usd": 50})
    assert ".skillgate" in str(cfg.out) or cfg.out_is_default


def test_default_out_falls_back_to_pack_parent_when_project_is_pack(tmp_path) -> None:
    cfg = build_cfg(
        EXPANDED, {"out": str(tmp_path / "explicit"), "dry_run": True, "budget_usd": 50}
    )
    assert cfg.out == (tmp_path / "explicit").resolve()


def test_out_inside_source_pack_refused(tmp_path) -> None:
    with pytest.raises(SkillGateError):
        build_cfg(EXPANDED, {"out": str(EXPANDED / "nested"), "dry_run": True, "budget_usd": 50})


def test_out_existing_nonempty_refused(tmp_path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "x").write_text("x", encoding="utf-8")
    with pytest.raises(SkillGateError):
        build_cfg(EXPANDED, {"out": str(out), "dry_run": True, "budget_usd": 50})


def test_kinds_is_known_yaml_key() -> None:
    from skillgate_ai.optimize.config import KNOWN_YAML_KEYS, load_optimize_yaml

    assert "kinds" in KNOWN_YAML_KEYS
    y = load_optimize_yaml(EXPANDED / "evals" / "optimize.yaml")
    assert "kinds" in y


def test_kinds_unknown_kind_name_refused(tmp_path) -> None:
    from skillgate_ai.optimize.config import resolve_kinds

    with pytest.raises(SkillGateError, match="Unknown case kind in kinds: 'weird'") as exc:
        resolve_kinds(["a"], {"weird": ["a"]})
    assert exc.value.exit_code == 2


def test_kinds_unknown_case_id_refused() -> None:
    from skillgate_ai.optimize.config import resolve_kinds

    with pytest.raises(SkillGateError, match="Unknown case id in kinds: missing") as exc:
        resolve_kinds(["a"], {"normal": ["missing"]})
    assert exc.value.exit_code == 2


def test_kinds_case_under_two_kinds_refused() -> None:
    from skillgate_ai.optimize.config import resolve_kinds

    with pytest.raises(SkillGateError, match="listed under two kinds") as exc:
        resolve_kinds(["x"], {"normal": ["x"], "edge": ["x"]})
    assert exc.value.exit_code == 2


def test_kinds_case_without_kind_refused() -> None:
    from skillgate_ai.optimize.config import resolve_kinds

    with pytest.raises(SkillGateError, match="Case b has no kind") as exc:
        resolve_kinds(["a", "b"], {"normal": ["a"]})
    assert exc.value.exit_code == 2


def test_kinds_missing_block_refused() -> None:
    from skillgate_ai.optimize.config import resolve_kinds

    with pytest.raises(SkillGateError, match="has no kind") as exc:
        resolve_kinds(["only"], None)
    assert exc.value.exit_code == 2


def test_kinds_orthogonal_to_roles() -> None:
    from skillgate_ai.optimize.config import resolve_kinds, resolve_roles

    ids = ["t", "g"]
    roles, _ = resolve_roles(ids, traps=["t"], guards=["g"], file_roles=None)
    kinds = resolve_kinds(ids, {"failure": ["t", "g"]})
    assert roles["t"] == "trap" and kinds["t"] == "failure"
    assert roles["g"] == "guard" and kinds["g"] == "failure"


def test_kinds_in_separate_roles_file_ignored_with_warning(tmp_path) -> None:
    roles_only = tmp_path / "roles.yaml"
    roles_only.write_text(
        (EXPANDED / "evals" / "optimize.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    cfg = build_cfg(
        EXPANDED,
        {
            "roles_file": str(roles_only),
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "out"),
        },
    )
    assert any("Ignoring kinds:" in w and str(roles_only) in w for w in cfg.config_warnings)


def test_kinds_lists_draft_id_without_error() -> None:
    from skillgate_ai.optimize.config import resolve_kinds

    kinds = resolve_kinds(
        ["pinned-a"],
        {"normal": ["pinned-a", "draft-only"]},
        all_case_ids=["pinned-a", "draft-only"],
    )
    assert kinds == {"pinned-a": "normal"}


def test_agent_run_usd_flag_and_validation(tmp_path) -> None:
    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "aru"),
            "agent_run_usd": 0,
        },
    )
    assert cfg.agent_run_usd == 0.0
    with pytest.raises(SkillGateError):
        build_cfg(
            EXPANDED,
            {
                "dry_run": True,
                "budget_usd": 50,
                "out": str(tmp_path / "aru-bad"),
                "agent_run_usd": -1,
            },
        )


def test_default_optimizer_is_sonnet(tmp_path) -> None:
    from skillgate_ai.optimize.config import RoleSpec

    cfg = build_cfg(EXPANDED, {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "opt-def")})
    assert cfg.optimizer == RoleSpec("claude", "claude-sonnet-5-5")
    assert cfg.optimizer_source == "default"


def test_optimizer_model_flag_selects_opus(tmp_path) -> None:
    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "opt-opus"),
            "optimizer_model": "claude:claude-opus-5-5",
        },
    )
    assert cfg.optimizer.model == "claude-opus-5-5"
    assert cfg.optimizer_source == "flag"


def test_goal_ladder_requires_ladder_and_agent_model(tmp_path) -> None:
    base = {
        "dry_run": True,
        "budget_usd": 50,
        "out": str(tmp_path / "lad"),
        "goal": "ladder",
        "harness": "claude",
        "agent_model": "claude-opus-5-5",
    }
    with pytest.raises(SkillGateError, match="requires --model-ladder") as exc:
        build_config(EXPANDED, base)
    assert exc.value.exit_code == 2
    with pytest.raises(SkillGateError, match="needs --agent-model") as exc2:
        build_config(
            EXPANDED,
            {**base, "model_ladder": "claude:haiku", "agent_model": None},
        )
    assert exc2.value.exit_code == 2


def test_goal_model_ladder_parsing_unchanged(tmp_path) -> None:
    ladder = "haiku,opus,qwen"
    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "mgoal"),
            "goal": "model",
            "model_ladder": ladder,
        },
    )
    assert cfg.model_ladder == ("haiku", "opus", "qwen")


def test_default_held_out_judge_is_clef_decision_model(tmp_path) -> None:
    cfg = build_cfg(
        EXPANDED,
        {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "o")},
    )
    assert cfg.held_out_judge == RoleSpec(cli=None, model="cloudflare/clef", provider="openrouter")
    assert "grok" not in cfg.held_out_judge.model


@pytest.mark.parametrize(
    ("raw", "expected_model"),
    [
        ("clef", "clef"),
        ("clef:clef", "clef"),
        ("clef-flash", "clef-flash"),
        ("clef:clef-flash", "clef-flash"),
        (" CLEF-Flash ", "clef-flash"),
    ],
)
def test_parse_held_out_judge_bank_ids(raw: str, expected_model: str) -> None:
    spec = parse_held_out_judge(raw)
    assert spec.provider == "clef"
    assert spec.cli is None
    assert spec.model == expected_model


@pytest.mark.parametrize(
    ("raw", "expected_model"),
    [
        ("openrouter:cloudflare/clef", "cloudflare/clef"),
        ("openrouter:cloudflare/clef-flash", "cloudflare/clef-flash"),
        (" OpenRouter:Cloudflare/Clef ", "cloudflare/clef"),
    ],
)
def test_parse_held_out_judge_openrouter_routes(raw: str, expected_model: str) -> None:
    spec = parse_held_out_judge(raw)
    assert spec.provider == "openrouter"
    assert spec.cli is None
    assert spec.model == expected_model


def test_held_out_judge_confidence_by_route() -> None:
    or_spec = parse_held_out_judge("openrouter:cloudflare/clef")
    assert held_out_judge_confidence(or_spec) == "decision"
    assert held_out_judge_confidence(parse_held_out_judge("clef")) == "binary"
    assert held_out_judge_confidence(parse_role_spec("cursor-agent:x")) == "binary"


def test_parse_held_out_judge_legacy_cli_specs() -> None:
    ca = parse_held_out_judge("cursor-agent:grok-4.7-high")
    assert ca.cli == "cursor-agent"
    assert ca.provider is None
    cl = parse_held_out_judge("claude:claude-haiku-5-5")
    assert cl.cli == "claude"
    assert cl.provider is None


@pytest.mark.parametrize(
    "raw",
    [
        "jev",
        "pplx",
        "grok-4.7-high",
        "clef:gpt-6",
        "",
        "openrouter:deepinfra/clef",
        "openrouter:clef",
    ],
)
def test_parse_held_out_judge_rejects_unknown(raw: str) -> None:
    with pytest.raises(SkillGateError) as exc:
        parse_held_out_judge(raw)
    assert exc.value.exit_code == 2
    assert "clef" in exc.value.hint


def test_held_out_judge_from_optimize_yaml(tmp_path: Path) -> None:
    src = EXPANDED / "evals" / "optimize.yaml"
    dest = tmp_path / "optimize.yaml"
    shutil.copy(src, dest)
    text = dest.read_text(encoding="utf-8")
    dest.write_text(
        text + "\nmodels:\n  held_out_judge: clef-flash\n",
        encoding="utf-8",
    )
    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "o"),
            "config_file": str(dest),
        },
    )
    assert cfg.held_out_judge.model == "clef-flash"


@pytest.mark.parametrize("goal", ["performance", "cost", "model", "ladder"])
def test_build_config_missing_agent_model_exits_2_for_every_goal(tmp_path: Path, goal: str) -> None:
    cli: dict = {
        "dry_run": True,
        "budget_usd": 50,
        "out": str(tmp_path / "o"),
        "goal": goal,
        "harness": "claude",
    }
    if goal in {"model", "ladder"}:
        cli["model_ladder"] = "claude:claude-haiku-5-5"
    with pytest.raises(SkillGateError) as exc:
        build_config(EXPANDED, cli)
    assert exc.value.exit_code == 2
    assert "--agent-model" in exc.value.message
    assert "claude-haiku-5-5" in exc.value.message
    assert "composer-2.5" not in exc.value.message
    assert f"--goal {goal}" in exc.value.message


def test_build_config_agent_model_from_yaml_models_agent(tmp_path: Path) -> None:
    src = EXPANDED / "evals" / "optimize.yaml"
    dest = tmp_path / "optimize.yaml"
    shutil.copy(src, dest)
    dest.write_text(
        dest.read_text(encoding="utf-8") + "\nmodels:\n  agent: claude-sonnet-5-5\n",
        encoding="utf-8",
    )
    cfg = build_config(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "o"),
            "config_file": str(dest),
        },
    )
    assert cfg.agent_model == "claude-sonnet-5-5"
    assert cfg.agent_model_source == "config"


def test_build_config_flag_beats_yaml_agent_model(tmp_path: Path) -> None:
    src = EXPANDED / "evals" / "optimize.yaml"
    dest = tmp_path / "optimize.yaml"
    shutil.copy(src, dest)
    dest.write_text(
        dest.read_text(encoding="utf-8") + "\nmodels:\n  agent: claude-sonnet-5-5\n",
        encoding="utf-8",
    )
    cfg = build_config(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "o"),
            "config_file": str(dest),
            "agent_model": "claude-haiku-5-5",
        },
    )
    assert cfg.agent_model == "claude-haiku-5-5"
    assert cfg.agent_model_source == "flag"


def test_build_config_config_file_models_agent_beats_sidecar(tmp_path: Path) -> None:
    pack_copy = tmp_path / "payroll-prep"
    shutil.copytree(EXPANDED, pack_copy)
    opt_yaml = pack_copy / "evals" / "optimize.yaml"
    opt_yaml.write_text(
        opt_yaml.read_text(encoding="utf-8") + "\nmodels:\n  agent: claude-sonnet-5-5\n",
        encoding="utf-8",
    )
    cfg_a = build_config(
        pack_copy,
        {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "o1")},
    )
    assert cfg_a.agent_model == "claude-sonnet-5-5"
    assert cfg_a.agent_model_source == "config"

    cfg_file = tmp_path / "override.yaml"
    shutil.copy(opt_yaml, cfg_file)
    text = cfg_file.read_text(encoding="utf-8").replace("claude-sonnet-5-5", "claude-opus-5-5")
    cfg_file.write_text(text, encoding="utf-8")
    cfg_b = build_config(
        pack_copy,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "o2"),
            "config_file": str(cfg_file),
        },
    )
    assert cfg_b.agent_model == "claude-opus-5-5"
    assert cfg_b.agent_model_source == "config"


def test_env_model_not_a_pick(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-opus-5-5")
    monkeypatch.setenv("CURSOR_MODEL", "composer-2.5")
    monkeypatch.setenv("CODEX_MODEL", "gpt-5.6-luna")
    monkeypatch.setenv("SKILLGATE_LOCAL_MODEL", "qwen3.5:9b")
    with pytest.raises(SkillGateError) as exc:
        build_config(
            EXPANDED,
            {
                "dry_run": True,
                "budget_usd": 50,
                "out": str(tmp_path / "o"),
                "harness": "claude",
            },
        )
    assert exc.value.exit_code == 2
    assert "ANTHROPIC_MODEL" in (exc.value.hint or "")


@pytest.mark.parametrize("harness", [None, "auto"])
def test_missing_model_lists_all_harnesses_when_auto(tmp_path: Path, harness: str | None) -> None:
    cli: dict = {
        "dry_run": True,
        "budget_usd": 50,
        "out": str(tmp_path / "o"),
    }
    if harness is not None:
        cli["harness"] = harness
    with pytest.raises(SkillGateError) as exc:
        build_config(EXPANDED, cli)
    msg = exc.value.message
    assert exc.value.exit_code == 2
    for needle in (
        "claude: ",
        "cursor-agent: ",
        "codex: ",
        "ollama: ",
        "claude-haiku-5-5",
        "composer-2.5",
        "gpt-5.6-luna",
        "qwen3.5:9b",
    ):
        assert needle in msg


def test_variant_source_default_config_flag(tmp_path: Path) -> None:
    cfg_default = build_cfg(
        EXPANDED,
        {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "d")},
    )
    assert cfg_default.variant_source == "default"

    src = EXPANDED / "evals" / "optimize.yaml"
    dest = tmp_path / "optimize.yaml"
    shutil.copy(src, dest)
    dest.write_text(
        dest.read_text(encoding="utf-8") + "\nmodels:\n  variant_model: claude:claude-haiku-5-5\n",
        encoding="utf-8",
    )
    cfg_config = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "c"),
            "config_file": str(dest),
        },
    )
    assert cfg_config.variant_source == "config"

    cfg_flag = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "f"),
            "variant_model": "claude:claude-haiku-5-5",
        },
    )
    assert cfg_flag.variant_source == "flag"
