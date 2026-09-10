import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const appRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const read = (relative) => fs.readFileSync(path.join(appRoot, relative), "utf8");

const app = read("src/App.tsx");
const main = read("src/main.tsx");
const navigation = read("src/navigation.tsx");
const dashboard = read("src/pages/DashboardPage.tsx");
const exceptions = read("src/pages/ExceptionCenterPage.tsx");
const login = read("src/pages/LoginPage.tsx");

assert(!app.includes('pages/AgentPage') && !app.includes('pages/agent/'), "commerce router must not import automation workspace pages");
assert(!app.includes('path="/agent'), "commerce router must not register /agent or workflow routes");
assert(main.includes("CommerceAuthProvider") && !main.includes("<AuthProvider"), "commerce entry point must use its own minimal auth surface");
assert(!navigation.includes('route: "/agent') && !navigation.includes('permission: "erp.agent"'), "commerce navigation must not expose the automation workspace");
assert(!navigation.includes("agentRuns") && !navigation.includes("agentWorkflows"), "commerce navigation must only declare commerce API methods");
assert(dashboard.includes('to: "/exceptions"') && !dashboard.includes('to: "/agent'), "dashboard exceptions must stay in the commerce exception center");
assert(exceptions.includes("/v1/erp/ops/health") && exceptions.includes("/v1/erp/events"), "exception center must use commerce health and outbox evidence");
for (const forbidden of ["agentRuns", "agentRun(", "ActionProposal", "Agent 提案", "/v1/erp/agent"]) {
  assert(!exceptions.includes(forbidden), `exception center must not depend on automation detail: ${forbidden}`);
}
for (const page of ["StatsPage.tsx", "ApacSetupPage.tsx", "ChannelsPage.tsx", "PurchasePage.tsx", "ListingPage.tsx"]) {
  const source = read(`src/pages/${page}`);
  assert(!/\bAgent\b|AI|自动降级/.test(source), `${page} must describe optional enhancements without requiring Agent`);
}
assert(!read("src/pages/ChannelsPage.tsx").includes("runDistribution"), "core channel page must not launch an automation-only approval flow");
assert(login.includes("MAP · 电商工作台"), "login screen must use the commerce workspace name");

const assetsDir = path.resolve(appRoot, "../../../static/erp/assets");
const bundles = fs.readdirSync(assetsDir)
  .filter((name) => name.endsWith(".js"))
  .map((name) => fs.readFileSync(path.join(assetsDir, name), "utf8"))
  .join("\n");
for (const endpoint of ["/v1/erp/agent", "/v1/platform/agent", "/v1/agents", "/v1/workflows", "/v1/workflow-runs"]) {
  assert(!bundles.includes(endpoint), `production commerce bundle must not contain Agent API endpoint: ${endpoint}`);
}
assert(!bundles.includes("自动化任务"), "production commerce bundle must not contain the automation workspace entry");

console.log("ERP ecommerce/automation boundary contract verified");
