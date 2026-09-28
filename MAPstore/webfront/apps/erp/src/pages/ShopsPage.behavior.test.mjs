import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";
import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { createTestViteServer } from "../../../../test/vite-test-server.mjs";

test("mounted Commerce shops: versioned moderation, two-owner self registration, integer commission and operator scope", async () => {
  const dom = new JSDOM("<!doctype html><html><body><div id='root'></div></body></html>", { url: "https://commerce.example.test/erp/" });
  const globals = { window: dom.window, document: dom.window.document, navigator: dom.window.navigator, localStorage: dom.window.localStorage, HTMLElement: dom.window.HTMLElement, Node: dom.window.Node, IS_REACT_ACT_ENVIRONMENT: true, confirm: () => true };
  const saved = new Map(Object.keys(globals).map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  for (const [key, value] of Object.entries(globals)) Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  const authKey = Symbol.for("commerce.shops.owner.test.auth");
  const calls = [];
  const shop = (id, status, version, commerce_kind = "merchant") => ({ id, tenant_id: id, store_name: id, store_slug: id, status, version, commerce_kind, commission_rate_bps: commerce_kind === "self_operated" ? 0 : 100, contact_email: `${id}@example.test`, created_at: "2026-09-28T00:00:00Z" });
  const shops = [shop("apply-one", "apply", 2), shop("active-one", "active", 3), shop("suspended-one", "suspended", 4), shop("rejected-one", "rejected", 5), shop("platform", "active", 1, "self_operated")];
  let rejectModeration, rejectRegistration, registrationAttempt = 0;
  const selfStores = [{ id: "platform", name: "Canonical", slug: "platform", commerce_kind: "self_operated" }];
  const users = [
    { id: "operator", email: "operator@example.test", is_commerce_admin: false, disabled: false, tenants: [] },
    { id: "manager", email: "manager@example.test", is_commerce_admin: true, disabled: false, tenants: [] },
    { id: "disabled", email: "disabled@example.test", is_commerce_admin: false, disabled: true, tenants: [] },
  ];
  const api = {
    get: async (path, query) => { calls.push(["get", path, query]);
      if (path === "/v1/platform/shops") return { total: shops.length, page: query.page, page_size: query.page_size, shops };
      if (path === "/v1/platform/self-operated-stores") return [...selfStores];
      if (path === "/v1/platform/users") return users.map(user => ({ ...user, tenants: [...user.tenants] }));
      if (path === "/v1/platform/shops/audit") return { events: [{ id: "audit-one", action: "shop.apply", actor_id: "operator", actor_kind: "user", before: {}, after: { status: "apply" }, created_at: "2026-09-28T00:00:00Z" }] };
      assert.fail(`unexpected owner request ${path}`);
    },
    post: async (path, body) => { calls.push(["post", path, body]);
      if (path.endsWith("/approve")) return new Promise((resolve, reject) => { rejectModeration = reject; });
      if (path === "/v1/platform/self-operated-stores") { selfStores.push({ id: "new-self", name: body.name, slug: body.slug, commerce_kind: "self_operated" }); return { tenant_id: "new-self" }; }
      if (path === "/v1/platform/shops/new-self/ensure-self") {
        if (registrationAttempt++ === 0) return new Promise((resolve, reject) => { rejectRegistration = reject; });
        const row = shop("new-self", "active", 1, "self_operated"); shops.push(row); return row;
      }
      if (path.endsWith("/self-operated-members/operator")) { users[0].tenants = [{ id: "new-self", name: "Outlet", role: "owner", commerce_kind: "self_operated" }]; return { ok: true }; }
      assert.fail(`unexpected mutation ${path}`);
    },
    put: async (path, body) => { calls.push(["put", path, body]); const row = shops.find(shop => path === `/v1/platform/shops/${shop.tenant_id}`); assert.ok(row); Object.assign(row, body, { version: row.version + 1 }); return { ...row }; },
    del: async path => { calls.push(["del", path]); users[0].tenants = []; return { ok: true }; },
  };
  globalThis[authKey] = { api, isPlatformAdmin: true, session: { role: "member", isPlatformAdmin: true, accountType: "platform_manager" } };
  let vite, root, client, act;
  try {
    vite = await createTestViteServer({ root: fileURLToPath(new URL("../..", import.meta.url)), configFile: false, plugins: [react(), {
      name: "shops-test-auth-transport", enforce: "pre",
      resolveId(id, importer) { if (id === "../commerceAuth" && importer?.endsWith("/ShopsPage.tsx")) return "\0shops-test-auth"; },
      load(id) { if (id === "\0shops-test-auth") return 'export function useCommerceAuth() { return globalThis[Symbol.for("commerce.shops.owner.test.auth")]; }'; },
    }], ssr: { noExternal: ["@shop/shared"] } });
    const React = await import("react"); ({ act } = React);
    const { createRoot } = await import("react-dom/client");
    const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
    const { ShopsPage } = await vite.ssrLoadModule("/src/pages/ShopsPage.tsx");
    const { ApiClientError } = await vite.ssrLoadModule(fileURLToPath(new URL("../../../../packages/shared/src/api/client.ts", import.meta.url)));
    client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity }, mutations: { gcTime: Infinity } } });
    const container = document.getElementById("root"); root = createRoot(container);
    const until = async (condition, label) => { for (let count = 0; count < 100; count++) { await act(async () => { await new Promise(resolve => setTimeout(resolve, 2)); }); if (condition()) return; } assert.fail(label); };
    const button = (text, scope = container) => [...scope.querySelectorAll("button")].find(node => node.textContent === text);
    const row = id => [...container.querySelectorAll("tbody tr")].find(node => node.textContent.includes(id));
    const change = async (node, value) => act(async () => { Object.getOwnPropertyDescriptor(node.tagName === "SELECT" ? dom.window.HTMLSelectElement.prototype : dom.window.HTMLInputElement.prototype, "value").set.call(node, value); node.dispatchEvent(new dom.window.Event(node.tagName === "SELECT" ? "change" : "input", { bubbles: true })); });
    await act(async () => root.render(React.createElement(QueryClientProvider, { client }, React.createElement(ShopsPage))));
    await until(() => row("apply-one"), "shop owner facts render");
    assert.ok(row("apply-one").textContent.includes("apply-one@example.test"), "Catalog contact email remains visible");
    assert.equal(button("通过开店", row("rejected-one")), undefined, "rejected shops must reapply; not an approve transition");
    assert.equal(button("冻结", row("platform")), undefined, "canonical self shop cannot be moderated");
    await act(async () => button("通过开店", row("apply-one")).click());
    await until(() => rejectModeration && button("通过开店", row("apply-one")).disabled, "pending moderation blocks duplicate actions");
    assert.deepEqual(calls.find(call => call[1].endsWith("/approve")), ["post", "/v1/platform/shops/apply-one/approve", { expected_version: 2 }]);
    await act(async () => rejectModeration(new ApiClientError({ status: 409, message: "shop version is stale" })));
    await until(() => container.querySelector('[role="alert"]')?.textContent.includes("shop version is stale"), "real conflict surfaced");
    assert.ok(row("apply-one"), "failed mutation does not erase known facts");
    await act(async () => button("店铺审计", row("apply-one")).click());
    await until(() => container.querySelector('section[aria-label="店铺审计"]')?.textContent.includes("shop.apply"), "Catalog audit envelope renders");
    assert.deepEqual(calls.find(call => call[1] === "/v1/platform/shops/audit"), ["get", "/v1/platform/shops/audit", { tenant_id: "apply-one", limit: 200 }]);
    await act(async () => button("1.00%", row("active-one")).click());
    const commissionDialog = container.querySelector('[role="dialog"][aria-label="平台抽成"]');
    assert.ok(commissionDialog, "commission editor has an accessible name");
    await change(commissionDialog.querySelector("input"), "2.25");
    await act(async () => button("保存", commissionDialog).click());
    await until(() => button("2.25%", row("active-one")), "confirmed commission re-reads Catalog");
    assert.deepEqual(calls.find(call => call[0] === "put"), ["put", "/v1/platform/shops/active-one", { commission_rate_bps: 225, expected_version: 3 }]);
    await act(async () => button("0.00%", row("platform")).click());
    await change(container.querySelector('[aria-label="平台抽成"] input'), "0.10");
    assert.equal(button("保存", container.querySelector('[aria-label="平台抽成"]')).disabled, true, "self commission must remain zero");
    await act(async () => button("取消", container.querySelector('[aria-label="平台抽成"]')).click());
    await act(async () => button("新建自营商城").click());
    await until(() => container.querySelector('select option[value="operator"]'), "Commerce operator list renders");
    assert.equal(container.querySelector('select option[value="manager"]'), null);
    assert.equal(container.querySelector('select option[value="disabled"]'), null);
    const dialog = container.querySelector('[role="dialog"]');
    const inputs = dialog.querySelectorAll("input");
    await change(inputs[0], "Outlet"); await change(inputs[1], "outlet"); await change(dialog.querySelector("select"), "operator");
    await act(async () => button("创建商城", dialog).click());
    await until(() => rejectRegistration && container.textContent.includes("Outlet · outlet"), "Identity is committed before Catalog registration");
    assert.equal(container.querySelectorAll("tbody tr").length, shops.length, "pending registration does not fabricate a Catalog shop");
    await act(async () => rejectRegistration(new ApiClientError({ status: 503, message: "Catalog self registration unavailable" })));
    await until(() => container.querySelector('[role="alert"]')?.textContent.includes("Catalog self registration unavailable"), "Catalog failure is explicit after successful Identity creation");
    assert.equal(row("new-self"), undefined, "failed registration is not an operating Catalog shop");
    const newSelf = [...container.querySelectorAll('section[aria-label="自营租户经营账号"] li')].find(node => node.textContent.includes("Outlet"));
    await act(async () => button("登记店铺", newSelf).click());
    await until(() => row("new-self") && container.textContent.includes("Catalog 已确认自营店铺开通"), "Catalog retry creates the real operating shop");
    assert.equal(calls.filter(call => call[0] === "post" && call[1] === "/v1/platform/self-operated-stores").length, 1, "retry does not recreate Identity");
    assert.equal(calls.filter(call => call[1] === "/v1/platform/shops/new-self/ensure-self").length, 2);
    await act(async () => button("经营账号", newSelf).click());
    await until(() => button("授权", container.querySelector('[role="dialog"]')), "operator authorization panel");
    await act(async () => button("授权", container.querySelector('[role="dialog"]')).click());
    await until(() => button("移除", container.querySelector('[role="dialog"]')), "successful authorization re-reads Identity");
    await act(async () => button("移除", container.querySelector('[role="dialog"]')).click());
    await until(() => button("授权", container.querySelector('[role="dialog"]')), "revocation re-reads Identity");
    assert.ok(calls.some(call => call[0] === "post" && call[1] === "/v1/platform/tenants/new-self/self-operated-members/operator"));
    assert.ok(calls.some(call => call[0] === "del" && call[1] === "/v1/platform/tenants/new-self/self-operated-members/operator"));
    assert.deepEqual(calls.find(call => call[1] === "/v1/platform/shops"), ["get", "/v1/platform/shops", { status: undefined, keyword: undefined, page: 1, page_size: 50 }]);
    assert.ok(!calls.some(call => call[2] && "limit" in call[2] && call[1] === "/v1/platform/shops"));
    await act(async () => { globalThis[authKey].isPlatformAdmin = false; root.render(React.createElement(QueryClientProvider, { client }, React.createElement(ShopsPage))); });
    const before = calls.length;
    await until(() => container.textContent.includes("仅 Commerce 管理员"), "store owner is denied");
    assert.equal(calls.length, before, "denied screen issues no management requests");
  } finally {
    if (root && act) await act(async () => root.unmount());
    client?.clear(); await vite?.close(); delete globalThis[authKey]; dom.window.close();
    for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key]; }
  }
});
