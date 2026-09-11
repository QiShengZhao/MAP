import assert from "node:assert/strict";
import {
  isShippingQuoteCurrent,
  isShippingQuoteReady,
  normalizeDestinationCountry,
  resolveShippingQuote,
  shippingQuoteIdentity,
  shippingQuoteItems,
} from "./shipping-quote.ts";

assert.equal(normalizeDestinationCountry(" us "), "US");
assert.equal(normalizeDestinationCountry("USA"), "");
assert.equal(shippingQuoteItems([
  { productId: "p", variantId: "red", quantity: 1 },
  { productId: "p", variantId: "red", quantity: 2 },
  { productId: "p", variantId: "blue", quantity: 1 },
]), "p~blue:1,p~red:3", "shipping identity aggregates only identical SKUs");
assert.equal(shippingQuoteItems([{ productId: "p", quantity: 0 }, { productId: "", quantity: 1 }]), "");

const base = { country: "US", shop: "merchant-a", lines: [{ productId: "p", variantId: "red", quantity: 1 }], revision: "USD:1000" };
assert.notDeepEqual(shippingQuoteIdentity(base), shippingQuoteIdentity({ ...base, country: "CA" }));
assert.notDeepEqual(shippingQuoteIdentity(base), shippingQuoteIdentity({ ...base, shop: "merchant-b" }));
assert.notDeepEqual(shippingQuoteIdentity(base), shippingQuoteIdentity({ ...base, lines: [{ productId: "p", variantId: "blue", quantity: 1 }] }));
assert.notDeepEqual(shippingQuoteIdentity(base), shippingQuoteIdentity({ ...base, lines: [{ productId: "p", variantId: "red", quantity: 2 }] }));
assert.notDeepEqual(shippingQuoteIdentity(base), shippingQuoteIdentity({ ...base, revision: "USD:1200" }));

let settleOld;
const oldController = new AbortController();
const oldQuote = resolveShippingQuote(oldController.signal, () => new Promise((resolve) => { settleOld = resolve; }));
oldController.abort();
settleOld({ currency: "USD" });
await assert.rejects(oldQuote, { name: "AbortError" }, "a late response for an aborted quote must be discarded");
const currentQuote = await resolveShippingQuote(new AbortController().signal, async () => ({ currency: "CAD" }));
assert.equal(currentQuote.currency, "CAD", "the replacement quote may resolve normally");

assert.equal(isShippingQuoteCurrent(true, true, { currency: "USD" }), false, "a refetching quote is not current");
assert.equal(isShippingQuoteCurrent(true, false, undefined), false);
assert.equal(isShippingQuoteCurrent(true, false, { currency: "USD" }), true);
assert.equal(isShippingQuoteReady(false, "USD", "USD"), false, "checkout remains gated while re-quoting");
assert.equal(isShippingQuoteReady(true, "CAD", "USD"), false, "a mismatched quote currency cannot unlock checkout");
assert.equal(isShippingQuoteReady(true, "USD", "USD"), true);
console.log("shipping quote: identity, abort-discard, replacement response, and re-quote submission-gate contracts passed");
