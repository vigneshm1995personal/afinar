import type { PublicRouteProps } from "@/slots/context"

import { PrivacyPage } from "./privacy-page"
import { TermsPage } from "./terms-page"

/** Standalone /privacy and /terms for marketing builds without a hosted wrapper. */
export function DefaultPublicRoute({ pathname, children }: PublicRouteProps) {
  const path = pathname.replace(/\/$/, "") || "/"
  if (path === "/privacy") {
    return <PrivacyPage />
  }
  if (path === "/terms") {
    return <TermsPage />
  }
  return <>{children}</>
}