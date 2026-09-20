import type { ApiClient } from "@shop/shared";

const SID_KEY = "map.erp.analytics.sid";

function sessionId(): string {
  try {
    let sid = localStorage.getItem(SID_KEY);
    if (!sid) {
      sid = (crypto.randomUUID && crypto.randomUUID()) ||
        `s${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`;
      localStorage.setItem(SID_KEY, sid);
    }
    return sid;
  } catch {
    return "";
  }
}

/** 电商工作台商家操作埋点：fire-and-forget，失败静默，绝不影响主流程。 */
export function trackEvent(
  api: ApiClient,
  event: string,
  meta: Record<string, unknown> = {},
): void {
  void api.post<unknown>("/v1/erp/analytics/track", {
    event,
    session_id: sessionId(),
    path: window.location.pathname + window.location.search,
    meta,
  }).catch(() => {});
}

export function trackPageView(api: ApiClient): void {
  trackEvent(api, "page_view");
}
