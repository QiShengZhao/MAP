/* Run with: node --experimental-strip-types src/lib/pending-checkout.contract.mjs */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import {
  PENDING_CHECKOUT_SCHEMA_VERSION,
  checkoutIntentFingerprint,
  readPendingCheckout,
  serializePendingCheckout,
} from "../state/pendingCheckout.ts";

const valid = readPendingCheckout(JSON.stringify({
  version: PENDING_CHECKOUT_SCHEMA_VERSION,
  idempotency_key: "checkout-key",
  destination_country: "US",
  order_no: "SHOP-123",
  checkout_url: "https://checkout.example/session",
  items: [{ product_id: "p-1", variant_id: "v-1", qty: 2, shop: "" }],
}));
if (valid.idempotency_key !== "checkout-key" || valid.items[0].qty !== 2) throw new Error("valid pending checkout envelope was not preserved");

if (readPendingCheckout(JSON.stringify({ version: 99, idempotency_key: "bad", destination_country: "US", items: [] })).idempotency_key !== "") {
  throw new Error("unknown pending checkout schema must fail closed");
}
const serialized = serializePendingCheckout(valid);
if (/guest_email|email|address|price_cents|tax/i.test(serialized)) throw new Error("pending checkout envelope must not contain PII or prices");
if (!serialized.includes("checkout-key") || !serialized.includes("SHOP-123")) throw new Error("pending checkout references were lost");
if (serialized.includes("checkout.example") || serialized.includes("checkout_url")) throw new Error("provider URLs must not be trusted from local pending storage");
if (!serialized.includes("destination_country") || !serialized.includes("US")) throw new Error("pending checkout must retain its non-PII destination identity");
if ("checkout_url" in valid) throw new Error("pending parser must discard provider URLs");
const sameCart = [{ product_id: "p-1", variant_id: "v-1", qty: 2, shop: "" }];
if (checkoutIntentFingerprint(sameCart) !== checkoutIntentFingerprint([...sameCart])) throw new Error("same cart must restore its intent fingerprint");
if (checkoutIntentFingerprint(sameCart) === checkoutIntentFingerprint([{ ...sameCart[0], qty: 1 }])) throw new Error("changed basket must invalidate its intent fingerprint");

const pagesPath = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../pages/shop.tsx");
const pagesSource = fs.readFileSync(pagesPath, "utf8");
const checkoutSource = pagesSource.slice(pagesSource.indexOf("export function CheckoutPage()"), pagesSource.indexOf("function OrderCard"));
if (!checkoutSource.includes("pendingCheckoutStore.save") || !checkoutSource.includes("pendingCheckoutStore.clear")) {
  throw new Error("CheckoutPage must persist and clear pending checkout explicitly");
}
if (checkoutSource.includes("clear();\n        window.location.assign")) {
  throw new Error("CheckoutPage must retain cart before hosted payment confirmation");
}
if (checkoutSource.includes("pending.checkout_url")) throw new Error("CheckoutPage must not navigate from local pending checkout URL");
if (!checkoutSource.includes("checkoutFingerprint") || !checkoutSource.includes("pending.destination_country === country") || !checkoutSource.includes("pendingMatches")) throw new Error("CheckoutPage must gate pending restore on cart and destination identity");
if (!checkoutSource.includes("PAYMENT_CONFIRMED_STATUSES.has(verifiedOrder.status)")) throw new Error("CheckoutPage must require a real confirmed payment status");
if (!checkoutSource.includes("window.location.assign(created.checkout_url)")) throw new Error("hosted checkout must navigate only from the fresh create response");
if (!checkoutSource.includes("if (pendingOrderNo)")) throw new Error("existing pending order must block a second createOrder");
if (!checkoutSource.includes("startFreshCheckout")) throw new Error("existing pending order must expose a fresh-checkout recovery action");
if (!checkoutSource.includes("status === 409")) throw new Error("idempotency conflicts must expose a fresh-checkout recovery path");
if (checkoutSource.indexOf("if (pendingOrderNo)") > checkoutSource.indexOf("shopApi.createOrder")) throw new Error("pending-order guard must precede createOrder");

console.log("phase4C pending checkout contract: ok");

const grouped = readPendingCheckout(JSON.stringify({version: PENDING_CHECKOUT_SCHEMA_VERSION, idempotency_key: "key", destination_country: "US", items: [{...sameCart[0], currency: "USD"}]}));
if (grouped.items[0].currency !== "USD") throw new Error("group identity currency must survive reload");
if (checkoutIntentFingerprint(grouped.items) === checkoutIntentFingerprint([{...grouped.items[0], currency: "EUR"}])) throw new Error("different currency must not reuse an order attempt");
if (readPendingCheckout(JSON.stringify({...grouped, items: [{...grouped.items[0], currency: "bad"}]})).idempotency_key) throw new Error("invalid currency must fail closed");
if (!checkoutSource.includes("consume(pending.items)")) throw new Error("paid checkout must consume only its snapshot");
if (/\n\s+clear\(\);/.test(checkoutSource)) throw new Error("paid checkout must never clear the entire multi-seller cart");
