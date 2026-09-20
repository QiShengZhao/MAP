import assert from "node:assert/strict";
import test from "node:test";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

const require = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require("jsdom")); }
catch { ({ JSDOM } = createRequire(`${process.env.MAP_DOM_TOOLS || "/private/tmp/map-support-dom"}/package.json`)("jsdom")); }

test("OfferPriceBreakdown real React rendering", async t => {
  const vite = await createTestViteServer({
    root: fileURLToPath(new URL("../..", import.meta.url)),
    appType: "custom",
  });
  try {
    const { OfferPriceBreakdown } = await vite.ssrLoadModule("/src/components/OfferPriceBreakdown.tsx");
    const labels = {
      itemPrice: "商品价", shipping: "运费", tax: "税费", notQuoted: "待报价",
      unavailable: "暂无法确认", itemPriceOnly: "仅商品价，运费及税费待报价",
    };
    const base = {
      priceBasis: "item_price_only", formattedItemPrice: "EUR 12,34", labels,
      fees: { shipping: { status: "not_quoted", amount_cents: null }, tax: { status: "not_quoted", amount_cents: null } },
    };
    const render = overrides => {
      const fragment = JSDOM.fragment(renderToStaticMarkup(createElement(OfferPriceBreakdown, { ...base, ...overrides })));
      return { terms: [...fragment.querySelectorAll("dt")].map(n => n.textContent),
        values: [...fragment.querySelectorAll("dd")].map(n => n.textContent),
        note: fragment.querySelector("p").textContent };
    };
    await t.test("item price and unquoted fees stay separate, with caller-provided copy", () => {
      assert.deepEqual(render(), { terms: ["商品价", "运费", "税费"], values: ["EUR 12,34", "待报价", "待报价"], note: labels.itemPriceOnly });
    });
    await t.test("unknown price basis hides the formatted price and all unconfirmed fees", () => {
      for (const priceBasis of [undefined, null, "landed_price", "", {}, 0]) {
        assert.deepEqual(render({ priceBasis }).values, Array(3).fill(labels.unavailable));
        assert.equal(render({ priceBasis }).note, labels.unavailable);
      }
    });
    await t.test("missing or contradictory fees never become zero or a quote", () => {
      for (const fee of [undefined, null, [], {}, { status: "not_quoted" },
        { status: "not_quoted", amount_cents: 0 }, { status: "not_quoted", amount_cents: "0" },
        { status: "quoted", amount_cents: 500 }, { status: "unknown", amount_cents: null }]) {
        assert.deepEqual(render({ fees: { shipping: fee, tax: base.fees.tax } }).values,
          [base.formattedItemPrice, labels.unavailable, labels.notQuoted]);
        assert.deepEqual(render({ fees: { shipping: base.fees.shipping, tax: fee } }).values,
          [base.formattedItemPrice, labels.notQuoted, labels.unavailable]);
      }
      for (const fees of [undefined, null, [], "invalid"]) {
        assert.deepEqual(render({ fees }).values, [base.formattedItemPrice, labels.unavailable, labels.unavailable]);
      }
    });
    await t.test("missing item display and extra API fields cannot fabricate prices or totals", () => {
      for (const formattedItemPrice of [null, "", "   "]) {
        assert.equal(render({ formattedItemPrice }).values[0], labels.unavailable);
      }
      assert.deepEqual(render({ fees: { ...base.fees, total_cents: 0, exchange_rate: 2 } }), render());
      const translated = Object.fromEntries(Object.keys(labels).map(key => [key, `localized:${key}`]));
      assert.deepEqual(render({ labels: translated }).values, [base.formattedItemPrice, translated.notQuoted, translated.notQuoted]);
    });
    await t.test("actual ProductOffers list renders fee metadata and fails closed for legacy responses", async () => {
      const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
      const { StaticRouter } = await import("react-router");
      const { ProductOffers } = await vite.ssrLoadModule("/src/components/offers.tsx");
      const { I18nProvider } = await vite.ssrLoadModule("/src/i18n/index.tsx");
      const { default: en } = await vite.ssrLoadModule("/src/i18n/en.ts");
      const { money } = await vite.ssrLoadModule("/src/lib/format.ts");
      const offer = { id: "test-offer", slug: "test/item", shop: "test-seller", seller_name: "Test seller",
        options: {}, price_cents: 1234, currency: "EUR", price_basis: "item_price_only", fees: base.fees };
      for (const legacy of [false, true]) {
        const client = new QueryClient({ defaultOptions: { queries: { gcTime: Infinity } } });
        try {
          client.setQueryData(["product-offers", "test-product", "test-seller", undefined, 1, "en"], {
            catalog_product: { title: "Test product", specification: "Test specification" },
            condition: "new", currency: "EUR", total: 1,
            offers: [{ ...offer, ...(legacy ? { price_basis: undefined, fees: undefined } : {}) }],
          });
          const markup = renderToStaticMarkup(createElement(QueryClientProvider, { client },
            createElement(StaticRouter, { location: "/product/test-product?shop=test-seller" }, createElement(I18nProvider, null,
              createElement(ProductOffers, { productId: "test-product", shop: "test-seller" })))));
          const fragment = JSDOM.fragment(markup);
          const productLink = fragment.querySelector('a[data-offer-product-link="test-offer"][href="/product/test%2Fitem?shop=test-seller"]');
          assert.ok(productLink, "exact seller product navigation is preserved");
          assert.ok(productLink.textContent.includes("Test seller"));
          const shopLink = fragment.querySelector('a[data-offer-shop-link="test-offer"][href="/shop/test-seller"]');
          assert.ok(shopLink, "direct seller shop navigation is present");
          assert.equal(shopLink.textContent, "Test seller");
          assert.deepEqual([...productLink.querySelectorAll("dt")].map(n => n.textContent),
            [en["offers.itemPrice"], en["offers.shipping"], en["offers.tax"]]);
          assert.deepEqual([...productLink.querySelectorAll("dd")].map(n => n.textContent), legacy
            ? Array(3).fill(en["offers.priceUnavailable"])
            : [money(1234, "EUR"), en["offers.notQuoted"], en["offers.notQuoted"]]);
        } finally { client.clear(); }
      }
    });
  } finally { await vite.close(); }
});
