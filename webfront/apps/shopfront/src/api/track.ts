/* 转化漏斗埋点 → POST /v1/shop/track（免登录，204）。
 *
 * 不走 api/client.ts 的 req()：那个封装在非 2xx 时抛 ShopApiError，且没有
 * keepalive。埋点两条都要反过来——失败必须静默（绝不能阻断下单主路径），
 * 且 begin_checkout / payment_redirect 紧跟着页面跳转，没有 keepalive 的
 * 请求会被浏览器在导航时直接丢掉，正好丢在漏斗最关键的那一环。
 */

/** 后端 FUNNEL_EVENTS 白名单；不在其中的事件后端返回 400。 */
export type FunnelEvent =
  | "product_view"
  | "add_to_cart"
  | "begin_checkout"
  | "payment_redirect"
  | "payment_success"
  | "payment_fail";

// 与旧版静态商城 (backend/app/static/js/shop.js) 用同一个 key：两套前台
// 共享 session id 空间，同一访客在新旧页面间往返不会被算成两个会话。
const SID_KEY = "sf_funnel_sid";
const ATTR_KEY = "sf_funnel_attr";

interface Attribution {
  utm_source: string;
  utm_medium: string;
  utm_campaign: string;
  referrer: string;
}

function safeGet(store: Storage, k: string): string {
  try {
    return store.getItem(k) || "";
  } catch {
    return ""; // 隐私模式下 storage 抛异常
  }
}

function safeSet(store: Storage, k: string, v: string) {
  try {
    store.setItem(k, v);
  } catch {
    /* 隐私模式：埋点降级为无会话，不报错 */
  }
}

function sessionId(): string {
  let sid = safeGet(localStorage, SID_KEY);
  if (!sid) {
    sid =
      (typeof crypto !== "undefined" && crypto.randomUUID?.()) ||
      `s${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`;
    safeSet(localStorage, SID_KEY, sid);
  }
  return sid;
}

/** 落地时的 UTM/referrer，整个会话内固定复用。
 *
 * 必须在**落地那一刻**存下来：站内翻几页后 URL 上的 utm 就没了，而首次触点
 * 恰恰是归因要记的那件事。后端按首次事件写 first_*，所以每个事件都带上这份
 * 快照，即使首个上报事件不是落地页浏览，归因也不会错。
 */
function attribution(): Attribution {
  const cached = safeGet(sessionStorage, ATTR_KEY);
  if (cached) {
    try {
      return JSON.parse(cached) as Attribution;
    } catch {
      /* 快照损坏则按下面重新采一次 */
    }
  }
  const q = new URLSearchParams(window.location.search);
  const attr: Attribution = {
    utm_source: (q.get("utm_source") || "").slice(0, 128),
    utm_medium: (q.get("utm_medium") || "").slice(0, 128),
    utm_campaign: (q.get("utm_campaign") || "").slice(0, 128),
    referrer: (document.referrer || "").slice(0, 512),
  };
  safeSet(sessionStorage, ATTR_KEY, JSON.stringify(attr));
  return attr;
}

/** 粗判设备；服务端会用 User-Agent 覆盖，这里只是无 UA 时的兜底。 */
function device(): "mobile" | "tablet" | "desktop" {
  const ua = navigator.userAgent.toLowerCase();
  if (/ipad/.test(ua) || (/android/.test(ua) && !/mobile/.test(ua))) return "tablet";
  if (/mobi|iphone|ipod|android/.test(ua)) return "mobile";
  return "desktop";
}

interface TrackExtra {
  product_id?: string;
  order_id?: string;
  variant_id?: string;
  placement?: string;
  meta?: Record<string, unknown>;
}

export function trackFunnel(event: FunnelEvent, extra: TrackExtra = {}): void {
  const body = JSON.stringify({
    event,
    session_id: sessionId(),
    product_id: extra.product_id || "",
    order_id: extra.order_id || "",
    variant_id: extra.variant_id || "",
    placement: extra.placement || "",
    path: window.location.pathname + (window.location.hash || ""),
    meta: extra.meta || {},
    device: device(),
    ...attribution(),
  });
  try {
    fetch("/v1/shop/track", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body,
      keepalive: true,
      credentials: "same-origin",
    }).catch(() => {});
  } catch {
    /* 埋点永不抛到调用方 */
  }
}
