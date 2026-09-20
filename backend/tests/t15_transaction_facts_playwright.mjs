/* T15 real ERP browser acceptance. Requires a running isolated service; no route interception. */
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const runtime = process.env.T15_PLAYWRIGHT_RUNTIME || process.env.MAP_PLAYWRIGHT_MODULE;
if (!runtime || !path.isAbsolute(runtime)) {
  throw new Error("T15_PLAYWRIGHT_RUNTIME must be an absolute Playwright runtime path");
}
const playwright = await import(runtime);
const { chromium } = playwright.default || playwright;
const base = process.env.T15_ERP_BASE_URL || "http://127.0.0.1:5197";
const authBase = process.env.T15_PLATFORM_URL || base;
const root = "/tmp/map-t15-transaction-facts";
fs.mkdirSync(root, { recursive: true });
const evidence = { checks: [], snapshots: [] };
const check = (name, passed) => evidence.checks.push({ name, passed: Boolean(passed) });
const login = async (page, email, password) => {
  page.on("console", (message) => console.error(`browser console ${message.type()}: ${message.text()}`));
  page.on("pageerror", (error) => console.error(`browser pageerror: ${error.stack || error}`));
  page.on("response", (response) => {
    if (response.url().includes("/v1/auth/")) console.error(`auth browser response=${response.status()} url=${response.url()}`);
  });
  page.on("request", (request) => {
    if (request.url().includes("/v1/auth/")) console.error(`auth browser request=${request.method()} url=${request.url()}`);
  });
  page.on("requestfailed", (request) => {
    if (request.url().includes("/v1/auth/")) console.error(`auth browser failed=${request.failure()?.errorText} url=${request.url()}`);
  });
  await page.goto(`${base}/login`);
  await page.screenshot({ path: `${root}/login-before.png`, fullPage: true });
  console.error(`login page ${page.url()} inputs=${await page.locator("input").count()} buttons=${JSON.stringify(await page.locator("button").allTextContents())}`);
  await page.locator("#erp-email").fill(email);
  await page.locator("#erp-password").fill(password);
  console.error(`login submit disabled=${await page.getByRole("button", { name: "登录", exact: true }).last().isDisabled()}`);
  const loginPromise = page.waitForResponse((response) => response.url().includes("/v1/auth/login"));
  await page.getByRole("button", { name: "登录", exact: true }).last().click({ force: true });
  const loginResponse = await loginPromise;
  if (loginResponse.status() !== 200) throw new Error(`real login failed: ${loginResponse.status()} ${await loginResponse.text()}`);
  console.error(`browser login response=${loginResponse.status()} url=${loginResponse.url()}`);
  await page.waitForURL((url) => !url.pathname.endsWith("/login"));
};
const browserJson = async (page, url) => page.evaluate(async (requestUrl) => {
  const token = JSON.parse(localStorage.getItem("map.erp.session") || "{}").accessToken;
  const response = await fetch(requestUrl, { headers: { Authorization: `Bearer ${token}` } });
  return { status: response.status, text: await response.text() };
}, url);

const browser = await chromium.launch({ channel: "chrome", headless: true,
  args: ["--no-proxy-server", "--proxy-bypass-list=<-loopback>"] });
try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1100 } });
  const page = await context.newPage();
  await login(page, process.env.T15_MERCHANT_A_EMAIL || "funnel-a@example.com", process.env.T15_MERCHANT_PASSWORD || "Str0ng!Passw0rd");
  const responsePromise = page.waitForResponse((response) => {
    const url = new URL(response.url());
    return url.pathname === "/v1/erp/analytics/merchant-funnel" && url.searchParams.get("market") === "US";
  });
  await page.goto(`${base}/stats?tab=overview`);
  await page.getByLabel("市场国家代码").fill("US");
  const response = await responsePromise;
  assert.equal(response.status(), 200, await response.text());
  const data = await response.json();
  evidence.snapshots.push({ merchant: "a", market: "US", data });
  check("API scopes transaction response to authenticated merchant", data.tenant_id.length > 0);
  check("market and half-open window are explicit", data.window.market === "US" && data.window.end_exclusive === true);
  check("money has separate GMV/refund/net arrays", Array.isArray(data.money.gmv_by_currency) && Array.isArray(data.money.refunds_by_currency) && Array.isArray(data.money.net_by_currency));
  const byCurrency = (rows) => Object.fromEntries(rows.map((row) => [row.currency, row.amount_cents]));
  check("US GMV/refund/net are provider facts", byCurrency(data.money.gmv_by_currency).USD === 1000 && byCurrency(data.money.refunds_by_currency).USD === 200 && byCurrency(data.money.net_by_currency).USD === 800);
  check("money fact labels exclude browser behavior", !data.money.payment_fact.includes("analytics") && !data.money.refund_fact.includes("analytics"));
  check("ERP renders the explicit money definitions", (await page.locator("body").innerText()).includes("净额（GMV - 退款）") && (await page.locator("body").innerText()).includes("重复回调不新增金额"));
  check("net is visible in ERP", await page.getByText("净额（GMV - 退款）", { exact: true }).count() === 1);
  const bounded = await browserJson(page, `${authBase}/v1/erp/analytics/merchant-funnel?market=US&since=${encodeURIComponent(data.window.start)}&until=${encodeURIComponent(data.window.end)}`);
  assert.equal(bounded.status, 200, bounded.text);
  const boundedData = JSON.parse(bounded.text);
  check("explicit since/until preserves the same half-open result", boundedData.window.start === data.window.start && byCurrency(boundedData.money.net_by_currency).USD === 800);
  await page.screenshot({ path: `${root}/merchant-a-us.png`, fullPage: true });

  const emptyResponse = await browserJson(page, `${authBase}/v1/erp/analytics/merchant-funnel?days=7&market=ZZ`);
  assert.equal(emptyResponse.status, 200, emptyResponse.text);
  const empty = JSON.parse(emptyResponse.text);
  check("real empty market is zero, not fallback data", empty.stages.find((stage) => stage.key === "paid").count === 0 && empty.money.gmv_by_currency.length === 0);
  const allMarkets = await browserJson(page, `${authBase}/v1/erp/analytics/merchant-funnel?days=7`);
  assert.equal(allMarkets.status, 200, allMarkets.text);
  const allMarketData = JSON.parse(allMarkets.text);
  check("missing market means all markets and is explicit", allMarketData.window.market === "" && byCurrency(allMarketData.money.gmv_by_currency).EUR === 3000 && byCurrency(allMarketData.money.gmv_by_currency).USD === 1000);

  const bContext = await browser.newContext({ viewport: { width: 1440, height: 1100 } });
  const bPage = await bContext.newPage();
  await login(bPage, process.env.T15_MERCHANT_B_EMAIL || "funnel-b@example.com", process.env.T15_MERCHANT_PASSWORD || "Str0ng!Passw0rd");
  const bResponse = await browserJson(bPage, `${authBase}/v1/erp/analytics/merchant-funnel?days=7&market=US`);
  assert.equal(bResponse.status, 200, bResponse.text);
  const bData = JSON.parse(bResponse.text);
  evidence.snapshots.push({ merchant: "b", market: "US", data: bData });
  check("ordinary merchant cannot read another seller", bData.tenant_id !== data.tenant_id);
  await bContext.close();
  await context.close();
  if (evidence.checks.some((item) => !item.passed)) process.exitCode = 1;
} catch (error) {
  evidence.fatal = String(error.stack || error);
  console.error(evidence.fatal);
  process.exitCode = 1;
} finally {
  fs.writeFileSync(`${root}/evidence.json`, JSON.stringify(evidence, null, 2));
  await browser.close();
}
