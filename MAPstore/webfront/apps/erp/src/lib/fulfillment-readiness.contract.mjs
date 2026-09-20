import assert from "node:assert/strict";
import fs from "node:fs";

const page = fs.readFileSync(new URL("../pages/FulfillmentPage.tsx", import.meta.url), "utf8");

assert.match(page, /yunReadinessError/, "fulfillment must render provider readiness failures instead of treating them as an empty order state");
assert.match(page, /data-testid=\"fulfillment-provider-readiness-error\"/, "provider readiness failure needs a stable acceptance locator");
assert.match(page, /role=\"alert\"/, "provider readiness failure must be announced accessibly");
assert.match(page, /重试状态检查/, "provider readiness failure must expose an actionable retry");
assert.match(page, /\/logistics\?tab=carriers/, "provider readiness failure must link to the existing carrier configuration route");
assert.match(page, /下方只有在订单接口真实返回空列表时才会显示空订单状态/, "provider failure must be explicitly distinguished from a real empty order response");
assert.match(page, /error=\{oError \?/, "fulfillment orders must render their own API error instead of falling through to an empty table");
assert.match(page, /onRetry=\{\(\) => void refetchOrders\(\)\}/, "fulfillment order errors must expose the table retry action");
assert.match(page, /empty=\"暂无待发货订单\"/, "the real empty-order state must remain available");

console.log("ERP fulfillment provider readiness, retry, configuration route, and real empty-order distinction contract passed");
