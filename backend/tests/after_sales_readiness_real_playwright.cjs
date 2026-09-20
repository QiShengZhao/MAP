/* Real desktop ERP after-sales readiness acceptance; no route interception. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || "playwright");

const base = process.env.AFTER_SALES_READINESS_ERP || "http://127.0.0.1:5317";
const evidencePath = process.env.AFTER_SALES_READINESS_EVIDENCE || "/private/tmp/map-after-sales-readiness-real/evidence.json";
const password = "Str0ng!Passw0rd";
const evidence = { merchants: [], assertions: [], responses: [] };
fs.mkdirSync(path.dirname(evidencePath), { recursive: true });
function check(condition, message) {
  assert.ok(condition, message);
  evidence.assertions.push(message);
}
function sameStatusCounts(actual, expected) {
  const normalize = value => Object.entries(value).sort(([a], [b]) => a.localeCompare(b));
  return JSON.stringify(normalize(actual)) === JSON.stringify(normalize(expected));
}

async function runMerchant(browser, email, expected) {
  const context = await browser.newContext();
  const page = await context.newPage();
  const errors = [];
  page.on("response", response => {
    if (response.url().includes("/v1/erp/")) evidence.responses.push({
      merchant: email, method: response.request().method(),
      status: response.status(), url: response.url(),
    });
  });
  page.on("pageerror", error => errors.push(error.message));
  page.on("console", message => {
    if (message.type() === "error" && !message.text().includes("404")) errors.push(message.text());
  });
  await page.goto(`${base}/login`, { waitUntil: "domcontentloaded" });
  await page.locator("input").nth(0).fill(email);
  await page.locator("input").nth(1).fill(password);
  await page.getByRole("button", { name: "登录", exact: true }).last().click();
  await page.waitForURL(url => !url.pathname.endsWith("/login"), { timeout: 15000 });
  const readinessResponse = page.waitForResponse(response =>
    response.url().includes("/v1/erp/opening-readiness") && response.status() === 200);
  await page.goto(`${base}/store?tab=profile`, { waitUntil: "domcontentloaded" });
  const body = await (await readinessResponse).json();
  const row = body.items.find(item => item.key === "after_sales_tasks");
  check(Boolean(row), `${email} exposes real after-sales task readiness item`);
  check(row.source === "Order after-sales-summary RPC", `${email} uses the Order-owned after-sales RPC`);
  check(row.href === "/orders?tab=after-sale", `${email} points to the existing desktop after-sales entry`);
  check(row.status === expected.status, `${email} reports ${expected.status} from real application facts`);
  check(row.evidence.pending_total === expected.pending_total, `${email} reports exact pending application count`);
  check(row.evidence.refund_requests.total === expected.refund_total, `${email} reports exact refund application total`);
  check(row.evidence.return_requests.total === expected.return_total, `${email} reports exact return application total`);
  check(sameStatusCounts(row.evidence.refund_requests.by_status, expected.refund_statuses), `${email} keeps refund status counts separate`);
  check(sameStatusCounts(row.evidence.return_requests.by_status, expected.return_statuses), `${email} keeps return status counts separate`);
  const refundLink = cardLink(page, "处理退款待办");
  const returnLink = cardLink(page, "查看退货待办");
  if (expected.pending_total > 0) {
    check(await refundLink.count() === 1, `${email} exposes a real refund deep link only when pending exists`);
    check(await returnLink.count() === 1, `${email} exposes a real return deep link only when pending exists`);
    check(new URL(await refundLink.getAttribute("href"), base).searchParams.get("status") === "pending", `${email} refund link preserves pending status`);
    check(new URL(await refundLink.getAttribute("href"), base).searchParams.get("kind") === "refund", `${email} refund link preserves refund context`);
    check(new URL(await returnLink.getAttribute("href"), base).searchParams.get("status") === "requested", `${email} return link preserves requested status`);
    check(new URL(await returnLink.getAttribute("href"), base).searchParams.get("kind") === "return", `${email} return link preserves return context`);
    check(!new URL(await refundLink.getAttribute("href"), base).searchParams.has("tenant_id"), `${email} deep links keep tenant context in the authenticated session, not the URL`);
    await refundLink.click();
    await page.waitForURL(url => url.pathname === "/orders" && url.searchParams.get("tab") === "after-sale" && url.searchParams.get("kind") === "refund" && url.searchParams.get("status") === "pending");
    await page.getByRole("heading", { name: "售后审批" }).waitFor();
    check(await page.getByRole("heading", { name: "售后审批" }).count() > 0, `${email} refund deep link opens the existing ERP after-sales page`);
    await page.goto(`${base}/store?tab=profile`, { waitUntil: "domcontentloaded" });
    const returnListResponse = page.waitForResponse(response => response.url().includes("/v1/erp/shop/return-requests") && response.request().method() === "GET" && response.status() === 200);
    await returnLink.click();
    await page.waitForURL(url => url.pathname === "/orders" && url.searchParams.get("tab") === "after-sale" && url.searchParams.get("kind") === "return" && url.searchParams.get("status") === "requested");
    await page.getByRole("heading", { name: "售后审批 · 退货待办" }).waitFor();
    check(await page.getByRole("heading", { name: "售后审批 · 退货待办" }).count() === 1, `${email} return deep link opens the existing ERP after-sales context`);
    const returnList = await (await returnListResponse).json();
    check(returnList.total === 1 && returnList.returns[0].status === "requested", `${email} return page renders the real requested application list`);
    await page.getByText("RMA-after-sales-a-0", { exact: true }).waitFor();
    check(await page.getByText("RMA-after-sales-a-0", { exact: true }).count() === 1, `${email} return page renders the real RMA identifier`);
    page.once("dialog", dialog => dialog.accept());
    const approveResponse = page.waitForResponse(response => response.url().includes("/v1/erp/shop/return-requests/") && response.url().endsWith("/approve") && response.request().method() === "POST" && response.status() === 200);
    await page.getByRole("button", { name: "通过", exact: true }).click();
    const approvedReturn = await (await approveResponse).json();
    check(approvedReturn.status === "approved" && approvedReturn.audit.actor_id, `${email} real ERP approval records an audit actor and approved state`);
    await page.getByText("暂无退货申请").waitFor();
    check(await page.getByText("暂无退货申请").count() === 1, `${email} approved return leaves the requested list empty after refresh`);
    await page.goto(`${base}/store?tab=profile`, { waitUntil: "domcontentloaded" });
  } else {
    check(await refundLink.count() === 0 && await returnLink.count() === 0, `${email} renders no zero-count after-sales action links`);
  }
  const card = page.locator("li").filter({ hasText: "售后待办" }).first();
  await card.getByText("来源事实", { exact: true }).click();
  check((await card.innerText()).includes(String(expected.pending_total)), `${email} renders the real task count in the ERP desktop entry`);
  check(errors.length === 0, `${email} has no browser runtime errors: ${JSON.stringify(errors)}`);
  evidence.merchants.push({ email, tenant_id: body.tenant_id, after_sales_tasks: row });
  await page.screenshot({ path: evidencePath.replace(/\.json$/, `-${email.split("@")[0]}.png`), fullPage: true });
  await context.close();
}

function cardLink(page, label) {
  return page.locator("li").filter({ hasText: "售后待办" }).first().getByRole("link", { name: new RegExp(label) });
}

(async () => {
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  try {
    await runMerchant(browser, "after-sales-a@example.com", {
      status: "pending", pending_total: 2, refund_total: 3, return_total: 3,
      refund_statuses: { pending: 1, approved: 1, rejected: 1 },
      return_statuses: { requested: 1, approved: 1, rejected: 1 },
    });
    await runMerchant(browser, "after-sales-b@example.com", {
      status: "ready", pending_total: 0, refund_total: 1, return_total: 1,
      refund_statuses: { rejected: 1 }, return_statuses: { approved: 1 },
    });
    check(evidence.merchants[0].tenant_id !== evidence.merchants[1].tenant_id,
      "two merchants receive distinct readiness tenant identities");
    const failures = evidence.responses.filter(response => response.status >= 400);
    assert.deepEqual(failures, [], `unexpected ERP responses: ${JSON.stringify(failures)}`);
    console.log(JSON.stringify({ ok: true, ...evidence }, null, 2));
  } finally {
    fs.writeFileSync(evidencePath, JSON.stringify(evidence, null, 2));
    await browser.close();
  }
})().catch(error => { console.error(error.stack || error); process.exitCode = 1; });
