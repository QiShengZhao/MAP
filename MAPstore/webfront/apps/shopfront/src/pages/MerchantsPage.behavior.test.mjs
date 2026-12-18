import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";
import { fileURLToPath } from "node:url";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";


test("MerchantsPage mounted behavior with isolated API injection", async (t) => {
  const dom = new JSDOM("<!doctype html><html><head></head><body></body></html>", { url: "http://localhost/store/merchants" });
  const globals = { window: dom.window, document: dom.window.document, navigator: dom.window.navigator,
    localStorage: dom.window.localStorage, HTMLElement: dom.window.HTMLElement, Node: dom.window.Node,
    IS_REACT_ACT_ENVIRONMENT: true };
  const saved = new Map(Object.keys(globals).map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  for (const [key, value] of Object.entries(globals)) Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  localStorage.setItem("mapshop_lang", "en");
  let vite, shopApi, originalGetShops;
  try {
    vite = await createTestViteServer({ root: fileURLToPath(new URL("../..", import.meta.url)), appType: "custom" });
    const React = await import("react");
    const { act, createElement: h } = React;
    const { createRoot } = await import("react-dom/client");
    const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
    const { createMemoryRouter, RouterProvider } = await import("react-router-dom");
    ({ shopApi } = await vite.ssrLoadModule("/src/api/client.ts"));
    originalGetShops = shopApi.getShops;
    const { MerchantsPage } = await vite.ssrLoadModule("/src/pages/MerchantsPage.tsx");
    const { I18nProvider } = await vite.ssrLoadModule("/src/i18n/index.tsx");
    const { default: en } = await vite.ssrLoadModule("/src/i18n/en.ts");
    const empty = { shops: [], total: 0, page: 1, page_size: 24 };
    const merchant = { id: "test-merchant", store_slug: "seller/one", store_name: "Injected test merchant", product_count: 2,
      preview: { name: "Example item", category: "Books", image_url: "/book.png" } };
    const populated = { ...empty, shops: [merchant], total: 1 };
    const deferred = () => { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return { promise, resolve, reject }; };
    const settle = async (predicate) => {
      for (let i = 0; i < 100; i++) {
        await act(async () => { await new Promise(resolve => setTimeout(resolve, 5)); });
        if (predicate()) return;
      }
      assert.fail("DOM state did not settle within 500ms");
    };
    const mount = async (url, handler) => {
      shopApi.getShops = handler;
      // Keep Query defaults: the page itself must opt out of automatic retries.
      const client = new QueryClient({ defaultOptions: { queries: { gcTime: Infinity } } });
      const container = document.createElement("div"); document.body.append(container);
      const root = createRoot(container);
      const router = createMemoryRouter([{ path: "*", element: h(MerchantsPage) }], { initialEntries: [url] });
      await act(async () => root.render(h(QueryClientProvider, { client }, h(I18nProvider, null, h(RouterProvider, { router })))));
      return { container, router, close: async () => { await act(async () => root.unmount()); router.dispose(); client.clear(); container.remove(); } };
    };
    const button = (container, key) => {
      const element = [...container.querySelectorAll("button")].find(node => node.textContent === en[key]);
      assert.ok(element, `visible ${key} button`); return element;
    };

    await t.test("API rejection is visible; manual retry recovers and renders a focusable real href", async () => {
      const first = deferred(), retry = deferred(); let calls = 0;
      const view = await mount("/merchants", () => (++calls === 1 ? first.promise : retry.promise));
      try {
        assert.ok(view.container.querySelector('[aria-busy="true"]'), "request is pending");
        await act(async () => first.reject(new Error("isolated API failure")));
        await settle(() => view.container.querySelector('[role="alert"]'));
        assert.equal(calls, 1);
        assert.ok(view.container.textContent.includes(en["common.loadError"]));
        assert.equal(view.container.querySelector('a[href="/shop/seller%2Fone"]'), null);
        const control = button(view.container, "common.retry");
        control.focus(); assert.equal(document.activeElement, control);
        await act(async () => control.click());
        assert.equal(calls, 2, "manual interaction starts the second request");
        await act(async () => retry.resolve(populated));
        await settle(() => view.container.querySelector('a[href="/shop/seller%2Fone"]'));
        assert.equal(view.container.querySelector('[role="alert"]'), null);
        assert.equal(view.container.querySelector('[aria-busy="true"]'), null);
        const link = view.container.querySelector('a[href="/shop/seller%2Fone"]');
        assert.ok(link.textContent.includes(merchant.store_name));
        assert.ok(link.textContent.includes(merchant.preview.category));
        assert.ok(link.textContent.includes(merchant.preview.name));
        const image = link.querySelector(".merchant-item-mark img");
        assert.equal(image.getAttribute("src"), merchant.preview.image_url);
        await act(async () => image.dispatchEvent(new dom.window.Event("error")));
        assert.ok(link.querySelector(".merchant-item-mark svg"), "broken image gets a product icon");
        assert.ok(link.querySelector(".merchant-brand-mark svg"), "missing logo gets a store icon");
        assert.equal(view.container.querySelector(".merchant-directory-pagination"), null);
        assert.equal(link.href, "http://localhost/shop/seller%2Fone");
        link.focus(); assert.equal(document.activeElement, link);
      } finally { await view.close(); }
    });

    await t.test("search without matches clears q and page through the router and reloads the directory", async () => {
      const requests = [], all = deferred();
      const view = await mount("/merchants?q=absent&page=2", params => {
        requests.push(params); return params.q ? Promise.resolve(empty) : all.promise;
      });
      try {
        await settle(() => view.container.textContent.includes(en["common.empty"]));
        assert.equal(view.container.querySelector("input").value, "absent");
        assert.equal(requests[0].q, "absent"); assert.equal(requests[0].page, 2);
        const clear = button(view.container, "common.viewAll");
        clear.focus(); assert.equal(document.activeElement, clear);
        await act(async () => clear.click());
        assert.equal(view.router.state.location.search, "");
        assert.equal(view.container.querySelector("input").value, "");
        assert.deepEqual(requests.at(-1), { q: "", page: 1, page_size: 24, include_preview: true });
        assert.ok(view.container.querySelector('[aria-busy="true"]'));
        await act(async () => all.resolve(populated));
        await settle(() => view.container.textContent.includes(merchant.store_name));
      } finally { await view.close(); }
    });

    await t.test("an empty directory renders no merchant cards and offers the shop link", async () => {
      const view = await mount("/merchants", () => Promise.resolve(empty));
      try {
        await settle(() => view.container.textContent.includes(en["common.empty"]));
        assert.equal(view.container.querySelector("h2"), null);
        assert.equal(view.container.querySelector('[role="alert"]'), null);
        const link = view.container.querySelector('a[href="/shop"]');
        assert.ok(link); link.focus(); assert.equal(document.activeElement, link);
        assert.ok([...view.container.querySelectorAll("nav button")].every(node => node.disabled));
      } finally { await view.close(); }
    });
  } finally {
    if (originalGetShops) shopApi.getShops = originalGetShops;
    await vite?.close(); dom.window.close();
    for (const [key, descriptor] of saved) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key];
    }
  }
});
