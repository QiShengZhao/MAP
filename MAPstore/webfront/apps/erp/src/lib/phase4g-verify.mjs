import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const root = resolve(new URL("../..", import.meta.url).pathname);
const read = (file) => readFileSync(resolve(root, file), "utf8");
let count = 0;
const assert = (condition, message) => {
  if (!condition) throw new Error(`Phase 4G verification failed: ${message}`);
  count += 1;
};

const page = read("src/pages/FulfillmentPdaPage.tsx");
const app = read("src/App.tsx");
const legacyPage = read("src/pages/FulfillmentPage.tsx");
const api = read("src/api.ts");
const plan = read("../../../../docs/phase4/batch4G-erp-pda.md");
const fulfillmentRoutes = app.split('<Route element={<RoleRoute permission="erp.fulfillment" />}>')[1]?.split("</Route>")[0] ?? "";

assert(app.includes('path="/fulfillment-pda"') && app.includes("FulfillmentPdaPage"), "PDA route is registered");
assert(app.includes('path="/fulfillment"') && legacyPage.includes('to="/fulfillment-pda"'), "legacy fulfillment route remains discoverable");
assert(fulfillmentRoutes.includes('path="/fulfillment-pda"') && fulfillmentRoutes.includes('path="/fulfillment"'), "PDA and legacy fulfillment share explicit fulfillment guard");
for (const endpoint of ["fulfillmentOrders", "carriers", "batches", "createBatch", "batchDetail", "shipBatch"]) {
  assert(page.includes(`erpApi(api).${endpoint}`), `PDA uses existing authority: ${endpoint}`);
  assert(api.includes(`${endpoint}:`), `API contract exists: ${endpoint}`);
}
for (const term of ["扫码", "onKeyDown", "Enter", "aria-live", "navigator.onLine", "离线", "min-h-\[48px\]", "防重复", "确认装箱"]) {
  assert(page.includes(term), `PDA safety/accessibility contract exists: ${term}`);
}
assert(page.includes("tracking_no") && page.includes("!tracking"), "ship action requires real tracking numbers");
assert(page.includes("disabled={offline") || page.includes("disabled={isOffline"), "offline disables writes");
assert(page.includes("resumableBatches") && page.includes("setBatchId(batch.id)"), "unfinished batches can resume after refresh");
assert(page.includes('result.status === "processing"') && page.includes("detailQuery.refetch()"), "processing keeps batch context for polling");
assert(!page.includes("mock") && !page.includes("假数据"), "PDA does not contain mock data");
assert(plan.includes("无扫码专用后端端点") && plan.includes("不展示 SKU 扫码动作"), "scan boundary is documented");

console.log(`Phase 4G verification passed (${count} checks)`);
