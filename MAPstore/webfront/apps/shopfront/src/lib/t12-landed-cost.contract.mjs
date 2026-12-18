/* T12 Shopfront contract: server quote identity, fee states, and order snapshots. */
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import {
  hasCompleteFeeQuote,
  hasConfirmedCharge,
  hasServerQuoteId,
  hasServerQuoteSnapshot,
  isChargeFact,
  isShippingQuoteReady,
} from "./shipping-quote.ts";

const here = path.dirname(fileURLToPath(import.meta.url));
const appRoot = path.resolve(here, "..");
const read = (relative) => fs.readFileSync(path.join(appRoot, relative), "utf8");
const checkout = read("pages/shop.tsx");
const shopping = read("components/shopping.tsx");
const client = read("api/client.ts");
const types = read("api/types.ts");
const orderDetail = read("pages/shop.tsx").slice(
  checkout.indexOf("export function OrderDetailPage()"),
  checkout.indexOf("function OrderCard"),
);

const quoteId = "a".repeat(64);
const charge = (amount) => ({
  status: "confirmed", source: "isolated-provider", amount_cents: amount, currency: "USD",
});
const confirmedTax = {
  status: "confirmed", source: "isolated-provider", tax_cents: 100,
  duty_cents: 20, payable_cents: 120, due_on_delivery_cents: 0,
  collected: true, incoterm: "DDP",
};
const confirmedCharges = { tax: charge(100), duty: charge(20), brokerage: charge(0) };
const nonZeroCharges = { tax: charge(100), duty: charge(20), brokerage: charge(37) };
const notQuoted = { tax: charge(100), duty: charge(20), brokerage: {
  status: "not_quoted", source: "none", amount_cents: null, currency: "USD",
} };

assert.equal(hasServerQuoteId(quoteId), true, "only a server-shaped quote id is usable");
assert.equal(hasServerQuoteId("client-created"), false);
const snapshot = { schema_version: 1, quote_id: quoteId, extra_server_fact: { cents: 37 } };
assert.equal(hasServerQuoteSnapshot(snapshot, quoteId), true);
for (const invalid of [undefined, null, [], {}, { ...snapshot, schema_version: 2 }, { ...snapshot, quote_id: "b".repeat(64) }]) {
  assert.equal(hasServerQuoteSnapshot(invalid, quoteId), false, "missing or mismatched snapshot cannot unlock checkout");
}
assert.ok(checkout.includes("hasServerQuoteSnapshot(quote.data?.quote_snapshot, quote.data?.quote_id)"));
assert.equal(hasConfirmedCharge(confirmedCharges.brokerage), true, "confirmed zero brokerage is a known charge");
assert.equal(hasConfirmedCharge(nonZeroCharges.brokerage), true, "confirmed non-zero brokerage is a known charge");
assert.equal(isChargeFact(notQuoted.brokerage), true, "not_quoted brokerage remains an explicit fact");
assert.equal(hasCompleteFeeQuote(confirmedTax, confirmedCharges), true, "confirmed zero brokerage can unlock a complete quote");
assert.equal(hasCompleteFeeQuote(confirmedTax, nonZeroCharges), true, "confirmed non-zero brokerage can unlock a complete quote");
assert.equal(hasCompleteFeeQuote(confirmedTax, notQuoted), false, "not_quoted brokerage cannot unlock checkout");
assert.equal(isShippingQuoteReady(true, "USD", "USD", 700, confirmedTax, confirmedCharges), true);
assert.equal(isShippingQuoteReady(true, "USD", "USD", 700, confirmedTax, nonZeroCharges), true);
assert.equal(isShippingQuoteReady(true, "USD", "USD", 700, confirmedTax, notQuoted), false);
assert.equal(isShippingQuoteReady(true, "USD", "USD", 700, confirmedTax, {
  ...confirmedCharges, brokerage: { ...charge(0), currency: "" },
}), false, "a confirmed charge without source currency is not payable");

for (const required of [
  "quote_id: string",
  "quote_snapshot: QuoteSnapshot",
  "brokerage: ChargeFact",
  "charges: Record<string, ChargeFact>",
  "interface OrderChargeBreakdown",
]) assert.ok(types.includes(required), `missing Shopfront fee contract: ${required}`);
for (const required of [
  "hasServerQuoteId(quote.data?.quote_id)",
  "quote_id: quote.data.quote_id",
  "quote_snapshot: quote.data.quote_snapshot",
  "data-charge-status={quoteDisplay.brokerage.status}",
  "data-charge-source={quoteDisplay.brokerage.source}",
  "data-charge-currency={quoteDisplay.brokerage.currency}",
]) assert.ok(checkout.includes(required), `checkout lost T12 marker: ${required}`);
for (const required of [
  "data-charge-status={brokerage?.status",
  "brokerageConfirmed",
  "hasServerQuoteId(quote.data?.quote_id)",
]) assert.ok(shopping.includes(required), `product quote display lost T12 marker: ${required}`);
for (const required of [
  "getShippingQuote:",
  "getOrder:",
  "Idempotency-Key",
  "payload: CreateOrderPayload",
]) assert.ok(client.includes(required), `client lost real checkout boundary: ${required}`);
for (const required of [
  "detail.charges?.[key]",
  "data-charge-status={charge.status}",
  "data-charge-source={charge.source}",
  "data-charge-currency={charge.currency}",
  't("order.shipping")',
  't("order.tax")',
  't("fees.duty")',
  't("fees.brokerage")',
  't("offers.notQuoted")',
]) assert.ok(orderDetail.includes(required), `order snapshot rendering lost: ${required}`);
if (orderDetail.includes("dduDisclosure")) throw new Error("legacy dduDisclosure must not be used for order snapshots");

console.log("T12 Shopfront quote, brokerage, and order-fee snapshot contract: ok");
