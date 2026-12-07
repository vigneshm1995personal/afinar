# Afinar AI plugin

> **Renamed from Skill Gate.** The MCP server key is now `afinar` (was `skillgate`) and the plugin id is `afinar` (was `skillgate-ai`).
> Headless permissions `mcp__skillgate__*` must become `mcp__afinar__*` (plugin tools: `mcp__plugin_afinar_afinar__*`).
> Configs that still use the `skillgate` key and command keep working while the `skillgate` command exists.


Dual **Cursor** and **Claude Code** plugin that bundles three agent skills plus the **afinar** MCP server.

## Prerequisites

```bash
pip install "skillgate-ai[mcp]"
```

Install `skillgate-ai[mcp]` so the `afinar` CLI is available (typically `~/.local/bin` via pip or pipx). The plugin starts MCP through `bin/afinar-mcp` with `--root .` as the **workspace project root** (the folder that contains your `skills/` directory). Set `AFINAR_ROOT` in the client MCP environment to override.

If `skillgate` is not on `PATH`, the launcher (`plugin/bin/afinar-mcp`) falls back to **`uvx`**, which fetches and runs the PyPI package `skillgate-ai[mcp]` and then `afinar mcp`. No separate install step is required when `uv` / `uvx` is available.

## Components

| Path | Role |
| --- | --- |
| `skills/afinar-setup` | `doctor`, `validate_skill`, `dataset_scaffold` |
| `skills/afinar-dataset` | `dataset_get`, `case_get`, case tools, `case_import`, `pack_tool_checks_set` |
| `skills/afinar-check` | `check_*`, `report_*` |
| `mcp.json` / `.mcp.json` | stdio MCP `afinar` server |

Full install instructions: [docs/plugin.md](../docs/plugin.md) in the repository root.

```bash
claude plugin marketplace add https://github.com/vigneshm1995personal/skillgate
claude plugin install afinar@afinar
```

## Legal

- [Privacy policy](https://www.afinar-ai.app/privacy)
- [Terms of use](https://www.afinar-ai.app/terms)