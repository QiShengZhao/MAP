import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const root = resolve(new URL("../..", import.meta.url).pathname);
const read = (file) => readFileSync(resolve(root, file), "utf8");
let count = 0;
const assert = (condition, message) => {
  if (!condition) throw new Error(`Phase 4E verification failed: ${message}`);
  count += 1;
};

const app = read("src/App.tsx");
const nav = read("src/navigation.tsx");
const page = read("src/pages/ExceptionCenterPage.tsx");

assert(app.includes('path="/exceptions"'), "Exception Center route is registered");
assert(nav.includes('route: "/exceptions"') && nav.includes('permission: "erp.read"'), "Exception Center has an explicit permission entry");
for (const endpoint of ["/v1/erp/ops/health", "/v1/erp/events"]) {
  assert(page.includes(endpoint), `commerce evidence source is used: ${endpoint}`);
}
for (const term of ["事实快照", "secret_ref", "只读", "fail closed", "不伪造重试或处理成功"]) {
  assert(page.includes(term), `read-only boundary is visible: ${term}`);
}
assert(page.includes("HIDDEN_ERROR") && page.includes('key === "error" || key === "last_error"'), "provider errors are hidden before rendering");
assert(!page.includes("useMutation") && !page.includes("api.post") && !page.includes("api.patch") && !page.includes("api.del"), "Exception Center has no write action");
assert(!page.includes("agentRuns") && !page.includes("Agent 提案") && !page.includes("/v1/erp/agent"), "Exception Center is independent from the automation application");

console.log(`Phase 4E verification passed (${count} checks)`);
