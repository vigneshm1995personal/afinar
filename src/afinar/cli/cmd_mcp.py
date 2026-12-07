"""afinar mcp — local MCP server over stdio."""

from __future__ import annotations

from pathlib import Path

import typer

from afinar.config import load_env
from afinar.errors import AfinarError
from afinar.paths import project_root


def mcp_cmd(
    root: Path | None = typer.Option(
        None,
        "--root",
        envvar=["AFINAR_ROOT", "SKILLGATE_ROOT"],
        show_envvar=False,
        help="Project root the tools act on (env: AFINAR_ROOT)",
    ),
) -> None:
    """Local MCP server (stdio) for agents. No account. Checks need `afinar login` or a key."""
    from afinar.extras import MCP_FEATURE, MissingExtraError, require_extra

    try:
        require_extra("mcp", feature=MCP_FEATURE)
    except MissingExtraError as exc:
        typer.echo(exc.render(), err=True)
        raise typer.Exit(exc.exit_code) from None
    workspace = (root or project_root()).expanduser().resolve()
    if not workspace.is_dir():
        typer.echo(f"Root {workspace} is not a folder.", err=True)
        raise typer.Exit(2)
    load_env(workspace)
    from afinar.mcp.server import serve

    try:
        serve(workspace)
    except AfinarError as exc:
        typer.echo(exc.render(), err=True)
        raise typer.Exit(exc.exit_code) from None
