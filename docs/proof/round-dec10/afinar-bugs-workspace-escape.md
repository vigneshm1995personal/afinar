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