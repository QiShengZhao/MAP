import assert from "node:assert/strict";
import test from "node:test";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

const require = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require("jsdom")); } catch { ({ JSDOM } = createRequire(`${process.env.MAP_DOM_TOOLS || "/private/tmp/map-support-dom"}/package.json`)("jsdom")); }

test("RefundSummaryPanel keeps request intent separate from provider evidence", async t => {
  const vite = await createTestViteServer({ root: fileURLToPath(new URL("../..", import.meta.url)), appType: "custom" });
  try {
    const { RefundSummaryPanel } = await vite.ssrLoadModule("/src/components/RefundSummaryPanel.tsx");
    const labels = { title: "Refund progress", request: "Request", requestedAmount: "Requested", fullOrder: "Full order", providerVerified: "Provider confirmed", providerPending: "Awaiting provider", verifiedAmount: "Confirmed", noReceipt: "No receipt", currencyMismatch: "Currency mismatch" };
    const formatMoney = (cents, currency) => `${currency} ${cents}`;
    const render = summary => JSDOM.fragment(renderToStaticMarkup(createElement(RefundSummaryPanel, { summary, orderCurrency: "USD", formatMoney, labels })));
    await t.test("pending request and no receipt never appear successful", () => {
      const fragment = render({ currency: "USD", request: { status: "pending", requested_cents: 2500, full_order_request: false }, provider_verified: { receipt_count: 0, cumulative_refunded_cents: 0 } });
      assert.match(fragment.textContent, /Requested.*USD 2500/s); assert.match(fragment.textContent, /Awaiting provider/); assert.match(fragment.textContent, /No receipt/); assert.doesNotMatch(fragment.textContent, /Provider confirmed/);
    });
    await t.test("full-order request does not become a refunded amount", () => {
      const fragment = render({ currency: "USD", request: { status: "approved", requested_cents: 0, full_order_request: true }, provider_verified: { receipt_count: 1, cumulative_refunded_cents: 1200 } });
      const values = [...fragment.querySelectorAll("dd")].map(node => node.textContent);
      assert.deepEqual(values, ["approved", "Full order", "Confirmed: USD 1200"]);
    });
    await t.test("currency mismatch fails closed", () => {
      const fragment = JSDOM.fragment(renderToStaticMarkup(createElement(RefundSummaryPanel, { summary: { currency: "EUR", request: { status: "succeeded", requested_cents: 100, full_order_request: false }, provider_verified: { receipt_count: 1, cumulative_refunded_cents: 100 } }, orderCurrency: "USD", formatMoney, labels })));
      assert.match(fragment.textContent, /Currency mismatch/); assert.doesNotMatch(fragment.textContent, /EUR 100/);
    });
    await t.test("pending, approved, and rejected request states are accessible and preserved", () => {
      for (const status of ["pending", "approved", "rejected"]) {
        const fragment = render({ currency: "USD", request: { status, requested_cents: 1800, full_order_request: false }, provider_verified: { receipt_count: 0, cumulative_refunded_cents: 0 } });
        const node = fragment.querySelector('[data-testid="refund-request-status"]');
        assert.ok(node);
        assert.equal(node.getAttribute("role"), "status");
        assert.equal(node.getAttribute("data-status"), status);
        assert.equal(node.getAttribute("aria-label"), `Request: ${status}`);
      }
    });
  } finally { await vite.close(); }
});
