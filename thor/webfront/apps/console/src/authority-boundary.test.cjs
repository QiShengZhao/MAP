const assert = require("node:assert/strict");
const { test } = require("node:test");
const { readFileSync, existsSync } = require("node:fs");
const { resolve } = require("node:path");
const { build, buildSync } = require("esbuild");

const root = __dirname;
const read = path => readFileSync(resolve(root, path), "utf8");
function load(path) {
  const result = buildSync({ entryPoints: [resolve(root, path)], bundle: true, write: false, format: "cjs", platform: "node", external: ["react", "react-dom", "react-router-dom", "@tanstack/react-query"] });
  const module = { exports: {} };
  new Function("require", "module", "exports", result.outputFiles[0].text)(require, module, module.exports);
  return module.exports;
}

test("Thor navigation and route tree expose only Thor administration", () => {
  const { CONSOLE_NAVIGATION } = load("navigation.tsx");
  assert.ok(CONSOLE_NAVIGATION.some(item => item.route === "/billing"));
  assert.ok(CONSOLE_NAVIGATION.every(item => item.group !== "commerce"));
  assert.doesNotMatch(read("App.tsx"), /ShopsPage|MarketplaceScreen|PayoutsPage|PaymentChannelsPage|CommerceRedirect|path="\/commerce/);
  for (const path of ["ShopsPage", "MarketplaceScreen", "PayoutsPage", "PaymentChannelsPage", "CommerceRedirect"]) {
    assert.equal(existsSync(resolve(root, `pages/${path}.tsx`)), false, `${path} must leave the Thor runtime source`);
  }
});

test("Thor admin API cannot issue retired Commerce management requests", async () => {
  assert.doesNotMatch(read("../../../packages/shared/src/index.ts"), /platformCommerce/);
  const { adminApi } = load("../../../packages/shared/src/api/endpoints.ts");
  const calls = [];
  const api = { get: async (...args) => { calls.push(args); return {}; } };
  const admin = adminApi(api);
  for (const method of ["listAdminShops", "approveShop", "listPayouts", "listPaymentChannels", "platformProducts", "platformOrders"]) assert.equal(admin[method], undefined, method);
  await admin.platformOverview();
  assert.deepEqual(calls, [["/v1/platform/overview"]]);
});

test("Thor overview, health, audit and token UI follow owner response contracts", () => {
  const dashboard = read("pages/DashboardPage.tsx");
  assert.doesNotMatch(dashboard, /\.shop|gmv_cents|orders_today|by_tenant|全商城/);
  assert.match(dashboard, /disabled_users/);
  assert.match(dashboard, /total_tokens/);
  const ops = read("pages/OpsPage.tsx");
  assert.doesNotMatch(ops, /commerce-health|data-health|Catalog|CommerceHealth/);
  assert.match(ops, /\/v1\/platform\/observability\/pipelines/);
  assert.match(ops, /disabled/);
  const audit = read("pages/AuditPage.tsx");
  assert.doesNotMatch(audit, /\/v1\/platform\/audit|before_json|actor_kind/);
  assert.match(audit, /\/v1\/platform\/runs/);
  assert.match(audit, /\/v1\/platform\/incidents/);
  const billing = read("pages/BillingPage.tsx");
  assert.match(billing, /tenants_total_tokens_used/);
  assert.doesNotMatch(billing, /platform_tokens_used|merchants_total_tokens_used|"merchant"|平台 \/ 商户|平台\/商户/);
  assert.match(billing, /tokenUsage\.isError/);
});

test("rendered Thor pages show owner facts and explicit errors, not Commerce zeros", async () => {
  const React = require("react");
  const { renderToStaticMarkup } = require("react-dom/server");
  const { QueryClient, QueryClientProvider } = require("@tanstack/react-query");
  const key = Symbol.for("thor.owner.render.test.auth");
  globalThis[key] = { api: {}, admin: {}, user: {} };
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, gcTime: Infinity, retry: false } } });
  const components = {};
  try {
    for (const page of ["DashboardPage", "OpsPage", "AuditPage", "BillingPage"]) {
      const result = await build({ entryPoints: [resolve(root, `pages/${page}.tsx`)], bundle: true, write: false, format: "cjs", platform: "node", jsx: "automatic", define: { "import.meta": JSON.stringify({ env: {} }) }, external: ["react", "react-dom", "react/jsx-runtime", "react-router-dom", "@tanstack/react-query"], plugins: [{
        name: "thor-render-test-auth",
        setup(builder) {
          builder.onResolve({ filter: /^@thor\/shared$/ }, () => ({ path: "auth-fixture", namespace: "test-auth" }));
          builder.onLoad({ filter: /.*/, namespace: "test-auth" }, () => ({ contents: `export { Button, Card, Spinner, ApiClientError } from ${JSON.stringify(resolve(root, "../../../packages/shared/src/index.ts"))}; export function useAuth() { return globalThis[Symbol.for("thor.owner.render.test.auth")]; }`, loader: "ts", resolveDir: root }));
        },
      }] });
      const module = { exports: {} }; new Function("require", "module", "exports", result.outputFiles[0].text)(require, module, module.exports);
      components[page] = module.exports[page];
    }
    const render = page => renderToStaticMarkup(React.createElement(QueryClientProvider, { client }, React.createElement(components[page])));
    client.setQueryData(["platform-overview"], { tenants: 19, users: 23, disabled_users: 2, paused_tenants: 1, active_runs: 7, total_runs: 83, total_tokens: 4567 });
    const dashboard = render("DashboardPage");
    assert.match(dashboard, />4567</); assert.match(dashboard, /禁用用户/); assert.doesNotMatch(dashboard, /GMV|商家经营|今日订单/);
    client.setQueryData(["ops", "server"], { cpu_count: 4, hostname: "thor-fixture", cpu_percent: null, memory: null, disk: null, load_avg: null, uptime_seconds: null });
    client.setQueryData(["ops", "pipelines"], { healthy: 0, unhealthy: 1, disabled: 1, pipelines: [{ name: "disabled-pipe", disabled: true, stale: false, ok: true, age_seconds: null, last_beat_at: null }, { name: "stale-pipe", disabled: false, stale: true, ok: false, age_seconds: 180, last_beat_at: 1700000000 }] });
    const ops = render("OpsPage"); assert.match(ops, /已关闭/); assert.match(ops, /失联/); assert.match(ops, /待采样/); assert.doesNotMatch(ops, /Catalog|商城服务/);
    client.setQueryData(["platform-runs", ""], [{ id: "run-fixture", tenant_id: "thor-tenant", status: "succeeded", usage: { tokens: 17 }, error: null, created_at: "2026-09-28T00:00:00Z" }]);
    client.setQueryData(["platform-incidents", ""], [{ id: "incident-fixture", tenant_id: "thor-tenant", rule_name: "budget-fixture", severity: "warning", action: "pause", action_executed: false, created_at: "2026-09-28T00:00:00Z" }]);
    const audit = render("AuditPage"); assert.match(audit, /run-fixture/); assert.match(audit, /budget-fixture/); assert.match(audit, /未执行/);
    client.setQueryData(["billing"], { plan: "fixture-plan", status: "active", seats_used: 2, seats_purchased: 3, interval: "month" });
    client.setQueryData(["platform-token-usage"], { api_base: "https://model.example.test", tenants_total_tokens_used: 4356, rows: [{ type: "tenant", tenant_id: "thor-tenant", name: "Thor Fixture", api_key: "", tokens_used: 4356, monthly_token_quota: 10000 }] });
    const billing = render("BillingPage"); assert.match(billing, /4356/); assert.match(billing, /Thor Fixture/); assert.doesNotMatch(billing, /商户/);
    const query = client.getQueryCache().find({ queryKey: ["platform-token-usage"] });
    query.setState({ status: "error", error: new Error("test failure"), fetchStatus: "idle" });
    const failure = render("BillingPage"); assert.match(failure, /role="alert"/); assert.match(failure, /租户 Token 用量加载失败/); assert.doesNotMatch(failure, /暂无 token 数据/);
  } finally { client.clear(); delete globalThis[key]; }
});
