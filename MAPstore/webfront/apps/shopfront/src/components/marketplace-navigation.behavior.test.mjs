import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";
import { fileURLToPath } from "node:url";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";

test("Header keeps one search, preserves filters, opens categories first and drops the browse bar on checkout", async () => {
  const dom = new JSDOM("<html><body><div id='root'></div></body></html>", { url: "http://localhost/store/" });
  const globals = {
    window: dom.window, document: dom.window.document, localStorage: dom.window.localStorage, HTMLElement: dom.window.HTMLElement,
    Node: dom.window.Node, Element: dom.window.Element, IS_REACT_ACT_ENVIRONMENT: true,
  };
  const saved = new Map(Object.keys(globals).map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  for (const [key, value] of Object.entries(globals)) Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  const vite = await createTestViteServer({ root: fileURLToPath(new URL("../..", import.meta.url)), appType: "custom" });
  try {
    const { act, createElement: h } = await import("react");
    const { createRoot } = await import("react-dom/client");
    const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
    const { createMemoryRouter, RouterProvider } = await import("react-router-dom");
    const { CartProvider } = await vite.ssrLoadModule("/src/state/cart.tsx");
    const { UIProvider } = await vite.ssrLoadModule("/src/state/ui.tsx");
    const { I18nProvider } = await vite.ssrLoadModule("/src/i18n/index.tsx");
    const { shopApi } = await vite.ssrLoadModule("/src/api/client.ts");
    shopApi.getCategories = async () => [{ id: "home", slug: "home", name: "Home & kitchen" }];
    shopApi.getShippingZones = async () => ({ zones: [] });
    const { Header } = await vite.ssrLoadModule("/src/components/layout.tsx");
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
    const router = createMemoryRouter([{ path: "*", element: h(Header) }], {
      basename: "/store", initialEntries: ["/store/search?q=chair&currency=USD&in_stock=true&page=3&shop=old-store"],
    });
    const root = createRoot(document.getElementById("root"));
    try {
      await act(async () => root.render(h(QueryClientProvider, { client }, h(I18nProvider, null, h(CartProvider, null, h(UIProvider, null, h(RouterProvider, { router })))))));
      await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
      const assertSingleStoreMenu = menu => {
        assert.ok(menu.querySelector('a[href="/store/shop"]'));
        assert.ok(menu.querySelector('a[href="/store/shop?sort=new"]'));
        assert.ok(menu.querySelector('a[href="/store/sale"]'));
        assert.equal(menu.querySelector('a[href^="/store/shops"], a[href^="/store/shop/"], a[href*="shop="]'), null);
      };
      assertSingleStoreMenu(document.querySelector(".shop-main-links"));
      const input = document.querySelector('form[role="search"] input[name="q"]');
      assert.equal(input?.value, "chair");
      assert.equal(input.labels[0].textContent, "Search");
      await act(async () => {
        Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value").set.call(input, "  chair & desk  ");
        input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
      });
      await act(async () => input.form.requestSubmit());
      assert.equal(router.state.location.pathname, "/store/search");
      assert.deepEqual(Object.fromEntries(new URLSearchParams(router.state.location.search)), { q: "chair & desk", currency: "USD", in_stock: "true" });
      // Browser history has moved ahead of the rendered search after removing a filter.
      window.history.pushState(null, "", "/store/search?q=chair&currency=USD");
      await act(async () => input.form.requestSubmit());
      assert.deepEqual(Object.fromEntries(new URLSearchParams(router.state.location.search)), { q: "chair & desk", currency: "USD" });
      const categories = document.querySelector(".shop-bottom-nav button");
      categories.focus();
      await act(async () => categories.click());
      assert.equal(document.querySelectorAll('input[name="q"]').length, 1);
      assertSingleStoreMenu(document.querySelector('[role="dialog"]'));
      assert.equal(document.querySelector('[role="dialog"] nav a').getAttribute("href"), "/store/c/home");
      await act(async () => document.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true })));
      assert.equal(document.activeElement, categories);
      await act(async () => router.navigate("/checkout"));
      assert.equal(router.state.location.pathname, "/store/checkout");
      assert.equal(document.querySelectorAll(".shop-bottom-nav, .shop-header-search").length, 0);
      assert.equal(document.querySelector(".checkout-cart-link").getAttribute("href"), "/store/cart");
      await act(async () => router.navigate("/shop"));
      assert.equal(document.querySelector('input[name="q"]').value, "");
    } finally {
      await act(async () => root.unmount());
      client.clear();
      router.dispose();
    }
  } finally {
    await vite.close();
    dom.window.close();
    for (const [key, descriptor] of saved) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else delete globalThis[key];
    }
  }
});
