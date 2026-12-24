# Afinar bugs observed in round-dec15 proof

## Conflicting id rules (`cases` vs `extra_questions`)

- Top-level **case** `id` values must use **hyphens** only (`x_prisma_no_counts` fails; `x-prisma-no-counts` loads).
- **`extra_questions[].id`** must use **underscores** only (`no-fake-properties` fails; `no_fake_properties` loads).

Pass 3–4 failed until both were normalized in `evals/cases.yaml`.

## Loose pack `name` must equal folder name

`afinar check` exits 1 when `SKILL.md` frontmatter `name:` differs from the pack directory name (e.g. `documentation-and-adrs` vs `addyosmani-agent-skills-documentation-and-adrs`). Pass 1 used upstream names unchanged; harness never scored (no `evals/history`).

**Mitigation:** `run_round.py` `align_pack_skill_name()` rewrites `name:` to the pack slug before checks.

## `delta` without `--allow-root`

`afinar delta` re-invokes `run_check` without propagating `--allow-root`, so upstream skills under `~/oss/round-dec15/upstream/` raise `PathTraversalError` during delta on proof packs.

## Workspace escape (same as dec10)

See `docs/proof/round-dec10/afinar-bugs-workspace-escape.md` — hide `~/.cursor/skills`, `~/.claude/skills`, `~/.codex/skills` during each check.

## Afinar 0.10.0 (`origin/main` `9b058ca`) findings on macOS

1. **macOS global skills visible (`cursor_env.py`):** PR #142 fixed the macOS `cursor-agent` hang by disabling throwaway `HOME` on `darwin`, which leaves `~/.cursor/skills`, `~/.claude/skills`, and `~/.codex/skills` exposed unless hidden externally around each `check`/`delta` call.
2. **Sandbox read escape into `~/oss/` and `/private/tmp/skillgate-*`:** Even with `cursor-agent --sandbox enabled` and per-call isolated `AFINAR_TMPDIR`, `cursor-agent` still read files under `~/oss/afinar` or stale `/private/tmp/skillgate-*` directories, causing `workspace_guard` to void 5/12 packs on `BEFORE 1/3`, 3/12 packs on `BEFORE 2-3/3`, and all 4 `afinar delta` runs.
3. **`afinar delta` fixture path resolution:** `afinar delta <baseline_skill> <pack> --skill <pack>` resolves `evals/fixtures/...` relative to `baseline_skill` instead of `pack` unless `pack/evals` is symlinked into `baseline_skill`.
4. **No-skill baseline uncacheable under `cursor-agent`:** `cursor-agent` reports `model_unknown` (`uncacheable_reason: model_unknown`), so `afinar check` re-runs the full no-skill baseline on every run unless `--no-baseline` is passed on subsequent runs.
5. **Pack check bug (`addyosmani-agent-skills-documentation-and-adrs`):** `evals/cases.yaml` triggers `The reply follows the skill's wording: must include true. No` on 5/6 cases.