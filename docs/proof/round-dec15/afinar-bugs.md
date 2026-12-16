# Afinar bugs observed in round-dec15 proof

## Loose pack `name` must equal folder name

`afinar check` exits 1 when `SKILL.md` frontmatter `name:` differs from the pack directory name (e.g. `documentation-and-adrs` vs `addyosmani-agent-skills-documentation-and-adrs`). Pass 1 used upstream names unchanged; harness never scored (no `evals/history`).

**Mitigation:** `run_round.py` `align_pack_skill_name()` rewrites `name:` to the pack slug before checks.

## `delta` without `--allow-root`

`afinar delta` re-invokes `run_check` without propagating `--allow-root`, so upstream skills under `~/oss/round-dec15/upstream/` raise `PathTraversalError` during delta on proof packs.

## Workspace escape (same as dec10)

See `docs/proof/round-dec10/afinar-bugs-workspace-escape.md` — hide `~/.cursor/skills`, `~/.claude/skills`, `~/.codex/skills` during each check.