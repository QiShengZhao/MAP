import type { AnalyticsConsent } from "../state/analytics-consent";

export function pageViewNavigationId(key: string, pathname: string) {
  return `${key}\n${pathname}`;
}

/** Only the currently granted navigation may emit; missed navigation is never queued. */
export function shouldTrackPageView(consent: AnalyticsConsent, navigationId: string, sent: ReadonlySet<string>) {
  return consent === "granted" && !sent.has(navigationId);
}
