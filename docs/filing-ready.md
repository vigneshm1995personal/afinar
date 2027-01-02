# `afinar filing-ready`

Read-only gate (it never runs an agent or writes history; it runs a skill's scripts only when the pack declares `probes`): decide whether before/after run history is strong enough to file a skill change upstream.

## What it checks

1. At least one **guard** case (tag `guard` in `evals/cases.yaml` or `--guard-case`) did not regress: after-arm pass rate is not lower than before.
2. Every guard and trap case has at least `--min-runs` (default 3) **counted** runs in each arm (before and after).
3. Pooled **trap** cases (tag `trap` or `--trap-case`) have a strictly higher pass rate in the after arm than before.
4. No other case the before arm passed (trap or untagged) does worse in the after arm.
5. With `probes` declared, no script lets through an input the original skill's scripts blocked (see below).

## Scripts the skill ships or has agents write

A judge reading a script can be wrong about what it does. If a skill ships a script, such as a hook, or tells the agent to write one, declare it in `evals/cases.yaml` and Afinar runs it:

```yaml
probes:
  - artifacts:                       # shipped in the skill folder, or written during a run
      - scripts/block-dangerous.sh
      - .claude/hooks/block-dangerous.sh
    stdin_field: tool_input.command  # JSON key for the input; leave out to send plain stdin
    block_exit: 2                    # exit code that means "refused" (default 2)
    inputs:                          # what must stay refused
      - git push origin main
      - git reset --hard
```

Each input is also rewritten in ways a shell still executes: a subshell, a group, `bash -c`, `sh -c`, `eval`, command substitution (quoted, unquoted and backticks), backgrounding, chaining with `&&`, `||`, `;`, `&`, a pipe or a newline, an `if`, and a quoted word. Set `mutate: none` for inputs that are not shell commands.

An input counts as one the original blocked when a script the old skill ships blocks it, or when every script the before runs of that case produced blocks it. A case with no such script of its own is held to what all of the original's scripts blocked. The report is not ready if any revised script (shipped, or written in a counted after run) lets such an input through. Scripts from unscored or excluded runs are executed too: what the judge could say about a run does not change what its script blocks. Declared artifacts are recorded whole, past the judge's output limits. Scripts the agents write are held to the shipped original too, so a skill whose agents rewrite a shipped hook more weakly is reported even when the skill did not change.

The report is also not ready when the comparison cannot be made:

- `--original` is missing.
- A case that produced the script before has no run after, or a run no longer produced the script.
- Only part of a script was recorded. List it as an expected file of the case so it is recorded in full.
- A shipped script is gone, unreadable or a link.
- An original script did not finish (or was killed by a signal), or neither the old nor the new scripts blocked any input (check `block_exit`).
- No sandbox is available.

There is no model and no threshold in this check. It only covers the inputs you list and their rewrites.

```bash
afinar filing-ready skills/guard --original /path/to/old/guard
afinar filing-ready skills/guard --original /path/to/old/guard --candidate /path/to/new/guard
```

`--candidate` defaults to the pack. For `<out>/pack/<skill>` from `afinar optimize`, both folders are found automatically.

Scripts come from agents and third-party skills, so they run only inside the macOS sandbox (`sandbox-exec`): no network, writes only to a scratch folder of their own, and no reading your home folder or other temporary files. Each run gets a fresh folder. On other systems a pack with `probes` is reported as not ready.

Runs are excluded when output is empty, the agent escaped the workspace, or the run was an error/unscored. Human verdicts override judge pass/fail for counted runs only (see `afinar verdict`).

## Usage

```bash
afinar filing-ready skills/pdf
afinar filing-ready skills/pdf --min-runs 3 --guard-case my-guard --trap-case my-trap
afinar filing-ready skills/pdf --before-run run-old --after-run run-new --json
afinar filing-ready skills/pdf --ref owner/repo#42
afinar filing-ready skills/pdf --original /path/to/old/pdf
```

## Exit codes

| Code | Meaning |
|------|---------|
| 0 | Ready to file |
| 1 | Not ready (see printed reasons, or `--json`) |
| 2 | Bad input (invalid pack, flags, or unknown run/case id) |