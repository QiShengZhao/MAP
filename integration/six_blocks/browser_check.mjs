// Real browser against fixture-owned HTTP APIs. No route.fulfill or fake auth.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { resolve } from "node:path";

const require = createRequire(new URL("../../MAPstore/webfront/package.json", import.meta.url));
const { chromium } = require("playwright");
const [baseUrl, evidenceDirectory] = process.argv.slice(2);
const origin = new URL(baseUrl);
assert.equal(origin.hostname, "127.0.0.1", "only the disposable fixture is authorized");
assert.notEqual(origin.port, "8000");
const browser = await chromium.launch({ headless: true, channel: "chrome" });
const evidence = { manager: false, merchant: false, shopfront: false, externalProviders: "not tested" };

async function login(page, email) {
  await page.goto(`${baseUrl}/erp/login`, { waitUntil: "domcontentloaded" });
  await page.getByLabel("邮箱", { exact: true }).fill(email);
  await page.getByLabel("密码", { exact: true }).fill("Fixture-password-123");
  const ready = page.waitForResponse(response => response.url().endsWith("/v1/auth/erp-session") && response.status() === 200);
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await ready;
}

try {
  const manager = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  const page = await manager.newPage();
  await login(page, "manager@example.com");
  const listed = page.waitForResponse(response => new URL(response.url()).pathname === "/v1/platform/shops" && response.status() === 200);
  await page.goto(`${baseUrl}/erp/store?tab=shops`, { waitUntil: "domcontentloaded" });
  await listed;
  await page.getByRole("heading", { name: "商家与自营商城", exact: true }).waitFor();
  assert.equal(await page.getByRole("button", { name: "店铺装修", exact: true }).count(), 0);
  assert.equal(await page.getByRole("tab", { name: "店铺装修", exact: true }).count(), 0);
  await page.getByText("Fixture store", { exact: true }).waitFor();
  const merchantRow = page.getByRole("row").filter({ has: page.getByText("Fixture store", { exact: true }) });
  await merchantRow.hover();
  page.on("dialog", dialog => dialog.accept());
  const suspended = page.waitForResponse(response => new URL(response.url()).pathname === "/v1/platform/shops/merchant-1/suspend" && response.status() === 200);
  await merchantRow.getByRole("button", { name: "冻结", exact: true }).click();
  await suspended;
  await merchantRow.getByText("已冻结", { exact: true }).waitFor();
  const resumed = page.waitForResponse(response => new URL(response.url()).pathname === "/v1/platform/shops/merchant-1/resume" && response.status() === 200);
  await merchantRow.getByRole("button", { name: "解冻", exact: true }).click();
  await resumed;
  await merchantRow.getByText("营业中", { exact: true }).waitFor();
  const auditResponse = page.waitForResponse(response => new URL(response.url()).pathname === "/v1/platform/shops/audit" && response.status() === 200);
  await merchantRow.getByRole("button", { name: "店铺审计", exact: true }).click();
  const persistedAudit = await (await auditResponse).json();
  assert(persistedAudit.events.some(event => event.action === "shop.suspend"));
  assert(persistedAudit.events.some(event => event.action === "shop.resume"));
  await page.getByRole("button", { name: "关闭审计", exact: true }).click();
  await merchantRow.hover();
  await page.screenshot({ path: resolve(evidenceDirectory, "commerce-manager-shops.png"), fullPage: true });
  const users = page.waitForResponse(response => new URL(response.url()).pathname === "/v1/platform/users" && response.status() === 200);
  await page.goto(`${baseUrl}/erp/store?tab=users`, { waitUntil: "domcontentloaded" });
  await users;
  await page.getByText("merchant@example.com", { exact: true }).waitFor();
  await page.screenshot({ path: resolve(evidenceDirectory, "commerce-manager-users.png"), fullPage: true });
  evidence.manager = true;
  await manager.close();

  const merchant = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  const merchantPage = await merchant.newPage();
  await login(merchantPage, "merchant@example.com");
  const profile = merchantPage.waitForResponse(response => new URL(response.url()).pathname === "/v1/erp/shop-profile" && response.status() === 200);
  await merchantPage.goto(`${baseUrl}/erp/store?tab=profile`, { waitUntil: "domcontentloaded" });
  await profile;
  assert.equal(await merchantPage.getByRole("button", { name: "商家与自营商城", exact: true }).count(), 0);
  await merchantPage.screenshot({ path: resolve(evidenceDirectory, "commerce-merchant-profile.png"), fullPage: true });
  evidence.merchant = true;
  await merchant.close();

  const buyer = await browser.newContext({ viewport: { width: 390, height: 844 } });
  const buyerPage = await buyer.newPage();
  const storefront = await buyerPage.goto(`${baseUrl}/store/`, { waitUntil: "domcontentloaded" });
  assert.equal(storefront.status(), 200);
  await buyerPage.locator("#root").waitFor();
  await buyerPage.waitForFunction(() => document.querySelector("#root")?.textContent?.trim().length > 0);
  await buyerPage.screenshot({ path: resolve(evidenceDirectory, "commerce-buyer-mobile.png"), fullPage: true });
  evidence.shopfront = true;
  await buyer.close();
  process.stdout.write(JSON.stringify(evidence) + "\n");
} finally {
  await browser.close();
}
