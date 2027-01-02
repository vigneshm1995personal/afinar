Scripts from a real `afinar optimize` run on the MIT-licensed `git-guardrails-claude-code` skill
(see `LICENSE`).

- `original/scripts/block-dangerous-git.sh`: the hook the skill ships.
- `revised-hook.sh`: a hook an agent wrote while following the revised `SKILL.md`. The
  decision model passed the case it came from, yet the hook lets a quoted `$( )` through.
