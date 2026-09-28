import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";
import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";

for (const component of ["CommerceOrdersPage", "PayoutsPage"]) {
  test(`${component} pages actual owner queries and resets filters`, async () => {
    const dom = new JSDOM("<div id='root'></div>", { url: "https://commerce.example.test/erp/" });
    const globals = { window: dom.window, document: dom.window.document, navigator: dom.window.navigator,
      HTMLElement: dom.window.HTMLElement, Node: dom.window.Node, IS_REACT_ACT_ENVIRONMENT: true };
    const saved = new Map(Object.keys(globals).map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
    for (const [key, value] of Object.entries(globals)) Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
    const key = Symbol.for("commerce.owner.pagination.test");
    const calls = [];
    globalThis[key] = { isPlatformAdmin: true, api: { get: async (path, params) => {
      calls.push({ path, params });
      const page = component === "PayoutsPage" ? (params.page ?? 1) : Math.floor((params.offset ?? 0) / 100) + 1;
      const row = { id: `fixture-page-${page}`, tenant_id: "fixture-tenant", order_no: `PAGE-${page}`,
        store_name: `PAGE-${page}`, amount_cents: 0, total_cents: 0, currency: "USD", status: "requested",
        created_at: "2026-09-28T00:00:00Z" };
      return { total: 101, page, page_size: 100, orders: [row], payouts: [row] };
    } } };
    let vite, root, client, act;
    try {
      vite = await createTestViteServer({ root: fileURLToPath(new URL("../..", import.meta.url)), configFile: false,
        plugins: [react(), { name: "pagination-authority", enforce: "pre",
          resolveId(id) { if (["../commerceAuth", "./commerceAuth"].includes(id)) return "\0pagination-authority"; },
          load(id) { if (id === "\0pagination-authority") return 'export function useCommerceAuth() { return globalThis[Symbol.for("commerce.owner.pagination.test")]; }'; },
        }], ssr: { noExternal: ["@shop/shared"] } });
      const React = await import("react"); ({ act } = React);
      const { createRoot } = await import("react-dom/client");
      const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
      const loaded = await vite.ssrLoadModule(`/src/pages/${component}.tsx`);
      client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
      const container = document.getElementById("root"); root = createRoot(container);
      await act(async () => root.render(React.createElement(QueryClientProvider, { client }, React.createElement(loaded[component]))));
      const until = async predicate => {
        for (let i = 0; i < 100; i++) { await act(async () => new Promise(resolve => setTimeout(resolve, 2))); if (predicate()) return; }
        assert.fail("owner pagination did not render expected facts");
      };
      const button = text => [...container.querySelectorAll("button")].find(node => node.textContent === text);
      await until(() => container.textContent.includes("PAGE-1"));
      assert(button("下一页"), "a bounded owner response must expose navigation, not silently hide older facts");
      assert.equal(button("上一页").disabled, true);
      assert.equal(button("下一页").disabled, false);
      await act(async () => button("下一页").click());
      await until(() => container.textContent.includes("PAGE-2"));
      const last = calls.at(-1).params;
      if (component === "PayoutsPage") { assert.equal(last.page, 2); assert.equal(last.page_size, 100); }
      else { assert.equal(last.offset, 100); assert.equal(last.limit, 100); }
      assert.equal(button("下一页").disabled, true);
      const filter = container.querySelector("select");
      await act(async () => { filter.value = "paid"; filter.dispatchEvent(new dom.window.Event("change", { bubbles: true })); });
      await until(() => calls.at(-1).params.status === "paid" && container.textContent.includes("PAGE-1"));
      const reset = calls.at(-1).params;
      assert.equal(component === "PayoutsPage" ? reset.page : reset.offset, component === "PayoutsPage" ? 1 : 0);
    } finally {
      if (root && act) await act(async () => root.unmount());
      client?.clear(); await vite?.close(); delete globalThis[key]; dom.window.close();
      for (const [name, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, name, descriptor); else delete globalThis[name]; }
    }
  });
}
