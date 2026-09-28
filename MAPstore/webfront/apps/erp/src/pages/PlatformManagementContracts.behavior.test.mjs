import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";
import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";

const authKey = Symbol.for("commerce.platform.contracts.test.auth");
const refund = (id, tenant_id = "merchant-one") => ({
  id, tenant_id, order_id: `order-${id}`, order_no: `ORDER-${id}`, reason: "买家申请",
  amount_cents: 1200, status: "pending", reviewed_by: "", reviewed_at: null,
  refund_id: "", created_at: "2026-09-28T01:00:00Z", updated_at: null,
});
const returned = (id, tenant_id) => ({
  id, tenant_id, order_id: `order-${id}`, order_no: `ORDER-${id}`, rma_no: `RMA-${id}`,
  reason: "商品退货", status: "requested", created_at: "2026-09-28T00:00:00Z",
  return_address: {}, audit: { actor_id: "", decided_at: null, decision: "" },
});
const event = (id, tenant_id, created_at, reason) => ({
  id, tenant_id, action: "platform_after_sales.refund-requests.reject", actor_id: "manager",
  actor_kind: "user", entity_id: id, entity_type: "refund_request", before_json: {},
  after_json: { decision_reason: reason }, created_at,
});

async function withPage(page, api, run) {
  const dom = new JSDOM("<!doctype html><html><body><div id='root'></div></body></html>", { url: "https://commerce.example.test/erp/" });
  const timers = new Set();
  const scheduleTimeout = globalThis.setTimeout;
  const globals = { window: dom.window, document: dom.window.document, navigator: dom.window.navigator,
    localStorage: dom.window.localStorage, HTMLElement: dom.window.HTMLElement, Node: dom.window.Node, IS_REACT_ACT_ENVIRONMENT: true,
    setTimeout: (callback, delay, ...args) => { const timer = scheduleTimeout(callback, delay, ...args); timers.add(timer); return timer; } };
  const saved = new Map(Object.keys(globals).map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  for (const [key, value] of Object.entries(globals)) Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  globalThis[authKey] = { api, isPlatformAdmin: true };
  let vite, root, client, act;
  try {
    vite = await createTestViteServer({ root: fileURLToPath(new URL("../..", import.meta.url)), configFile: false,
      plugins: [react(), {
        name: "platform-contract-test-auth-transport", enforce: "pre",
        resolveId(id, importer) { if (id === "../commerceAuth" && /\/(PlatformAfterSalePage|PaymentChannelsPage|PlatformContentGovernancePage)\.tsx$/.test(importer ?? "")) return "\0platform-contract-test-auth"; },
        load(id) { if (id === "\0platform-contract-test-auth") return 'export function useCommerceAuth() { return globalThis[Symbol.for("commerce.platform.contracts.test.auth")]; }'; },
      }], optimizeDeps: { noDiscovery: true, include: [] }, ssr: { noExternal: ["@shop/shared"] } });
    const React = await import("react"); ({ act } = React);
    const { createRoot } = await import("react-dom/client");
    const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
    const { [page]: Component } = await vite.ssrLoadModule(`/src/pages/${page}.tsx`);
    const { ToastProvider } = await vite.ssrLoadModule("/src/components/ui.tsx");
    client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity }, mutations: { gcTime: Infinity } } });
    const container = document.getElementById("root"); root = createRoot(container);
    const until = async (condition, label) => {
      for (let count = 0; count < 100; count++) {
        await act(async () => { await new Promise(resolve => setTimeout(resolve, 2)); });
        if (condition()) return;
      }
      assert.fail(label);
    };
    const button = (text, scope = container) => [...scope.querySelectorAll("button")].find(node => node.textContent === text);
    const row = id => [...container.querySelectorAll("tbody tr")].find(node => node.textContent.includes(id));
    const click = node => { assert.ok(node, "expected actionable UI control"); return act(async () => node.click()); };
    const change = (node, value) => act(async () => {
      Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value").set.call(node, value);
      node.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
    await act(async () => root.render(React.createElement(QueryClientProvider, { client },
      React.createElement(ToastProvider, null, React.createElement(Component)))));
    await run({ container, dom, until, button, row, click, change });
  } finally {
    if (root && act) await act(async () => root.unmount());
    client?.clear(); await vite?.close(); delete globalThis[authKey]; dom.window.close();
    for (const timer of timers) clearTimeout(timer);
    for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key]; }
  }
}

for (const [action, buttonText] of [["approve", "执行退款"], ["reject", "拒绝"]]) {
  test(`the refund ${action} UI cancels invalid reasons and accepts the 1000-character boundary`, async () => {
    const calls = [];
    const api = {
      get: async path => {
        if (path === "/v1/platform/refund-requests") return { refund_requests: [refund("refund-one")] };
        if (path === "/v1/platform/returns") return { returns: [] };
        if (path === "/v1/platform/after-sales/audit") return { events: [] };
        assert.fail(`unexpected request ${path}`);
      },
      post: async (path, body) => { calls.push([path, body]); return { ...refund("refund-one"), ok: true, status: action === "approve" ? "approved" : "rejected" }; },
    };
    await withPage("PlatformAfterSalePage", api, async ({ container, dom, until, button, row, click }) => {
      await until(() => row("refund-one"), "real refund renders");
      let reason = null, confirmations = 0;
      dom.window.prompt = () => reason;
      dom.window.confirm = () => { confirmations++; return true; };
      await click(button(buttonText, row("refund-one")));
      assert.equal(confirmations, 0, "cancelled reason entry never opens money confirmation");
      assert.deepEqual(calls, []);
      for (const invalid of ["", "   ", "理".repeat(1001)]) {
        reason = invalid;
        await click(button(buttonText, row("refund-one")));
        assert.equal(calls.length, 0, "invalid refund reason never reaches Order");
        assert.equal(confirmations, 0, "validation precedes irreversible-action confirmation");
        assert.ok(container.textContent.includes(invalid.trim() ? "1000" : "原因不能为空"), "the validation error is visible");
      }
      reason = `  ${"理".repeat(1000)}  `;
      await click(button(buttonText, row("refund-one")));
      await until(() => calls.length === 1, "valid reason submits the real decision");
      assert.deepEqual(calls, [[`/v1/platform/refund-requests/refund-one/${action}`, { reason: "理".repeat(1000) }]]);
      assert.equal(confirmations, 1);
    });
  });
}

test("payment edits preserve nested capabilities and priority zero in the complete PUT body", async () => {
  const channel = { id: "channel-one", provider: "stripe", display_name: "Primary", enabled: true,
    countries: ["DE"], currencies: ["EUR"], priority: 0,
    capabilities: { refunds: true, capture: { partial: true, methods: ["card", "sepa"] } },
    secret_masked: "sk_…", has_secret: true, key_version: "v1", last_error: "", updated_at: "2026-09-28T00:00:00Z" };
  const calls = [];
  const api = {
    get: async path => { assert.equal(path, "/v1/platform/payment-channels"); return { channels: [channel], secret_box_configured: true }; },
    put: async (path, body) => { calls.push([path, body]); return { ...channel, ...body }; },
  };
  await withPage("PaymentChannelsPage", api, async ({ container, until, button, click, change }) => {
    await until(() => button("编辑"), "owner payment configuration renders");
    await click(button("编辑"));
    const name = [...container.querySelectorAll("label")].find(node => node.textContent.includes("显示名")).querySelector("input");
    await change(name, "Primary updated");
    await click(button("保存"));
    await until(() => calls.length === 1, "edited payment channel is saved");
    assert.deepEqual(calls, [["/v1/platform/payment-channels/stripe", {
      provider: "stripe", display_name: "Primary updated", enabled: true, countries: ["DE"], currencies: ["EUR"],
      priority: 0, capabilities: channel.capabilities, secret: "",
    }]]);
  });
});

test("the after-sales queue merges audits from its real merchants, never an unscoped platform feed", async () => {
  const calls = [];
  const events = {
    "merchant-one": [event("older-audit", "merchant-one", "2026-09-28T01:00:00Z", "原始审核依据")],
    "merchant-two": [event("newer-audit", "merchant-two", "2026-09-28T02:00:00Z", "最新审核依据")],
  };
  const api = { get: async (path, params) => {
    calls.push([path, params]);
    if (path === "/v1/platform/refund-requests") return { refund_requests: [refund("refund-one"), refund("refund-two")] };
    if (path === "/v1/platform/returns") return { returns: [returned("return-one", "merchant-two")] };
    if (path === "/v1/platform/after-sales/audit") return { events: events[params?.tenant_id] ?? [] };
    assert.fail(`unexpected request ${path}`);
  } };
  await withPage("PlatformAfterSalePage", api, async ({ container, until, row }) => {
    await until(() => row("return-one"), "multi-merchant queue renders");
    assert.deepEqual(calls.filter(call => call[0] === "/v1/platform/after-sales/audit"), [
      ["/v1/platform/after-sales/audit", { tenant_id: "merchant-one" }],
      ["/v1/platform/after-sales/audit", { tenant_id: "merchant-two" }],
    ], "a real tenant is sent once per merchant");
    assert.ok(container.textContent.includes("最新审核依据"));
    assert.ok(container.textContent.includes("原始审核依据"));
    assert.ok(container.textContent.indexOf("newer-audit") < container.textContent.indexOf("older-audit"), "merged audit facts remain newest-first");
  });
});

test("content detail uses resource audit scope and renders the decision reason from after_json", async () => {
  const post = { id: "post-one", tenant_id: "merchant-one", title: "Merchant journal", slug: "merchant-journal",
    status: "submitted", body: "真实商家内容", created_at: "2026-09-28T00:00:00Z", links: [],
    source: { owner_tenant_id: "merchant-one", author: "merchant-author" } };
  const audit = { events: [{ ...event("content-audit", "merchant-one", "2026-09-28T01:00:00Z", "真实内容审核依据"),
    action: "platform_content.reject", entity_type: "shop_blog_post", entity_id: post.id, metadata_json: {} }] };
  const calls = [];
  const api = { get: async (path, params) => {
    calls.push([path, params]);
    if (path === "/v1/platform/content-governance") return { items: [post], total: 1, page: 1, page_size: 20, has_more: false };
    if (path === "/v1/platform/content-governance/post-one") return post;
    if (path.endsWith("/audit")) return audit;
    assert.fail(`unexpected request ${path}`);
  } };
  await withPage("PlatformContentGovernancePage", api, async ({ container, until, row, click }) => {
    await until(() => row("Merchant journal"), "content queue renders");
    await click(row("Merchant journal"));
    await until(() => container.textContent.includes("platform_content.reject"), "real content audit renders");
    assert.ok(container.textContent.includes("真实内容审核依据"), "decision_reason is an after_json business fact, not metadata_json.reason");
    assert.deepEqual(calls.filter(call => call[0].endsWith("/audit")), [["/v1/platform/content-governance/post-one/audit", undefined]]);
  });
});
