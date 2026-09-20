/* Run with: node --experimental-strip-types src/lib/analytics-v1.contract.mjs */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";

const vite = await createTestViteServer({ root: process.cwd(), appType: "custom" });
const {
  ANALYTICS_OPERATIONAL_EVENTS,
  consentForAnalyticsEvent,
  makeAnalyticsIdempotencyKey,
  sanitizeAnalyticsContext,
  sanitizeAnalyticsMeta,
  shouldSendV1Signal,
} = await vite.ssrLoadModule("/src/lib/analytics.ts");

if (consentForAnalyticsEvent("page_view") !== "unknown") throw new Error("without an authority, page_view consent must remain unknown");
if (consentForAnalyticsEvent("search") !== "unknown") throw new Error("search must remain consent-gated without an authority");
if (consentForAnalyticsEvent("search_click") !== "unknown") throw new Error("search_click must remain consent-gated without an authority");
if (ANALYTICS_OPERATIONAL_EVENTS.size !== 0 || ANALYTICS_OPERATIONAL_EVENTS.has("search")) throw new Error("no event may be operationally allowlisted without a consent authority");
if (shouldSendV1Signal("page_view", "unknown") || shouldSendV1Signal("page_view", "denied")) throw new Error("unknown/denied v1 signals must not fetch");
if (!shouldSendV1Signal("page_view", "granted")) throw new Error("future v1 adapter must accept authority-backed granted consent");

const key = makeAnalyticsIdempotencyKey("page_view", "logical-1");
if (key !== makeAnalyticsIdempotencyKey("page_view", "logical-1")) throw new Error("retry must reuse a stable idempotency key");
if (key === makeAnalyticsIdempotencyKey("product_view", "logical-1")) throw new Error("different events must not collide");

const meta = sanitizeAnalyticsMeta({ product_id: "p-1", query: "secret free text", price_cents: 10, email: "buyer@example.com" });
if ("price_cents" in meta || "email" in meta || "query" in meta || !meta.product_id) throw new Error("unknown-consent analytics meta must exclude free text, PII, and owner price facts");
if (!sanitizeAnalyticsMeta({ query: "explicitly granted" }, true).query) throw new Error("granted adapter may carry the backend-allowlisted query field");
const context = sanitizeAnalyticsContext({ page: "/shop", device: "desktop", experiment: "blue", email: "buyer@example.com" });
if ("email" in context || context.page !== "/shop") throw new Error("analytics context must be allowlisted");

const trackSource = fs.readFileSync(path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../api/track.ts"), "utf8");
const analyticsSource = fs.readFileSync(path.resolve(path.dirname(fileURLToPath(import.meta.url)), "./analytics.ts"), "utf8");
if (!trackSource.includes("sendShopfrontSignal")) throw new Error("funnel tracking must use the consent-gated v1 sender");
if (!analyticsSource.includes("sendLegacyShopEvent")) throw new Error("non-query legacy events must preserve their compatibility path");
if (!analyticsSource.includes("if (!shouldSendV1Signal(event, consentForAnalyticsEvent(event))) return")) throw new Error("unknown/denied legacy signals must fail closed before fetch");
if (!analyticsSource.includes("analyticsConsentStore.getSnapshot")) throw new Error("analytics consent must come from the cookie authority store, not client persistence");
if (!analyticsSource.includes("idempotency_key")) throw new Error("v1 signals must include idempotency_key");
if (!analyticsSource.includes("context:")) throw new Error("v1 signals must include context");
if (!analyticsSource.includes("checkout_items")) throw new Error("checkout events must use Hume's top-level checkout_items contract");
if (!analyticsSource.includes("analytics_redirect_token")) throw new Error("payment redirect must carry the Hume capability only at the transport boundary");
if (!analyticsSource.includes("event === \"payment_redirect\" && (!order_id || !redirectToken || !redirectIdempotencyKey)")) throw new Error("payment redirect must fail closed without Order id, Hume capability, and Hume key");
if (!analyticsSource.includes("? redirectIdempotencyKey\n    : makeAnalyticsIdempotencyKey(event)")) throw new Error("only payment_redirect may override the generated idempotency key");
if (analyticsSource.includes("analytics_redirect_token: redirectToken } : {}),\n    ...(options.placement")) throw new Error("redirect capability must not be nested into meta");

console.log("phase4F shopfront analytics contract: ok");
await vite.close();
