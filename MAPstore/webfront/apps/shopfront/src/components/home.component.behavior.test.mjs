import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";
import { fileURLToPath } from "node:url";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";


test("HomePage mounted component behavior with explicit local test fixtures", async (t) => {
  const dom = new JSDOM("<!doctype html><html><head></head><body></body></html>", { url: "http://localhost/store/" });
  const globals = {
    window: dom.window, document: dom.window.document, navigator: dom.window.navigator,
    localStorage: dom.window.localStorage, HTMLElement: dom.window.HTMLElement, Node: dom.window.Node,
    FormData: dom.window.FormData,
    IS_REACT_ACT_ENVIRONMENT: true,
  };
  const saved = new Map(Object.keys(globals).map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  for (const [key, value] of Object.entries(globals)) Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  localStorage.setItem("mapshop_lang", "en");

  let vite;
  let shopApi;
  let originals;
  try {
    vite = await createTestViteServer({ root: fileURLToPath(new URL("../..", import.meta.url)), appType: "custom" });
    const React = await import("react");
    const { act, createElement: h } = React;
    const { createRoot } = await import("react-dom/client");
    const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
    const { createMemoryRouter, RouterProvider } = await import("react-router-dom");
    const { CartProvider } = await vite.ssrLoadModule("/src/state/cart.tsx");
    const { UIProvider } = await vite.ssrLoadModule("/src/state/ui.tsx");
    ({ shopApi } = await vite.ssrLoadModule("/src/api/client.ts"));
    const { SearchBox } = await vite.ssrLoadModule("/src/components/layout.tsx");
    const { HomeSections } = await vite.ssrLoadModule("/src/components/home.tsx");
    const { I18nProvider } = await vite.ssrLoadModule("/src/i18n/index.tsx");
    const { default: en } = await vite.ssrLoadModule("/src/i18n/en.ts");
    originals = { getCategories: shopApi.getCategories, getMarketplaceProducts: shopApi.getMarketplaceProducts };

    // These are component fixtures only. They are never presented as real API or inventory evidence.
    const category = { id: "fixture-category", name: "Fixture Home", slug: "fixture-home", icon: "H" };
    const product = { id: "fixture-product", slug: "fixture-blue-lamp", name: "Fixture Blue Lamp", price_cents: 1200, currency: "USD", image_url: "/missing-fixture-image.jpg", in_stock: true };
    const empty = { items: [], total: 0, page: 1, page_size: 24 };
    const populated = { items: [product], total: 1, page: 1, page_size: 12 };
    const deferred = () => { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return { promise, resolve, reject }; };
    const settle = async (predicate) => {
      for (let i = 0; i < 120; i++) {
        await act(async () => { await new Promise(resolve => setTimeout(resolve, 5)); });
        if (predicate()) return;
      }
      assert.fail("component state did not settle within 600ms");
    };
    const mount = async (handler, initialEntries = ["/store/"]) => {
      shopApi.getCategories = handler.categories;
      shopApi.getMarketplaceProducts = handler.products;
      const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
      const container = document.createElement("div"); document.body.append(container);
      const root = createRoot(container);
      const router = createMemoryRouter([{ path: "*", element: h(React.Fragment, null, h(SearchBox), h(HomeSections)) }], { basename: "/store", initialEntries });
      await act(async () => root.render(h(QueryClientProvider, { client }, h(I18nProvider, null, h(CartProvider, null, h(UIProvider, null, h(RouterProvider, { router })))))));
      return { container, router, close: async () => { await act(async () => root.unmount()); router.dispose(); client.clear(); container.remove(); } };
    };
    const productsFor = (params, latest, deals = empty, rated = empty) => params?.sort === "new" ? latest : params?.on_sale ? deals : rated;

    await t.test("loading settles into the real HomeSections markup with live-hook-shaped data", async () => {
      const categories = deferred(); const latest = deferred(); let calls = 0;
      const view = await mount({ categories: () => categories.promise, products: params => { calls++; return params.sort === "new" ? latest.promise : Promise.resolve(empty); } });
      try {
        assert.ok(view.container.querySelector('[aria-busy="true"]'), "loading state is mounted");
        categories.resolve([category]); latest.resolve(populated);
        await settle(() => view.container.textContent.includes(product.name));
        assert.ok(view.container.querySelector('a[href="/store/c/fixture-home"]'));
        assert.ok(view.container.querySelector('a[href="/store/product/fixture-blue-lamp"]'));
        assert.ok(calls >= 3, "all home marketplace shelves use their live hook queries");
        assert.equal(view.container.querySelector('[role="alert"]'), null);
      } finally { await view.close(); }
    });

    await t.test("home limits discovery to distinct destinations and real catalog entries", async () => {
      const seller = { tenant_id: "default", store_slug: "platform", store_name: "Platform seller" };
      const item = { ...product, seller, rating: { count: 0, average: 0 } };
      const view = await mount({
        categories: async () => [category, { ...category, id: "empty", slug: "empty", product_count: 0 }],
        products: async params => productsFor(params, { ...populated, items: [item] }, empty, { ...populated, items: [item] }),
      });
      try {
        await settle(() => view.container.textContent.includes(item.name));
        assert.ok(view.container.querySelector('a[href="/store/product/fixture-blue-lamp"]'));
        assert.ok(view.container.querySelector('a[href="/store/shop"]'));
        assert.equal(view.container.querySelector('a[href^="/store/shops"], a[href^="/store/shop/"], a[href*="shop="]'), null);
        assert.ok(!view.container.textContent.includes(seller.store_name));
        assert.ok(view.container.textContent.includes(en["home.heroEyebrow"]));
        assert.equal(view.container.querySelector('a[href="/store/c/empty"]'), null);
        assert.equal(view.container.querySelectorAll(".marketplace-category-list a").length, 1);
        assert.equal(view.container.querySelectorAll(".marketplace-shelf").length, 1);
        const links = [...view.container.querySelectorAll(".marketplace-discovery-links a")].map(a => a.pathname + a.search);
        assert.deepEqual(links, ["/store/shop?sort=new", "/store/compare", "/store/coverage"]);
        assert.equal(view.container.querySelectorAll(".marketplace-intro form").length, 0);
        assert.ok(view.container.querySelector(".marketplace-shelf").compareDocumentPosition(
          view.container.querySelector(".marketplace-discovery-links")) & Node.DOCUMENT_POSITION_FOLLOWING);
      } finally { await view.close(); }
    });

    await t.test("empty fixture data renders explicit category and product empty states", async () => {
      const view = await mount({ categories: async () => [], products: async () => empty });
      try {
        await settle(() => view.container.querySelector(".marketplace-state-empty") && view.container.querySelector(".card-surface"));
        assert.ok(view.container.querySelector(".marketplace-state-empty"));
        assert.ok(view.container.textContent.includes(en["common.empty"]));
        assert.equal(view.container.querySelector('[role="alert"]'), null);
      } finally { await view.close(); }
    });

    await t.test("latest shelf error is visible, retry calls the real hook again, and renders recovery", async () => {
      let latestCalls = 0;
      const view = await mount({ categories: async () => [category], products: params => params.sort === "new" ? (++latestCalls === 1 ? Promise.reject(new Error("fixture API failure")) : Promise.resolve(populated)) : Promise.resolve(empty) });
      try {
        await settle(() => view.container.querySelector(".marketplace-shelf [role=alert]"));
        const retry = [...view.container.querySelectorAll(".marketplace-shelf button")].find(node => node.textContent === en["common.retry"]);
        assert.ok(retry, "shelf exposes a retry control"); retry.focus(); assert.equal(document.activeElement, retry);
        await act(async () => retry.click());
        await settle(() => view.container.textContent.includes(product.name));
        assert.equal(latestCalls, 2);
        assert.equal(view.container.querySelector(".marketplace-shelf [role=alert]"), null);
      } finally { await view.close(); }
    });

    await t.test("basename-aware search preserves and encodes q through Router navigation", async () => {
      const view = await mount({ categories: async () => [category], products: async params => productsFor(params, empty) });
      try {
        const form = view.container.querySelector('form[role="search"]');
        const input = form?.querySelector('input[name="q"]');
        assert.ok(form && input && form.querySelector(`label[for="${input.id}"]`), "search form is labeled and accessible");
        assert.equal(view.container.querySelectorAll('form[role="search"]').length, 1);
        await act(async () => {
          Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value").set.call(input, "cobalt & ivory");
          input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
        });
        await act(async () => form.dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true })));
        assert.equal(view.router.state.location.pathname, "/store/search");
        assert.equal(view.router.state.location.search, "?q=cobalt+%26+ivory");
        assert.equal(new URLSearchParams(view.router.state.location.search).get("q"), "cobalt & ivory");
      } finally { await view.close(); }
    });
  } finally {
    if (originals) { shopApi.getCategories = originals.getCategories; shopApi.getMarketplaceProducts = originals.getMarketplaceProducts; }
    await vite?.close(); dom.window.close();
    for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key]; }
  }
});
