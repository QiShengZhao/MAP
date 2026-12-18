import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { JSDOM } from "jsdom";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";

test("single-store metadata follows the rendered page", async t => {
  const html = readFileSync(new URL("../../index.html", import.meta.url), "utf8");
  const dom = new JSDOM(html, { url: "https://shop.example/store/" });
  const { window } = dom;
  window.HTMLDialogElement.prototype.close = function () { this.open = false; };
  const globals = { window, document: window.document, navigator: window.navigator, localStorage: window.localStorage,
    Node: window.Node, Element: window.Element, HTMLElement: window.HTMLElement, IS_REACT_ACT_ENVIRONMENT: true,
    fetch: async () => Response.json({ products: [] }) };
  const saved = new Map(Object.keys(globals).map(k => [k, Object.getOwnPropertyDescriptor(globalThis, k)]));
  for (const [key, value] of Object.entries(globals)) Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  const vite = await createTestViteServer({ root: fileURLToPath(new URL("../..", import.meta.url)), appType: "custom" });
  try {
    localStorage.setItem("mapshop_lang", "en");
    const { act, createElement: h, Fragment } = await import("react");
    const { createRoot } = await import("react-dom/client");
    const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
    const { createMemoryRouter, RouterProvider, Outlet } = await import("react-router-dom");
    const { GlobalSeo, useSeo } = await vite.ssrLoadModule("/src/seo/useSeo.ts");
    const { buildProductLd, buildBlogPostingLd } = await vite.ssrLoadModule("/src/seo/schema.ts");
    const { pageUrl, canonicalUrl, imageUrl, SITE } = await vite.ssrLoadModule("/src/seo/site.ts");
    const { I18nProvider, useI18n, LANGS } = await vite.ssrLoadModule("/src/i18n/index.tsx");
    const { CartProvider } = await vite.ssrLoadModule("/src/state/cart.tsx");
    const { UIProvider } = await vite.ssrLoadModule("/src/state/ui.tsx");
    const { ProductPage, CategoryPage, ShopPage } = await vite.ssrLoadModule("/src/pages/shop.tsx");
    const { BlogArticlePage, PolicyPage, NotFoundPage, AboutPage, CoveragePage, BlogPage, KitsPage, SalePage, ReviewsPage }
      = await vite.ssrLoadModule("/src/pages/content.tsx");
    const { ShopPolicyPage } = await vite.ssrLoadModule("/src/pages/ShopPolicyPage.tsx");
    const { CmsPage } = await vite.ssrLoadModule("/src/components/content.tsx");
    const { shopApi } = await vite.ssrLoadModule("/src/api/client.ts");
    const product = { id: "first", name: "Table lamp", slug: "table lamp", image_url: "/media/base.jpg", description: "A lamp.",
      currency: "EUR", price_cents: 1000, gross_cents: 1200, in_stock: true, rating: { average: 4, count: 0 } };
    const selected = { id: "blue", sku: "SKU-05", image_url: "images/blue.jpg", price_cents: 2399, in_stock: false, stock: 0 };
    const post = { id: "1", slug: "our guide", title: "Our guide", cover_url: "/media/cover.jpg", body: "Useful tips" };

    await t.test("URLs stay within the storefront, with no fabricated merchant or article data", () => {
      assert.equal(pageUrl("/store/product/lamp?token=secret#details"), SITE.url + "/store/product/lamp");
      assert.equal(canonicalUrl("/shop", "?brand=lamp&page=3&token=secret"), SITE.url + "/store/shop?page=3");
      assert.equal(canonicalUrl("/c/desk", "?page=1"), SITE.url + "/store/c/desk");
      assert.equal(canonicalUrl("/sale", "?page=2", "https://elsewhere.example/store/sale"), SITE.url + "/store/sale?page=2");
      assert.equal(canonicalUrl("/journal/desk", "?page=2"), SITE.url + "/store/journal/desk");
      assert.equal(imageUrl("https://user:pass@cdn.example/secret.png"), undefined);
      assert.equal(imageUrl("https://cdn.example/desk.png#title"), "https://cdn.example/desk.png");
      const ld = buildProductLd(product, pageUrl("/product/first"));
      assert.equal(ld.offers.price, "12.00");
      assert.deepEqual(ld.image, [SITE.url + "/media/base.jpg"]);
      for (const field of ["sku", "brand", "aggregateRating"]) assert.equal(ld[field], undefined, field);
      const partial = buildProductLd({ ...product, in_stock: undefined, image_url: "javascript:alert(1)" }, pageUrl("/product/first"));
      assert.equal(partial.offers.availability, undefined);
      assert.equal(partial.image, undefined);
      assert.equal(buildProductLd({ ...product, currency: "", price_cents: -1 }, pageUrl("/product/first")).offers, undefined);
      assert.equal(buildProductLd({ ...product, stock: 0, sale_policy: { kind: "digital" } }, pageUrl("/product/first")).offers.availability, "https://schema.org/InStock");
      assert.equal(buildProductLd({ ...product, sale_policy: { kind: "preorder" } }, pageUrl("/product/first")).offers.availability, "https://schema.org/PreOrder");
      const article = buildBlogPostingLd(post, pageUrl("/journal/our-guide"));
      assert.equal(article.datePublished, undefined);
      assert.equal(article.author, undefined);
      assert.deepEqual(article.image, [SITE.url + "/media/cover.jpg"]);
    });

    const client = new QueryClient({ defaultOptions: { queries: { gcTime: Infinity, retry: false } } });
    Object.assign(shopApi, {
      getProduct: async slug => slug === "absent" ? Promise.reject(new Error("unavailable"))
        : slug === "invalid" ? { ...product, price_cents: -1 }
        : { ...product, has_variants: true, variants: [selected] },
      getReviews: async () => ({ reviews: [], summary: { average: 4.3, count: 12 } }),
      getProductQa: async () => ({ questions: [] }), getProducts: async () => ({ items: [] }),
      getCategories: async () => [], getMarketplaceProducts: async params => {
        if (params?.on_sale) return { items: [], total: 0 };
        throw new Error("offline");
      },
      getKits: async () => ({ items: [], total: 0 }), getBlogPosts: async () => ({ items: [], total: 0 }),
      getAllReviews: async () => [], getShippingZones: async () => ({ zones: [{ name: "Test lane", countries: ["US", "US", "ZZ"] }] }),
      getBlogPost: async slug => slug === "missing" ? Promise.reject(new Error("missing")) : post,
      getStorefrontPage: async () => { throw new Error("No custom page"); },
      getContent: async () => [{ handle: "guide", title: "Public guide", body: "Guide text" }],
    });
    // Match the anonymous JSON-LD blocks inserted into the SPA shell on the server.
    document.head.insertAdjacentHTML("beforeend", '<script type="application/ld+json">' + JSON.stringify({
      "@type": "Organization", name: "MAP Shop", url: pageUrl("/"), sameAs: ["https://social.example/shop"],
    }) + '</script><script type="application/ld+json">' + JSON.stringify({
      "@type": "BreadcrumbList", itemListElement: [{ position: 1, name: "Home", item: pageUrl("/") }],
    }) + '</script>');
    let changeLang;
    function Frame() {
      changeLang = useI18n().setLang;
      return h(Fragment, null, h(GlobalSeo), h(Outlet));
    }
    function Page({ options }) { useSeo(options); return null; }
    const router = createMemoryRouter([{ element: h(Frame), children: [
      { path: "/", element: h(Page, {}) },
      { path: "/bad-image", element: h(Page, { options: { image: "data:text/html,hi", canonical: "https://other.example/bad" } }) },
      { path: "/product/:slug", element: h(ProductPage) },
      { path: "/c/:slug", element: h(CategoryPage) },
      { path: "/shop", element: h(ShopPage) },
      { path: "/about", element: h(AboutPage) },
      { path: "/coverage", element: h(CoveragePage) },
      { path: "/journal", element: h(BlogPage) },
      { path: "/kits", element: h(KitsPage) },
      { path: "/sale", element: h(SalePage) },
      { path: "/reviews", element: h(ReviewsPage) },
      { path: "/journal/:slug", element: h(BlogArticlePage) },
      { path: "/policy/:slug", element: h(PolicyPage) },
      { path: "/returns", element: h(ShopPolicyPage) },
      { path: "/pages/:handle", element: h(CmsPage) },
      { path: "/messages", element: h("main") },
      { path: "/orders/:id", element: h(Page, { options: { title: "Orders" } }) },
      { path: "*", element: h(NotFoundPage) },
    ] }], { basename: "/store", initialEntries: ["/store/"] });
    const root = createRoot(document.getElementById("root"));
    const get = selector => document.head.querySelector(selector);
    const meta = key => get('meta[property="' + key + '"],meta[name="' + key + '"]')?.content;
    const canonical = () => get('link[rel="canonical"]')?.href;
    const schemas = type => [...document.head.querySelectorAll('script[type="application/ld+json"]')]
      .map(el => JSON.parse(el.textContent)).filter(row => row["@type"] === type);
    const wait = async predicate => {
      for (let i = 0; i < 100; i++) {
        await act(async () => { await new Promise(resolve => setTimeout(resolve, 8)); });
        if (predicate()) return;
      }
      assert.fail("Unexpected metadata: " + document.head.innerHTML.slice(-1500));
    };
    const go = async path => {
      await act(async () => { await router.navigate(path); });
      await wait(() => !client.isFetching());
      assert.equal(router.state.errors, null, "route should render without an error boundary");
    };
    try {
      await act(async () => root.render(h(QueryClientProvider, { client }, h(I18nProvider, null,
        h(CartProvider, null, h(UIProvider, null, h(RouterProvider, { router })))))));
      await t.test("one organization and website, no invented social profiles, all supported languages", async () => {
        assert.equal(schemas("Organization").length, 1);
        assert.deepEqual(schemas("Organization")[0].sameAs, ["https://social.example/shop"]);
        assert.equal(schemas("WebSite").length, 1);
        assert.equal(meta("twitter:site"), undefined);
        for (const { code } of LANGS) {
          await act(async () => changeLang(code));
          await wait(() => document.documentElement.lang === code);
          assert.match(meta("og:locale"), new RegExp("^" + code.split("-")[0] + "_[A-Z]{2}$"));
          assert.equal(meta("og:title"), document.title);
        }
        await act(async () => changeLang("en"));
        await wait(() => document.documentElement.lang === "en");
      });
      await t.test("an exact SKU owns the displayed offer, canonical product URL and localized media", async () => {
        await go("/product/first?variant=blue&content_source=private");
        await wait(() => schemas("Product").length === 1);
        const ld = schemas("Product")[0];
        assert.equal(canonical(), SITE.url + "/store/product/table%20lamp");
        assert.equal(ld.url, canonical());
        assert.equal(meta("og:url"), canonical());
        assert.equal(ld.sku, selected.sku);
        assert.equal(ld.offers.price, "23.99");
        assert.equal(ld.offers.url, canonical() + "?variant=blue");
        assert.equal(ld.mainEntityOfPage.inLanguage, "en");
        assert.equal(ld.offers.availability, "https://schema.org/OutOfStock");
        assert.equal(ld.aggregateRating.reviewCount, 12);
        assert.equal(meta("og:image"), SITE.url + "/store/images/blue.jpg");
        assert.equal(meta("twitter:image"), meta("og:image"));
        assert.equal(schemas("BreadcrumbList").length, 1);
        assert.ok(!document.head.innerHTML.includes("content_source"));
      });
      await t.test("article, fallback and private navigation remove stale identifiers and structured data", async () => {
        await go("/journal/guide");
        await wait(() => schemas("BlogPosting").length === 1);
        assert.equal(schemas("Product").length, 0);
        assert.equal(canonical(), SITE.url + "/store/journal/our%20guide");
        assert.equal(meta("og:image"), SITE.url + "/media/cover.jpg");
        assert.equal(schemas("BlogPosting")[0].inLanguage, "en");
        await go("/messages?token=secret");
        assert.equal(meta("robots"), "noindex,nofollow");
        assert.equal(meta("og:type"), "website");
        assert.equal(schemas("BlogPosting").length, 0);
        assert.equal(schemas("BreadcrumbList").length, 0);
        assert.ok(!document.head.innerHTML.includes("Our guide"));
        await go("/orders/private-123");
        assert.equal(meta("robots"), "noindex,nofollow");
        assert.ok(!document.head.innerHTML.includes("private-123"));
        await go("/bad-image");
        assert.equal(canonical(), SITE.url + "/store/bad-image");
        assert.equal(meta("og:image"), SITE.image);
        assert.equal(meta("robots"), "index,follow");
      });
      await t.test("failed, missing and invalid pages cannot publish a product offer or canonical", async () => {
        for (const path of ["/product/first?variant=unknown", "/product/absent", "/product/invalid", "/shop", "/c/missing", "/journal/missing", "/policy/unpublished", "/pages/missing", "/returns", "/404"]) {
          await go(path);
          assert.equal(meta("robots"), "noindex,nofollow", path);
          assert.equal(canonical(), undefined, path);
          assert.equal(schemas("Product").length + schemas("BlogPosting").length + schemas("BreadcrumbList").length, 0, path);
        }
        await go("/pages/guide?session=private");
        await wait(() => canonical() === SITE.url + "/store/pages/guide");
        assert.match(document.title, /Public guide/);
        assert.equal(meta("description"), "Guide text");
        assert.equal(meta("robots"), "index,follow");
      });
      await t.test("an unpublished preview does not expose public sharing or structured data", async () => {
        window.__MAP_STOREFRONT_PREVIEW__ = true;
        await go("/product/first?variant=blue");
        assert.equal(meta("robots"), "noindex,nofollow");
        assert.equal(meta("og:url"), undefined);
        assert.equal(canonical(), undefined);
        assert.equal(schemas("Product").length, 0);
        delete window.__MAP_STOREFRONT_PREVIEW__;
      });
      await t.test("content pages localize published destinations and empty collections without invented statistics", async () => {
        await act(async () => changeLang("zh-CN"));
        await wait(() => document.documentElement.lang === "zh-CN");
        await go("/about");
        const body = () => document.getElementById("root").textContent;
        assert.doesNotMatch(body(), /平均评分|已送达订单|13–22|DDU/);
        assert.ok(document.querySelector('a[href="/store/coverage"]'));
        assert.ok(document.querySelector('a[href="/store/policy/shipping"]'));
        await go("/coverage");
        await wait(() => meta("robots") === "index,follow");
        assert.match(body(), /美国/);
        assert.doesNotMatch(body(), /美国.*美国|United States|Test lane|ZZ|加拿大|Canada/);
        await act(async () => changeLang("ja"));
        await wait(() => document.documentElement.lang === "ja");
        assert.match(body(), /アメリカ/);
        assert.doesNotMatch(body(), /美国|United States/);
        await act(async () => changeLang("zh-CN"));
        await wait(() => document.documentElement.lang === "zh-CN");
        for (const [path, localized] of [["/journal", "专栏文章"], ["/kits", "暂无礼盒"], ["/sale", "当前没有"], ["/reviews", "还没有评价"]]) {
          await go(path);
          await wait(() => body().includes(localized));
          assert.equal(meta("robots"), "noindex,nofollow", path);
          assert.doesNotMatch(body(), /[A-Za-z]{4}/, path);
        }
      });
    } finally {
      await act(async () => root.unmount());
      router.dispose();
      client.clear();
    }
  } finally {
    await vite.close();
    window.close();
    for (const [key, descriptor] of saved) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key];
    }
  }
});
