"""Optimize CLI configuration and role resolution."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, cast

import yaml

from skillgate_ai.errors import SkillGateError
from skillgate_ai.optimize.ladder_config import (
    LadderRung,
    parse_ladder_rung,  # noqa: F401
    parse_ladder_rungs,
)
from skillgate_ai.paths import config_root_for, is_skill_pack

DEFAULT_OPTIMIZER = "claude:claude-sonnet-5-5"
OptimizerSource = Literal["default", "config", "flag"]
AgentModelSource = Literal["flag", "config"]

Goal = Literal["performance", "cost", "model", "ladder"]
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


DEFAULT_HELD_OUT_JUDGE = "openrouter:cloudflare/clef"
HELD_OUT_BANK_IDS: dict[str, tuple[str, str]] = {
    "openrouter:cloudflare/clef": ("openrouter", "cloudflare/clef"),
    "openrouter:cloudflare/clef-flash": ("openrouter", "cloudflare/clef-flash"),
    "clef": ("clef", "clef"),
    "clef:clef": ("clef", "clef"),
    "clef-flash": ("clef", "clef-flash"),
    "clef:clef-flash": ("clef", "clef-flash"),
}
HELD_OUT_JUDGE_HINT = (
    "Use openrouter:cloudflare/clef (default) or openrouter:cloudflare/clef-flash, "
    "or clef / clef-flash via Cloudflare directly. "
    "claude:<model> and cursor-agent:<model> still work as opt-in reasoning judges."
)


@dataclass(frozen=True)
class RoleSpec:
    cli: Literal["claude", "cursor-agent"] | None
    model: str
    provider: str | None = None


@dataclass(frozen=True)
class OptimizeConfig:
    pack: Path
    goal: Goal
    runs: int
    runs_explicit: bool
    budget_usd: float | None
    budget_tokens: int | None
    holdout: float
    seed: int
    min_cases: int
    patience: int
    max_rounds: int
    turns_per_round: int
    max_diff_lines: int
    max_diff_ratio: float
    min_effect: float
    overfit_gap: float
    min_saving: float
    target_saving: float
    harness: str | None
    agent_model: str | None
    timeout: int | None
    judge: str
    held_out_judge: RoleSpec
    optimizer: RoleSpec
    variant_model: RoleSpec
    model_ladder: tuple[str, ...]
    place_equivalents: tuple[tuple[str, ...], ...]
    roles: Mapping[str, Role]
    roles_source: str
    kinds: Mapping[str, CaseKind]
    unlabeled_case_ids: tuple[str, ...]
    config_warnings: tuple[str, ...]
    candidate_path: Path | None
    out: Path
    out_is_default: bool
    dry_run: bool
    keep_sandbox: bool
    weakened_gates: tuple[str, ...]
    agent_run_usd: float | None = None
    screen: bool = True
    cache: bool = True
    cache_ttl_days: float = 7.0
    adaptive_repeats: bool = True
    optimizer_source: OptimizerSource = "default"
    variant_source: OptimizerSource = "default"
    agent_model_source: AgentModelSource = "flag"
    cursor_agent_bin: str = "agent"
    ladder_rungs: tuple[LadderRung, ...] = ()
    refix_per_rung: bool = False


def parse_role_spec(raw: str) -> RoleSpec:
    text = (raw or "").strip()
    if not text:
        raise SkillGateError("Empty role spec.", exit_code=2)
    if ":" in text:
        cli_s, model = text.split(":", 1)
        if cli_s not in {"claude", "cursor-agent"}:
            raise SkillGateError(f"Unknown CLI in role spec: {cli_s}", exit_code=2)
        return RoleSpec(cli=cli_s, model=model.strip())  # type: ignore[arg-type]  # CLI slug from user YAML
    return RoleSpec(cli=None, model=text)


def parse_held_out_judge(raw: str) -> RoleSpec:
    text = (raw or "").strip()
    low = text.lower()
    if low in HELD_OUT_BANK_IDS:
        provider, model = HELD_OUT_BANK_IDS[low]
        return RoleSpec(cli=None, model=model, provider=provider)
    if low.startswith("claude:") or low.startswith("cursor-agent:"):
        return parse_role_spec(text)
    raise SkillGateError(
        f"Unknown held-out judge: {text or '(empty)'}.",
        hint=HELD_OUT_JUDGE_HINT,
        exit_code=2,
    )


def held_out_judge_kind(spec: RoleSpec) -> Literal["decision", "reasoning"]:
    return "decision" if spec.provider is not None else "reasoning"


def held_out_judge_confidence(spec: RoleSpec) -> Literal["decision", "binary"]:
    return "decision" if spec.provider == "openrouter" else "binary"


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
                roles[cid] = label  # type: ignore[assignment]  # trap|guard label from YAML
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


def _missing_agent_model_error(goal: str, harness: str | None) -> SkillGateError:
    from skillgate_ai.config import get_llm_config
    from skillgate_ai.optimize.prices import (
        AGENT_HARNESS_NAMES,
        resolve_harness_name,
        supported_models_for_harness,
    )

    raw = (harness or "").strip().lower()
    name = "" if raw in {"", "auto"} else resolve_harness_name(raw, get_llm_config())
    models = supported_models_for_harness(name)
    if models:
        listing = f"Supported models for {name}: {', '.join(models)}."
    else:
        listing = (
            "Supported models: "
            + "; ".join(
                f"{h}: {', '.join(supported_models_for_harness(h))}" for h in AGENT_HARNESS_NAMES
            )
            + "."
        )
    return SkillGateError(
        f"--goal {goal} needs --agent-model (the reference/agent-under-test model) "
        f"or models.agent in evals/optimize.yaml. {listing}",
        hint=(
            "ANTHROPIC_MODEL, CURSOR_MODEL, CODEX_MODEL, SKILLGATE_LOCAL_MODEL and the "
            "Claude CLI default are not used as the optimize agent model."
        ),
        exit_code=2,
    )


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

    goal = str(
        cli.get("goal")
        or _mapping(file_cfg.get("defaults")).get("goal")
        or _mapping(sidecar.get("defaults")).get("goal")
        or "performance"
    )
    if goal not in {"performance", "cost", "model", "ladder"}:
        raise SkillGateError(f"Invalid --goal: {goal}", exit_code=2)

    if "runs_explicit" in cli:
        runs_explicit = bool(cli["runs_explicit"])
    else:
        runs_explicit = cli.get("runs") is not None
        if not runs_explicit:
            runs_explicit = bool(
                _mapping(file_cfg.get("defaults")).get("runs") is not None
                or _mapping(sidecar.get("defaults")).get("runs") is not None
            )
    runs = _coerce_int(
        cli.get("runs"),
        _coerce_int(
            _mapping(file_cfg.get("defaults")).get("runs"),
            _coerce_int(_mapping(sidecar.get("defaults")).get("runs"), 3),
        ),
    )
    if runs < 1 or runs > 10:
        raise SkillGateError("--runs must be between 1 and 10.", exit_code=2)

    budget_raw = cli.get("budget_usd")
    if budget_raw is None:
        budget_raw = _mapping(file_cfg.get("defaults")).get(
            "budget", _mapping(sidecar.get("defaults")).get("budget", 5.0)
        )
    budget_usd = None if _coerce_float(budget_raw, 0) == 0 else _coerce_float(budget_raw, 0)

    budget_tokens = cli.get("budget_tokens")
    if budget_tokens is None:
        bt = _mapping(file_cfg.get("defaults")).get("budget_tokens")
        budget_tokens = _coerce_int(bt, 0) if bt is not None else None

    if budget_usd is None and budget_tokens is None:
        raise SkillGateError(
            "Budget USD is 0; set --budget-tokens for a token cap.",
            exit_code=2,
        )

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

    max_diff_ratio = _coerce_float(
        cli.get("max_diff_ratio"),
        _coerce_float(
            _mapping(file_cfg.get("defaults")).get("max_diff_ratio"),
            0.35 if goal == "cost" else 0.15,
        ),
    )

    sidecar_models = _mapping(sidecar.get("models"))
    file_models = _mapping(file_cfg.get("models"))
    models = dict(sidecar_models)
    models.update(file_models)
    optimizer_source: OptimizerSource = "default"
    if "optimizer" in file_models or "optimizer" in sidecar_models:
        optimizer_source = "config"
    if cli.get("optimizer_model"):
        models["optimizer"] = cli["optimizer_model"]
        optimizer_source = "flag"
    variant_source: OptimizerSource = "default"
    if "variant_model" in file_models or "variant_model" in sidecar_models:
        variant_source = "config"
    if cli.get("held_out_judge"):
        models["held_out_judge"] = cli["held_out_judge"]
    if cli.get("variant_model"):
        models["variant_model"] = cli["variant_model"]
        variant_source = "flag"

    optimizer = parse_role_spec(str(models.get("optimizer", DEFAULT_OPTIMIZER)))
    held_out_judge = parse_held_out_judge(str(models.get("held_out_judge", DEFAULT_HELD_OUT_JUDGE)))
    variant_model = parse_role_spec(str(models.get("variant_model", "claude:claude-haiku-5-5")))

    ladder_raw = (
        cli.get("model_ladder") or file_cfg.get("model_ladder") or sidecar.get("model_ladder")
    )
    ladder: tuple[str, ...] = tuple()
    if ladder_raw:
        if isinstance(ladder_raw, str):
            ladder = tuple(x.strip() for x in ladder_raw.split(",") if x.strip())
        elif isinstance(ladder_raw, list):
            ladder = tuple(str(x) for x in ladder_raw)
    if goal == "model" and not ladder:
        raise SkillGateError(
            "--goal model requires --model-ladder or model_ladder in config.",
            exit_code=2,
        )

    ladder_rungs = parse_ladder_rungs(ladder, goal=goal)
    if goal == "ladder" and not ladder_rungs:
        raise SkillGateError(
            "--goal ladder requires --model-ladder or model_ladder in config.",
            exit_code=2,
        )
    agent_model = str(cli.get("agent_model") or "").strip()
    agent_model_source: AgentModelSource = "flag"
    if not agent_model:
        yaml_agent = models.get("agent")
        agent_model = str(yaml_agent).strip() if yaml_agent is not None else ""
        agent_model_source = "config"
    if not agent_model:
        raise _missing_agent_model_error(goal, cli.get("harness"))
    refix_per_rung = bool(cli.get("refix_per_rung"))

    variants_cfg = _mapping(sidecar.get("variants")) or _mapping(file_cfg.get("variants"))
    eq_raw = variants_cfg.get("equivalents")
    eq: list[object] = eq_raw if isinstance(eq_raw, list) else []
    place_equivalents = tuple(tuple(str(x) for x in row) for row in eq if isinstance(row, list))

    out_is_default = cli.get("out") is None
    warnings: list[str] = []
    project = default_project_for_pack(pack)
    if project != config_root_for(pack):
        warnings.append("Default output dir uses pack parent (pack is the config root).")
    out = (
        Path(cli["out"]).expanduser().resolve()
        if cli.get("out")
        else default_out_dir(pack, pack.name, datetime.now())
    )
    _validate_out_dir(pack, out, project)

    candidate_path = None
    if cli.get("candidate"):
        candidate_path = Path(cli["candidate"]).expanduser().resolve()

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

    screen_raw = cli.get("screen")
    if screen_raw is None:
        sr = _mapping(file_cfg.get("defaults")).get("screen")
        if sr is None:
            sr = _mapping(sidecar.get("defaults")).get("screen")
        screen = True if sr is None else bool(sr)
    else:
        screen = bool(screen_raw)

    agent_run_usd_raw = cli.get("agent_run_usd")
    if agent_run_usd_raw is None:
        ar = _mapping(file_cfg.get("defaults")).get("agent_run_usd")
        if ar is None:
            ar = _mapping(sidecar.get("defaults")).get("agent_run_usd")
        agent_run_usd_raw = ar
    agent_run_usd: float | None
    if agent_run_usd_raw is not None:
        agent_run_usd = _coerce_float(agent_run_usd_raw, 0)
        if agent_run_usd < 0 or agent_run_usd > 50:
            raise SkillGateError("--agent-run-usd must be between 0 and 50.", exit_code=2)
    else:
        agent_run_usd = None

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

    adapt_raw = cli.get("adaptive_repeats")
    if adapt_raw is None:
        ar = _mapping(file_cfg.get("defaults")).get("adaptive_repeats")
        if ar is None:
            ar = _mapping(sidecar.get("defaults")).get("adaptive_repeats")
        adaptive_repeats = True if ar is None else bool(ar)
    else:
        adaptive_repeats = bool(adapt_raw)

    return OptimizeConfig(
        pack=pack,
        goal=goal,  # type: ignore[arg-type]  # validated goal literal
        runs=runs,
        runs_explicit=runs_explicit,
        budget_usd=budget_usd,
        budget_tokens=budget_tokens,
        holdout=holdout,
        seed=seed,
        min_cases=min_cases,
        patience=_coerce_int(
            cli.get("patience"), _coerce_int(_mapping(file_cfg.get("defaults")).get("patience"), 2)
        ),
        max_rounds=_coerce_int(
            cli.get("max_rounds"),
            _coerce_int(_mapping(file_cfg.get("defaults")).get("max_rounds"), 6),
        ),
        turns_per_round=_coerce_int(
            cli.get("turns_per_round"),
            _coerce_int(_mapping(file_cfg.get("defaults")).get("turns_per_round"), 8),
        ),
        max_diff_lines=_coerce_int(
            cli.get("max_diff_lines"),
            _coerce_int(_mapping(file_cfg.get("defaults")).get("max_diff_lines"), 40),
        ),
        max_diff_ratio=max_diff_ratio,
        min_effect=_coerce_float(
            cli.get("min_effect"),
            _coerce_float(_mapping(file_cfg.get("defaults")).get("min_effect"), 0.15),
        ),
        overfit_gap=_coerce_float(
            cli.get("overfit_gap"),
            _coerce_float(_mapping(file_cfg.get("defaults")).get("overfit_gap"), 0.34),
        ),
        min_saving=_coerce_float(
            cli.get("min_saving"),
            _coerce_float(_mapping(file_cfg.get("defaults")).get("min_saving"), 0.10),
        ),
        target_saving=_coerce_float(
            cli.get("target_saving"),
            _coerce_float(_mapping(file_cfg.get("defaults")).get("target_saving"), 0.30),
        ),
        harness=cli.get("harness"),
        agent_model=agent_model,
        agent_model_source=agent_model_source,
        agent_run_usd=agent_run_usd,
        screen=screen,
        cache=cache,
        cache_ttl_days=cache_ttl_days,
        adaptive_repeats=adaptive_repeats,
        timeout=_coerce_int(cli.get("timeout"), 0) if cli.get("timeout") is not None else None,
        judge=str(cli.get("judge") or models.get("train_judge") or "jev"),
        held_out_judge=held_out_judge,
        optimizer=optimizer,
        optimizer_source=optimizer_source,
        variant_source=variant_source,
        variant_model=variant_model,
        model_ladder=ladder,
        ladder_rungs=ladder_rungs,
        refix_per_rung=refix_per_rung,
        place_equivalents=place_equivalents,
        roles=roles,
        roles_source=str(roles_path) if roles_path else "",
        kinds=kinds,
        unlabeled_case_ids=unlabeled,
        config_warnings=tuple(warnings),
        candidate_path=candidate_path,
        out=out,
        out_is_default=out_is_default,
        dry_run=bool(cli.get("dry_run")),
        keep_sandbox=bool(cli.get("keep_sandbox")),
        weakened_gates=tuple(weakened),
        cursor_agent_bin=str(cli.get("cursor_agent_bin") or "agent"),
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
