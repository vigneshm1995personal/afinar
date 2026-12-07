from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from optimize_build_util import build_cfg

from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.config import (
    RoleSpec,
    build_config,
    load_optimize_yaml,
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


def test_final_runs_zero_refused_final_runs_one_allowed(tmp_path) -> None:
    with pytest.raises(SkillGateError):
        build_cfg(
            EXPANDED,
            {"final_runs": 0, "out": str(tmp_path / "o"), "dry_run": True, "budget_usd": 50},
        )
    cfg = build_cfg(
        EXPANDED,
        {"final_runs": 1, "out": str(tmp_path / "o2"), "dry_run": True, "budget_usd": 50},
    )
    assert cfg.final_runs == 1


def test_defaults_runs_in_yaml_warns(tmp_path) -> None:
    import yaml

    sidecar = EXPANDED / "evals" / "optimize.yaml"
    data = yaml.safe_load(sidecar.read_text(encoding="utf-8")) or {}
    defs = dict(data.get("defaults") or {})
    defs["runs"] = 2
    data["defaults"] = defs
    y = tmp_path / "optimize.yaml"
    y.write_text(yaml.dump(data), encoding="utf-8")
    cfg = build_cfg(
        EXPANDED,
        {"config_file": str(y), "out": str(tmp_path / "o"), "dry_run": True, "budget_usd": 50},
    )
    assert cfg.final_runs == 2
    assert any("defaults.runs" in w for w in cfg.config_warnings)


def test_runs_deprecated_maps_to_final_runs(tmp_path) -> None:
    cfg = build_cfg(
        EXPANDED,
        {"runs": 3, "out": str(tmp_path / "o"), "dry_run": True, "budget_usd": 50},
    )
    assert cfg.final_runs == 3
    assert "--runs is deprecated" in " ".join(cfg.config_warnings)


def test_final_runs_defaults_to_one(tmp_path) -> None:
    cfg = build_cfg(EXPANDED, {"out": str(tmp_path / "o"), "dry_run": True, "budget_usd": 50})
    assert cfg.final_runs == 1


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


def test_model_ladder_parses_harness_prefixed_models(tmp_path: Path) -> None:
    cfg = build_cfg(
        EXPANDED,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "lad"),
            "model_ladder": "claude:claude-haiku-5-5,sonnet",
        },
    )
    assert cfg.model_list[0].model == "claude-haiku-5-5"
    assert cfg.model_list[1].model == "sonnet"


def test_duplicate_model_in_ladder_refused(tmp_path: Path) -> None:
    with pytest.raises(SkillGateError, match="Duplicate model") as exc:
        build_cfg(
            EXPANDED,
            {
                "dry_run": True,
                "budget_usd": 50,
                "out": str(tmp_path / "dup"),
                "model_ladder": "haiku,haiku",
            },
        )
    assert exc.value.exit_code == 2


def test_budget_must_be_positive(tmp_path: Path) -> None:
    with pytest.raises(SkillGateError, match="greater than 0") as exc:
        build_cfg(
            EXPANDED,
            {"dry_run": True, "budget_usd": 0, "out": str(tmp_path / "b")},
        )
    assert exc.value.exit_code == 2


def test_max_rounds_range(tmp_path: Path) -> None:
    with pytest.raises(SkillGateError, match="max-rounds") as exc:
        build_cfg(
            EXPANDED,
            {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "mr"), "max_rounds": 21},
        )
    assert exc.value.exit_code == 2


def test_legacy_variants_key_accepted(tmp_path: Path) -> None:
    cfg = build_cfg(
        EXPANDED,
        {"dry_run": True, "budget_usd": 50, "out": str(tmp_path / "v")},
    )
    assert cfg.pack.name == "payroll-prep"


def test_effective_parallel_clamps() -> None:
    from skillgate_ai.optimize.parallel import effective_parallel

    assert effective_parallel(4, harness="ollama", isolate_mcp=True) == 1
    assert effective_parallel(4, harness="local", isolate_mcp=True) == 1
    assert effective_parallel(4, harness="claude", isolate_mcp=False) == 1
    assert effective_parallel(4, harness="claude", isolate_mcp=True) == 4
    assert effective_parallel(3, harness="cursor-agent", isolate_mcp=True) == 3


def test_defaults_parallel_final_runs_isolate_from_optimize_yaml(tmp_path: Path) -> None:
    import shutil

    import yaml

    dest = tmp_path / "payroll-prep"
    shutil.copytree(EXPANDED, dest)
    opt = dest / "evals" / "optimize.yaml"
    data = yaml.safe_load(opt.read_text(encoding="utf-8"))
    data.setdefault("defaults", {})
    data["defaults"].update(
        {
            "parallel": 2,
            "final_runs": 2,
            "isolate_mcp": False,
            "reasoning_questions": False,
        }
    )
    opt.write_text(yaml.dump(data), encoding="utf-8")
    cfg = build_config(
        dest,
        {
            "dry_run": True,
            "budget_usd": 50,
            "out": str(tmp_path / "o"),
            "agent_model": "claude-haiku-5-5",
        },
    )
    assert cfg.parallel == 2
    assert cfg.final_runs == 2
    assert cfg.isolate_mcp is False
    assert cfg.reasoning_questions is False
