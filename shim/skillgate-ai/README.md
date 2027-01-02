# skillgate-ai (deprecated)

`skillgate-ai` is now **`afinar`** ([Afinar AI](https://www.afinar-ai.app/)). This package is a compatibility shim:

- It installs `afinar` (`afinar>=0.12.0,<1`). Extras forward too: `skillgate-ai[mcp]` installs `afinar[mcp]`.
- It keeps the `skillgate` and `skillgate-ai` commands. They run `afinar` and print a one-line notice on stderr. `skillgate mcp` stays silent, so MCP client configs that run `skillgate mcp` keep working.
- It keeps `import skillgate_ai` working as an alias of `afinar`, with a `DeprecationWarning`.

The commands and the `skillgate_ai` import stop working after 2027-03. This package stays on PyPI for at least 12 months after 0.8.0, so `pip install -U skillgate-ai` keeps working.

## Move to afinar

```bash
pip uninstall skillgate-ai
pip install afinar            # extras: afinar[ui], afinar[docs], afinar[mcp], afinar[all], afinar[demo]
afinar --help
```

With uv: `uv tool uninstall skillgate-ai && uv tool install "afinar[mcp]"`.

- Replace `skillgate <command>` with `afinar <command>`.
- Replace `import skillgate_ai` with `import afinar`.
- MCP clients: change the server key and the command from `skillgate` to `afinar`, and rename `mcp__skillgate__*` permissions to `mcp__afinar__*`.
- Environment variables are `AFINAR_*`. `SKILLGATE_*` names are still read until the sunset.

`pip install skillgate` is a different project and is not related to Afinar AI.

Source and changelog: https://github.com/vigneshm1995personal/afinar (CHANGELOG.md, 0.8.0). License: Apache-2.0.