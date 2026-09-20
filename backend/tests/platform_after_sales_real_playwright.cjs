/* Real desktop ERP platform after-sales acceptance; no route interception or mocks. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || "playwright");

const base = process.env.PLATFORM_AFTER_SALES_ERP || "http://127.0.0.1:5317";
const password = "Str0ng!Passw0rd";
const platformEmail = "platform-after-sales@example.com";
const merchants = ["after-sales-a@example.com", "after-sales-b@example.com"];
const evidencePath = process.env.PLATFORM_AFTER_SALES_EVIDENCE || "/private/tmp/map-platform-after-sales-real/evidence.json";
const evidence = { assertions: [], responses: [], platform: {}, denied: [] };
fs.mkdirSync(path.dirname(evidencePath), { recursive: true });
function check(condition, message) {
  assert.ok(condition, message);
  evidence.assertions.push(message);
}
async function login(page, email) {
  await page.goto(`${base}/login`, { waitUntil: "domcontentloaded" });
  await page.locator("#erp-email").fill(email);
  await page.locator("#erp-password").fill(password);
  await page.getByRole("button", { name: "登录", exact: true }).last().click();
  await page.waitForURL(url => !url.pathname.endsWith("/login"), { timeout: 15000 });
}
function capture(page, actor) {
  page.on("response", response => {
    if (response.url().includes("/v1/platform/")) evidence.responses.push({
      actor, method: response.request().method(), status: response.status(), url: response.url(),
    });
  });
}
async function accessToken(page) {
  return page.evaluate(() => {
    for (const key of Object.keys(localStorage)) {
      try {
        const value = JSON.parse(localStorage.getItem(key) || "null");
        if (value && typeof value.accessToken === "string") return value.accessToken;
      } catch {}
    }
    return "";
  });
}

(async () => {
  const browser = await chromium.launch({
    executablePath: process.env.MAP_PLAYWRIGHT_EXECUTABLE || chromium.executablePath(),
    headless: true,
  });
  try {
    const platformContext = await browser.newContext();
    const platform = await platformContext.newPage();
    const errors = [];
    capture(platform, "platform");
    platform.on("pageerror", error => errors.push(error.message));
    await login(platform, platformEmail);
    const platformToken = await accessToken(platform);
    const returnsResponse = platform.waitForResponse(response => response.url().includes("/v1/platform/returns?status=requested") && response.status() === 200);
    const refundsResponse = platform.waitForResponse(response => response.url().includes("/v1/platform/refund-requests?status=pending") && response.status() === 200);
    await platform.goto(`${base}/orders?tab=platform-after-sale`, { waitUntil: "domcontentloaded" });
    await platform.getByRole("heading", { name: "平台售后审核" }).waitFor();
    const returns = await (await returnsResponse).json();
    const refunds = await (await refundsResponse).json();
    await platform.getByText("RMA-after-sales-a-0", { exact: true }).waitFor();
    const merchantAReturn = returns.returns.find(row => row.rma_no === "RMA-after-sales-a-0");
    check(Boolean(merchantAReturn && merchantAReturn.tenant_id), "platform reads a real return from merchant A");
    check(refunds.refund_requests.some(row => row.tenant_id && row.status === "pending"), "platform reads a real pending refund application");
    check(await platform.getByText("RMA-after-sales-a-0", { exact: true }).count() === 1, "platform queue renders the real RMA");
    check(await platform.getByText(merchantAReturn.tenant_id, { exact: true }).count() > 0, "platform queue renders merchant tenant identity");

    const allReturnsResponse = platform.waitForResponse(response => response.url().includes("/v1/platform/returns") && !response.url().includes("status=") && response.status() === 200);
    const allRefundsResponse = platform.waitForResponse(response => response.url().includes("/v1/platform/refund-requests") && !response.url().includes("status=") && response.status() === 200);
    await platform.getByRole("combobox", { name: "售后状态" }).selectOption("");
    const allReturns = await (await allReturnsResponse).json();
    const allRefunds = await (await allRefundsResponse).json();
    const merchantBTenant = allReturns.returns.find(row => row.rma_no === "RMA-after-sales-b-0")?.tenant_id || allRefunds.refund_requests.find(row => row.tenant_id !== merchantAReturn.tenant_id)?.tenant_id;
    check(Boolean(merchantBTenant && merchantBTenant !== merchantAReturn.tenant_id), "platform queue includes the other merchant without tenant switching");
    await platform.getByText(merchantBTenant, { exact: true }).first().waitFor();
    check(await platform.getByText(merchantBTenant, { exact: true }).count() > 0, "platform queue renders the other merchant tenant identity");

    const returnRow = platform.locator("tr").filter({ hasText: "RMA-after-sales-a-0" });
    platform.on("dialog", async dialog => { if (dialog.type() === "prompt") await dialog.accept("platform policy review"); else await dialog.accept(); });
    const approveResponse = platform.waitForResponse(response => response.url().includes("/v1/platform/returns/") && response.url().endsWith("/approve") && response.request().method() === "POST" && response.status() === 200);
    await returnRow.getByRole("button", { name: "通过", exact: true }).click();
    const approved = await (await approveResponse).json();
    check(approved.status === "approved" && approved.audit.actor_id === "platform-admin", "platform approval uses the real return state machine and audit actor");
    const duplicateApprove = await platform.evaluate(async ({ token, id }) => (await fetch(`/v1/platform/returns/${id}/approve`, { method: "POST", headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" }, body: JSON.stringify({ return_address: { line1: "100 After Sales Road" } }) })).status, { token: platformToken, id: merchantAReturn.id });
    check(duplicateApprove === 409, "duplicate platform return approval is rejected by the real state machine");
    const pendingRefund = refunds.refund_requests.find(row => row.status === "pending");
    const refundRow = platform.locator("tr").filter({ hasText: pendingRefund.id });
    const rejectRefundResponse = platform.waitForResponse(response => response.url().includes("/v1/platform/refund-requests/") && response.url().endsWith("/reject") && response.request().method() === "POST" && response.status() === 200);
    await refundRow.getByRole("button", { name: "拒绝", exact: true }).click();
    const rejectedRefund = await (await rejectRefundResponse).json();
    check(rejectedRefund.status === "rejected" && rejectedRefund.reviewed_by === "platform-admin" && rejectedRefund.decision_reason === "platform policy review", "platform refund rejection records operator, reason and time");
    const duplicateReject = await platform.evaluate(async ({ token, id }) => (await fetch(`/v1/platform/refund-requests/${id}/reject`, { method: "POST", headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" }, body: JSON.stringify({ reason: "duplicate retry" }) })).status, { token: platformToken, id: pendingRefund.id });
    check(duplicateReject === 409, "duplicate platform refund rejection returns 409");
    const approvedRefund = allRefunds.refund_requests.find(row => row.status === "approved");
    const illegalApprove = await platform.evaluate(async ({ token, id }) => (await fetch(`/v1/platform/refund-requests/${id}/approve`, { method: "POST", headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" }, body: JSON.stringify({ reason: "illegal retry" }) })).status, { token: platformToken, id: approvedRefund.id });
    check(illegalApprove === 409, "platform refund approval of a completed request returns 409");
    const auditResponse = await platform.evaluate(async token => { const response = await fetch("/v1/platform/after-sales/audit", { headers: { Authorization: `Bearer ${token}` } }); return { status: response.status, body: await response.json() }; }, platformToken);
    evidence.platform.audit = auditResponse;
    check(auditResponse.status === 200, "platform audit query returns a real ERP response");
    check(auditResponse.body.events.some(event => event.action === "platform_after_sales.returns.approve" && event.after_json?.note === "platform policy review"), "platform approval is persisted in the real ERP audit stream with its note");
    check(!auditResponse.body.events.some(event => event.after_json?.detail), "failed 409 after-sales actions are not recorded as successful ERP audits");
    await platform.getByRole("combobox", { name: "售后状态" }).selectOption("approved");
    await platform.getByText("RMA-after-sales-a-0", { exact: true }).waitFor();
    check((await platform.locator("tr").filter({ hasText: "RMA-after-sales-a-0" }).innerText()).includes("platform-admin"), "platform queue exposes the persisted review actor after refresh");
    check(errors.length === 0, `platform page has no browser runtime errors: ${JSON.stringify(errors)}`);
    evidence.platform = { returns, refunds, approved, rejectedRefund, audit: auditResponse };
    await platformContext.close();

    for (const email of merchants) {
      const context = await browser.newContext();
      const page = await context.newPage();
      capture(page, email);
      await login(page, email);
      await page.goto(`${base}/orders?tab=platform-after-sale`, { waitUntil: "domcontentloaded" });
      const deniedHeading = page.getByRole("heading", { name: "此功能仅限平台管理员" });
      await deniedHeading.waitFor();
      check(await deniedHeading.count() === 1, `${email} cannot open the platform after-sales ERP page`);
      const accessToken = await page.evaluate(() => {
        for (const key of Object.keys(localStorage)) {
          try {
            const value = JSON.parse(localStorage.getItem(key) || "null");
            if (value && typeof value.accessToken === "string") return value.accessToken;
          } catch {}
        }
        return "";
      });
      const apiStatus = await page.evaluate(async token => (await fetch("/v1/platform/returns", {
        headers: { Authorization: `Bearer ${token}` },
      })).status, accessToken);
      check(apiStatus === 403, `${email} is denied by the real platform after-sales API`);
      evidence.denied.push({ email, api_status: apiStatus });
      await context.close();
    }
    const unexpected = evidence.responses.filter(row => row.status >= 400 && !(row.status === 403 && merchants.some(email => row.actor === email)) && !(row.status === 409 && row.actor === "platform"));
    assert.deepEqual(unexpected, [], `unexpected platform responses: ${JSON.stringify(unexpected)}`);
    console.log(JSON.stringify({ ok: true, ...evidence }, null, 2));
  } finally {
    fs.writeFileSync(evidencePath, JSON.stringify(evidence, null, 2));
    await browser.close();
  }
})().catch(error => { console.error(error.stack || error); process.exitCode = 1; });
