import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createElement as h } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { QueryClient, QueryClientProvider, IsRestoringProvider } from "@tanstack/react-query";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const read = name => fs.readFileSync(path.resolve(here, name), "utf8");
const ui = read("ui.tsx");
const page = read("../pages/shop.tsx");
const css = read("../styles/marketplace.css");

assert.match(ui, /data-image-placeholder="true"/);
assert.match(ui, /data-image-state=\{src \? "error" : "missing"\}/);
assert.match(ui, /className="image-empty-label"/);
assert.match(ui, /object-contain/);
assert.match(page, /data-pdp-image-stage/);
assert.match(page, /data-pdp-title/);
assert.doesNotMatch(page, /data-pdp-seller|ProductOffers|data-pdp-offer-summary|\?shop=|\/shops/);
assert.match(page, /<CompareButton product=\{p\}/);
assert.match(page, /data-pdp-price-summary/);
assert.match(page, /data-pdp-delivery-summary/);
assert.match(css, /\.marketplace-product-image \{[^}]*aspect-ratio:1 \/ 1/);
assert.match(css, /\.marketplace-product-layout > \* \{ min-width:0; \}/);
assert.match(css, /\.marketplace-product-title \{[^}]*overflow-wrap:anywhere/);
assert.match(css, /\.marketplace-product-panel \.pdp-quantity-stepper[^}]*min-width:44px/);
assert.match(css, /\.marketplace-product-panel \.pdp-option-button[^}]*min-width:44px/);
console.log("PDP visual hierarchy contract passed");

// Component fixtures exercise incomplete quote payloads without placing an order.
const vite = await createTestViteServer({ root: path.resolve(here, "../.."), appType: "custom" });
try {
  const { DeliveryEstimate } = await vite.ssrLoadModule("/src/components/shopping.tsx");
  const { money } = await vite.ssrLoadModule("/src/lib/format.ts");
  const { I18nProvider } = await vite.ssrLoadModule("/src/i18n/index.tsx");
  const { shoppingStore } = await vite.ssrLoadModule("/src/state/shopping.ts");
  const quote = {
    quote_id: "b".repeat(64), currency: "USD", shipping_fee_cents: 600,
    eta_min_business_days: 4, eta_max_business_days: 6,
  };
  const render = (country, data) => {
    const client = new QueryClient();
    try {
      shoppingStore.setCountry(country);
      client.setQueryData(["shipping-quote", country, "platform", "item:2", "", "USD"], data);
      // Restore a settled query for SSR. A live mount always refetches.
      const view = h(DeliveryEstimate, { productId: "item", quantity: 2, currency: "USD", inStock: true });
      return renderToStaticMarkup(h(QueryClientProvider, { client },
        h(IsRestoringProvider, { value: true }, h(I18nProvider, null, view))));
    } finally {
      client.clear();
    }
  };
  const unknown = render("", quote);
  assert.match(unknown, /data-status="destination-required"/);
  assert.doesNotMatch(unknown, /data-shipping-fee|data-delivery-estimate/);
  const known = render("US", quote);
  assert.ok(known.includes(`data-shipping-fee="true">${money(600, "USD")}`));
  assert.match(known, /data-delivery-estimate="true"/);
  assert.match(known, /data-charge-status="unknown"/);
  for (const invalid of [{ currency: "CAD" }, { shipping_fee_cents: null }, { shipping_fee_cents: -1 }, { quote_id: "" }]) {
    const html = render("US", { ...quote, ...invalid });
    assert.match(html, /data-status="quote-unavailable"/);
    assert.doesNotMatch(html, /data-shipping-fee|data-delivery-estimate/);
  }
  assert.doesNotMatch(render("US", { ...quote, eta_max_business_days: 3 }), /data-delivery-estimate/);
  console.log("PDP delivery quote identity, currency, missing fees and ETA checks passed");
} finally {
  await vite.close();
}
