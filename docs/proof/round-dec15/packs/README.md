# Round 2025-12-15 proof packs

Twelve Afinar case packs (6 cases each: 3 `trap` / `missing-input`, 3 `guard` *-given) for skills shortlisted in [../shortlist.md](../shortlist.md).

## Layout (matches round-dec10)

```
<repo>-<skill>/
  SKILL.md              # pack-root skill (name == folder); for ingest/lint
  skill/                # upstream snapshot at pinned SHA (see skill/README.md)
  evals/cases.yaml
  evals/fixtures/<case-id>/input/...
```

## Load / check (afinar 0.9.0)

These paths are outside the default `skills/` workspace mount. Load them with an allow-root parent:

```bash
PACKS="$(pwd)/docs/proof/round-dec15/packs"
afinar check "$PACKS/anthropics-skills-internal-comms" --allow-root "$PACKS" --no-judge
```

Ingest + `cases.yaml` validation (no agent) was verified with `set_cli_allow_root($PACKS)` in-process; see [../pack-validation.json](../pack-validation.json).

## Lint

Upstream text is under `skill/`. TL findings are recorded in [../lint-report.md](../lint-report.md); upstream snapshots were not edited.