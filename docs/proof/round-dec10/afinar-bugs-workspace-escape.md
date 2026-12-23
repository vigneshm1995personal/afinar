# Afinar bug: harness workspace escape voids proof runs (round-dec10 pass 1)

**Afinar version:** 0.9.0 (cursor/round-dec10-shortlist)  
**Harness:** `cursor-agent` with `CURSOR_API_KEY`  
**Judge:** JEV (`typesafe/jev-1.14` via OpenRouter) — not involved in this failure (run never scored)

## Symptom

`afinar check` exits with code 2. JSON run record has `report: null` and:

```text
error.message: The agent used files outside its workspace. This check cannot run.
```

CLI stderr may instead show:

```text
Warning: the agent used files outside its workspace; run not scored.
```

## Guard rule

Workspace guard policy (`afinar.workspace_guard_policy`) classifies filesystem accesses into buckets `ignore | logged | warned | void`. Reads/writes under the agent’s configured skill/workspace roots that are **not** allowed are promoted to **`void`**, which triggers `raise_if_workspace_escaped` and aborts scoring (`afinar.workspace_guard` + transcript parsing).

Pass 1 did **not** hide installer-global skill trees, so `cursor-agent` legitimately opened co-installed skills; Afinar correctly detected escapes but the harness environment is unsuitable for eval without isolating those paths.

## Escaped paths (representative)

| Pack | Example escaped paths |
|------|------------------------|
| paywalls | `~/.claude/skills/.../skill-creator/SKILL.md` |
| brainstorming | `~/.claude/skills/.../brainstorming/SKILL.md`, `~/.codex/skills/brainstorming/SKILL.md` |
| cold-email | `~/.cursor/skills` (and many pack/upstream paths logged on mixed void runs) |
| linkedin-reply-handler | `~/.claude/skills/...` |
| on-call-handoff-patterns / startup-metrics-framework | Same class of `~/.claude/skills/...` reads mid-run (void/warn mix) |

## Related: `afinar delta` / `filing-ready` on proof packs (pass 2c)

- **`filing-ready`**: rejects `--before-run` ids that exist in pack `evals/history/*.jsonl` with `Unknown --before-run` when those runs have `passed: false` or paired void rows in the same history file (observed on on-call / startup).
- **`delta`**: from repo root, `afinar delta <skill-before> <pack> --skill <upstream>` can raise an uncaught exception (Typer traceback) even when `is_skill_pack(pack)` is true and `SKILL.md` is a regular file after materialize. Pass 2c recorded `delta_ok: false` for on-call and startup despite after arms `3/3` traps.
- **`afinar check` timeouts**: after Mini worker reconnect, several arms aborted with `The agent timed out. This check cannot run.` (cold-email, brainstorming, systematic-debugging, linkedin-profile-optimizer).

Full unique path set from pass-1 history JSONL is reproduced in `summary-run.json` `bugs` entries and per-pack `evals/history/*.jsonl` `error.escaped_paths`.

## Mitigation (proof harness)

`~/oss/round-dec10/run_round.py` temporarily renames during each `afinar check`:

- `~/.cursor/skills` → `~/.cursor/skills.round-<round>-hidden`
- `~/.claude/skills` → `~/.claude/skills.round-<round>-hidden`
- `~/.codex/skills` → `~/.codex/skills.round-<round>-hidden`

Restored in `finally` after every check and again when the runner exits.

## Pass-1 impact

| Skill | Result |
|-------|--------|
| cold-email | Marked `no_repro` but at least one run voided — **rerun** |
| paywalls, brainstorming, linkedin-reply-handler | Before arm exit 2 — **rerun** |
| systematic-debugging, linkedin-profile-optimizer | Before exit 2 (worker reconnect) — **rerun** |
| on-call-handoff-patterns, startup-metrics-framework | Partial rows; `filing_ready` false / delta pack error — **rerun** |

## Pass-2 findings on Afinar 0.10.0 (`origin/main` `9b058ca`)

1. **macOS global skills still visible (`cursor_env.py`):** PR #142 fixed the macOS `cursor-agent` hang by disabling throwaway `HOME` on `darwin`, which leaves `~/.cursor/skills`, `~/.claude/skills`, and `~/.codex/skills` exposed unless hidden around each `check`/`delta` call.
2. **`scorers.py` `description_fits_request` false negative (`brainstorming`):** Even when `cursor-agent` selected and read `brainstorming/SKILL.md` (`selected_skill == 'brainstorming'`), `scorers.py:161-175` rejected the upstream description lexically and forced `skill_trigger: passed=False` on all 6 cases (including all 3 guard cases).
3. **`afinar delta` fixture path resolution:** `afinar delta <baseline_skill> <pack> --skill <pack>` resolves `evals/fixtures/...` relative to `baseline_skill` instead of `pack`, failing with `Couldn't find evals/fixtures/...` unless `pack/evals` is symlinked into `baseline_skill`.
4. **No-skill baseline uncacheable under `cursor-agent`:** Because `cursor-agent` does not report a model (`uncacheable_reason: model_unknown`), `afinar check` re-runs the full no-skill baseline on every check unless `--no-baseline` is passed on subsequent runs.
5. **Sandbox read escape into `~/oss/` (`systematic-debugging`, `linkedin-reply-handler`):** Even with `cursor-agent --sandbox enabled` and isolated per-run `AFINAR_TMPDIR`, `systematic-debugging` searched `~/oss/` for the missing `TestCheckout.test_payment_idempotency` test and read `evals/cases.yaml` on 3/3 attempts (voided by `workspace_guard`).