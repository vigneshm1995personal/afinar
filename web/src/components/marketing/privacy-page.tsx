import { SgMark } from "@/components/brand/sg-mark"

import { MarketingFooter } from "./marketing-footer"
import styles from "./landing-page.module.css"
import legal from "./legal-page.module.css"

const CONTACT = "mailto:vignesh.dranzer@gmail.com"

export function PrivacyPage() {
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

        <h1 className={legal.title}>Privacy</h1>
        <p className={legal.updated}>Last updated: November 30, 2026</p>

        <div className={legal.prose}>
          <p>
            Skill Gate is designed to run on your machine. The open-source CLI,
            local UI, stdio MCP server, and Cursor / Claude Code plugin do not
            require a Skill Gate account and do not send your skill packs, eval
            data, or source code to a Skill Gate-operated cloud service for
            checking or scoring.
          </p>

          <h2>Local tools and the plugin</h2>
          <ul>
            <li>
              Checks and judges call model providers you configure (for example
              OpenAI, Anthropic, or OpenRouter) using API keys and credentials
              stored on your computer.
            </li>
            <li>
              The plugin starts a local MCP server on your machine. It does not
              upload repository contents to Skill Gate.
            </li>
            <li>
              The <code>doctor</code> tool reports only whether keys are present
              (booleans), not secret values.
            </li>
            <li>
              If <code>skillgate</code> is not on your PATH, the plugin launcher
              may run <code>uvx</code> to download and execute the{" "}
              <code>skillgate-ai[mcp]</code> package from PyPI. That is a
              package fetch to PyPI, not Skill Gate telemetry.
            </li>
          </ul>

          <h2>This website</h2>
          <p>
            The marketing and documentation pages at skill-gate-ai.app are served
            like a normal website. Our hosting provider may log standard request
            metadata (for example IP address, browser user agent, and URLs
            requested) as part of operating the site. The UI sources in this
            open-source repository do not embed third-party analytics scripts; a
            given deployment may add its own analytics or sign-in features outside
            this tree.
          </p>
          <p>
            If you use a hosted Skill Gate web product that requires sign-in,
            that service may collect account and usage information needed to
            operate it. That collection is separate from the local CLI, MCP, and
            plugin.
          </p>

          <h2>Contact</h2>
          <p>
            Questions about this policy:{" "}
            <a href={CONTACT}>vignesh.dranzer@gmail.com</a>.
          </p>
        </div>
      </div>
      <MarketingFooter />
    </div>
  )
}