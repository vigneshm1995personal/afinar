"""MCP tool context: project root and shared run registry."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from afinar.catalog import find_skill
from afinar.errors import AfinarError
from afinar.path_traversal import PathTraversalError
from afinar.paths import require_under
from afinar.run_registry import RunRegistry


@dataclass
class McpContext:
    root: Path
    registry: RunRegistry
    run_meta: dict[str, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def for_root(cls, root: Path) -> McpContext:
        root = root.expanduser().resolve()
        return cls(root=root, registry=RunRegistry(root))


def resolve_pack(ctx: McpContext, skill: str) -> Path:
    """Accept a pack dir, a skill name/slug, or a path to SKILL.md."""
    text = str(skill or "").strip()
    if not text:
        raise AfinarError("A skill name is required.")
    if Path(text).name == "SKILL.md":
        text = str(Path(text).parent)
    return find_skill(ctx.root, text)


def resolve_workspace_path(ctx: McpContext, raw_path: str, *, label: str = "path") -> Path:
    """Resolve a path inside the MCP workspace root (rejecting traversal or escapes)."""
    text = str(raw_path or "").strip()
    if not text:
        raise AfinarError(f"A {label} is required.", exit_code=2)
    if "\x00" in text:
        raise AfinarError(f"{label} contains an invalid NUL byte.", exit_code=2)
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        candidate = ctx.root / candidate
    try:
        return require_under(ctx.root, candidate)
    except (PathTraversalError, ValueError) as exc:
        raise AfinarError(
            f"{label} must stay inside the project root ({ctx.root}).",
            hint="Pass a path inside the workspace root.",
            exit_code=2,
        ) from exc


def tool_error_payload(exc: AfinarError) -> dict[str, Any]:
    out: dict[str, Any] = {"message": exc.message}
    if exc.hint:
        out["hint"] = exc.hint
    return out
