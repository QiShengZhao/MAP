import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";
import { fileURLToPath } from "node:url";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";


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
    await t.test("comparison only links verified local IDs even with cached seller offers and stale slugs", async () => {
      const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
      const { StaticRouter } = await import("react-router");
      const { ComparePage } = await vite.ssrLoadModule("/src/pages/shop.tsx");
      const { compareStore } = await vite.ssrLoadModule("/src/state/compare.ts");
      const { I18nProvider } = await vite.ssrLoadModule("/src/i18n/index.tsx");
      const client = new QueryClient();
      try {
        assert.equal(compareStore.add({ id: "foreign", shop: "elsewhere" }), false);
        const rows = [
          { id: "first", name: "First item", slug: "new/slug", seller: { store_slug: "platform" } },
          { id: "second", name: "Foreign item", slug: "foreign", seller: { store_slug: "another" } },
          { id: "wrong", name: "Reused slug", slug: "old" },
        ];
        for (const [index, id] of ["first", "second", "third"].entries()) {
          assert.equal(compareStore.add({ id, slug: "old" }), true);
          client.setQueryData(["compare-product", id, "platform", "en"], {
            price_cents: 1234, currency: "EUR", ...rows[index],
          });
        }
        client.setQueryData(["product-offers", "first", "other"], { offers: [{ seller_name: "Other store" }] });
        const markup = renderToStaticMarkup(createElement(QueryClientProvider, { client },
          createElement(StaticRouter, { location: "/compare" }, createElement(I18nProvider, null,
            createElement(ComparePage)))));
        const fragment = JSDOM.fragment(markup);
        assert.equal(fragment.querySelector('a[href="/product/new%2Fslug"]')?.textContent, "First item");
        assert.equal(fragment.querySelectorAll('a[href^="/product/"]').length, 1);
        assert.equal(fragment.querySelector('a[href^="/shop/"], a[href*="shop="]'), null);
        assert.doesNotMatch(fragment.textContent, /Foreign item|Reused slug|Other store/);
      } finally { compareStore.clear(); client.clear(); }
    });
  } finally { await vite.close(); }
});
