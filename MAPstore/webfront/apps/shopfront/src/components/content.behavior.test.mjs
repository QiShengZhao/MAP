import assert from "node:assert/strict";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { JSDOM } from "jsdom";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";

test("journal recommendations and CMS links only lead to this store", async () => {
  const dom = new JSDOM("<html><body><main></main></body></html>", { url: "http://localhost/store/journal/guide" });
  const { window } = dom;
  const globals = { window, document: window.document, localStorage: window.localStorage, Node: window.Node,
    HTMLElement: window.HTMLElement, IS_REACT_ACT_ENVIRONMENT: true, fetch: globalThis.fetch };
  const saved = new Map(Object.keys(globals).map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  for (const [key, value] of Object.entries(globals)) Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  let vite;
  try {
    localStorage.setItem("mapshop_lang", "en");
    vite = await createTestViteServer({ root: fileURLToPath(new URL("../..", import.meta.url)), appType: "custom" });
    const { act, createElement: h } = await import("react");
    const { createRoot } = await import("react-dom/client");
    const { MemoryRouter, Routes, Route } = await import("react-router-dom");
    const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
    const { I18nProvider } = await vite.ssrLoadModule("/src/i18n/index.tsx");
    const { BlogArticlePage } = await vite.ssrLoadModule("/src/pages/content.tsx");
    const { AnnouncementBar, BannerCarousel } = await vite.ssrLoadModule("/src/components/content.tsx");
    const { shopApi } = await vite.ssrLoadModule("/src/api/client.ts");
    shopApi.getContent = async type => [
      { id: "old", image_url: "/old.jpg", title: "Old directory", link_url: type === "banner" ? "/shops" : "/shop/another" },
      { id: "cross", image_url: "/cross.jpg", title: "Other store", link_url: "/product/shared?shop=another" },
      { id: "current", image_url: "/current.jpg", title: "New lamp", link_url: "/product/lamp?shop=platform&variant=red" },
    ];
    const item = { slug: "shared", product_id: "one", name: "Local lamp", availability: "available",
      seller: { store_slug: "platform", store_name: "Seller name" }, price_cents: 1800, currency: "USD" };
    const requests = [];
    globalThis.fetch = async input => {
      const url = new URL(input, window.location.href);
      requests.push(url);
      if (url.pathname === "/v1/shop/blog/guide") return Response.json({ slug: "guide", title: "Guide", body: "Lighting" });
      if (url.pathname === "/v1/shop/blog/guide/products") return Response.json({ products: [
        item,
        { ...item, product_id: "two", slug: "shade", variant_id: "red", content_source_token: "article & lamp" },
        { ...item, product_id: "gone", slug: "gone", availability: "out_of_stock" },
        { ...item, product_id: "other", seller: { store_slug: "another" }, name: "Foreign lamp" },
      ] });
      return Response.json({}, { status: 404 });
    };
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
    const root = createRoot(document.querySelector("main"));
    try {
      const content = h(MemoryRouter, { basename: "/store", initialEntries: ["/store/journal/guide?shop=another"] },
        h(AnnouncementBar), h(BannerCarousel), h(Routes, null, h(Route, { path: "/journal/:slug", element: h(BlogArticlePage) })));
      await act(async () => root.render(h(QueryClientProvider, { client }, h(I18nProvider, null, content))));
      for (let i = 0; i < 100 && !document.querySelector("[data-related-product]"); i++) {
        await act(async () => { await new Promise(resolve => setTimeout(resolve, 5)); });
      }
      assert.deepEqual(requests.map(url => url.pathname), ["/v1/shop/blog/guide", "/v1/shop/blog/guide/products"]);
      assert.ok(requests.every(url => url.searchParams.get("shop") === "platform" && url.searchParams.get("lang") === "en"));
      assert.equal(requests[1].searchParams.get("same_shop_only"), "true");
      assert.equal(document.querySelectorAll('a[href="/store/product/lamp?variant=red"]').length, 2);
      assert.equal(document.querySelector('[data-related-product="one"]').getAttribute("href"), "/store/product/shared");
      const variant = document.querySelector('[data-related-product="two"]');
      assert.equal(variant.pathname, "/store/product/shade");
      assert.deepEqual(Object.fromEntries(new URLSearchParams(variant.search)), { variant: "red", content_source: "article & lamp" });
      assert.ok(document.querySelector('[data-related-product="gone"] [data-related-unavailable]'));
      assert.equal(document.querySelector('a[data-related-product="gone"], [data-related-product="other"], a[href*="shop="]'), null);
      assert.doesNotMatch(document.body.textContent, /Old directory|Other store|Foreign lamp|Seller name/);
    } finally {
      await act(async () => root.unmount());
      client.clear();
    }
  } finally {
    await vite?.close();
    window.close();
    for (const [key, descriptor] of saved) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else delete globalThis[key];
    }
  }
});
