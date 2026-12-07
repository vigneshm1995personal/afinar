import { readFileSync } from "node:fs"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"
import { describe, expect, it } from "vitest"

import { gateTone, stageTitle, stampBadgeProps } from "@/components/dashboard/chrome"

const dir = dirname(fileURLToPath(import.meta.url))

describe("stampBadgeProps", () => {
  it("shows a passing run as Ready, not Blocked", () => {
    const props = stampBadgeProps("pass")
    expect(props.passed).toBe(true)
    expect(gateTone(props.gate, props.passed)).toBe("green")
    expect(gateTone("blocked", false)).toBe("red")
  })

  it("shows a needs-review run as REVIEW, not RED", () => {
    const props = stampBadgeProps("review")
    expect(props.passed).toBe(true)
    expect(gateTone(props.gate, props.passed)).toBe("review")
    expect(gateTone("needs review", true)).toBe("review")
    expect(gateTone("needs review", true)).not.toBe("green")
  })
})

describe("stageTitle", () => {
  it("calls the skills list Skill Repository, matching the hosted shell", () => {
    expect(stageTitle("repository")).toBe("Skill Repository")
  })
})

describe("sidebar header", () => {
  it("shows the mark beside the Afinar AI wordmark", () => {
    const sidebar = readFileSync(join(dir, "app-sidebar.tsx"), "utf8")
    const mark = readFileSync(join(dir, "../brand/sg-mark.tsx"), "utf8")
    const svg = readFileSync(join(dir, "../../../public/sg-mark.svg"), "utf8")
    const aPath =
      "M156.6 365.5V190L212.1 134.5H287.9L343.4 190V365.5H289.6V276.9H210.4V365.5Z M210.4 188.3H289.6V223.1H210.4Z"
    const oldLetters = "M156.6 134.5H321.3V188.3H210.4V223.1H321.3V365.5H156.6V311.7H267.5V276.9H156.6Z"
    expect(sidebar).toMatch(/Afinar AI/)
    expect(sidebar).not.toMatch(/Skill\s*Gate/)
    expect(sidebar).toMatch(/Evaluate, Gate, Deploy/)
    expect(sidebar).toMatch(/SgMark/)
    expect(sidebar).not.toMatch(/skill-gate-mark/)
    expect(sidebar).not.toMatch(/sg-ink-bar/)
    expect(mark).toContain("M100 0")
    expect(mark).toContain('fill="currentColor"')
    expect(mark).toContain('fillRule="evenodd"')
    expect(mark).toContain(aPath)
    expect(mark).not.toContain(oldLetters)
    expect(svg).toContain("M100 0")
    expect(svg).toContain("currentColor")
    expect(svg).toContain('fill-rule="evenodd"')
    expect(svg).toContain(aPath)
    expect(svg).not.toContain(oldLetters)
  })
})

describe("hosted gate badge", () => {
  it("uses the hosted GREEN and RED badges", () => {
    const chrome = readFileSync(join(dir, "chrome.tsx"), "utf8")
    const badge = chrome.slice(
      chrome.indexOf("export function GateBadge"),
      chrome.indexOf("export function SectionLabel")
    )
    expect(badge).toMatch(/GREEN/)
    expect(badge).toMatch(/RED/)
    expect(badge).toMatch(/REVIEW/)
    expect(badge).toMatch(/variant="destructive"/)
    expect(badge).toMatch(/variant="warning"/)
  })

  it("keeps missing-key and deploy Blocked banners monochrome", () => {
    const evalPage = readFileSync(join(dir, "eval-page.tsx"), "utf8")
    const deploy = readFileSync(join(dir, "deploy-page.tsx"), "utf8")
    const missing = evalPage.slice(
      evalPage.indexOf('id="missing-key"'),
      evalPage.indexOf('id="missing-key-hint"')
    )
    expect(missing).not.toMatch(/variant="destructive"/)
    expect(deploy).toMatch(/id="deploy-note"/)
    expect(deploy).toMatch(
      /id="deploy-note"[\s\S]{0,120}variant=\{deployAllowed \? "default" : "destructive"\}/
    )
  })
})
