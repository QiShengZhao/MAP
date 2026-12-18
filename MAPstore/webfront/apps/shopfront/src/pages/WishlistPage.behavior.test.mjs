import assert from "node:assert/strict";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { JSDOM } from "jsdom";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";

test("wishlist uses localized single-store cards and recoverable account sync", async t => {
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
    const accounts = { alpha: ["known"], beta: ["private"], migrated: [] };
    let failSync = true, failLookup = false, setLang, pause, pauseLookup;
    const product = (id, lang) => ({ id, name: lang + "-" + id, slug: "item-" + id, price_cents: 4200, currency: "USD",
      seller: { store_slug: id === "foreign" ? "another-shop" : "platform", store_name: "Seller name", tenant_id: id === "foreign" ? "another" : "default" } });
    globalThis.fetch = async (url, options) => {
      const { pathname, searchParams } = new URL(url, dom.window.location.href);
      const lang = searchParams.get("lang");
      if (searchParams.get("shop") !== "platform") mistakes.push("incorrect store " + pathname);
      const headers = new Headers(options.headers);
      if (!lang || headers.get("Accept-Language") !== lang) mistakes.push("incorrect language");
      const buyer = headers.get("Authorization")?.replace("Bearer token-", "");
      const body = options.body ? JSON.parse(options.body) : {};
      if (pathname === "/v1/shop/wishlist/products" && options.method === "POST" && !buyer) {
        batches.push(body.product_ids);
        if (pauseLookup) await pauseLookup;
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

    const legacyGuest = "mapshop_wishlist";
    const legacyPending = legacyGuest + ":pending:migrated";
    const stored = key => JSON.parse(localStorage.getItem(key) || "[]");
    await t.test("migrates only verified guest products and never reimports an unfollowed item", async () => {
      localStorage.setItem(legacyGuest, JSON.stringify(["foreign", "kept", "hidden", "kept"]));
      failLookup = true;
      await mount();
      await waitFor(() => text().includes(en["common.loadError"]));
      assert.deepEqual(stored(legacyGuest), ["foreign", "kept", "hidden", "kept"]);
      failLookup = false;
      await retry();
      await waitFor(() => text().includes("en-kept"));
      assert.deepEqual(wishlistStore.get(), ["kept"]);
      assert.deepEqual(stored(legacyGuest), ["foreign", "hidden"]);
      assert.ok(!text().includes(en["product.notFoundHint"]));
      await act(async () => wishlistStore.toggle("kept"));
      await close();
      await mount();
      await waitFor(() => text().includes(en["wishlist.empty"]));
      assert.ok(!text().includes(en["product.notFoundHint"]));
      assert.deepEqual(wishlistStore.get(), []);
      assert.deepEqual(stored(legacyGuest), ["foreign", "hidden"]);
      localStorage.removeItem(legacyGuest);
    });

    await t.test("guest refresh, retry, unavailable items and store-free links in two languages", async () => {
      wishlistStore.set(["first", "second", "hidden"]);
      failLookup = true;
      await mount();
      await waitFor(() => text().includes(en["common.loadError"]));
      assert.ok(!text().includes(en["wishlist.empty"]));
      failLookup = false;
      await retry();
      await waitFor(() => text().includes("en-second"));
      assert.ok(text().includes(en["product.notFoundHint"]));
      for (const id of ["first", "second"]) {
        assert.ok(document.querySelector('a[href="/product/item-' + id + '"]'));
      }
      assert.equal(document.querySelector('a[href*="shop="], a[href^="/shop/"], a[href*="item-foreign"]'), null);
      assert.doesNotMatch(text(), /Seller name|en-foreign/);
      await act(async () => setLang("zh-CN"));
      await waitFor(() => text().includes("zh-CN-first"));
      assert.ok(text().includes(zh["product.notFoundHint"]));
      assert.deepEqual(wishlistStore.get(), ["first", "second", "hidden"]);
      await close();
    });

    await t.test("partial login sync survives refresh and cannot leak to another account", async () => {
      wishlistStore.set(["known", "first", "second"]);
      const client = await mount();
      await waitFor(() => text().includes("zh-CN-second"));
      await act(async () => session.set("token-alpha", "alpha@example.test"));
      await waitFor(() => text().includes(zh["wishlist.syncFailed"]) && text().includes("zh-CN-second"));
      assert.ok(text().includes("zh-CN-first") && text().includes("zh-CN-second"));
      assert.deepEqual(uploads, [["alpha", "first"], ["alpha", "second"]]);
      assert.deepEqual(wishlistStore.get(), []);
      await act(async () => session.set("token-beta", "beta@example.test"));
      await waitFor(() => text().includes("zh-CN-private"));
      assert.ok(!text().includes("zh-CN-second") && !text().includes("zh-CN-first"));
      assert.equal(uploads.length, 2);
      assert.doesNotMatch(JSON.stringify(client.getQueryCache().getAll().map(q => q.queryKey)), /token-alpha|token-beta/);
      await act(async () => session.clear());
      await waitFor(() => text().includes(zh["wishlist.empty"]));
      await close();
      session.set("token-alpha", "alpha@example.test");
      await mount();
      await waitFor(() => text().includes(zh["wishlist.syncFailed"]) && text().includes("zh-CN-second"));
      failSync = false;
      await retry();
      await waitFor(() => accounts.alpha.includes("second") && !document.querySelector('[role="alert"]') && text().includes("zh-CN-second"));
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
      await waitFor(() => text().includes("zh-CN-private"));
      await act(async () => release());
      await waitFor(() => wishlistStore.get("alpha").length === queued.length - started);
      assert.deepEqual(accounts.beta, ["private"]);
      assert.ok(uploads.slice(before).every(([buyer]) => buyer === "alpha"));
      assert.ok(!text().includes("zh-CN-pending"));
      await act(async () => session.set("token-alpha"));
      await waitFor(() => text().includes("zh-CN-pending7"));
      assert.deepEqual(wishlistStore.get("alpha"), []);
      assert.deepEqual(uploads.slice(before).map(([, id]) => id), queued);
      await close();
    });

    await t.test("legacy guest and pending items cannot cross accounts while eligibility is checked", async () => {
      const before = uploads.length;
      localStorage.setItem(legacyGuest, JSON.stringify(["local-guest", "foreign"]));
      localStorage.setItem(legacyPending, JSON.stringify(["foreign", "hidden", "queued"]));
      localStorage.setItem(legacyGuest + ":pending:other", JSON.stringify(["unrelated"]));
      session.set("token-migrated");
      let release;
      pauseLookup = new Promise(resolve => { release = resolve; });
      await mount();
      await waitFor(() => batches.some(ids => ids.includes("queued")));
      await act(async () => session.set("token-beta"));
      await waitFor(() => text().includes("zh-CN-private"));
      await act(async () => { release(); pauseLookup = null; });
      await waitFor(() => !document.querySelector('[role="status"]'));
      assert.deepEqual(uploads.slice(before), []);
      assert.deepEqual(accounts.beta, ["private"]);
      assert.ok(!text().includes("zh-CN-queued"));
      await act(async () => session.set("token-migrated"));
      await waitFor(() => text().includes("zh-CN-queued") && text().includes("zh-CN-local-guest"));
      assert.deepEqual(uploads.slice(before), [["migrated", "queued"], ["migrated", "local-guest"]]);
      assert.ok(!text().includes(zh["product.notFoundHint"]));
      assert.deepEqual(stored(legacyPending), ["foreign", "hidden"]);
      assert.deepEqual(stored(legacyGuest), ["foreign"]);
      assert.deepEqual(stored(legacyGuest + ":pending:other"), ["unrelated"]);
      assert.deepEqual(wishlistStore.get("migrated"), []);
    });

    await t.test("legacy verification failure retries safely and never resubmits a removed product", async () => {
      const before = uploads.length;
      localStorage.setItem(legacyPending, JSON.stringify(["foreign", "queued", "retry-me"]));
      failLookup = true;
      await mount();
      await waitFor(() => text().includes(zh["wishlist.syncFailed"]));
      assert.deepEqual(uploads.slice(before), []);
      assert.deepEqual(stored(legacyPending), ["foreign", "queued", "retry-me"]);
      failLookup = false;
      await retry();
      await waitFor(() => text().includes("zh-CN-retry-me") && !document.querySelector('[role="alert"]'));
      assert.deepEqual(stored(legacyPending), ["foreign"]);
      assert.deepEqual(uploads.slice(before), [["migrated", "retry-me"]]);
      await close();
      accounts.migrated = [];
      await mount();
      await waitFor(() => text().includes(zh["wishlist.empty"]));
      assert.deepEqual(uploads.slice(before), [["migrated", "retry-me"]]);
      assert.ok(!text().includes(zh["product.notFoundHint"]));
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
