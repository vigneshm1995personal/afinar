# `afinar filing-ready`

Read-only gate (it never runs an agent or writes history): decide whether before/after run history is strong enough to file a skill change upstream.

## What it checks

1. At least one **guard** case (tag `guard` in `evals/cases.yaml` or `--guard-case`) did not regress: after-arm pass rate is not lower than before.
2. Every guard and trap case has at least `--min-runs` (default 3) **counted** runs in each arm (before and after).
3. Pooled **trap** cases (tag `trap` or `--trap-case`) have a strictly higher pass rate in the after arm than before.
4. No other case the before arm passed (trap or untagged) does worse in the after arm.
5. The revision does not remove or loosen a protection the original skill had (see below).

## Protections the cases do not cover

Cases only test the inputs you wrote down. A revision can pass all of them and still let through something the original stopped, for example by replacing a broad blocking rule with a narrower one. Pass the old skill folder and Afinar asks the decision model that question about the two versions (`SKILL.md`, `reference/`, `references/` and `scripts/`; hidden files and links are skipped and likely secrets redacted):

```bash
afinar filing-ready skills/pdf --original /path/to/old/pdf
afinar filing-ready skills/pdf --original /path/to/old/pdf --candidate /path/to/new/pdf
```

`--candidate` defaults to the pack. For `<out>/pack/<skill>` from `afinar optimize`, both folders are found automatically. A yes (probability 0.5 or higher) makes the report not ready. Without `--original`, or without a decision model, the report carries a warning that protections were not compared. This sends both skill versions to the configured decision model, and it is a judgment, not a proof: add guard cases for inputs that matter.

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