import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const root = resolve(new URL("../..", import.meta.url).pathname);
const read = (file) => readFileSync(resolve(root, file), "utf8");
const checks = [];
const assert = (condition, message) => {
  if (!condition) throw new Error(`Phase 4D verification failed: ${message}`);
  checks.push(message);
};

const navigation = read("src/navigation.tsx");
const app = read("src/App.tsx");
const layout = read("src/components/Layout.tsx");
const commandPalette = read("src/components/CommandPalette.tsx");
const dashboard = read("src/pages/DashboardPage.tsx");
const config = read("src/config.ts");
const fulfillmentRoutes = app.split('<Route element={<RoleRoute permission="erp.fulfillment" />}>')[1]?.split("</Route>")[0] ?? "";
const inventoryRoutes = app.split('<Route element={<RoleRoute permission="erp.inventory" />}>')[1]?.split("</Route>")[0] ?? "";

for (const domain of ["经营", "商品", "履约", "客户", "增长", "自动化"]) {
  assert(navigation.includes(`section: "${domain}"`), `six-domain section exists: ${domain}`);
}
for (const legacyRoute of ["/suppliers", "/purchase", "/products", "/inventory", "/fulfillment", "/crm", "/support", "/shop-orders", "/after-sale", "/coupons", "/website", "/settlement", "/channels"]) {
  assert(app.includes(`path="${legacyRoute}"`), `legacy route remains registered: ${legacyRoute}`);
  assert(navigation.includes(`"${legacyRoute}"`), `legacy route is in compatibility contract: ${legacyRoute}`);
}
assert(config.includes("VITE_ERP_PHASE4D_WORKSPACE"), "feature flag is explicit");
assert(layout.includes("CommandPalette") && layout.includes("event.metaKey || event.ctrlKey"), "keyboard command palette is wired");
assert(commandPalette.includes("ArrowDown") && commandPalette.includes("ArrowUp") && commandPalette.includes("Enter") && commandPalette.includes("Escape"), "command palette keyboard controls exist");
assert(layout.includes("canAccessErpPermission"), "navigation is permission-filtered");
for (const route of ["/logistics", "/fulfillment-pda", "/carriers", "/fulfillment", "/fulfillment-rules", "/order-operations", "/warehouse-routing"]) {
  assert(fulfillmentRoutes.includes(`path="${route}"`), `fulfillment route uses explicit fulfillment guard: ${route}`);
}
assert(inventoryRoutes.includes('path="/inventory-integrity"'), "inventory integrity uses explicit inventory guard");
assert(dashboard.includes("数据新鲜度") && dashboard.includes("API 请求失败") && dashboard.includes("API 返回空"), "dashboard exposes freshness, failure, and empty states");
assert(!dashboard.includes("?? 0"), "dashboard does not turn unavailable API data into zero");

console.log(`Phase 4D verification passed (${checks.length} checks)`);
