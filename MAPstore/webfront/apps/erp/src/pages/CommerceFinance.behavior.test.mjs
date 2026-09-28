import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";
import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";

test("Commerce finance shows pending/error/unknown facts without stale merchant data or false configuration", async () => {
  const dom = new JSDOM("<!doctype html><html><body><div id='root'></div></body></html>", { url: "https://commerce.example.test/erp/" });
  const globals = { window: dom.window, document: dom.window.document, navigator: dom.window.navigator, localStorage: dom.window.localStorage, HTMLElement: dom.window.HTMLElement, Node: dom.window.Node, IS_REACT_ACT_ENVIRONMENT: true, confirm: () => true };
  const saved = new Map(Object.keys(globals).map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  for (const [key, value] of Object.entries(globals)) Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  const authKey = Symbol.for("commerce.finance.owner.test.auth");
  const calls = [];
  const deferred = () => { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return { promise, resolve, reject }; };
  const firstSummary = deferred(), secondSummary = deferred(), paymentChannels = deferred(), payoutAction = deferred();
  let secondAttempt = 0, paymentAttempt = 0;
  const payouts = ["first", "second"].map(id => ({ id, tenant_id: id, store_name: id, amount_cents: 1200, currency: "USD", status: "requested", created_at: "2026-09-28T00:00:00Z" }));
  const api = {
    get: async (path, params) => {
      calls.push(["get", path, params]);
      if (path === "/v1/platform/payouts") return { payouts };
      if (path === "/v1/platform/shops/first/settlement") return firstSummary.promise;
      if (path === "/v1/platform/shops/second/settlement") return secondAttempt++ === 0 ? secondSummary.promise : { tenant_id: "second", balance_cents: 6789, sales_cents: 0 };
      if (path === "/v1/platform/payment-channels") return paymentAttempt++ === 0 ? paymentChannels.promise : { channels: [], secret_box_configured: false };
      assert.fail(`unexpected owner request ${path}`);
    },
    post: async (path, body) => { calls.push(["post", path, body]); return payoutAction.promise; },
  };
  globalThis[authKey] = { api, isPlatformAdmin: true };
  let vite, root, client, act;
  try {
    vite = await createTestViteServer({ root: fileURLToPath(new URL("../..", import.meta.url)), configFile: false, plugins: [react(), {
      name: "finance-test-auth-transport", enforce: "pre",
      resolveId(id, importer) { if (id === "../commerceAuth" && /\/(PayoutsPage|PaymentChannelsPage)\.tsx$/.test(importer ?? "")) return "\0finance-test-auth"; },
      load(id) { if (id === "\0finance-test-auth") return 'export function useCommerceAuth() { return globalThis[Symbol.for("commerce.finance.owner.test.auth")]; }'; },
    }], ssr: { noExternal: ["@shop/shared"] } });
    const React = await import("react"); ({ act } = React);
    const { createRoot } = await import("react-dom/client");
    const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
    const { PayoutsPage } = await vite.ssrLoadModule("/src/pages/PayoutsPage.tsx");
    const { PaymentChannelsPage } = await vite.ssrLoadModule("/src/pages/PaymentChannelsPage.tsx");
    const { ApiClientError } = await vite.ssrLoadModule(fileURLToPath(new URL("../../../../packages/shared/src/api/client.ts", import.meta.url)));
    client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity }, mutations: { gcTime: Infinity } } });
    const container = document.getElementById("root"); root = createRoot(container);
    const render = Component => act(async () => root.render(React.createElement(QueryClientProvider, { client }, React.createElement(Component))));
    const until = async (condition, label) => { for (let count = 0; count < 100; count++) { await act(async () => { await new Promise(resolve => setTimeout(resolve, 2)); }); if (condition()) return; } assert.fail(label); };
    const button = (text, scope = container) => [...scope.querySelectorAll("button")].find(node => node.textContent === text);
    const row = id => [...container.querySelectorAll("tbody tr")].find(node => node.textContent.includes(id));
    const drawer = () => container.querySelector('[aria-label="商家结算详情"]');
    await render(PayoutsPage);
    await until(() => row("first"), "payout facts render");
    await act(async () => button("结算详情", row("first")).click());
    await until(() => container.textContent.includes("结算明细加载中"), "first merchant pending state is explicit");
    await act(async () => button("结算详情", row("second")).click());
    await until(() => calls.some(call => call[1] === "/v1/platform/shops/second/settlement"), "query follows the selected merchant");
    await act(async () => secondSummary.reject(new ApiClientError({ status: 503, message: "Order settlement unavailable" })));
    await until(() => drawer()?.querySelector('[role="alert"]')?.textContent.includes("Order settlement unavailable"), "owner error stays inside the selected drawer");
    await act(async () => firstSummary.resolve({ tenant_id: "first", balance_cents: 12345 }));
    assert.ok(!drawer().textContent.includes("123.45"), "late response for another merchant cannot overwrite selection");
    assert.ok(!drawer().textContent.includes("暂无结算数据"), "failure is not reported as empty data");
    await act(async () => button("重新加载", drawer()).click());
    await until(() => drawer().textContent.includes("67.89"), "settlement retry renders real values");
    const amount = label => [...drawer().querySelectorAll(".grid > div")].find(node => node.textContent.includes(label)).querySelector(".tnum").textContent;
    assert.equal(amount("累计销售"), "USD 0.00", "an actual zero remains zero");
    assert.equal(amount("平台抽成"), "—", "a missing field is not made into a financial zero");
    await act(async () => button("打款", row("first")).click());
    await until(() => button("打款", row("first")).disabled, "pending money action disables repeated submission");
    assert.equal(calls.filter(call => call[0] === "post").length, 1);
    await act(async () => payoutAction.resolve({ ok: true, payout: payouts[0] }));
    await until(() => row("first").textContent.includes("等待支付回调确认"), "requested status is not fabricated as paid");
    assert.equal(button("打款", row("first")).disabled, true, "submitted payout remains locked until provider confirmation");
    await render(PaymentChannelsPage);
    await until(() => calls.some(call => call[1] === "/v1/platform/payment-channels"), "payment configuration request");
    assert.ok(!container.textContent.includes("Commerce 未配置凭据加密主密钥"), "pending configuration is unknown");
    await act(async () => paymentChannels.reject(new ApiClientError({ status: 503, message: "Order configuration unavailable" })));
    await until(() => container.querySelector('[role="alert"]')?.textContent.includes("Order configuration unavailable"), "payment config failure is explicit");
    assert.ok(!container.textContent.includes("Commerce 未配置凭据加密主密钥"), "failed configuration is not falsely reported as missing");
    await act(async () => button("重新加载").click());
    await until(() => container.textContent.includes("Commerce 未配置凭据加密主密钥"), "only known missing credentials show the warning");
    await act(async () => { globalThis[authKey].isPlatformAdmin = false; });
    const before = calls.length;
    await render(PayoutsPage); assert.ok(container.textContent.includes("仅 Commerce 管理员"));
    await render(PaymentChannelsPage); assert.ok(container.textContent.includes("仅 Commerce 管理员"));
    assert.equal(calls.length, before, "operation accounts do not request manager finance APIs");
  } finally {
    if (root && act) await act(async () => root.unmount());
    client?.clear(); await vite?.close(); delete globalThis[authKey]; dom.window.close();
    for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key]; }
  }
});
