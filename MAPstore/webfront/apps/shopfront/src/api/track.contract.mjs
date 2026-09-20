import assert from "node:assert/strict";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";

const originalWindow = globalThis.window;
const originalLocalStorage = globalThis.localStorage;
const originalFetch = globalThis.fetch;
const vite = await createTestViteServer({ root: process.cwd(), appType: "custom" });
try {
  const { analyticsConsentStore } = await vite.ssrLoadModule("/src/state/analytics-consent.ts");
  const { trackFunnel, shouldTrackCurrentProductView } = await vite.ssrLoadModule("/src/api/track.ts");
  globalThis.window = { location: { pathname: "/product/keyboard" } };
  globalThis.localStorage = { getItem: () => "session-1", setItem() {}, removeItem() {} };
  const requests = [];
  globalThis.fetch = async (url, options = {}) => {
    if (!options.method) return { ok: true, json: async () => ({ consent: "granted", policy_version: "shop-analytics-v1" }) };
    requests.push([url, JSON.parse(options.body)]);
    return { ok: true, json: async () => ({}) };
  };
  await analyticsConsentStore.refresh();
  trackFunnel("product_view", { product_id: "product-1" });
  trackFunnel("add_to_cart", { product_id: "product-1", variant_id: "variant-blue" });
  trackFunnel("begin_checkout", {
    product_ids: ["product-1", "product-2", "product-1"],
    checkoutItems: [
      { product_id: "product-1", variant_id: "variant-blue" },
      { product_id: "product-2" },
    ],
    analyticsRedirectIdempotencyKey: "must-not-override-begin-checkout",
  });
  trackFunnel("payment_redirect", {
    order_id: "order-id-actual-1",
    analyticsRedirectToken: "hume-signed-redirect-capability",
    analyticsRedirectIdempotencyKey: "hume-redirect-idempotency-key",
  });
  assert.equal(requests.length, 4);
  assert.deepEqual([requests[0][1].event, requests[0][1].product_id, requests[0][1].variant_id], ["product_view", "product-1", undefined]);
  assert.deepEqual([requests[1][1].event, requests[1][1].product_id, requests[1][1].variant_id], ["add_to_cart", "product-1", "variant-blue"]);
  assert.notEqual(requests[0][1].idempotency_key, requests[1][1].idempotency_key, "each user action has a distinct idempotency key");
  assert.equal("shop" in requests[1][1] || "merchant" in requests[1][1], false, "client merchant hints are not sent as ownership facts");
  assert.deepEqual(requests[2][1].product_ids, ["product-1", "product-2"], "checkout must carry the bounded current product set");
  assert.deepEqual(requests[2][1].checkout_items, [
    { product_id: "product-1", variant_id: "variant-blue" },
    { product_id: "product-2" },
  ], "checkout items must keep each variant attached to its product while supporting no-variant products");
  assert.deepEqual(
    Array.from(new Set(requests[2][1].checkout_items.map((item) => item.product_id))),
    requests[2][1].product_ids,
    "checkout_items and product_ids must describe the same product set",
  );
  assert.equal(requests[2][1].meta.product_ids, undefined, "checkout product identifiers are top-level, not free-form meta");
  assert.notEqual(requests[2][1].idempotency_key, "must-not-override-begin-checkout", "only payment_redirect may accept a server key override");
  assert.equal(requests[3][1].order_id, "order-id-actual-1", "payment redirect must use the actual Order id");
  assert.equal(requests[3][1].analytics_redirect_token, "hume-signed-redirect-capability");
  assert.equal(requests[3][1].idempotency_key, "hume-redirect-idempotency-key", "payment redirect must use Hume's exact server key");
  assert.equal("analytics_redirect_token" in requests[3][1].meta, false, "redirect capability must not enter meta");
  assert.equal("analytics_redirect_token" in requests[3][1].context, false, "redirect capability must not enter context");
  trackFunnel("payment_redirect", { order_id: "order-id-actual-1", analyticsRedirectToken: "hume-signed-redirect-capability" });
  assert.equal(requests.length, 4, "payment redirect without Hume's server key must fail closed");
  trackFunnel("payment_redirect", { order_id: "order-id-actual-1", analyticsRedirectIdempotencyKey: "hume-redirect-idempotency-key" });
  assert.equal(requests.length, 4, "payment redirect without the Hume capability must fail closed");
  assert.equal(shouldTrackCurrentProductView("unknown", "product-1", ""), false);
  assert.equal(shouldTrackCurrentProductView("granted", "product-1", ""), true);
  assert.equal(shouldTrackCurrentProductView("granted", "product-1", "product-1"), false, "late consent does not replay the same confirmed product");
  assert.equal(shouldTrackCurrentProductView("granted", "product-2", "product-1"), true, "only the current confirmed product is eligible");
  assert.equal(shouldTrackCurrentProductView("denied", "product-2", "product-1"), false);
  globalThis.fetch = async () => { throw new Error("offline"); };
  await analyticsConsentStore.refresh();
  trackFunnel("add_to_cart", { product_id: "product-2", variant_id: "variant-red" });
  assert.equal(requests.length, 4, "unknown consent must not send legacy or v1 funnel events");
} finally {
  await vite.close();
  if (originalWindow === undefined) delete globalThis.window; else globalThis.window = originalWindow;
  if (originalLocalStorage === undefined) delete globalThis.localStorage; else globalThis.localStorage = originalLocalStorage;
  globalThis.fetch = originalFetch;
}
console.log("track funnel: consent-gated v1 product/variant envelope, action idempotency, and current-product gating passed");
