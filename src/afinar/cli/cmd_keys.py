"""CLI commands."""

from __future__ import annotations

import typer

import afinar.cli.base as base
from afinar.errors import AfinarError


def keys_set(
    name: str = typer.Argument(
        ...,
        help=(
            "CURSOR_API_KEY | CODEX_API_KEY | OPENAI_API_KEY | "
            "JEV_API_KEY | CLOUDFLARE_API_TOKEN | CUSTOM_DECISION_API_KEY | "
            "AI Gateway key | …"
        ),
    ),
    value: str | None = typer.Argument(
        None,
        help="The secret. Omit to paste hidden (TTY) or read stdin.",
    ),
) -> None:
    """Write a key into `.afinar/keys` (mode 0600).

    Names include CURSOR_API_KEY, CODEX_API_KEY, OPENAI_API_KEY, JEV_API_KEY,
    CLOUDFLARE_API_TOKEN, CUSTOM_DECISION_API_KEY, and AI Gateway key
    (AI_GATEWAY_API_KEY).
    """
    from afinar.keys import public_key_name, set_vault_key

    root = base._boot()
    secret = value
    if secret is None:
        secret = (base._read_omitted_key() or "").strip()
    if not secret:
        base.console.print("Pass a key value, or paste it when prompted.")
        raise typer.Exit(2)
    try:
        saved = set_vault_key(root, name, secret)
    except AfinarError as exc:
        base.console.print(exc.render())
        raise typer.Exit(exc.exit_code) from None
    base.console.print(
        f"Saved {public_key_name(name)} in Settings (`{saved.parent.name}/{saved.name}`)."
    )


def keys_clear(
    name: str = typer.Argument(..., help="Key name to remove"),
) -> None:
    """Remove a key from `.afinar/keys`."""
    from afinar.keys import clear_vault_key, internal_key_name, public_key_name, read_vault

    root = base._boot()
    try:
        key = internal_key_name(name)
        if key not in read_vault(root):
            base.console.print(f"No {public_key_name(name)} in Settings.")
            raise typer.Exit(1)
        clear_vault_key(root, name)
    except AfinarError as exc:
        base.console.print(exc.render())
        raise typer.Exit(exc.exit_code) from None
    base.console.print(f"Cleared {public_key_name(name)}.")


def keys_list() -> None:
    """Show which keys are set. Never prints values."""
    from afinar.keys import home_keys_path, key_presence

    root = base._boot()
    presence = key_presence(root)
    found = False
    from afinar.keys import public_key_name

    for name, meta in presence.items():
        if not meta["set"]:
            continue
        found = True
        if meta["from_vault"]:
            source = "Settings"
        elif meta.get("from_home"):
            source = f"~/{home_keys_path().parent.name}/keys"
        else:
            source = "AFINAR_* / --key-env"
        base.console.print(f"{public_key_name(name)}  ({source})")
    if not found:
        base.console.print("No keys set. Use `afinar keys set` or Settings in `afinar ui`.")
