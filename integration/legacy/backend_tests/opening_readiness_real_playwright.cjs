/* Real desktop ERP opening-readiness acceptance; no route interception or mocks. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || "playwright");

const base = process.env.OPENING_READINESS_ERP || "http://127.0.0.1:5297";
const evidencePath = process.env.OPENING_READINESS_EVIDENCE || "/private/tmp/map-opening-readiness-real/evidence.json";
const password = "Str0ng!Passw0rd";
const evidence = { merchants: [], assertions: [], responses: [] };
fs.mkdirSync(path.dirname(evidencePath), { recursive: true });
function check(condition, message) { assert.ok(condition, message); evidence.assertions.push(message); }

async function runMerchant(browser, email) {
  const context = await browser.newContext();
  const page = await context.newPage();
  page.on("response", response => {
    if (response.url().includes("/v1/erp/")) evidence.responses.push({
      merchant: email, method: response.request().method(), status: response.status(), url: response.url(),
    });
  });
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("console", message => { if (message.type() === "error" && !message.text().includes("404")) errors.push(message.text()); });
  await page.goto(`${base}/login`, { waitUntil: "domcontentloaded" });
  await page.locator("input").nth(0).fill(email);
  await page.locator("input").nth(1).fill(password);
  await page.getByRole("button", { name: "登录", exact: true }).last().click();
  await page.waitForURL(url => !url.pathname.endsWith("/login"), { timeout: 15000 });
  const readinessResponse = page.waitForResponse(response => response.url().includes("/v1/erp/opening-readiness") && response.status() === 200);
  await page.goto(`${base}/store?tab=profile`, { waitUntil: "domcontentloaded" });
  const body = await (await readinessResponse).json();
  const keys = new Set(body.items.map(row => row.key));
  for (const key of ["fulfillment", "inventory_anomalies", "aftersales", "publication", "scheduled_publication"]) check(keys.has(key), `${email} exposes real ${key} readiness fact`);
  for (const key of ["fulfillment", "inventory_anomalies", "aftersales", "publication", "scheduled_publication"]) {
    const row = body.items.find(item => item.key === key);
    check(typeof row.href === "string" && row.href.startsWith("/"), `${email} ${key} has an actionable existing desktop entry`);
    check(["ready", "pending", "unknown", "error"].includes(row.status), `${email} ${key} reports an explicit non-fabricated status`);
  }
  check(typeof body.tenant_id === "string" && body.tenant_id.length > 0, `${email} readiness is tenant-scoped`);
  check(errors.length === 0, `${email} has no browser runtime errors: ${JSON.stringify(errors)}`);
  evidence.merchants.push({ email, tenant_id: body.tenant_id, items: body.items });
  await page.screenshot({ path: evidencePath.replace(/\.json$/, `-${email.split("@")[0]}.png`), fullPage: true });
  await context.close();
}

(async () => {
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  try {
    await runMerchant(browser, "schedule-a@example.com");
    await runMerchant(browser, "schedule-b@example.com");
    check(evidence.merchants[0].tenant_id !== evidence.merchants[1].tenant_id, "two merchants receive distinct readiness tenant identities");
    const failures = evidence.responses.filter(response => response.status >= 400);
    assert.deepEqual(failures, [], `unexpected ERP responses: ${JSON.stringify(failures)}`);
    console.log(JSON.stringify({ ok: true, ...evidence }, null, 2));
  } finally {
    fs.writeFileSync(evidencePath, JSON.stringify(evidence, null, 2));
    await browser.close();
  }
})().catch(error => { console.error(error.stack || error); process.exitCode = 1; });
