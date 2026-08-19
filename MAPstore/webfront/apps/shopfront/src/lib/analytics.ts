const SID_KEY = "mapshop.analytics.sid";

export function analyticsSessionId(): string {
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

/** 买家前台埋点：匿名 POST /v1/shop/track，fire-and-forget。 */
export function trackShopEvent(
  event: string,
  meta: Record<string, unknown> = {},
): void {
  try {
    const body = JSON.stringify({
      event,
       session_id: analyticsSessionId(),
      path: window.location.pathname + window.location.search,
      meta,
    });
    fetch("/v1/shop/track", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body,
      keepalive: true,
    }).catch(() => {});
  } catch {
    /* 埋点失败静默 */
  }
}
