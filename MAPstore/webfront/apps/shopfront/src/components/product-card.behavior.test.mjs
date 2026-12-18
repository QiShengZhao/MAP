import assert from "node:assert/strict";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { JSDOM } from "jsdom";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";

test("product cards keep seller, price, image and quick-add state truthful", async (t) => {
  const dom = new JSDOM("<!doctype html><main></main>", { url: "http://localhost/store/" });
  const { window } = dom;
  const globals = { window, document: window.document, localStorage: window.localStorage,
    navigator: window.navigator, HTMLElement: window.HTMLElement, IS_REACT_ACT_ENVIRONMENT: true };
  const saved = new Map(Object.keys(globals).map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  for (const [key, value] of Object.entries(globals)) {
    Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  }
  const restoreGlobals = () => {
    window.close();
    for (const [key, descriptor] of saved) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else delete globalThis[key];
    }
  };
  const vite = await createTestViteServer({ root: fileURLToPath(new URL("../..", import.meta.url)), appType: "custom" });
  const { createElement: h, act } = await import("react");
  const { createRoot } = await import("react-dom/client");
  const { MemoryRouter } = await import("react-router-dom");
  const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
  const { ProductCard } = await vite.ssrLoadModule("/src/components/ui.tsx");
  const { CartProvider } = await vite.ssrLoadModule("/src/state/cart.tsx");
  const { UIProvider, useUI } = await vite.ssrLoadModule("/src/state/ui.tsx");
  const { I18nProvider, LANGS } = await vite.ssrLoadModule("/src/i18n/index.tsx");
  const { shopApi } = await vite.ssrLoadModule("/src/api/client.ts");
  const client = new QueryClient({ defaultOptions: { queries: { gcTime: Infinity } } });
  const main = document.querySelector("main");
  const root = createRoot(main);
  t.after(async () => {
    await act(async () => root.unmount());
    client.clear();
    await vite.close();
    restoreGlobals();
  });
  await t.test("all storefront languages provide the card labels and interpolation variables", async () => {
    const { default: en } = await vite.ssrLoadModule("/src/i18n/en.ts");
    const placeholders = text => text.match(/\{\w+\}/g) ?? [];
    for (const { code } of LANGS) {
      const { default: dict } = await vite.ssrLoadModule(`/src/i18n/${code}.ts`);
      for (const key of ["product.options", "product.ratingOutOfFive", "product.addProductToCart", "product.addedToCart",
        "product.cardAvailable", "product.imageError", "product.imageUnavailable", "common.lowStock", "common.outOfStock"]) {
        assert.ok(dict[key]?.trim(), `${code} needs ${key}`);
        assert.deepEqual(placeholders(dict[key]), placeholders(en[key]), `${code} placeholders in ${key}`);
      }
    }
  });
  const product = { id: "p1", name: "USB keyboard", price_cents: 1800, currency: "USD", in_stock: true,
    seller: { store_slug: "seller-one", store_name: "Seller One", tenant_id: "1" } };
  shopApi.getCartProduct = async () => product;
  const DrawerState = () => h("output", { "data-open": useUI().cartOpen });
  const render = async (changes = {}, lang = "en") => act(async () => {
    localStorage.setItem("mapshop_lang", lang);
    root.render(h(QueryClientProvider, { client }, h(I18nProvider, { key: lang }, h(CartProvider, null,
      h(UIProvider, null, h(MemoryRouter, null, h(ProductCard, { p: { ...product, ...changes } }), h(DrawerState)))))));
  });
  await render({ name: "  " }, "zh-CN");
  assert.equal(main.querySelector("h3 a").textContent, "商品详情");
  assert.equal(main.querySelector(".product-card-placeholder span").textContent, "商家暂未提供商品图片");
  assert.equal(main.querySelector("button").getAttribute("aria-label"), "加入购物车");
  const mixed = "سماعات " + "ABC".repeat(40);
  await render({ name: mixed });
  assert.equal(main.querySelector('article[dir="auto"] h3[dir="auto"] a').textContent, mixed);
  assert.equal(main.querySelector("bdi").textContent, "Seller One");
  await render({ rating: { average: 4.2, count: 0 } });
  assert.equal(main.querySelectorAll("img, picture").length, 0);
  assert.match(main.textContent, /Merchant has not provided a product image/);
  assert.equal(main.querySelectorAll('[aria-label*="out of 5"]').length, 0);
  assert.equal(main.querySelector('a[href="/shop/seller-one"]').textContent, "Seller One");
  assert.equal(main.querySelector("h3 a").getAttribute("href"), "/product/p1?shop=seller-one");
  await render({ in_stock: undefined, rating: { average: 0, count: 5 } });
  assert.doesNotMatch(main.textContent, /In stock|Out of stock/);
  assert.equal(main.querySelectorAll('button, [aria-label*="out of 5"]').length, 0);

  await render({ image_url: "/broken.jpg", in_stock: false });
  await act(async () => main.querySelector("img").dispatchEvent(new window.Event("error")));
  assert.match(main.textContent, /Image unavailable/);
  assert.doesNotMatch(main.textContent, /Merchant has not provided/);
  assert.match(main.textContent, /Out of stock/);
  assert.equal(main.querySelectorAll("button").length, 0);
  for (const options of [{ has_variants: true }, { variants: [{ id: "v1" }] },
    { sale_policy: { custom_fields: [{ key: "engraving", required: true }] } }]) {
    await render(options);
    assert.equal(main.querySelectorAll("button").length, 0);
    assert.ok(main.querySelector('a[aria-label*="Product options"]'));
  }
  await render({ image_url: "/product.jpg", rating: { average: 4.2, count: 16 }, stock: 3,
    compare_at_price_cents: 2400, display_mode: "gross", tax_rate_bps: 2000 });
  assert.equal(main.querySelector("img").getAttribute("src"), "/product.jpg");
  assert.ok(main.querySelector('[aria-label="Rating: 4.2 out of 5"]'));
  for (const text of ["Only 3 left", "18.00", "24.00", "-25%", "20%"]) assert.ok(main.textContent.includes(text), text);
  await act(async () => main.querySelector('button[aria-label="Add USB keyboard to cart"]').click());
  assert.equal(main.querySelector("output").dataset.open, "true");
  assert.equal(JSON.parse(localStorage.getItem("mapshop_cart"))[0].shop, "seller-one");
  assert.equal(main.querySelector('article [role="status"]').textContent, "Added USB keyboard to cart");
});
