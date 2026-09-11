import assert from "node:assert/strict";
import { analyticsConsentStore } from "./analytics-consent.ts";

const originalFetch = globalThis.fetch;
try {
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push([url, options]);
    return { ok: true, json: async () => ({ consent: options.method === "POST" ? JSON.parse(options.body).consent : "granted", policy_version: "shop-analytics-v1" }) };
  };
  assert.equal(await analyticsConsentStore.refresh(), "granted");
  assert.equal(analyticsConsentStore.getSnapshot().consent, "granted");
  assert.deepEqual(calls[0], ["/v1/shop/analytics-consent", { credentials: "same-origin", headers: { Accept: "application/json" } }]);
  assert.equal(await analyticsConsentStore.setConsent("denied"), "denied");
  assert.deepEqual(JSON.parse(calls[1][1].body), { consent: "denied" });
  assert.equal(analyticsConsentStore.getSnapshot().consent, "denied");
  globalThis.fetch = async () => { throw new Error("offline"); };
  assert.equal(await analyticsConsentStore.refresh(), "unknown");
  assert.equal(analyticsConsentStore.getSnapshot().consent, "unknown", "GET failure must fail closed");
} finally {
  globalThis.fetch = originalFetch;
}
console.log("analytics consent: cookie-authority GET/POST and GET failure fail-closed checks passed");
