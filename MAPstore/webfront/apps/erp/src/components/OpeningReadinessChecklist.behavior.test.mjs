import assert from "node:assert/strict";
import { test } from "node:test";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";
import react from "@vitejs/plugin-react";

// Reuse the existing isolated DOM-test runtime without changing ERP dependencies.
const require = createRequire(import.meta.url);
let JSDOM;
try {
  ({ JSDOM } = require("jsdom"));
} catch (error) {
  if (error.code !== "MODULE_NOT_FOUND") throw error;
  ({ JSDOM } = createRequire(process.env.MAP_DOM_TEST_PACKAGE || "/tmp/map-support-dom/package.json")("jsdom"));
}

test("mounted readiness: pending refresh, retained facts on failure, accessible retry and request counts", { timeout: 20_000 }, async () => {
  const dom = new JSDOM("<!doctype html><html><body><div id='root'></div></body></html>", { url: "http://localhost/" });
  const globals = {
    window: dom.window, document: dom.window.document, navigator: dom.window.navigator,
    HTMLElement: dom.window.HTMLElement, Node: dom.window.Node,
    IS_REACT_ACT_ENVIRONMENT: true,
  };
  const originals = new Map(Object.keys(globals).map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  for (const [key, value] of Object.entries(globals)) Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  const contextKey = Symbol.for("map.opening-readiness.behavior.auth");
  const previousContext = Object.getOwnPropertyDescriptor(globalThis, contextKey);
  const requests = [];
  Object.defineProperty(globalThis, contextKey, { configurable: true, value: {
    session: { tenantId: "isolated-component-tenant" },
    api: { get: (url, scope) => new Promise((resolve, reject) => requests.push({ url, scope: { ...scope }, resolve, reject })) },
  } });
  let vite, root, client, act;
  try {
    vite = await createTestViteServer({
      root: fileURLToPath(new URL("../../", import.meta.url)),
      configFile: false,
      plugins: [react(), {
        name: "readiness-test-auth-boundary",
        enforce: "pre",
        resolveId(id, importer) {
          if (id === "../commerceAuth" && importer?.endsWith("/OpeningReadinessChecklist.tsx")) return "\0readiness-test-auth";
        },
        load(id) {
          if (id === "\0readiness-test-auth") return 'export function useCommerceAuth() { return globalThis[Symbol.for("map.opening-readiness.behavior.auth")]; }';
        },
      }],
      server: { middlewareMode: true },
      appType: "custom",
      ssr: { noExternal: ["@shop/shared"] },
    });
    const React = await import("react");
    ({ act } = React);
    const { createRoot } = await import("react-dom/client");
    const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
    const { MemoryRouter } = await import("react-router-dom");
    const { OpeningReadinessChecklist } = await vite.ssrLoadModule("/src/components/OpeningReadinessChecklist.tsx");
    client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity, refetchOnWindowFocus: false } } });
    const container = dom.window.document.getElementById("root");
    root = createRoot(container);
    const flush = async () => act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
    const until = async (predicate, label) => {
      for (let attempt = 0; attempt < 100; attempt += 1) {
        await flush();
        if (predicate()) return;
      }
      assert.fail(`Timed out: ${label}`);
    };
    const button = text => {
      const result = [...container.querySelectorAll("button")].find(node => node.textContent === text);
      assert.ok(result, `rendered button: ${text}`);
      return result;
    };
    const alert = () => container.querySelector('[role="alert"]');
    const assertBusy = () => {
      assert.ok(container.querySelector('[role="status"]'));
      for (const node of container.querySelectorAll("button")) assert.equal(node.disabled, true, `${node.textContent} disabled while pending`);
    };
    const duplicateWhilePending = async expected => {
      await act(async () => {
        for (let i = 0; i < 3; i += 1) {
          for (const node of container.querySelectorAll("button")) node.click();
          container.querySelector("form").dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
        }
      });
      await flush();
      assert.equal(requests.length, expected, "disabled clicks and repeated submits must not issue requests");
    };
    // Synthetic transport responses are component fixtures, not business evidence.
    const initial = {
      tenant_id: "isolated-component-tenant", checked_at: "2026-09-10T01:00:00Z",
      items: [{ key: "scheduled_publication", title: "待执行装修排期", status: "pending", reason: "fixture: scheduled publication is not live", source: "ERP publication schedules", href: "/store/design", evidence: { scheduled: 1, next_page_id: "fixture-page", next_release_revision: 4 } }],
    };
    const initialSnapshot = JSON.stringify(initial);
    await act(async () => {
      root.render(React.createElement(QueryClientProvider, { client }, React.createElement(MemoryRouter, null, React.createElement(OpeningReadinessChecklist))));
    });
    await until(() => requests.length === 1, "initial request");
    assertBusy();
    await duplicateWhilePending(1);
    await act(async () => requests[0].resolve(initial));
    await until(() => container.textContent.includes("fixture: scheduled publication is not live"), "initial facts rendered");
    assert.equal(alert(), null);
    assert.equal(button("刷新事实").disabled, false);
    const knownFacts = container.querySelector("ul").textContent;

    await act(async () => button("刷新事实").click());
    await until(() => requests.length === 2 && button("刷新事实").disabled, "refresh pending");
    assertBusy();
    assert.equal(container.querySelector("ul").textContent, knownFacts, "pending refresh retains known facts");
    await duplicateWhilePending(2);
    await act(async () => requests[1].reject(new Error("injected backend failure")));
    await until(() => alert(), "backend failure alert");
    assert.match(alert().textContent, /当前状态不能判定/);
    assert.equal(container.querySelector("ul").textContent, knownFacts, "failed refresh retains exact previous facts");
    assert.match(container.textContent, /上次成功核对时间（最新读取失败）/);
    assert.doesNotMatch(container.textContent, /已完成|全部完成/);
    const retry = button("重新读取");
    assert.equal(retry.getAttribute("aria-label"), "重新读取开店准备状态");
    assert.equal(retry.disabled, false);
    retry.focus();
    assert.equal(dom.window.document.activeElement, retry, "retry is keyboard focusable");
    assert.equal(requests.length, 2, "failure does not automatically retry");

    await act(async () => retry.click());
    await until(() => requests.length === 3 && button("刷新事实").disabled, "explicit retry pending");
    assertBusy();
    assert.equal(container.querySelector("ul").textContent, knownFacts);
    await duplicateWhilePending(3);
    const recovered = { ...initial, checked_at: "2026-09-10T02:00:00Z", items: [{ ...initial.items[0], status: "unknown", reason: "fixture: authority cannot determine", evidence: { scheduled: 1, next_page_id: "fixture-page", next_release_revision: 4 } }] };
    await act(async () => requests[2].resolve(recovered));
    await until(() => container.textContent.includes(recovered.items[0].reason) && !alert(), "retry recovery");
    assert.match(container.querySelector("ul").textContent, /尚不能判定/);
    assert.doesNotMatch(container.textContent, /fixture: scheduled publication is not live|最新读取失败|已完成|全部完成/);
    assert.equal(button("刷新事实").disabled, false);
    assert.equal(button("核对指定范围").disabled, false);
    assert.equal(requests.length, 3, "exactly initial + refresh + explicit retry");
    for (const request of requests) {
      assert.equal(request.url, "/v1/erp/opening-readiness");
      assert.deepEqual(request.scope, { country: "", product_id: "", variant_id: "" });
    }
    assert.equal(JSON.stringify(initial), initialSnapshot, "the component does not mutate source facts");
    assert.deepEqual(client.getQueryData(["erp", "opening-readiness", "isolated-component-tenant", { country: "", product_id: "", variant_id: "" }]), recovered);
    console.log("JSDOM + real component/React Query: initial=1, pending refresh=2, failed refresh=2, explicit retry=3, recovered=3; duplicate pending actions=0 extra requests");
  } finally {
    if (root && act) await act(async () => root.unmount());
    client?.clear();
    await vite?.close();
    dom.window.close();
    for (const [key, descriptor] of originals) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else delete globalThis[key];
    }
    if (previousContext) Object.defineProperty(globalThis, contextKey, previousContext);
    else delete globalThis[contextKey];
  }
});
