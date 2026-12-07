# Afinar AI plugin (Cursor and Claude Code)

> **Renamed from Skill Gate.** The MCP server key is now `afinar` (was `skillgate`) and the plugin id is `afinar` (was `skillgate-ai`).
> Headless permissions `mcp__skillgate__*` must become `mcp__afinar__*` (plugin tools: `mcp__plugin_afinar_afinar__*`).
> Configs that still use the `skillgate` key and command keep working while the `skillgate` command exists.


The repository ships a [plugin](../plugin/) directory for the [Cursor plugin directory](https://cursor.com/docs/plugins) and [Claude Code plugins](https://code.claude.com/docs/en/plugins).

## Prerequisite

```bash
pip install "skillgate-ai[mcp]"
```

See also [MCP setup](mcp.md) for tool names and headless `--allowedTools` patterns.

The plugin launcher (`plugin/bin/afinar-mcp`) resolves `afinar` on `PATH` (or `SKILLGATE_BIN`). If nothing suitable is found, it runs **`uvx --from "skillgate-ai[mcp]" afinar mcp`** so MCP can start without a prior global install when `uvx` is available.

## Install from Cursor

1. Open Cursor **Settings → Plugins** (or the marketplace UI on [cursor.directory](https://cursor.directory)).
2. Add or browse the marketplace that lists this repository (manifest at [`.cursor-plugin/marketplace.json`](../.cursor-plugin/marketplace.json)).
3. Install the **afinar** plugin. Skills load from `plugin/skills/`; MCP loads from `plugin/mcp.json`.

## Install from Claude Code marketplace

From a clone of this repo:

```bash
claude plugin marketplace add /path/to/skillgate
claude plugin install afinar@afinar
```

The marketplace name is `afinar` (see [`.claude-plugin/marketplace.json`](../.claude-plugin/marketplace.json)). Restart Claude Code after install.

## Local install (Claude)

Validate and load from disk:

```bash
claude plugin validate /path/to/skillgate/plugin
claude plugin marketplace add /path/to/skillgate
claude plugin install afinar@afinar
```

Confirm with `claude plugin list` and `/mcp` (server **afinar**).

## Local install (Cursor)

1. Use **Plugins** UI to add the git repo or local folder that contains `.cursor-plugin/marketplace.json`.
2. Enable **afinar**. Skills and MCP follow `plugin/.cursor-plugin/plugin.json`.

For headless `cursor-agent`, pass `--plugin-dir /path/to/skillgate/plugin` when your build supports it.

## MCP behavior

The plugin launches MCP via `plugin/bin/afinar-mcp` (resolves `afinar` on `PATH`, optional `uvx` fallback to PyPI `skillgate-ai[mcp]`). Override with env `AFINAR_BIN` (legacy `SKILLGATE_BIN` still read) if needed. Server args: `mcp --root .` where `.` is your workspace root.

Headless Claude (installed plugin) tools are prefixed `mcp__plugin_afinar_afinar__*`. Allow with `--allowedTools "mcp__afinar"` (server-wide) or a specific tool name. The plugin starts MCP via `bin/afinar-mcp`, which resolves an `afinar` build with the `mcp` subcommand (`../.venv/bin` when developing from a git checkout, then `~/.local/bin`, optional `AFINAR_BIN` (legacy `SKILLGATE_BIN`), then `uvx`).

For scripted runs after connection failures, touch `plugin/.mcp.json` to force a retry and clear stale entries in `~/.claude/mcp-needs-auth-cache.json` if needed.

Do not commit API keys into plugin JSON. `doctor` reports key **presence** only as booleans.