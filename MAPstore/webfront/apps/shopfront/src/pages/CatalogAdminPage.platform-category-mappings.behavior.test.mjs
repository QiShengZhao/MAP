import assert from "node:assert/strict";
import test from "node:test";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const { JSDOM } = createRequire(`${process.env.MAP_DOM_TOOLS || "/private/tmp/map-support-dom"}/package.json`)("jsdom");

test("CatalogAdminPage performs mapping edit and failed-delete recovery in a real mounted component", async () => {
  const dom = new JSDOM("<!doctype html><html><head></head><body></body></html>", { url: "http://localhost/catalog-admin" });
  const keys = ["window", "document", "navigator", "localStorage", "HTMLElement", "Node", "IS_REACT_ACT_ENVIRONMENT"];
  const saved = new Map(keys.map((key) => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  for (const [key, value] of [["window", dom.window], ["document", dom.window.document], ["navigator", dom.window.navigator], ["localStorage", dom.window.localStorage], ["HTMLElement", dom.window.HTMLElement], ["Node", dom.window.Node]]) Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  Object.defineProperty(globalThis, "IS_REACT_ACT_ENVIRONMENT", { configurable: true, writable: true, value: true });
  let vite;
  try {
    vite = await createTestViteServer({ root: fileURLToPath(new URL("../..", import.meta.url)), appType: "custom" });
    const React = await import("react"); const { act, createElement: h } = React;
    const { createRoot } = await import("react-dom/client"); const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query"); const { createMemoryRouter, RouterProvider } = await import("react-router-dom");
    const { platformCategoryMappingsApi } = await vite.ssrLoadModule("/src/api/platformCategoryMappings.ts"); const { shopApi } = await vite.ssrLoadModule("/src/api/client.ts"); const { CatalogAdminPage } = await vite.ssrLoadModule("/src/pages/CatalogAdminPage.tsx"); const { I18nProvider } = await vite.ssrLoadModule("/src/i18n/index.tsx");
    const originals = { ...platformCategoryMappingsApi, getCatalogAdmin: shopApi.getCatalogAdmin, getCatalogOffers: shopApi.getCatalogOffers };
    let mappings = [{ id: "map-1", platform_category_id: "platform-1", merchant_tenant_id: "tenant-1", merchant_category_id: "merchant-cat-1" }]; let failDelete = true;
    Object.assign(platformCategoryMappingsApi, {
      getPlatformCategories: async () => [{ id: "platform-1", name: "Keyboards", slug: "keyboards" }],
      getMerchantShops: async () => [{ tenant_id: "tenant-1", store_slug: "seller-one", store_name: "Seller One" }],
      getMerchantCategories: async () => [{ id: "merchant-cat-1", name: "Hardware", slug: "hardware" }],
      getMappings: async () => ({ mappings, total: mappings.length, page: 1, page_size: 50 }),
      upsertMapping: async (body) => { assert.deepEqual(body, { platform_category_id: "platform-1", merchant_shop: "seller-one", merchant_category_id: "merchant-cat-1" }); return mappings[0]; },
      deleteMapping: async () => { if (failDelete) throw new Error("delete failed"); mappings = []; return { ok: true }; },
    });
    shopApi.getCatalogAdmin = async () => ({ products: [] }); shopApi.getCatalogOffers = async () => ({ offers: [], total: 0 });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } }); const container = document.createElement("div"); document.body.append(container); const root = createRoot(container); const router = createMemoryRouter([{ path: "*", element: h(CatalogAdminPage) }], { initialEntries: ["/catalog-admin"] });
    const settle = async (predicate) => { for (let i = 0; i < 100; i++) { await act(async () => { await new Promise((resolve) => setTimeout(resolve, 5)); }); if (predicate()) return; } assert.fail("component state did not settle"); };
    const section = () => container.querySelector('section[aria-labelledby="platform-mapping-heading"]'); const select = (text) => [...section().querySelectorAll("label")].find((node) => node.textContent.includes(text)).querySelector("select"); const button = (text) => [...section().querySelectorAll("button")].find((node) => node.textContent.includes(text));
    localStorage.setItem("mapshop_lang", "en"); await act(async () => root.render(h(QueryClientProvider, { client }, h(I18nProvider, null, h(RouterProvider, { router }))))); await settle(() => button("编辑"));
    await act(async () => button("编辑").click()); await settle(() => select("商家店铺").value === "seller-one"); assert.equal(select("商家店铺").value, "seller-one"); await settle(() => select("商家类目").querySelector('option[value="merchant-cat-1"]'));
    await act(async () => button("更新映射").click()); await settle(() => button("更新映射") === undefined);
    await act(async () => button("删除").click()); await settle(() => container.querySelector('[role="alert"]')); assert.ok(container.textContent.includes("delete failed")); assert.ok(section().textContent.includes("platform-1"));
    failDelete = false; await act(async () => button("删除").click()); await settle(() => button("删除") === undefined);
    await act(async () => root.unmount()); router.dispose(); client.clear(); container.remove();
    for (const [key, value] of Object.entries(originals)) { if (key in platformCategoryMappingsApi) platformCategoryMappingsApi[key] = value; else shopApi[key] = value; }
  } finally { await vite?.close(); dom.window.close(); for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key]; } }
});
