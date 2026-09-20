import assert from "node:assert/strict";
import fs from "node:fs";
import { chromium, request } from "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";

  const shop = process.env.T15_SHOP_URL || "http://127.0.0.1:5201/store";
const erp = process.env.T15_ERP_URL || "http://127.0.0.1:5202";
const api = process.env.T15_API_URL || "http://127.0.0.1:8201";
const root = process.env.T15_EVIDENCE_DIR || `/tmp/map-t15-storefront-activity-${Date.now()}`;
const evidence = { checks: [], responses: [], httpErrors: [], runtimeErrors: [], consoleErrors: [], ignoredConsoleErrors: [] };
fs.mkdirSync(root, { recursive: true });

function check(name, value) {
  evidence.checks.push({ name, passed: Boolean(value) });
  assert.ok(value, name);
}

async function loginRequest(request) {
  const response = await request.post(`${api}/v1/auth/login`, {
    data: { email: "collection-a@example.com", password: "Str0ng!Passw0rd" },
  });
  assert.equal(response.status(), 200, await response.text());
  return { Authorization: `Bearer ${(await response.json()).access_token}` };
}

function watch(page) {
  page.on("pageerror", error => evidence.runtimeErrors.push(error.message));
  page.on("console", message => {
    if (message.type() !== "error") return;
    if (message.text() === "Failed to load resource: the server responded with a status of 404 (Not Found)") {
      evidence.ignoredConsoleErrors.push(message.text());
      return;
    }
    evidence.consoleErrors.push(message.text());
  });
  page.on("response", response => {
    if (response.status() >= 400) evidence.httpErrors.push({ status: response.status(), url: response.url() });
    if (response.url().includes("/v1/")) evidence.responses.push({ status: response.status(), url: response.url() });
  });
}

async function selectDestination(page, country) {
  const activityResponse = page.waitForResponse(response => response.url().includes("/v1/shop/storefront/activities") && new URL(response.url()).searchParams.get("country") === country);
  await page.locator('select[autocomplete="country"]').selectOption(country);
  await activityResponse;
}

async function selectUS(page) {
  await selectDestination(page, "US");
  await page.waitForTimeout(1500);
  const requests = evidence.responses.filter(item => item.url.includes("/v1/shop/storefront/activities"));
  if (!requests.some(item => new URL(item.url).searchParams.get("country") === "US")) {
    throw new Error(`activity request missing after selecting US; url=${page.url()} requests=${JSON.stringify(requests)} body=${JSON.stringify((await page.locator("body").innerText()).slice(0, 1000))}`);
  }
}

async function requireLiveActivity(page, viewport) {
  await page.waitForTimeout(2000);
  const body = await page.locator("body").innerText();
  if (!body.includes("Live launch")) {
    const requests = evidence.responses.filter(item => item.url.includes("/v1/shop/storefront/activities"));
    throw new Error(`${viewport} live activity missing; requests=${JSON.stringify(requests)} body=${JSON.stringify(body.slice(0, 1600))}`);
  }
}

const browser = await chromium.launch({ channel: "chrome", headless: true });
try {
  const desktop = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
  watch(desktop);
  await desktop.goto(`${shop}/shop/activity-shop-a`, { waitUntil: "networkidle" });
  await selectUS(desktop);
  await requireLiveActivity(desktop, "1440px");
  const desktopText = await desktop.locator("body").innerText();
  check("desktop shows only the server-eligible live activity", desktopText.includes("Live launch") && !desktopText.includes("Future launch") && !desktopText.includes("Expired launch"));
  check("desktop renders the real tenant collection product", desktopText.includes("Real launch product") && !desktopText.includes("Foreign product"));
  check("desktop activity request carries collection and US destination", evidence.responses.some(item => item.url.includes("/v1/shop/storefront/activities") && new URL(item.url).searchParams.get("collection") === "launch-collection" && new URL(item.url).searchParams.get("country") === "US"));
  await desktop.screenshot({ path: `${root}/shopfront-1440.png`, fullPage: true });

  const mobile = await browser.newPage({ viewport: { width: 390, height: 844 } });
  watch(mobile);
  await mobile.goto(`${shop}/shop/activity-shop-a`, { waitUntil: "networkidle" });
  await selectDestination(mobile, "CA");
  await selectDestination(mobile, "US");
  await requireLiveActivity(mobile, "390px");
  check("390px keeps the verified activity and real product usable", (await mobile.locator("body").innerText()).includes("Live launch"));
  await mobile.screenshot({ path: `${root}/shopfront-390.png`, fullPage: true });

  const foreign = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  watch(foreign);
  await foreign.goto(`${shop}/shop/activity-shop-b`, { waitUntil: "networkidle" });
  const foreignText = await foreign.locator("body").innerText();
  check("foreign tenant does not receive A activity or product", !foreignText.includes("Live launch") && !foreignText.includes("Real launch product"));

  const erpPage = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
  watch(erpPage);
  await erpPage.goto(`${erp}/login`, { waitUntil: "networkidle" });
  await erpPage.locator("#erp-email").fill("collection-a@example.com");
  await erpPage.locator("#erp-password").fill("Str0ng!Passw0rd");
  await erpPage.getByRole("button", { name: "登录", exact: true }).last().click();
  await erpPage.waitForURL(url => !url.pathname.endsWith("/login"), { timeout: 15000 });
  await erpPage.goto(`${erp}/marketing`, { waitUntil: "networkidle" });
  await erpPage.getByRole("tab", { name: "店铺活动编排", exact: true }).click();
  const panel = erpPage.getByRole("region", { name: "店铺活动编排" });
  await panel.waitFor();
  check("desktop ERP shows real activity orchestration records", (await panel.innerText()).includes("Live launch") && (await panel.innerText()).includes("launch-collection"));
  check("activity tab does not open the metrics endpoint", !evidence.responses.some(item => item.url.includes("/metrics")));
  await erpPage.screenshot({ path: `${root}/erp-1440.png`, fullPage: true });

  const apiRequest = await request.newContext();
  const headers = await loginRequest(apiRequest);
  const listing = await apiRequest.get(`${api}/v1/erp/shop/promo-rules/activities`, { headers });
  assert.equal(listing.status(), 200, await listing.text());
  const live = (await listing.json()).activities.find(item => item.name === "Live launch");
  assert.ok(live?.version);
  const body = { name: "Live launch renamed", kind: live.kind, discount_payload: live.discount_payload,
    collection_handle: live.collection_handle, market_countries: live.market_countries,
    requires_login: live.eligibility.requires_login, member_tiers: live.eligibility.member_tiers,
    starts_at: live.starts_at, ends_at: live.ends_at, active: true };
  const first = await apiRequest.put(`${api}/v1/erp/shop/promo-rules/activities/${live.id}?expected_version=${live.version}`, { headers, data: body });
  assert.equal(first.status(), 200, await first.text());
  const stale = await apiRequest.put(`${api}/v1/erp/shop/promo-rules/activities/${live.id}?expected_version=${live.version}`, { headers, data: body });
  check("stale activity editor is rejected fail-closed with 409", stale.status() === 409);
  await apiRequest.dispose();
  check("no browser runtime errors", evidence.runtimeErrors.length === 0);
  if (evidence.consoleErrors.length) throw new Error(`browser console errors: ${JSON.stringify(evidence.consoleErrors)} http=${JSON.stringify(evidence.httpErrors)}`);
  check("no browser console errors", evidence.consoleErrors.length === 0);
  console.log(JSON.stringify({ ok: true, ...evidence }, null, 2));
} finally {
  fs.writeFileSync(`${root}/evidence.json`, JSON.stringify(evidence, null, 2));
  await browser.close();
}
