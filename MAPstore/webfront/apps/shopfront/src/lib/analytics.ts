const SID_KEY = "mapshop.analytics.sid";
const ATTR_KEY = "sf_funnel_attr";

export type AnalyticsConsent = "unknown" | "granted" | "not_required" | "denied";

/** No consent authority is wired into shopfront yet; this set is intentionally empty. */
export const ANALYTICS_OPERATIONAL_EVENTS = new Set<string>();
const ANALYTICS_CONTEXT_KEYS = new Set(["page", "device", "country", "placement", "experiment"]);
const ANALYTICS_META_KEYS = new Set([
  "query", "results_count", "product_id", "product_ids", "compare_product_ids",
  "order_id", "reason_code", "category_id", "variant_id", "placement",
]);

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

/** No implicit granted/default state: unknown is the only current result. */
export function consentForAnalyticsEvent(_event: string): AnalyticsConsent {
  return "unknown";
}

/** A future authority-backed retry key is namespaced so event types cannot collide. */
export function makeAnalyticsIdempotencyKey(event: string, logicalId?: string): string {
  const nonce = logicalId || crypto.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  return `shopfront:${event}:${nonce}`.slice(0, 128);
}

function bounded(value: unknown, max = 512): string {
  return String(value ?? "").trim().slice(0, max);
}

function safeMetaValue(key: string, value: unknown): unknown {
  if (key === "product_ids" || key === "compare_product_ids") {
    return Array.isArray(value) ? value.slice(0, 3).map((item) => bounded(item, 36)) : undefined;
  }
  if (key === "results_count") {
    return typeof value === "number" && Number.isInteger(value) && value >= 0 ? Math.min(value, 1_000_000) : undefined;
  }
  return bounded(value);
}

/** Meta is allowlisted; free-text query is opt-in only for a granted v1 signal. */
export function sanitizeAnalyticsMeta(meta: Record<string, unknown> = {}, allowFreeText = false): Record<string, unknown> {
  const result: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(meta)) {
    if (!ANALYTICS_META_KEYS.has(key) || (key === "query" && !allowFreeText)) continue;
    const safe = safeMetaValue(key, value);
    if (safe !== undefined && safe !== "") result[key] = safe;
  }
  return result;
}

export function sanitizeAnalyticsContext(context: Record<string, unknown> = {}): Record<string, string> {
  const result: Record<string, string> = {};
  for (const [key, value] of Object.entries(context)) {
    if (!ANALYTICS_CONTEXT_KEYS.has(key)) continue;
    const safe = bounded(value, 128);
    if (safe) result[key] = safe;
  }
  return result;
}

export function analyticsDevice(): "mobile" | "tablet" | "desktop" {
  const ua = navigator.userAgent.toLowerCase();
  if (/ipad/.test(ua) || (/android/.test(ua) && !/mobile/.test(ua))) return "tablet";
  if (/mobi|iphone|ipod|android/.test(ua)) return "mobile";
  return "desktop";
}

export interface ShopfrontSignalOptions {
  consent?: AnalyticsConsent;
  product_id?: string;
  order_id?: string;
  variant_id?: string;
  placement?: string;
  meta?: Record<string, unknown>;
  context?: Record<string, unknown>;
  idempotencyKey?: string;
}

export function shouldSendV1Signal(event: string, consent: AnalyticsConsent): boolean {
  // not_required is not client-assertable: only an external authority may
  // produce granted, including for an event with no free-text fields.
  return Boolean(event) && consent === "granted";
}

/**
 * Future authority-backed v1 adapter. Current callers intentionally do not pass
 * granted, so this returns before fetch; denied/unknown/not_required never send.
 */
export function sendShopfrontSignal(event: string, options: ShopfrontSignalOptions = {}): void {
  const consent = options.consent || consentForAnalyticsEvent(event);
  if (!shouldSendV1Signal(event, consent)) return;
  const path = window.location.pathname;
  const meta = sanitizeAnalyticsMeta({
    ...options.meta,
    ...(options.product_id ? { product_id: options.product_id } : {}),
    ...(options.order_id ? { order_id: options.order_id } : {}),
    ...(options.variant_id ? { variant_id: options.variant_id } : {}),
    ...(options.placement ? { placement: options.placement } : {}),
  }, consent === "granted");
  const context = sanitizeAnalyticsContext({ page: path, device: analyticsDevice(), ...options.context });
  const idempotency_key = makeAnalyticsIdempotencyKey(event, options.idempotencyKey);
  const body = JSON.stringify({
    event, session_id: analyticsSessionId(), path, meta, consent, idempotency_key, context,
  });
  try {
    fetch("/v1/shop/track", {
      method: "POST", headers: { "Content-Type": "application/json" }, body,
      keepalive: true, credentials: "same-origin",
    }).catch(() => {});
  } catch {
    /* v1 telemetry never blocks the buyer journey */
  }
}

function safeGet(store: Storage, key: string): string {
  try { return store.getItem(key) || ""; } catch { return ""; }
}

function safeSet(store: Storage, key: string, value: string): void {
  try { store.setItem(key, value); } catch { /* legacy best effort */ }
}

function legacyAttribution() {
  const cached = safeGet(sessionStorage, ATTR_KEY);
  if (cached) {
    try { return JSON.parse(cached) as Record<string, string>; } catch { /* recapture */ }
  }
  const q = new URLSearchParams(window.location.search);
  const value = {
    utm_source: (q.get("utm_source") || "").slice(0, 128),
    utm_medium: (q.get("utm_medium") || "").slice(0, 128),
    utm_campaign: (q.get("utm_campaign") || "").slice(0, 128),
    referrer: (document.referrer || "").slice(0, 512),
  };
  safeSet(sessionStorage, ATTR_KEY, JSON.stringify(value));
  return value;
}

/** Explicit legacy compatibility path. It is not a v1 consent assertion. */
export function sendLegacyShopEvent(event: string, meta: Record<string, unknown> = {}, extra: Record<string, unknown> = {}): void {
  const body = JSON.stringify({
    event, session_id: analyticsSessionId(), path: window.location.pathname + window.location.search,
    meta, ...extra,
  });
  try {
    fetch("/v1/shop/track", {
      method: "POST", headers: { "Content-Type": "application/json" }, body,
      keepalive: true, credentials: "same-origin",
    }).catch(() => {});
  } catch { /* legacy telemetry is best effort */ }
}

/** Legacy search events are blocked because they contain free text without consent. */
export function trackShopEvent(event: string, meta: Record<string, unknown> = {}): void {
  if (event === "search" || event === "search_click" || event === "return_reason") return;
  sendLegacyShopEvent(event, meta);
}

export { legacyAttribution };
