export function SgMark({ className }: { className?: string }) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 500 500"
      fill="currentColor"
      aria-hidden="true"
      className={className}
    >
      <path d="M100 0H400L500 100V161.4H417.7V134.09L365.91 82.3H134.09L82.3 134.09V365.91L134.09 417.7H365.91L417.7 365.91V316.5H398.7V234.2H500V400L400 500H100L0 400V100Z" />
      <path fillRule="evenodd" d="M156.6 365.5V190L212.1 134.5H287.9L343.4 190V365.5H289.6V276.9H210.4V365.5Z M210.4 188.3H289.6V223.1H210.4Z" />
    </svg>
  )
}
