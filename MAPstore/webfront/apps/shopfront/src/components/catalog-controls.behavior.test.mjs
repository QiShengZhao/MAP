import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";
import { fileURLToPath } from "node:url";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";

test("catalog filters preserve the search context and wait for mobile confirmation", async (t) => {
  const dom = new JSDOM("<!doctype html><div id='root'></div>", { url: "http://localhost/store/search" });
  const { window } = dom;
  const globals = { window, document: window.document, localStorage: window.localStorage, navigator: window.navigator, IS_REACT_ACT_ENVIRONMENT: true };
  const restore = [];
  for (const [key, value] of Object.entries(globals)) {
    const before = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { configurable: true, value });
    restore.push(() => before ? Object.defineProperty(globalThis, key, before) : delete globalThis[key]);
  }
  // jsdom has no browser top layer. Test draft semantics here and use Chrome for actual modal focus.
  window.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  window.HTMLDialogElement.prototype.close = function () { this.open = false; this.dispatchEvent(new window.Event("close")); };
  const vite = await createTestViteServer({ root: fileURLToPath(new URL("../..", import.meta.url)), appType: "custom" });
  const { act, createElement: h } = await import("react");
  const { createRoot } = await import("react-dom/client");
  const { createMemoryRouter, RouterProvider } = await import("react-router-dom");
  const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
  const { CatalogControls } = await vite.ssrLoadModule("/src/components/catalog-controls.tsx");
  const { I18nProvider } = await vite.ssrLoadModule("/src/i18n/index.tsx");
  const client = new QueryClient({ defaultOptions: { queries: { gcTime: Infinity } } });
  const { shopApi } = await vite.ssrLoadModule("/src/api/client.ts");
  const original = shopApi.getCategories;
  shopApi.getCategories = async () => [{ id: "office", name: "Office" }];
  const root = createRoot(document.querySelector("#root"));
  const props = { total: 80, currencies: ["USD", "EUR"], brands: ["First"], attributes: [{ key: "color", values: ["red", "blue"] }] };
  const router = createMemoryRouter([
    { path: "/search", element: h(CatalogControls, props) },
    { path: "/short", element: h(CatalogControls, { ...props, total: 1 }) },
  ], {
    initialEntries: ["/search?q=keyboard&page=2&currency=EUR&category=office&sort=new&brand=First&attribute_key=color&attribute_value=red"],
  });
  t.after(async () => {
    await act(async () => root.unmount());
    router.dispose();
    client.clear();
    shopApi.getCategories = original;
    await vite.close();
    window.close();
    restore.forEach(reset => reset());
  });
  const params = () => Object.fromEntries(new URLSearchParams(router.state.location.search));
  const click = async (selector) => {
    const control = document.querySelector(selector);
    assert.ok(control, selector);
    await act(async () => control.click());
  };
  const choose = async (selector, value) => {
    const control = document.querySelector(selector);
    control.value = value;
    await act(async () => control.dispatchEvent(new window.Event("change", { bubbles: true })));
  };
  await act(async () => root.render(h(QueryClientProvider, { client }, h(I18nProvider, null, h(RouterProvider, { router })))));
  const before = params();
  await click(".catalog-filter-trigger");
  assert.ok(document.querySelector("dialog[open]"));
  const trigger = document.querySelector(".catalog-filter-trigger");
  assert.equal(trigger.getAttribute("aria-expanded"), "true");
  assert.equal(trigger.getAttribute("aria-controls"), document.querySelector("dialog").id);
  assert.equal(document.activeElement, document.querySelector(".catalog-dialog-close"));
  await choose("#catalog-price-range", "2000-4999");
  await click("#catalog-in-stock");
  assert.deepEqual(params(), before);
  await click(".catalog-dialog-close");
  assert.equal(document.activeElement, trigger);
  assert.equal(trigger.getAttribute("aria-expanded"), "false");
  assert.deepEqual(params(), before);
  await click(".catalog-filter-trigger");
  await click("#catalog-in-stock");
  await act(async () => document.querySelector("dialog").dispatchEvent(new window.Event("cancel", { cancelable: true })));
  assert.equal(document.querySelector("dialog[open]"), null);
  assert.equal(document.activeElement, trigger);
  assert.deepEqual(params(), before);
  await click(".catalog-filter-trigger");
  assert.equal(document.querySelector("#catalog-price-range").value, "");
  await choose("#catalog-price-range", "0-1999");
  await click("#catalog-in-stock");
  await click(".catalog-apply");
  assert.equal(document.activeElement, trigger);
  const { page, ...rest } = before;
  assert.equal(page, "2");
  assert.deepEqual(params(), { ...rest, min_price_cents: "0", max_price_cents: "1999", in_stock: "true" });
  await click('[data-remove-filter="attribute_key"]');
  assert.equal(document.activeElement, document.querySelector('[data-remove-filter="in_stock"]'));
  assert.equal(params().attribute_key, undefined);
  assert.equal(params().attribute_value, undefined);
  await click('[data-remove-filter="min_price_cents"]');
  assert.equal(params().min_price_cents, undefined);
  assert.equal(params().max_price_cents, undefined);
  await click(".catalog-active .catalog-clear");
  assert.equal(document.activeElement, trigger);
  assert.deepEqual(params(), { q: "keyboard", sort: "new", currency: "EUR" });
  await choose("#catalog-sort", "price_asc");
  await choose("#catalog-rating", "4");
  assert.deepEqual(params(), { q: "keyboard", sort: "price_asc", currency: "EUR", min_rating: "4" });
  await click(".marketplace-catalog-pagination button:last-child");
  assert.equal(params().page, "2");
  await act(async () => router.navigate(-1));
  assert.equal(params().page, undefined);
  await act(async () => router.navigate("/short?q=desk&page=8&min_price_cents=300&max_price_cents=1400"));
  assert.deepEqual(params(), { q: "desk", min_price_cents: "300", max_price_cents: "1400" });
  assert.equal(document.querySelector(".marketplace-catalog-pagination"), null);
  assert.equal(document.querySelector("#catalog-price-range").value, "custom");
});
