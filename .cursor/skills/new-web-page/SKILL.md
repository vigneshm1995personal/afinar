---
name: new-web-page
description: >-
  Use when creating or updating any page or component under web/ (dashboard UI,
  marketing, legal, or docs pages) to enforce design tokens, accessibility,
  SEO/meta, and copy standards.
---
# New web page checklist

Follow [AGENTS.md](../../../AGENTS.md) and `.cursor/skills/frontend-design/SKILL.md` whenever creating or modifying a page in `web/`.

## 1. Design tokens & visual system

- Import and use tokens from `web/src/tokens.css` (`--background`, `--foreground`, `--muted-foreground`, `--placeholder`, `--border`, `--radius`, `--font-sans`, `--font-display`).
- Keep surfaces, chrome, and warnings neutral gray (OKLCH chroma `0`). Reserve chroma strictly for pass green (`--success`) and fail red (`--destructive`).
- Use `Geist Variable` typography; never introduce serif display fonts or ad-hoc color palettes.
- Reuse existing primitives in `web/src/components/ui/`, `SgMark`, and `MarketingFooter` before creating new components.

## 2. Accessibility & motion

- Preserve the keyboard skip-link targeting `#main` (`tabIndex={-1}`) and semantic landmarks (`<nav>`, `<main>`, `<footer>`, `aria-labelledby`).
- Ensure every interactive element is keyboard-operable (`Enter`/`Space`), has a visible focus ring (`outline-ring/50`), and meets WCAG AA contrast (enforced by `web/src/lib/tokens.test.ts` and `web/src/lib/copy.test.ts`: never use `/60` or `/70` washed-out ink or `disabled:opacity-50`).
- Honor `prefers-reduced-motion: reduce` for all CSS animations, transitions, and scroll reveals.
- Include meaningful `alt`, `width`, and `height` on images and explicit `htmlFor` labels on form controls.

## 3. SEO, metadata & copy

- Provide a single `<h1>`, clean heading hierarchy (`h1` → `h2` → `h3`), clear page `<title>`, and `<meta name="description">` on public pages.
- Write plain, direct customer copy ("Afinar AI", "decision model", "Run details", "Deploy"). Avoid internal jargon blocked by `web/src/lib/copy.test.ts` and never hardcode hosted Afinar URLs (`tests/test_oss_surface.py`).

## 4. Verification

- From `web/`, run `pnpm typecheck`, `pnpm test`, and `pnpm build`, plus `pnpm exec eslint` on the new or modified files.
- Add or update tests in `web/src/lib/` when adding new UI state, copy, or accessibility contracts.
