import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const root = resolve(import.meta.dirname, "..");
const api = readFileSync(resolve(root, "api.ts"), "utf8");
const page = readFileSync(resolve(root, "pages/StatsPage.tsx"), "utf8");

if (!api.includes('merchantFunnel: (days = 7, market = "")') ||
    !api.includes('/v1/erp/analytics/merchant-funnel') ||
    !api.includes('...(market ? { market } : {})')) {
  throw new Error("ERP merchant funnel client is missing");
}
for (const text of ["商家经营漏斗", "当前不可归因", "GMV（支付确认）", "退款（支付确认）", "unknown"]) {
  if (!page.includes(text)) throw new Error(`merchant funnel UI is missing: ${text}`);
}
console.log("merchant-funnel contract passed");
