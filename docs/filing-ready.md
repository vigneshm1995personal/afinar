# `afinar filing-ready`

Read-only gate: decide whether before/after run history is strong enough to file a skill change upstream.

## What it checks

1. At least one **guard** case (tag `guard` in `evals/cases.yaml` or `--guard-case`) did not regress: after-arm pass rate is not lower than before.
2. Every guard and trap case has at least `--min-runs` (default 3) **counted** runs in each arm (before and after).
3. Pooled **trap** cases (tag `trap` or `--trap-case`) have a strictly higher pass rate in the after arm than before.

Runs are excluded when output is empty, the agent escaped the workspace, or the run was an error/unscored. Human verdicts override judge pass/fail for counted runs only (see `afinar verdict`).

## Usage

```bash
afinar filing-ready skills/pdf
afinar filing-ready skills/pdf --min-runs 3 --guard-case my-guard --trap-case my-trap
afinar filing-ready skills/pdf --before-run run-old --after-run run-new --json
afinar filing-ready skills/pdf --ref owner/repo#42
```

## Exit codes

| Code | Meaning |
|------|---------|
| 0 | Ready to file |
| 1 | Not ready (see reasons on stderr or in `--json`) |
| 2 | Bad input (invalid pack, flags, or unknown run/case id) |