import assert from "node:assert/strict";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { JSDOM } from "jsdom";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";

test("wishlist uses localized, seller-scoped cards and recoverable account sync", async t => {
  const dom = new JSDOM("<!doctype html><html><head></head><body></body></html>", { url: "http://localhost/store/wishlist" });
  const globals = { window: dom.window, document: dom.window.document, navigator: dom.window.navigator,
    localStorage: dom.window.localStorage, HTMLElement: dom.window.HTMLElement, Node: dom.window.Node,
    IS_REACT_ACT_ENVIRONMENT: true, fetch: globalThis.fetch };
  const saved = new Map(Object.keys(globals).map(k => [k, Object.getOwnPropertyDescriptor(globalThis, k)]));
  for (const [key, value] of Object.entries(globals)) Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  let vite, close;
  try {
    localStorage.setItem("mapshop_lang", "en");
    vite = await createTestViteServer({ root: fileURLToPath(new URL("../..", import.meta.url)), appType: "custom" });
    const { act, createElement: h } = await import("react");
    const { createRoot } = await import("react-dom/client");
    const { MemoryRouter } = await import("react-router-dom");
    const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
    const { session } = await vite.ssrLoadModule("/src/api/session.ts");
    const { shopApi, wishlistStore } = await vite.ssrLoadModule("/src/api/client.ts");
    const { WishlistPage } = await vite.ssrLoadModule("/src/pages/content.tsx");
    const { I18nProvider, useI18n } = await vite.ssrLoadModule("/src/i18n/index.tsx");
    const { default: en } = await vite.ssrLoadModule("/src/i18n/en.ts");
    const { default: zh } = await vite.ssrLoadModule("/src/i18n/zh-CN.ts");
    const batches = [], uploads = [], mistakes = [];
    const accounts = { alpha: ["known"], beta: ["private"] };
    let failSync = true, failLookup = false, setLang, pause;
    const product = (id, lang) => ({ id, name: lang + "-" + id, slug: "shared", price_cents: 4200, currency: "USD",
      seller: { store_slug: "store-" + id, store_name: lang + "-store-" + id, tenant_id: "tenant-" + id } });
    globalThis.fetch = async (url, options) => {
      const { pathname, searchParams } = new URL(url, dom.window.location.href);
      const lang = searchParams.get("lang");
      const headers = new Headers(options.headers);
      if (!lang || headers.get("Accept-Language") !== lang) mistakes.push("incorrect language");
      const buyer = headers.get("Authorization")?.replace("Bearer token-", "");
      const body = options.body ? JSON.parse(options.body) : {};
      if (pathname === "/v1/shop/wishlist/products" && options.method === "POST" && !buyer) {
        batches.push(body.product_ids);
        if (failLookup) return Response.json({}, { status: 503 });
        return Response.json({ products: body.product_ids.filter(id => id !== "hidden").reverse().map(id => product(id, lang)) });
      }
      if (pathname === "/v1/shop/wishlist" && accounts[buyer]) {
        const ids = accounts[buyer];
        if (options.method === "GET") return Response.json({ user_id: buyer, product_ids: ids, products: ids.map(id => product(id, lang)) });
        if (options.method === "POST") {
          uploads.push([buyer, body.product_id]);
          if (pause) await pause;
          if (body.product_id === "second" && failSync) return Response.json({}, { status: 503 });
          if (!ids.includes(body.product_id)) ids.push(body.product_id);
          return Response.json({ ok: true });
        }
      }
      mistakes.push(pathname);
      return Response.json({}, { status: 404 });
    };
    function Screen() { setLang = useI18n().setLang; return h(WishlistPage); }
    const mount = async () => {
      const client = new QueryClient({ defaultOptions: { queries: { gcTime: Infinity } } });
      const container = document.createElement("div");
      document.body.append(container);
      const root = createRoot(container);
      close = async () => { await act(async () => root.unmount()); client.clear(); container.remove(); close = null; };
      await act(async () => root.render(h(QueryClientProvider, { client }, h(I18nProvider, null, h(MemoryRouter, null, h(Screen))))));
      return client;
    };
    const waitFor = async predicate => {
      for (let i = 0; i < 100; i++) {
        await act(async () => { await new Promise(resolve => setTimeout(resolve, 5)); });
        if (predicate()) return;
      }
      assert.fail("Wishlist did not settle: " + document.body.textContent);
    };
    const text = () => document.body.textContent;
    const retry = async () => {
      const button = document.querySelector('[role="alert"] button');
      assert.ok(button);
      await act(async () => button.click());
    };
    t.afterEach(async () => { await close?.(); });

    await t.test("guest lookup deduplicates, batches by 100 and restores the saved order", async () => {
      const ids = Array.from({ length: 207 }, (_, i) => "item" + i);
      const products = await shopApi.getWishlistProducts([...ids, ids[0]]);
      assert.deepEqual(batches.map(b => b.length), [100, 100, 7]);
      assert.deepEqual(products.map(p => p.id), ids);
    });

    await t.test("guest refresh, retry, unavailable items and same-slug merchants in two languages", async () => {
      wishlistStore.set(["first", "second", "hidden"]);
      failLookup = true;
      await mount();
      await waitFor(() => text().includes(en["common.loadError"]));
      assert.ok(!text().includes(en["wishlist.empty"]));
      failLookup = false;
      await retry();
      await waitFor(() => text().includes("en-store-second"));
      assert.ok(text().includes(en["product.notFoundHint"]));
      for (const id of ["first", "second"]) {
        assert.ok(document.querySelector('a[href="/product/shared?shop=store-' + id + '"]'));
        assert.ok(document.querySelector('a[href="/shop/store-' + id + '"]'));
      }
      await act(async () => setLang("zh-CN"));
      await waitFor(() => text().includes("zh-CN-store-first"));
      assert.ok(text().includes(zh["product.notFoundHint"]));
      assert.deepEqual(wishlistStore.get(), ["first", "second", "hidden"]);
      await close();
    });

    await t.test("partial login sync survives refresh and cannot leak to another account", async () => {
      wishlistStore.set(["known", "first", "second"]);
      const client = await mount();
      await waitFor(() => text().includes("zh-CN-store-second"));
      await act(async () => session.set("token-alpha", "alpha@example.test"));
      await waitFor(() => text().includes(zh["wishlist.syncFailed"]) && text().includes("zh-CN-store-second"));
      assert.ok(text().includes("zh-CN-store-first") && text().includes("zh-CN-store-second"));
      assert.deepEqual(uploads, [["alpha", "first"], ["alpha", "second"]]);
      assert.deepEqual(wishlistStore.get(), []);
      await act(async () => session.set("token-beta", "beta@example.test"));
      await waitFor(() => text().includes("zh-CN-store-private"));
      assert.ok(!text().includes("zh-CN-store-second") && !text().includes("zh-CN-store-first"));
      assert.equal(uploads.length, 2);
      assert.doesNotMatch(JSON.stringify(client.getQueryCache().getAll().map(q => q.queryKey)), /token-alpha|token-beta/);
      await act(async () => session.clear());
      await waitFor(() => text().includes(zh["wishlist.empty"]));
      await close();
      session.set("token-alpha", "alpha@example.test");
      await mount();
      await waitFor(() => text().includes(zh["wishlist.syncFailed"]) && text().includes("zh-CN-store-second"));
      failSync = false;
      await retry();
      await waitFor(() => accounts.alpha.includes("second") && !document.querySelector('[role="alert"]') && text().includes("zh-CN-store-second"));
      assert.deepEqual(uploads.slice(2), [["alpha", "second"], ["alpha", "second"]]);
      assert.deepEqual(accounts.beta, ["private"]);
      await close();
    });

    await t.test("switching accounts mid-upload leaves unfinished work with the original buyer", async () => {
      session.clear();
      const queued = Array.from({ length: 8 }, (_, i) => "pending" + i);
      wishlistStore.set(queued);
      const before = uploads.length;
      let release;
      pause = new Promise(resolve => { release = resolve; });
      await mount();
      await act(async () => session.set("token-alpha"));
      await waitFor(() => uploads.length > before);
      const started = uploads.length - before;
      assert.ok(started < queued.length);
      await act(async () => session.set("token-beta"));
      await waitFor(() => text().includes("zh-CN-store-private"));
      await act(async () => release());
      await waitFor(() => wishlistStore.get("alpha").length === queued.length - started);
      assert.deepEqual(accounts.beta, ["private"]);
      assert.ok(uploads.slice(before).every(([buyer]) => buyer === "alpha"));
      assert.ok(!text().includes("zh-CN-store-pending"));
      await act(async () => session.set("token-alpha"));
      await waitFor(() => text().includes("zh-CN-store-pending7"));
      assert.deepEqual(wishlistStore.get("alpha"), []);
      assert.deepEqual(uploads.slice(before).map(([, id]) => id), queued);
      await close();
    });

    await t.test("a delayed 401 from the previous buyer cannot log out the next buyer", async () => {
      const request = globalThis.fetch;
      try {
        let finish;
        globalThis.fetch = (_, options) => {
          assert.equal(new Headers(options.headers).get("Authorization"), "Bearer token-alpha");
          return new Promise(resolve => { finish = resolve; });
        };
        session.set("token-alpha");
        const old = shopApi.getWishlist();
        session.set("token-beta");
        finish(Response.json({}, { status: 401 }));
        await assert.rejects(old, error => error.status === 401);
        assert.equal(session.token, "token-beta");
      } finally {
        globalThis.fetch = request;
        session.clear();
      }
    });
    assert.deepEqual(mistakes, []);
  } finally {
    await close?.();
    await vite?.close();
    dom.window.close();
    for (const [key, descriptor] of saved) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key];
    }
  }
});
