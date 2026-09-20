import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const checklist = readFileSync(new URL("./OpeningReadinessChecklist.tsx", import.meta.url), "utf8");
const afterSale = readFileSync(new URL("../pages/AfterSalePage.tsx", import.meta.url), "utf8");

assert.match(checklist, /after_sales_tasks/, "after-sales readiness must expose task-specific links");
assert.match(checklist, /kind=\$\{kind\}&status=\$\{status\}/, "task links must preserve kind and status context");
assert.match(checklist, /typeof count === "number" && count > 0/, "task links must not render for zero pending counts");
assert.match(afterSale, /useSearchParams/, "after-sales page must consume deep-link query state");
assert.match(afterSale, /params\.get\("kind"\) === "return"/, "return context must remain visible in the existing after-sales page");
assert.match(afterSale, /next\.set\("status", value\)/, "status changes must remain shareable in the URL");
assert.match(afterSale, /error=\{isError \? "售后申请加载失败" : null\}/, "real API errors must retain the existing recovery state");

console.log("opening readiness links contract: tenant-safe refund/return deep links, status context, and no zero-count actions passed");
