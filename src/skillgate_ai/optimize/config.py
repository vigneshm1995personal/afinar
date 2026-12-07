"""Optimize CLI configuration and role resolution."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, cast

import yaml

from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.agent_model import (
    AgentModelSource,
    ModelChoice,
    merge_yaml_models_with_cli,
    parse_model_list,
    resolve_agent_model,
    resolve_agent_run_usd,
)
from skillgate_ai.optimize.clef_grade import (
    DEFAULT_SECOND_JUDGE,
    SecondJudgeSpec,
    parse_second_judge,
)
from skillgate_ai.paths import config_root_for, is_skill_pack

DEFAULT_OPTIMIZER = "claude:claude-sonnet-5-5"
OptimizerSource = Literal["default", "config", "flag"]
ModelListSource = Literal["flag", "config", "none", "suggested"]
Role = Literal["trap", "guard"]
CaseKind = Literal["normal", "edge", "failure"]
_VALID_CASE_KINDS = frozenset({"normal", "edge", "failure"})


def _mapping(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


KNOWN_YAML_KEYS = frozenset(
    {
        "schema",
        "roles",
        "kinds",
        "models",
        "defaults",
        "model_ladder",
        "variants",
    }
)


@dataclass(frozen=True)
class RoleSpec:
    cli: Literal["claude", "cursor-agent"] | None
    model: str


@dataclass(frozen=True)
class OptimizeConfig:
    pack: Path
    final_runs: int
    budget_usd: float
    holdout: float
    seed: int
    min_cases: int
    max_rounds: int
    harness: str | None
    agent_model: str
    agent_model_source: AgentModelSource
    agent_run_usd: float | None
    timeout: int | None
    judge: str
    second_judge: SecondJudgeSpec
    optimizer: RoleSpec
    optimizer_source: OptimizerSource
    model_list: tuple[ModelChoice, ...]
    model_list_source: ModelListSource
    roles: Mapping[str, Role]
    roles_source: str
    kinds: Mapping[str, CaseKind]
    unlabeled_case_ids: tuple[str, ...]
    config_warnings: tuple[str, ...]
    out: Path
    out_is_default: bool
    dry_run: bool
    keep_sandbox: bool
    weakened_gates: tuple[str, ...]
    cache: bool = True
    cache_ttl_days: float = 7.0
    cursor_agent_bin: str = "agent"
    isolate_mcp: bool = True
    parallel: int = 3
    reasoning_questions: bool = True

    @property
    def runs(self) -> int:
        """Deprecated alias for final_runs (strict final-phase repeats)."""
        return self.final_runs


def parse_role_spec(raw: str) -> RoleSpec:
    text = (raw or "").strip()
    if not text:
        raise SkillGateError("Empty role spec.", exit_code=2)
    if ":" in text:
        cli_s, model = text.split(":", 1)
        if cli_s not in {"claude", "cursor-agent"}:
            raise SkillGateError(f"Unknown CLI in role spec: {cli_s}", exit_code=2)
        return RoleSpec(cli=cli_s, model=model.strip())  # type: ignore[arg-type]  # cli_s checked vs RoleSpec.cli Literal
    return RoleSpec(cli=None, model=text)


def load_optimize_yaml(path: Path) -> dict[str, object]:
    if not path.is_file():
        return {}
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise SkillGateError(
            f"Invalid YAML in {path}",
            hint="Fix the optimize config file.",
            exit_code=2,
        ) from exc
    if not isinstance(raw, dict):
        raise SkillGateError(f"{path} must be a YAML mapping.", exit_code=2)
    for key in raw:
        if key not in KNOWN_YAML_KEYS:
            raise SkillGateError(f"Unknown key in {path}: {key}", exit_code=2)
    return raw


def resolve_roles(
    case_ids: Sequence[str],
    *,
    traps: Sequence[str],
    guards: Sequence[str],
    file_roles: Mapping[str, Sequence[str]] | None,
) -> tuple[dict[str, Role], tuple[str, ...]]:
    roles: dict[str, Role] = {}
    ids = set(case_ids)
    if file_roles:
        for label, key in (("trap", "trap"), ("guard", "guard")):
            for cid in file_roles.get(key, ()) or ():
                if cid not in ids:
                    raise SkillGateError(
                        f"Unknown case id in roles: {cid}",
                        hint="Use ids from evals/cases.yaml.",
                        exit_code=2,
                    )
                roles[cid] = label  # type: ignore[assignment]  # trap/guard tuple literal
    for cid in traps:
        if cid not in ids:
            raise SkillGateError(f"Unknown --trap id: {cid}", exit_code=2)
        roles[cid] = "trap"
    for cid in guards:
        if cid not in ids:
            raise SkillGateError(f"Unknown --guard id: {cid}", exit_code=2)
        roles[cid] = "guard"
    unlabeled: list[str] = []
    for cid in case_ids:
        if cid not in roles:
            roles[cid] = "guard"
            unlabeled.append(cid)
    return roles, tuple(unlabeled)


def resolve_kinds(
    case_ids: Sequence[str],
    file_kinds: Mapping[str, Sequence[str]] | None,
    *,
    all_case_ids: Sequence[str] | None = None,
) -> dict[str, CaseKind]:
    if not file_kinds:
        missing = sorted(case_ids)
        if missing:
            raise SkillGateError(
                f"Case {missing[0]} has no kind. "
                "List every case under kinds: in evals/optimize.yaml.",
                hint=(
                    "Give every authored case a kind under kinds: in evals/optimize.yaml "
                    "(normal, edge or failure), with at least two cases of each kind. "
                    "A failure case feeds bad input that the skill must flag and refuse to compute."
                ),
                exit_code=2,
            )
        return {}
    ids = set(case_ids)
    pack_ids = set(all_case_ids) if all_case_ids is not None else ids
    kinds: dict[str, CaseKind] = {}
    for key, values in file_kinds.items():
        if key not in _VALID_CASE_KINDS:
            raise SkillGateError(
                f"Unknown case kind in kinds: '{key}'. Use normal, edge or failure.",
                exit_code=2,
            )
        label = cast(CaseKind, key)
        for cid in values or ():
            if cid not in pack_ids:
                raise SkillGateError(
                    f"Unknown case id in kinds: {cid}",
                    hint="Use ids from evals/cases.yaml.",
                    exit_code=2,
                )
            if cid not in ids:
                continue
            if cid in kinds:
                prior = kinds[cid]
                raise SkillGateError(
                    f"Case {cid} is listed under two kinds: {prior}, {label}.",
                    exit_code=2,
                )
            kinds[cid] = label
    for cid in sorted(case_ids):
        if cid not in kinds:
            raise SkillGateError(
                f"Case {cid} has no kind. List every case under kinds: in evals/optimize.yaml.",
                hint=(
                    "Give every authored case a kind under kinds: in evals/optimize.yaml "
                    "(normal, edge or failure), with at least two cases of each kind. "
                    "A failure case feeds bad input that the skill must flag and refuse to compute."
                ),
                exit_code=2,
            )
    return kinds


def default_out_dir(pack: Path, skill: str, now: datetime) -> Path:
    base = f"{skill}-{now:%Y%m%d-%H%M%S}"
    parent = default_project_for_pack(pack)
    out = parent / ".skillgate" / "optimize" / base
    n = 2
    while out.exists():
        out = parent / ".skillgate" / "optimize" / f"{base}-{n}"
        n += 1
    return out


def default_project_for_pack(pack: Path) -> Path:
    project = config_root_for(pack)
    pack_r = pack.resolve()
    proj_r = project.resolve()
    if proj_r == pack_r or str(pack_r).startswith(str(proj_r) + "/"):
        return pack_r.parent
    return proj_r


def _coerce_float(val: Any, default: float) -> float:
    if val is None:
        return default
    return float(val)


def _coerce_int(val: Any, default: int) -> int:
    if val is None:
        return default
    return int(val)


def build_config(pack: Path, cli: Mapping[str, Any]) -> OptimizeConfig:
    pack = pack.expanduser().resolve()
    if not is_skill_pack(pack):
        raise SkillGateError(
            f"Not a skill pack: {pack}",
            hint="Pass a folder with SKILL.md and evals/cases.yaml.",
            exit_code=2,
        )
    sidecar_path = pack / "evals" / "optimize.yaml"
    sidecar = load_optimize_yaml(sidecar_path) if sidecar_path.is_file() else {}
    config_path = cli.get("config_file")
    file_cfg: dict[str, object] = {}
    if config_path is not None:
        file_cfg = load_optimize_yaml(Path(config_path).expanduser().resolve())
    elif sidecar_path.is_file() and cli.get("config_file") is not False:
        file_cfg = sidecar

    roles_path = cli.get("roles_file") or sidecar_path
    roles_yaml: dict[str, object] = {}
    roles_yaml_path: Path | None = None
    if roles_path and Path(roles_path).is_file():
        roles_yaml_path = Path(roles_path).expanduser().resolve()
        roles_yaml = load_optimize_yaml(roles_yaml_path)

    defaults_block = _mapping(file_cfg.get("defaults")) or _mapping(sidecar.get("defaults"))
    deprecated_defaults_runs = False
    if cli.get("final_runs") is not None:
        final_runs = _coerce_int(cli.get("final_runs"), 1)
    elif cli.get("runs") is not None:
        final_runs = _coerce_int(cli.get("runs"), 1)
    elif defaults_block.get("final_runs") is not None:
        final_runs = _coerce_int(defaults_block.get("final_runs"), 1)
    elif defaults_block.get("runs") is not None:
        final_runs = _coerce_int(defaults_block.get("runs"), 1)
        deprecated_defaults_runs = True
    else:
        final_runs = 1
    if final_runs < 1 or final_runs > 10:
        raise SkillGateError("--final-runs must be between 1 and 10.", exit_code=2)

    budget_usd = _coerce_float(
        cli.get("budget_usd"),
        _coerce_float(
            _mapping(file_cfg.get("defaults")).get("budget"),
            _coerce_float(_mapping(sidecar.get("defaults")).get("budget"), 5.0),
        ),
    )
    if budget_usd <= 0:
        raise SkillGateError("--budget must be greater than 0.", exit_code=2)

    holdout = _coerce_float(
        cli.get("holdout"), _coerce_float(_mapping(file_cfg.get("defaults")).get("holdout"), 0.3)
    )
    if not 0.1 <= holdout <= 0.5:
        raise SkillGateError("--holdout must be between 0.1 and 0.5.", exit_code=2)

    seed = _coerce_int(
        cli.get("seed"), _coerce_int(_mapping(file_cfg.get("defaults")).get("seed"), 0)
    )
    min_cases = _coerce_int(
        cli.get("min_cases"), _coerce_int(_mapping(file_cfg.get("defaults")).get("min_cases"), 6)
    )
    if min_cases < 4 or min_cases > 100:
        raise SkillGateError("--min-cases must be between 4 and 100.", exit_code=2)

    weakened: list[str] = []
    if min_cases < 6:
        weakened.append(f"min_cases={min_cases}")

    max_rounds = _coerce_int(
        cli.get("max_rounds"),
        _coerce_int(_mapping(file_cfg.get("defaults")).get("max_rounds"), 6),
    )
    if max_rounds < 0 or max_rounds > 20:
        raise SkillGateError("--max-rounds must be between 0 and 20.", exit_code=2)

    sidecar_models = _mapping(sidecar.get("models"))
    file_models = _mapping(file_cfg.get("models"))
    models, optimizer_source = merge_yaml_models_with_cli(cli, sidecar_models, file_models)

    optimizer = parse_role_spec(str(models.get("optimizer", DEFAULT_OPTIMIZER)))

    model_list_source: ModelListSource = "none"
    ladder_raw: object | None = None
    if cli.get("model_ladder"):
        ladder_raw = cli.get("model_ladder")
        model_list_source = "flag"
    elif file_cfg.get("model_ladder"):
        ladder_raw = file_cfg.get("model_ladder")
        model_list_source = "config"
    elif sidecar.get("model_ladder"):
        ladder_raw = sidecar.get("model_ladder")
        model_list_source = "config"
    model_list = parse_model_list(ladder_raw) if ladder_raw else ()

    agent_model, agent_model_source = resolve_agent_model(cli, models, harness=cli.get("harness"))

    out_is_default = cli.get("out") is None
    warnings: list[str] = []
    if cli.get("runs") is not None:
        warnings.append("--runs is deprecated; use --final-runs")
    if deprecated_defaults_runs:
        warnings.append("defaults.runs in optimize config is deprecated; use defaults.final_runs")
    project = default_project_for_pack(pack)
    if project != config_root_for(pack):
        warnings.append("Default output dir uses pack parent (pack is the config root).")
    out = (
        Path(cli["out"]).expanduser().resolve()
        if cli.get("out")
        else default_out_dir(pack, pack.name, datetime.now())
    )
    _validate_out_dir(pack, out, project)

    from skillgate_ai.case_pack.store import load_case_pack

    loaded = load_case_pack(pack)
    if loaded is None:
        raise SkillGateError("This pack has no evals/cases.yaml.", exit_code=2)
    case_ids = [c.id for c in loaded.cases if c.status == "pinned"]
    all_case_ids = [c.id for c in loaded.cases]
    raw_roles = _mapping(roles_yaml.get("roles")) if roles_yaml else {}
    file_roles = cast(Mapping[str, Sequence[str]] | None, raw_roles or None)
    roles, unlabeled = resolve_roles(
        case_ids,
        traps=tuple(cli.get("trap") or ()),
        guards=tuple(cli.get("guard") or ()),
        file_roles=file_roles,
    )
    kinds_source = file_cfg if config_path is not None else sidecar
    raw_kinds = _mapping(kinds_source.get("kinds"))
    file_kinds = cast(Mapping[str, Sequence[str]] | None, raw_kinds or None)
    if roles_yaml.get("kinds") is not None and roles_yaml_path is not None:
        rp = roles_yaml_path.resolve()
        ks_path = (pack / "evals" / "optimize.yaml").resolve()
        if config_path is not None:
            ks_path = Path(config_path).expanduser().resolve()
        if rp != ks_path:
            warnings.append(
                f"Ignoring kinds: in {roles_yaml_path} (kinds come from the optimize config)."
            )
    kinds = resolve_kinds(case_ids, file_kinds, all_case_ids=all_case_ids)

    agent_run_usd = resolve_agent_run_usd(cli, file_cfg, sidecar)

    cache_raw = cli.get("cache")
    if cache_raw is None:
        cr = _mapping(file_cfg.get("defaults")).get("cache")
        if cr is None:
            cr = _mapping(sidecar.get("defaults")).get("cache")
        cache = True if cr is None else bool(cr)
    else:
        cache = bool(cache_raw)

    ttl_raw = cli.get("cache_ttl_days")
    if ttl_raw is None:
        ttl_raw = _mapping(file_cfg.get("defaults")).get(
            "cache_ttl_days", _mapping(sidecar.get("defaults")).get("cache_ttl_days", 7.0)
        )
    cache_ttl_days = _coerce_float(ttl_raw, 7.0)
    if not 0 < cache_ttl_days <= 365:
        raise SkillGateError("--cache-ttl-days must be between 0 and 365.", exit_code=2)

    from skillgate_ai.optimize.isolation import resolve_isolate_mcp

    # AFINAR_ISOLATE_MCP (then SKILLGATE_ISOLATE_MCP) when cli/yaml omit isolate_mcp.
    isolate_mcp = resolve_isolate_mcp(cli=cli, defaults=defaults_block)
    if "parallel" in cli and cli.get("parallel") is not None:
        parallel = _coerce_int(cli.get("parallel"), 3)
    else:
        parallel = _coerce_int(defaults_block.get("parallel"), 3)
    if parallel < 1 or parallel > 4:
        raise SkillGateError("--parallel must be between 1 and 4.", exit_code=2)
    reasoning_questions = bool(defaults_block.get("reasoning_questions", True))
    if cli.get("reasoning_questions") is not None:
        reasoning_questions = bool(cli.get("reasoning_questions"))

    return OptimizeConfig(
        pack=pack,
        final_runs=final_runs,
        budget_usd=budget_usd,
        holdout=holdout,
        seed=seed,
        min_cases=min_cases,
        max_rounds=max_rounds,
        harness=cli.get("harness"),
        agent_model=agent_model,
        agent_model_source=agent_model_source,
        agent_run_usd=agent_run_usd,
        timeout=_coerce_int(cli.get("timeout"), 0) if cli.get("timeout") is not None else None,
        judge=str(cli.get("judge") or models.get("train_judge") or "jev"),
        second_judge=parse_second_judge(str(cli.get("second_judge") or DEFAULT_SECOND_JUDGE)),
        optimizer=optimizer,
        optimizer_source=optimizer_source,
        model_list=model_list,
        model_list_source=model_list_source,
        roles=roles,
        roles_source=str(roles_path) if roles_path else "",
        kinds=kinds,
        unlabeled_case_ids=unlabeled,
        config_warnings=tuple(warnings),
        out=out,
        out_is_default=out_is_default,
        dry_run=bool(cli.get("dry_run")),
        keep_sandbox=bool(cli.get("keep_sandbox")),
        weakened_gates=tuple(weakened),
        cache=cache,
        cache_ttl_days=cache_ttl_days,
        cursor_agent_bin=str(cli.get("cursor_agent_bin") or "agent"),
        isolate_mcp=isolate_mcp,
        parallel=parallel,
        reasoning_questions=reasoning_questions,
    )


def _validate_out_dir(pack: Path, out: Path, project: Path) -> None:
    pack_r = pack.resolve()
    out_r = out.resolve()
    if str(out_r).startswith(str(pack_r) + "/") or out_r == pack_r:
        raise SkillGateError(
            "--out must not be inside the source pack.",
            exit_code=2,
        )
    if out_r.exists() and any(out_r.iterdir()):
        raise SkillGateError(
            f"--out already exists and is not empty: {out}",
            exit_code=2,
        )
