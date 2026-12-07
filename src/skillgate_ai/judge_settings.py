"""Scoring provider file: `{project}/.skillgate/judge`, falling back to `~/.skillgate/judge`."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeGuard

from skillgate_ai.compat_paths import state_dir_under
from skillgate_ai.errors import SkillGateError
from skillgate_ai.judge_setup import option_for, prepare_option_fields
from skillgate_ai.paths import project_root

JUDGE_FILENAME = "judge"
REMOVED_IDS = frozenset({"other", "compatible", "aws", "unknown"})
_ACCOUNT_ID = re.compile(r"^[A-Za-z0-9]+$")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PREFERRED_DECISION_IDS = ("openai", "jev", "clef", "custom")
# A plugin id with no catalog row. Key-source names live on the known options.
_GENERIC_DECISION_COPY: dict[str, Any] = {
    "label": "Decision model",
    "detail": "Picks one answer for each check.",
    "fields": ["base_url", "model", "key"],
    "advanced": [],
    "models": [],
    "model_free": True,
    "defaults": {},
    "key_name": None,
    "key_label": "API key",
    "needs_endpoint": True,
}


@dataclass(frozen=True)
class JudgeProviderSettings:
    provider: str = "auto"
    region: str | None = None
    model: str | None = None
    base_url: str | None = None
    decisions_path: str | None = None
    key_env: tuple[str, ...] = ()
    account_id: str | None = None

    @property
    def chosen(self) -> bool:
        if self.provider in {"", "auto", "skip"} or self.provider in REMOVED_IDS:
            return False
        return _is_decision_endpoint(self.provider)

    def to_public_dict(self) -> dict[str, Any]:
        payload = {
            "provider": self.provider,
            "chosen": self.chosen,
            "region": self.region,
            "model": self.model,
            "base_url": self.base_url,
            "account_id": self.account_id,
        }
        if self.key_env:
            payload["key_env"] = list(self.key_env)
        return payload


def decision_judges() -> list[dict[str, Any]]:
    """System 1 decision models the engine still accepts.

    Chat and reasoning ids are not registered, so they are not listed.
    An id the engine drops disappears here.
    """
    from skillgate_ai.judge import ensure_builtin_decision_endpoints
    from skillgate_ai.judge_providers.decision import registered_decision_endpoint_ids

    ensure_builtin_decision_endpoints()
    registered = set(registered_decision_endpoint_ids())
    ordered = [item for item in _PREFERRED_DECISION_IDS if item in registered]
    ordered.extend(item for item in sorted(registered) if item not in ordered)
    rows: list[dict[str, Any]] = []
    for endpoint_id in ordered:
        option = option_for(endpoint_id)
        if option is not None:
            rows.append(option.to_public())
            continue
        rows.append({"id": endpoint_id, **_GENERIC_DECISION_COPY})
    return rows


def judge_settings_path(root: str | Path | None = None) -> Path:
    base = Path(root).expanduser().resolve() if root is not None else project_root()
    return state_dir_under(base) / JUDGE_FILENAME


def home_judge_settings_path() -> Path:
    from skillgate_ai.paths import user_skillgate_dir

    return user_skillgate_dir() / JUDGE_FILENAME


def _selects_provider(settings: JudgeProviderSettings | None) -> TypeGuard[JudgeProviderSettings]:
    return settings is not None and settings.provider not in {"", "auto", "skip"}


def _same_judge_path(left: Path, right: Path) -> bool:
    try:
        return left.expanduser().resolve() == right.expanduser().resolve()
    except OSError:
        return False


def _read_judge_file(
    path: Path,
    *,
    migrate: bool,
    ignore_account_errors: bool = False,
) -> JudgeProviderSettings | None:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    provider = str(raw.get("provider") or "auto").strip().lower() or "auto"
    decisions_path = _blank(raw.get("decisions_path"))
    try:
        account_id = _account_id(raw.get("account_id"), required=False)
    except SkillGateError:
        if ignore_account_errors:
            return None
        raise
    settings = JudgeProviderSettings(
        provider=provider,
        region=_blank(raw.get("region")),
        model=_blank(raw.get("model")),
        base_url=_blank(raw.get("base_url")),
        decisions_path=decisions_path,
        key_env=_stored_key_env(raw.get("key_env")),
        account_id=account_id,
    )
    if migrate and "decisions_path" in raw:
        _rewrite_judge_file(path, settings)
    return settings


def load_project_judge_settings(root: str | Path | None = None) -> JudgeProviderSettings:
    """Project `.skillgate/judge` only (no home fallback)."""
    return _read_judge_file(judge_settings_path(root), migrate=True) or JudgeProviderSettings()


def load_judge_settings(root: str | Path | None = None) -> JudgeProviderSettings:
    project_path = judge_settings_path(root)
    project = _read_judge_file(project_path, migrate=True)
    if _selects_provider(project):
        return project
    home_path = home_judge_settings_path()
    if _same_judge_path(home_path, project_path):
        return project or JudgeProviderSettings()
    home = _read_judge_file(home_path, migrate=False, ignore_account_errors=True)
    if _selects_provider(home):
        return home
    return project or JudgeProviderSettings()


def _rewrite_judge_file(path: Path, settings: JudgeProviderSettings) -> None:
    payload: dict[str, Any] = {
        "provider": settings.provider,
        "region": settings.region,
        "model": settings.model,
        "base_url": settings.base_url,
        "account_id": settings.account_id,
    }
    if settings.key_env:
        payload["key_env"] = list(settings.key_env)  # tuple[str, ...] → list for JSON
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(path, flags, 0o600)
        try:
            os.write(fd, json.dumps(payload, indent=2, sort_keys=True).encode("utf-8"))
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
    except OSError:
        return


def save_judge_settings(
    root: str | Path,
    *,
    provider: str,
    region: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    decisions_path: str | None = None,
    key_env: list[str] | tuple[str, ...] | None = None,
    account_id: str | None = None,
    _persist_decisions_path: bool = False,
) -> JudgeProviderSettings:
    name = (provider or "auto").strip().lower() or "auto"
    if name in REMOVED_IDS:
        from skillgate_ai.judge_providers.decision import REMOVED_SETUP

        raise SkillGateError(REMOVED_SETUP, exit_code=2)
    if name != "auto" and not _is_decision_endpoint(name):
        from skillgate_ai.judge_providers.decision import NOT_A_DECISION_MODEL

        raise SkillGateError(NOT_A_DECISION_MODEL, exit_code=2)
    region, model, base_url, account_id = prepare_option_fields(
        name,
        region=region,
        model=model,
        base_url=base_url,
        account_id=account_id,
    )
    settings = JudgeProviderSettings(
        provider=name,
        region=region,
        model=model,
        base_url=base_url,
        decisions_path=_blank(decisions_path),
        key_env=_require_key_env(key_env),
        account_id=_account_id(account_id, required=False),
    )
    dest = judge_settings_path(root)
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(dest.parent, 0o700)
    payload: dict[str, Any] = {
        "provider": settings.provider,
        "region": settings.region,
        "model": settings.model,
        "base_url": settings.base_url,
        "account_id": settings.account_id,
    }
    if settings.key_env:
        payload["key_env"] = list(settings.key_env)
    if _persist_decisions_path and settings.decisions_path:
        payload["decisions_path"] = settings.decisions_path
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(dest, flags, 0o600)
    try:
        os.write(fd, json.dumps(payload, indent=2, sort_keys=True).encode("utf-8"))
        os.fchmod(fd, 0o600)
    except OSError as exc:
        raise SkillGateError(
            "Couldn't save scoring settings.",
            hint="Check that this project folder is writable.",
        ) from exc
    finally:
        os.close(fd)
    return settings


def _require_key_env(value: Any) -> tuple[str, ...]:
    names = _key_env_items(value)
    for name in names:
        if not _ENV_NAME.fullmatch(name):
            raise SkillGateError(
                "Pass the env var name, not the key.",
                hint="Example: --key-env DECISION_MODEL_API_KEY",
                exit_code=2,
            )
    return tuple(names)


def _stored_key_env(value: Any) -> tuple[str, ...]:
    return tuple(name for name in _key_env_items(value) if _ENV_NAME.fullmatch(name))


def _key_env_items(value: Any) -> list[str]:
    if value is None:
        return []
    raw_items = value if isinstance(value, (list, tuple)) else [value]
    names: list[str] = []
    for item in raw_items:
        name = str(item or "").strip()
        if name and name not in names:
            names.append(name)
    return names


def _is_decision_endpoint(name: str) -> bool:
    from skillgate_ai.judge import ensure_builtin_decision_endpoints
    from skillgate_ai.judge_providers.decision import decision_endpoint

    ensure_builtin_decision_endpoints()
    return decision_endpoint(name) is not None


def _account_id(value: Any, *, required: bool) -> str | None:
    text = _blank(value)
    if text is None:
        return None
    if not _ACCOUNT_ID.fullmatch(text):
        from skillgate_ai.judge_providers.decision import ACCOUNT_ID_FORMAT

        raise SkillGateError(ACCOUNT_ID_FORMAT, exit_code=2)
    del required
    return text


def _blank(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None
