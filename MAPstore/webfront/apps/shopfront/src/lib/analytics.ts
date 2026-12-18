import { analyticsConsentStore, type AnalyticsConsent } from "../state/analytics-consent";
import { STORE_SLUG } from "./single-store";

const SID_KEY = "mapshop.analytics.sid";
const ATTR_KEY = "sf_funnel_attr";

/** Consent is read from the same-origin, HttpOnly-cookie authority. */
export const ANALYTICS_OPERATIONAL_EVENTS = new Set<string>();
const ANALYTICS_CONTEXT_KEYS = new Set(["page", "device", "country", "placement", "experiment"]);
const ANALYTICS_META_KEYS = new Set([
  "query", "results_count", "product_id", "product_ids", "compare_product_ids",
  "order_id", "reason_code", "category_id", "variant_id", "placement",
  "content_source_id",
]);

export function analyticsSessionId(): string {
  // A full page navigation briefly starts the cookie-authority refresh in the
  // `unknown` state. Keep the opaque SID during that fail-closed interval so
  // a later explicit grant can continue the same session; only an authority
  // confirmed denial/revocation must erase it. No event is sent unless the
  // current snapshot is granted.
  const consent = analyticsConsentStore.getSnapshot().consent;
  if (consent === "unknown") return "";
  if (consent === "denied") {
    try { localStorage.removeItem(SID_KEY); } catch { /* storage is not required for shopping */ }
    return "";
  }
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

/** This does not infer consent from localStorage, URL state, or caller input. */
export function consentForAnalyticsEvent(_event: string): AnalyticsConsent {
  return analyticsConsentStore.getSnapshot().consent;
}

/** A future authority-backed retry key is namespaced so event types cannot collide. */
export function makeAnalyticsIdempotencyKey(event: string, logicalId?: string): string {
  const nonce = logicalId || crypto.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  return `shopfront:${event}:${nonce}`.slice(0, 128);
}

function bounded(value: unknown, max = 512): string {
  return String(value ?? "").trim().slice(0, max);
}

/** URL query/hash data can contain search text, tokens or checkout information. */
export function sanitizeAnalyticsPath(input: string): string {
  try { return new URL(input, "https://storefront.invalid").pathname.slice(0, 255); }
  catch { return ""; }
}

export function sanitizeAnalyticsReferrer(input: unknown): string {
  if (typeof input !== "string" || !input) return "";
  try {
    const url = new URL(input);
    return ["https:", "http:"].includes(url.protocol) ? `${url.origin}${url.pathname}`.slice(0, 512) : "";
  } catch { return ""; }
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
  if (/ipad/.test(ua) || (/android/.test(ua) && !/mobile/.test(ua)) ||
    (/macintosh/.test(ua) && navigator.maxTouchPoints > 1)) return "tablet";
  if (/mobi|iphone|ipod|android/.test(ua)) return "mobile";
  if (window.matchMedia?.("(pointer: coarse)").matches && window.innerWidth < 768) return "mobile";
  return "desktop";
}

export interface ShopfrontSignalOptions {
  consent?: AnalyticsConsent;
  product_id?: string;
  product_ids?: string[];
  order_id?: string;
  variant_id?: string;
  checkoutItems?: Array<{ product_id: string; variant_id?: string; content_source_token?: string }>;
  placement?: string;
  meta?: Record<string, unknown>;
  context?: Record<string, unknown>;
  /** Opaque server capability for payment_redirect; never persisted or nested. */
  analyticsRedirectToken?: string | null;
  /** Opaque Hume-issued request key; accepted only for payment_redirect. */
  analyticsRedirectIdempotencyKey?: string | null;
  /** Catalog-issued journal source capability; never persisted as raw metadata. */
  contentSourceToken?: string | null;
}

function boundedIdentifier(value: unknown, max = 128): string {
  if (typeof value !== "string") return "";
  const identifier = value.trim();
  return identifier && identifier.length <= max ? identifier : "";
}

function checkoutProductReferences(options: ShopfrontSignalOptions) {
  const checkout_items = (options.checkoutItems ?? []).flatMap((item) => {
    const product_id = boundedIdentifier(item?.product_id, 128);
    const variant_id = boundedIdentifier(item?.variant_id, 128);
    const content_source_token = boundedIdentifier(item?.content_source_token, 2048);
    return product_id ? [{ product_id, ...(variant_id ? { variant_id } : {}),
      ...(content_source_token ? { content_source_token } : {}) }] : [];
  }).slice(0, 50);
  // Checkout lines establish the authoritative client-side collection. This
  // prevents a caller from pairing a product_ids set with unrelated variants.
  const product_ids = checkout_items.length
    ? Array.from(new Set(checkout_items.map((item) => item.product_id)))
    : Array.from(new Set((options.product_ids ?? [])
      .map((productId) => boundedIdentifier(productId, 128))
      .filter(Boolean))).slice(0, 50);
  return { product_ids, checkout_items };
}

function analyticsRedirectToken(value: unknown): string {
  // Tokens are opaque bearer capabilities. Truncating or normalizing them can
  // accidentally change their authorization meaning, so invalid values drop.
  return typeof value === "string"
    && value.length > 0
    && value.length <= 4096
    && value === value.trim()
    ? value
    : "";
}

function analyticsRedirectIdempotencyKey(value: unknown): string {
  // Like the capability, this value is an exact server proof binding. Do not
  // normalize, truncate, store, or reuse it for any other event type.
  return typeof value === "string"
    && value.length > 0
    && value.length <= 512
    && value === value.trim()
    ? value
    : "";
}

export function shouldSendV1Signal(event: string, consent: AnalyticsConsent): boolean {
  return Boolean(event) && consent === "granted";
}

/** Only a current grant from the server can enable the storefront sender. */
export function sendShopfrontSignal(event: string, options: ShopfrontSignalOptions = {}): void {
  const consent = consentForAnalyticsEvent(event);
  if (!shouldSendV1Signal(event, consent)) return;
  const path = sanitizeAnalyticsPath(window.location.pathname).replace(/(\/orders)\/[^/]+$/, "$1");
  const product_id = options.product_id ? bounded(options.product_id, 36) : "";
  const variant_id = options.variant_id ? bounded(options.variant_id, 36) : "";
  const order_id = boundedIdentifier(options.order_id, 128);
  const { product_ids, checkout_items } = checkoutProductReferences(options);
  const redirectToken = analyticsRedirectToken(options.analyticsRedirectToken);
  const redirectIdempotencyKey = analyticsRedirectIdempotencyKey(options.analyticsRedirectIdempotencyKey);
  // Hume issues this capability only after creating the Order. Do not emit an
  // unauthenticated redirect assertion, and never downgrade to order_no. Its
  // proof is bound server-side to Order id, seller, purpose and a 300s TTL.
  if (event === "payment_redirect" && (!order_id || !redirectToken || !redirectIdempotencyKey)) return;
  const meta = sanitizeAnalyticsMeta({
    ...options.meta,
    ...(options.placement ? { placement: options.placement } : {}),
  });
  const context = sanitizeAnalyticsContext({ ...options.context, page: path, device: analyticsDevice(), placement: STORE_SLUG });
  const idempotency_key = event === "payment_redirect"
    ? redirectIdempotencyKey
    : makeAnalyticsIdempotencyKey(event);
  const body = JSON.stringify({
    event, session_id: analyticsSessionId(), path, meta, consent, idempotency_key, context,
    ...(product_id ? { product_id } : {}),
    ...(product_ids.length ? { product_ids } : {}),
    ...(variant_id ? { variant_id } : {}),
    ...(checkout_items.length ? { checkout_items } : {}),
    ...(order_id ? { order_id } : {}),
    ...(redirectToken ? { analytics_redirect_token: redirectToken } : {}),
    ...(options.contentSourceToken ? { content_source_token: options.contentSourceToken } : {}),
  });
  try {
    fetch("/v1/shop/track", {
      method: "POST", headers: { "Content-Type": "application/json" }, body,
      keepalive: true, credentials: "same-origin", referrerPolicy: "no-referrer",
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
  if (consentForAnalyticsEvent("legacy_attribution") !== "granted") return {};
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
  if (!shouldSendV1Signal(event, consentForAnalyticsEvent(event))) return;
  const body = JSON.stringify({
    ...extra,
    event, session_id: analyticsSessionId(), path: sanitizeAnalyticsPath(window.location.href),
    referrer: sanitizeAnalyticsReferrer(extra.referrer),
    meta: sanitizeAnalyticsMeta(meta, false),
  });
  try {
    fetch("/v1/shop/track", {
      method: "POST", headers: { "Content-Type": "application/json" }, body,
      keepalive: true, credentials: "same-origin",
    }).catch(() => {});
  } catch { /* legacy telemetry is best effort */ }
}

/** Never include search text, filter values or URL parameters in the funnel. */
export function trackShopEvent(event: "search" | "search_click" | "page_view", meta: Record<string, unknown> = {}): void {
  sendShopfrontSignal(event, {
    product_id: event === "search_click" ? boundedIdentifier(meta.product_id) : undefined,
    meta: event === "search" ? { results_count: meta.results_count } :
      event === "page_view" && meta.placement === "cart_drawer" ? { placement: "cart_drawer" } : {},
  });
}

if (typeof window !== "undefined") {
  if (analyticsConsentStore.getSnapshot().consent !== "granted") analyticsSessionId();
  analyticsConsentStore.subscribe(() => { if (analyticsConsentStore.getSnapshot().consent !== "granted") analyticsSessionId(); });
}

export { legacyAttribution };
