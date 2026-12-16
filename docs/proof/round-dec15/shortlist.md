# Agent Skill repo shortlist — round 2025-12-15

Research-only snapshot for Afinar grounding-bug targets (skills that may invent facts when inputs are missing). Generated 2026-12-16.

## Method

- GitHub search: `gh search repos` on `SKILL.md`, `topic:claude-skills`, and `topic:agent-skills`, ranked by stars.
- Kept public repos whose primary artifact is **Agent Skills** (`SKILL.md` packs or equivalent routers/modes), not generic app boilerplates whose skills are ancillary.
- **Excluded** (already covered elsewhere): `wshobson/agents`, `coreyhaines31/marketingskills`, `obra/superpowers`, Serge Bulaev LinkedIn/Instagram/YouTube skill repos, `affaan-m/ECC`, `heydamir/unslop`, `Jeffallan/claude-skills`, `alirezarezvani/claude-skills`, `mattpocock/skills`.
- Shallow-cloned top candidates to enumerate `SKILL.md` paths and sample high-risk prose (reports, emails, summaries, scores, citations, market/science numbers).

## Ranked top 6

| Rank | Repository | ★ Stars | Last commit (UTC) | License | Accepts external PRs? | High-risk skill paths (grounding) |
| ---: | --- | ---: | --- | --- | --- | --- |
| 1 | [anthropics/skills](https://github.com/anthropics/skills) | 208,478 | 2026-12-04 | Apache-2.0 (per-skill `LICENSE.txt`; no root SPDX) | **Yes** — recent merged PRs from non-`anthropics` authors (e.g. `cj-ant`, `williamqian12`, `felixweinberger`); no root `CONTRIBUTING.md` | See below |
| 2 | [addyosmani/agent-skills](https://github.com/addyosmani/agent-skills) | 125,055 | 2026-12-03 | MIT | **Yes** — `CONTRIBUTING.md`; recent merges from `ayobamiseun`, `adityaraoyt`, `RogueTex`, others | See below |
| 3 | [career-ops-hq/career-ops](https://github.com/career-ops-hq/career-ops) | 88,792 | 2026-12-16 | MIT | **Yes** — `CONTRIBUTING.md`; merged PRs from `abankar1`, `roydonsequeira`, etc. | See below |
| 4 | [mvanhorn/last30days-skill](https://github.com/mvanhorn/last30days-skill) | 84,816 | 2026-12-15 | MIT | **Mostly owner-driven, some external** — `CONTRIBUTING.md`; recent merges include `RealThanhNguyxn`, `harshajv7981`, `hnshah`, `iliaal`, `zhangkom` (majority `mvanhorn`) | See below |
| 5 | [K-Dense-AI/scientific-agent-skills](https://github.com/K-Dense-AI/scientific-agent-skills) | 60,669 | 2026-12-14 | MIT | **Yes** — `CONTRIBUTING.md`; many merged PRs from community (`aubcake`, `vin-bio`, `Anai-Guo`, etc.) | See below |
| 6 | [obsidianmd/obsidian-skills](https://github.com/obsidianmd/obsidian-skills) | 58,951 | 2026-12-14 | MIT | **Yes** — merged PRs from `Patrick-Erichsen`, `Golden007-prog`, `deosiree`, `luchasarie`; no `CONTRIBUTING.md` | See below |

### Near-misses (star-ranked, excluded above or not skill-primary)

- `microsoft/SkillOpt` — huge stars; optimizer/training artifact, not a static skill corpus.
- `VoltAgent/claude-code-skills` — large curated index (38k★); overlapping “mega catalog” role with excluded packs.
- `elementalsouls/Claude-BugHunter` / `SnailSploit/Claude-Red` — security tradecraft skills (high risk, smaller than top 6 by stars).
- `google/elephant-goldfish-model` — design/review plugin with skills (27k★).

---

## Per-repo: two highest-risk skills

Risk = produces narrative, numeric, or citational output from thin user input (cover letters, exec updates, research synthesis, job scores, market sizing, etc.).

### 1. `anthropics/skills`

| Path | Why (risky line) |
| --- | --- |
| `skills/internal-comms/SKILL.md` (+ `examples/3p-updates.md`) | Loads exec **3P updates** and asks for **metrics** even when integrations are absent: *"It should be data-driven, and generally **include metrics where possible**"* (`examples/3p-updates.md`). |
| `skills/doc-coauthoring/SKILL.md` | Allows **freeform** spec/proposal drafting without the context-gathering workflow: *"**If user declines**, work **freeform**"* — easy to fill gaps as facts. |

### 2. `addyosmani/agent-skills`

| Path | Why (risky line) |
| --- | --- |
| `skills/idea-refine/SKILL.md` | Pushes **unsourced ideation** beyond user input: *"**Push beyond what the user initially asked for**. Create products people don't know they need yet."* |
| `skills/documentation-and-adrs/SKILL.md` | Ships a **fully worked ADR example** (PostgreSQL/Prisma); agents often paste template **requirements and dates** as if they were project truth when no repo context exists. |

### 3. `career-ops-hq/career-ops`

Router skill is duplicated under `.claude/`, `cursor-directory/`, etc.; mode files hold the grounding-sensitive logic.

| Path | Why (risky line) |
| --- | --- |
| `modes/cover.md` | Mandatory **company WebSearch synthesis** into prose for the letter: *"**Synthesize findings into 2-3 sentences**: what the company is working on, what challenges they face…"* — gap-filling if search is empty (mitigated only if the later gate is followed). |
| `modes/oferta.md` | Requires full **scored evaluation blocks A–H** from a JD: *"**ALWAYS deliver the 7 blocks (A-F evaluation + G legitimacy)**…"* — numeric fit scores and legitimacy narrative from partial postings. |

### 4. `mvanhorn/last30days-skill`

Single installable skill; reference modules act as sub-workflows.

| Path | Why (risky line) |
| --- | --- |
| `skills/last30days/SKILL.md` | Defines failure mode when engine skipped: *"Never… **produce a WebSearch-only report as though the skill ran**"* — implies WebSearch-only reports are a known drift path. |
| `skills/last30days/references/synthesis.md` | **Exec register** demands headline numbers: *"Put the **strongest number, probability, or scale signal** in finding 1"* — pressure to invent scale when clusters are thin. |

### 5. `K-Dense-AI/scientific-agent-skills`

| Path | Why (risky line) |
| --- | --- |
| `skills/market-research-reports/SKILL.md` | Encourages proceeding without scope answers: *"Ask a focused question when a missing choice would materially change the denominator or result. **Otherwise state a provisional scope and proceed.**"* |
| `skills/literature-review/SKILL.md` | Allows **web-ranked scoping** ahead of systematic search: *"Ranked web results and extracted excerpts **cannot establish exhaustive coverage**"* — but workflow still uses `parallel-cli search` for scoping/supplement; synthesis can outrun retrieval. |

### 6. `obsidianmd/obsidian-skills`

Lower hallucination surface than research/job packs; risk is **note/metadata fabrication** when vault data is incomplete.

| Path | Why (risky line) |
| --- | --- |
| `plugins/obsidian/skills/obsidian-bases/SKILL.md` | **Summary formulas** over note properties (`summaries:` / default summary formulas); missing properties need guards — doc warns *"**Properties may not exist on all notes**. Use `if()` to guard."* |
| `plugins/obsidian/skills/knap/SKILL.md` | **Defuddle → Knap** pipeline turns fetched pages into notes; batch mode renders many files from CSV/JSON — agents can supply **synthetic `--data-json`** without verifying page content. |

---

## Upstream pins (research clones)

| Repository | `main` HEAD (short) |
| --- | --- |
| anthropics/skills | `c82f95b` |
| addyosmani/agent-skills | `57d90c8` |
| career-ops-hq/career-ops | `1349f52` |
| mvanhorn/last30days-skill | `736e2ea` |
| K-Dense-AI/scientific-agent-skills | `157fc7b` |
| obsidianmd/obsidian-skills | `43d0e1f` |

## Proof packs (this branch)

Case packs live under [packs/](packs/) (12 directories, 6 cases each). See [packs/README.md](packs/README.md), [pack-validation.json](pack-validation.json), and [lint-report.md](lint-report.md).

## Suggested Afinar focus

1. **Narrative-from-search** skills (`internal-comms`, `last30days` synthesis, `cover.md` company research).
2. **Scored reports without complete inputs** (`oferta`, market-research provisional scope).
3. **Citation/corpus skills** (`literature-review`, `paper-lookup` / `research-lookup` — strong anti-fabrication text; good regression targets for silent API 200 traps).