import styles from "./landing-page.module.css"

const GITHUB = "https://github.com/vigneshm1995personal/skillgate"

export function MarketingFooter() {
  return (
    <footer className={styles.footer}>
      <div className={styles.footerInner}>
        <span>Skill Gate</span>
        <div className={styles.footerLinks}>
          <a href="/privacy">Privacy</a>
          <a href="/terms">Terms</a>
          <a href={GITHUB} rel="noreferrer" target="_blank">
            Open source on GitHub
          </a>
        </div>
      </div>
    </footer>
  )
}