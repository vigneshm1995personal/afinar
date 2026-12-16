# TL lint report — round 2025-12-15 packs

Command (per pack): `afinar lint <pack>/skill --json` on **verbatim upstream** under `skill/`. Exit **0** = no TL01–TL04 hits; exit **1** = one or more template-literal / example slots that can invite gap-filling.

Full machine output: [pack-validation.json](./pack-validation.json).

| Pack | Lint exit | Finding count | Notes |
| --- | ---: | ---: | --- |
| `anthropics-skills-internal-comms` | 0 | 0 | Clean under TL rules |
| `anthropics-skills-doc-coauthoring` | 1 | 6 | TL03/TL04 on brainstorming/curation; TL01 on freeform feedback path |
| `addyosmani-agent-skills-idea-refine` | 1 | 2 | TL01 template brackets in one-pager outline |
| `addyosmani-agent-skills-documentation-and-adrs` | 1 | 3 | TL01 shell placeholders in drift-detection snippet |
| `career-ops-hq-career-ops-cover` | 1 | 4 | TL01 `{degree}` / greeting / JSON credential slots |
| `career-ops-hq-career-ops-oferta` | 1 | 13 | Many TL01 slots in report template (scores, blocks) |
| `mvanhorn-last30days-skill-last30days` | 1 | 69 | Large reference tree; many TL01 path/register slots |
| `mvanhorn-last30days-skill-synthesis` | 1 | 10 | Exec/creator register and ODDS-line instructions |
| `k-dense-ai-scientific-agent-skills-market-research-reports` | 1 | 1 | Single TL hit in scaffold text |
| `k-dense-ai-scientific-agent-skills-literature-review` | 1 | 7 | PRISMA/schematic prompt placeholders |
| `obsidianmd-obsidian-skills-obsidian-bases` | 0 | 0 | Clean under TL rules |
| `obsidianmd-obsidian-skills-knap` | 1 | 2 | TL01 in template variable examples |

**Hard-to-trap skills:** None of the twelve are poor grounding targets. `obsidian-bases` and `internal-comms` have **zero TL lint hits** but still produce narrative output (metrics, summaries, YAML over missing vault data); traps target those behaviors. `career-ops` packs ship **mode markdown only** (not the full career-ops repo); evals exercise the mode contract—full scripted gates need the product checkout on the Mac mini.