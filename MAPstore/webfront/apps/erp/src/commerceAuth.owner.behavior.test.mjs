import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";
import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { createTestViteServer } from "../../../test/vite-test-server.mjs";

test("Commerce human login verifies live Identity on its own origin and never trusts Thor padm", async () => {
  const dom = new JSDOM("<!doctype html><html><body><div id='root'></div></body></html>", { url: "https://commerce.example.test/erp/" });
  const globals = { window: dom.window, document: dom.window.document, navigator: dom.window.navigator, localStorage: dom.window.localStorage, HTMLElement: dom.window.HTMLElement, Node: dom.window.Node, IS_REACT_ACT_ENVIRONMENT: true };
  const saved = new Map(Object.keys(globals).concat("fetch").map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  for (const [key, value] of Object.entries(globals)) Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  const thorStorage = JSON.stringify({ accessToken: "thor-human-sentinel", isPlatformAdmin: true });
  localStorage.setItem("map.console.session", thorStorage);
  const jwt = claims => `test.${Buffer.from(JSON.stringify(claims)).toString("base64url")}.fixture`;
  const managerToken = jwt({ sub: "commerce-manager", tid: "commerce-tenant", role: "member", commerce_admin: true });
  const operatorToken = jwt({ sub: "commerce-operator", tid: "commerce-self", role: "owner", commerce_admin: false, padm: true });
  const response = body => new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
  const calls = [];
  let resolveIdentity, activeToken = managerToken;
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url: String(url), options });
    assert.equal(new URL(url).origin, "https://commerce.example.test");
    assert.notEqual(options.headers?.Authorization, "Bearer thor-human-sentinel");
    const path = new URL(url).pathname;
    if (path === "/v1/auth/login") return response({ access_token: activeToken, refresh_token: "commerce-refresh", tenants: [] });
    if (path === "/v1/auth/erp-session") return new Promise(resolve => { resolveIdentity = body => resolve(response(body)); });
    if (path === "/v1/auth/logout") return response({ ok: true });
    assert.fail(`unexpected auth request ${path}`);
  };
  let vite, root, client, act;
  try {
    vite = await createTestViteServer({ root: fileURLToPath(new URL("..", import.meta.url)), configFile: false, plugins: [react()], ssr: { noExternal: ["@shop/shared"] } });
    const React = await import("react"); ({ act } = React);
    const { createRoot } = await import("react-dom/client");
    const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
    const { CommerceAuthProvider, useCommerceAuth } = await vite.ssrLoadModule("/src/commerceAuth.tsx");
    const { canEditOwnStorefront } = await vite.ssrLoadModule("/src/storefront/permissions.ts");
    function Probe() {
      const auth = useCommerceAuth();
      return React.createElement("div", { "data-testid": "probe" },
        React.createElement("p", null, JSON.stringify({ admin: auth.isPlatformAdmin, type: auth.session?.accountType, storeAccess: auth.session?.storeAccess, editor: canEditOwnStorefront(auth.session) })),
        React.createElement("button", { onClick: () => auth.login("commerce@example.test", "fixture-only") }, "login"),
        React.createElement("button", { onClick: () => auth.logout() }, "logout"));
    }
    client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity }, mutations: { gcTime: Infinity } } });
    const container = document.getElementById("root"); root = createRoot(container);
    const button = label => [...container.querySelectorAll("button")].find(node => node.textContent === label);
    const until = async (condition, label) => { for (let count = 0; count < 100; count++) { await act(async () => { await new Promise(resolve => setTimeout(resolve, 2)); }); if (condition()) return; } assert.fail(label); };
    await act(async () => root.render(React.createElement(QueryClientProvider, { client }, React.createElement(CommerceAuthProvider, { storageKey: "commerce.owner.test", baseUrl: "https://commerce.example.test" }, React.createElement(Probe)))));
    assert.equal(calls.length, 0, "fresh Commerce session does not reuse another origin's Thor login");
    await act(async () => button("login").click());
    await until(() => resolveIdentity, "live manager Identity verification requested");
    assert.equal(container.querySelector('[data-testid="probe"]'), null, "cached claims cannot unlock pages before live verification");
    assert.match(container.textContent, /正在核验/);
    await act(async () => resolveIdentity({ access_token: managerToken, refresh_token: "commerce-refresh", tenants: [], account_type: "platform_manager", store_access: false }));
    await until(() => button("logout"), "live verified manager renders");
    assert.match(container.textContent, /"admin":true/);
    assert.match(container.textContent, /"editor":false/);
    assert.equal(calls[0].options.headers.Authorization, undefined, "anonymous Commerce login");
    assert.equal(calls[1].options.headers.Authorization, `Bearer ${managerToken}`);
    await act(async () => button("logout").click());
    await until(() => !localStorage.getItem("commerce.owner.test"), "Commerce local logout clears only Commerce storage");
    activeToken = operatorToken; resolveIdentity = null;
    await act(async () => button("login").click());
    await until(() => resolveIdentity, "live self-store verification requested");
    await act(async () => resolveIdentity({ access_token: operatorToken, refresh_token: "commerce-refresh", tenants: [], account_type: "self_operated", store_access: true }));
    await until(() => container.textContent.includes('"type":"self_operated"'), "dedicated self-store fact renders");
    assert.match(container.textContent, /"admin":false/);
    assert.match(container.textContent, /"storeAccess":true/);
    assert.match(container.textContent, /"editor":true/);
    assert.equal(localStorage.getItem("map.console.session"), thorStorage);
    assert.ok(calls.every(call => new URL(call.url).pathname.startsWith("/v1/auth/")));
  } finally {
    if (root && act) await act(async () => root.unmount());
    client?.clear(); await vite?.close(); dom.window.close();
    for (const [key, descriptor] of saved) { if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key]; }
  }
});
