# `afinar optimize`

`afinar optimize <pack>` improves a skill's `SKILL.md` body (and any text files under `reference/`) from failing eval cases, verifies before/after on train and held-out cases, enforces held-out leak checks, and writes a fixed skill plus a runnable pack and report that `afinar delta` and `afinar filing-ready` consume directly.

The source pack is **read-only**: all outputs are written to `--out` (default `.afinar/optimize/<skill>-<timestamp>`).

## Quick usage

```bash
# Plan the split and run the preflight held-out leak check (no agent/judge calls):
afinar optimize skills/my-skill --dry-run

# Run optimization on cursor-agent and write outputs to a scratch folder:
afinar optimize skills/my-skill \
  --harness cursor-agent \
  --verify-runs 3 \
  --out /tmp/my-skill-opt
```

## How it works

1. **Stratified split:** Pinned cases in `evals/cases.yaml` are split deterministically (`--seed`, `--holdout`) into `train` and `held_out`, stratified by `guard` and `trap` tags (or `--guard` / `--trap` overrides).
2. **Preflight leak check:** Before any agent call, Afinar verifies that held-out case ids, prompts, rubrics, judge questions, and fixture literals cannot reach the proposer prompt or workspace.
3. **Baseline (before):** Runs the original skill on all cases using Afinar's current harness, sandbox/workspace guard, and configured judge.
4. **Propose & gate:** On train failures, the proposer (`--optimizer-harness` / `--optimizer-model`, defaulting to the eval harness/model) proposes a general `SKILL.md` body edit. Each candidate must:
   - Pass strict `SKILL.md` validation and preserve `name:`,
   - Modify the `SKILL.md` body (or `reference/`), not just the YAML description,
   - Pass the held-out leakage scan (`scan_leakage`) with zero leaked held-out literals, names, identifiers, backticked strings, numbers, dates, filenames, or n-grams. Only held-out-specific text counts: anything the train cases or the skill already contain is ignored, and a capitalised word is a name only when no case or skill text writes it in lowercase and it appears capitalised mid-sentence (or as a fixture label or CSV name). A word the held-out case only uses to open a sentence is flagged only when the candidate capitalises it mid-sentence.
5. **Verify before/after:** When train passes, the candidate is evaluated on the full pack (train + held-out). With `--verify-runs N`, both `before` and `after` arms are run `N` times and persisted to `<out>/pack/<skill>/evals/history/` with `config.arm = "before" | "after"`.
6. **No worse than the original:** a candidate that fails a case the original passed is never kept. With [`probes`](filing-ready.md#scripts-the-skill-ships-or-has-agents-write) in the pack, the scripts the runs produced are also executed, and a candidate that lets through an input the original blocked is not kept either. If a fresh verification run shows one of these, the run ends `fail` with `stopped_reason: regression` and it is listed under `regressions`.

## What the probes cover, and what they miss

The rewrites are **best effort**, a fixed list and not every way a shell can write a command. A pass means the revision lost nothing on these inputs; it does not show that a script is safe.

Each input is tried as written, and (with `mutate: shell`, the default):

- through `bash -c`, `sh -c` and `eval`;
- after `&&`, `||`, `;`, a newline and `&`;
- in a subshell, braces, `$(…)` and backticks;
- in the background, into a pipe and inside `if`;
- with its first or second word quoted.

A rewrite counts only when the original blocked it. A form the original also lets through is not a regression.

Known limits:

- Rewrites are applied one at a time, never combined or nested.
- Not tried: variables or aliases (`g=git; $g push`), here-documents, `xargs`, prefixes such as `env`, `command`, `nohup` or `sudo`, full paths (`/usr/bin/git`), backslash escapes and encoded commands.
- Options such as `git -C dir push` are different inputs. List every form you care about under `inputs`.
- "Blocked" means the script exits with `block_exit`. A script that blocks some other way, for example by printing a decision and exiting 0, reads as allowing.
- Only the declared `artifacts` are run, and only on macOS.
- Each script runs alone, with the system interpreter. One that names a neighbouring file is reported as not compared, even if it never loads it. A file outside its folder counts only when named as a path. Finding these is best effort: the script has to spell the name, so one built while it runs is not seen.
- Probes are read from the current pack. Removing an input removes the check.
- When nothing was revised (`already_green`), no script is run.
- Case pass rates come from the verification runs, not from earlier failed candidates.
- History recorded before this version may not hold the scripts. Run the `before` runs again.

## Outputs

Under `--out`:

- `original/<skill>/SKILL.md` — snapshot of the original skill
- `optimized/<skill>/SKILL.md` — the fixed skill (and any edited `reference/` files)
- `pack/<skill>/` — self-contained copy of the pack with the fixed `SKILL.md` and `evals/history/` containing the stamped `before` and `after` runs
- `combined.diff` — unified diff from original to optimized
- `checkpoint/` — each finished evaluation and proposal, and `rounds.json` with every round's gate or eval verdict
- `report.json` & `report.md` — schema `afinar.optimize/v1`, recording the exact `command`, `harness`, `agent_model`, `optimizer_harness`, `optimizer_model`, `judge`, `split`, `before`, `after`, `rounds`, `before_run_ids`, `after_run_ids`, `delta_command`, `filing_ready_command`, `filing_ready` summary, and `regressions`

## Resuming a stopped run

Each evaluation and each proposal is saved under `<out>/checkpoint/` as soon as it finishes. If the run stops (timeout, crash, a blocked harness, a voided check, or a killed process), run the same command with `--resume`:

```bash
afinar optimize skills/my-skill --harness cursor-agent --verify-runs 3 --resume /tmp/my-skill-opt
```

- Finished steps are reused, not run again. The step that was running when the run stopped is run from the start.
- The pack files, cases, split, options, agent and judge settings, and Afinar version must match the checkpoint. Anything that changed is named and the resume is refused (exit 2).
- A resumed report has a `resume` block and a warning with the number of resumes, the number of reused steps, and what stopped the run. A voided check stays on the record this way, even though the resumed run checks it again.
- A run into an `--out` that holds an unfinished checkpoint is refused, so finished steps are not thrown away by accident.
- The checkpoint includes held-out case results. It is protected the same way the pack is, from the proposer and from the agent under test: blocked by the sandbox where there is one (`cursor-agent` on macOS), and otherwise the guard voids the run that read it.
- One run at a time can use an `--out` folder (not enforced on Windows). A new run removes only files optimize wrote there.

The `optimize_skill` MCP tool writes checkpoints too; resuming is CLI-only.

## Downstream verification

```bash
afinar delta <out>/original/<skill> <out>/pack/<skill> --skill <out>/optimized/<skill> --allow-root <out>
afinar filing-ready <out>/pack/<skill> --min-runs <verify-runs> --allow-root <out>
```

## MCP tool

The local MCP server exposes the same flow as `optimize_skill` (see [docs/mcp.md](mcp.md)).
