const assert = require("node:assert/strict");
const { test } = require("node:test");
const { readFileSync, existsSync } = require("node:fs");
const { resolve } = require("node:path");
const { buildSync } = require("esbuild");

function load(path) {
  const result = buildSync({ entryPoints: [resolve(__dirname, path)], bundle: true, write: false, format: "cjs", platform: "node" });
  const module = { exports: {} };
  new Function("require", "module", "exports", result.outputFiles[0].text)(require, module, module.exports);
  return module.exports;
}
const read = path => readFileSync(resolve(__dirname, path), "utf8");

test("Commerce manager tabs preserve shop, users, payments and payouts without store authority", () => {
  const { ERP_WORKSPACE_TABS, canAccessWorkspaceTab } = load("navigation.tsx");
  for (const key of ["shops", "users", "payments", "payouts"]) {
    const tab = ERP_WORKSPACE_TABS["/store"].find(item => item.key === key);
    assert.ok(tab, key);
    assert.equal(canAccessWorkspaceTab("/store", tab, "member", true), true, "Commerce admin can manage");
    assert.equal(canAccessWorkspaceTab("/store", tab, "owner", false), false, "store owner cannot manage the marketplace");
    assert.match(read("pages/StorePage.tsx"), new RegExp(`key: "${key}"`));
  }
});

test("shop owner API uses gateway contracts and optimistic versions, never Thor identity", async () => {
  assert.ok(existsSync(resolve(__dirname, "commerceManagementApi.ts")), "Commerce owner API is missing");
  const { commerceManagementApi } = load("commerceManagementApi.ts");
  const calls = [];
  const api = Object.fromEntries(["get", "post", "put", "del"].map(method => [method, async (...args) => { calls.push([method, ...args]); return { shops: [] }; }]));
  const owner = commerceManagementApi(api);
  await owner.listShops({ status: "apply", page: 2, page_size: 200, keyword: "needle" });
  await owner.moderateShop({ tenant_id: "tenant-one", version: 3 }, "approve");
  await owner.updateShop({ tenant_id: "tenant-one", version: 3 }, { commission_rate_bps: 200 });
  await owner.users();
  await owner.setCommerceAdmin("user-one", true);
  await owner.selfStores();
  await owner.createSelfStore({ name: "Outlet", slug: "outlet", operator_user_id: "user-one" });
  assert.equal(typeof owner.ensureSelfShop, "function", "Catalog self-store registration is missing");
  await owner.ensureSelfShop("tenant-one");
  await owner.setSelfOperator("tenant-one", "user-one", true);
  await owner.setSelfOperator("tenant-one", "user-one", false);
  await owner.shopAudit("tenant-one");
  assert.equal(typeof owner.identityAudit, "function", "Commerce Identity audit API is missing");
  await owner.identityAudit();
  assert.deepEqual(calls, [
    ["get", "/v1/platform/shops", { status: "apply", page: 2, page_size: 200, keyword: "needle" }],
    ["post", "/v1/platform/shops/tenant-one/approve", { expected_version: 3 }],
    ["put", "/v1/platform/shops/tenant-one", { commission_rate_bps: 200, expected_version: 3 }],
    ["get", "/v1/platform/users", { limit: 500 }],
    ["put", "/v1/platform/users/user-one/commerce-admin", { grant: true }],
    ["get", "/v1/platform/self-operated-stores", { limit: 500 }],
    ["post", "/v1/platform/self-operated-stores", { name: "Outlet", slug: "outlet", operator_user_id: "user-one" }],
    ["post", "/v1/platform/shops/tenant-one/ensure-self", {}],
    ["post", "/v1/platform/tenants/tenant-one/self-operated-members/user-one", { role: "owner" }],
    ["del", "/v1/platform/tenants/tenant-one/self-operated-members/user-one"],
    ["get", "/v1/platform/shops/audit", { tenant_id: "tenant-one", limit: 200 }],
    ["get", "/v1/platform/identity-audit", { limit: 200 }],
  ]);
});

test("Commerce store-management UI uses Commerce human auth and owner fields", () => {
  assert.ok(existsSync(resolve(__dirname, "pages/ShopsPage.tsx")), "Commerce shop management is missing");
  const shops = read("pages/ShopsPage.tsx");
  assert.match(shops, /useCommerceAuth/);
  assert.match(shops, /is_commerce_admin/);
  assert.doesNotMatch(shops, /is_platform_admin|@thor|platformOverview/);
  assert.match(shops, /page_size/);
  assert.match(shops, /keyword:/);
  assert.match(shops, /data\?\.total/);
  assert.match(shops, /selfStores/);
  assert.match(shops, /shopAudit/);
  assert.match(shops, /ensureSelfShop/);
  assert.doesNotMatch(shops, /Catalog 尚不支持新自营店登记/);
  for (const page of ["PayoutsPage", "PaymentChannelsPage", "CommerceUsersPage"]) {
    const source = read(`pages/${page}.tsx`);
    assert.match(source, /useCommerceAuth/);
    assert.doesNotMatch(source, /@thor|is_platform_admin/);
  }
  assert.doesNotMatch(read("pages/PayoutsPage.tsx"), /Number\(v\) \|\| 0/);
  assert.match(read("pages/PayoutsPage.tsx"), /settlement\.isError/);
  assert.match(read("pages/PaymentChannelsPage.tsx"), /q\.isSuccess && !boxOk/);
  const auth = read("commerceAuth.tsx");
  assert.match(auth, /claims\?\.commerce_admin === true/);
  assert.match(auth, /\/v1\/auth\/erp-session/);
  assert.doesNotMatch(auth, /claims\?\.padm|thor\.session|VITE_THOR/);
  assert.doesNotMatch(read("../../../packages/shared/src/auth/AuthProvider.tsx"), /claims\?\.padm/);
});

test("editor guard rejects Commerce managers and preserves dedicated self-store access", () => {
  assert.ok(existsSync(resolve(__dirname, "storefront/permissions.ts")), "live store editor guard is missing");
  const { canEditOwnStorefront } = load("storefront/permissions.ts");
  const dedicated = { accountType: "self_operated", storeAccess: true, role: "owner", isPlatformAdmin: false };
  assert.equal(canEditOwnStorefront(dedicated), true);
  assert.equal(canEditOwnStorefront({ ...dedicated, role: "admin" }), true);
  assert.equal(canEditOwnStorefront({ ...dedicated, storeAccess: false }), false);
  assert.equal(canEditOwnStorefront({ ...dedicated, accountType: "platform_manager", isPlatformAdmin: true }), false);
  assert.equal(canEditOwnStorefront({ ...dedicated, role: "member" }), false);
  assert.match(read("storefront/permissions.ts"), /merchant/);
  for (const path of ["App.tsx", "pages/StorePage.tsx", "pages/StorefrontEditorPage.tsx", "components/OpeningPolicySetup.tsx"]) assert.match(read(path), /canEditOwnStorefront/, path);
});
