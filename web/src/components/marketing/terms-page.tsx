import { SgMark } from "@/components/brand/sg-mark"

import { MarketingFooter } from "./marketing-footer"
import styles from "./landing-page.module.css"
import legal from "./legal-page.module.css"

const CONTACT = "mailto:vignesh.dranzer@gmail.com"
const LICENSE = "https://github.com/vigneshm1995personal/skillgate/blob/main/LICENSE"

export function TermsPage() {
  return (
    <div className={styles.root}>
      <div className={legal.page}>
        <nav className={legal.nav}>
          <div className={styles.logo}>
            <SgMark className={styles.mark} />
            Skill Gate
          </div>
          <a className={legal.back} href="/">
            Home
          </a>
        </nav>

        <h1 className={legal.title}>Terms</h1>
        <p className={legal.updated}>Last updated: November 30, 2026</p>

        <div className={legal.prose}>
          <p>
            Skill Gate is open-source software licensed under the{" "}
            <a href={LICENSE} rel="noreferrer" target="_blank">
              Apache License 2.0
            </a>
            . By using the software, documentation, plugin, or this website you
            agree to these terms.
          </p>

          <h2>Software</h2>
          <p>
            The Skill Gate CLI, libraries, MCP server, plugin, and related
            materials are provided <strong>“as is”</strong>, without warranty of
            any kind, express or implied, including but not limited to
            warranties of merchantability, fitness for a particular purpose, and
            non-infringement. See the Apache-2.0 license for the full disclaimer.
          </p>
          <p>
            You are responsible for how you use the tools, including model API
            usage, cost, and compliance with your providers&apos; terms.
          </p>

          <h2>Website</h2>
          <p>
            Information on this site is provided for convenience. It may change
            without notice. We do not guarantee uninterrupted availability of
            the website or any hosted services.
          </p>

          <h2>Contact</h2>
          <p>
            Questions about these terms:{" "}
            <a href={CONTACT}>vignesh.dranzer@gmail.com</a>.
          </p>
        </div>
      </div>
      <MarketingFooter />
    </div>
  )
}