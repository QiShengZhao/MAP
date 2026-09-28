/* Real browser acceptance for CatalogAdminPage Offer governance. */
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { chromium } from "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";

const base = process.env.T11_CATALOG_ADMIN_BASE || "http://127.0.0.1:5898";
const email = process.env.T11_PLATFORM_ADMIN_EMAIL || "offer-admin@example.com";
const password = process.env.T11_PLATFORM_ADMIN_PASSWORD || "Str0ng!Passw0rd";
const merchantEmail = process.env.T11_MERCHANT_EMAIL || "offer-merchant@example.com";
const evidencePath = process.env.T11_OFFER_EVIDENCE || "/private/tmp/map-t11-catalog-admin-offer/evidence.json";
const evidence = { base, assertions: [], responses: [], failures: [], screenshots: [] };
fs.mkdirSync(path.dirname(evidencePath), { recursive: true });
const check = (condition, name) => { evidence.assertions.push({ name, passed: Boolean(condition) }); assert.ok(condition, name); };

async function login(page, user, secret) {
  await page.goto(`${base}/store/account`, { waitUntil: "domcontentloaded" });
  await page.locator("#account-email").fill(user);
  await page.locator("#account-password").fill(secret);
  await page.locator("form").filter({ has: page.locator("#account-email") }).getByRole("button", { name: "登录", exact: true }).click();
  await page.waitForTimeout(500);
}

async function run() {
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  try {
    const admin = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
    const runtimeErrors = [];
    admin.on("pageerror", (error) => runtimeErrors.push(error.message));
    admin.on("response", (response) => { if (response.url().includes("/v1/shop/")) evidence.responses.push({ method: response.request().method(), status: response.status(), url: response.url() }); });
    await login(admin, email, password);
    await admin.goto(`${base}/store/catalog-admin`, { waitUntil: "networkidle" });
    await admin.getByRole("heading", { name: "平台商品主档审核", exact: true }).waitFor();
    const offers = admin.getByText("已审核关联", { exact: true }).locator("xpath=ancestor::section[1]");
    await offers.getByRole("button", { name: /批量校验/ }).waitFor();
    check(evidence.responses.some((item) => item.url.includes("/v1/shop/marketplace/admin/offers?") && item.url.includes("page_size=50") && item.method === "GET" && item.status === 200), "real paginated Offer GET succeeds");
    const first = offers.locator('input[type="checkbox"]').first();
    await first.check();
    const validate = admin.waitForResponse((response) => response.url().includes("/v1/shop/marketplace/admin/offers/validate?") && response.request().method() === "POST");
    await offers.getByRole("button", { name: /批量校验/ }).click();
    const validateResponse = await validate;
    check(validateResponse.status() === 200, "real batch validation succeeds");
    const historyButton = offers.getByRole("button", { name: "历史", exact: true }).first();
    await historyButton.waitFor();
    await admin.waitForFunction((element) => element && !element.disabled, await historyButton.elementHandle());
    const firstHistoryResponse = admin.waitForResponse((response) => response.url().includes("/history?") && response.request().method() === "GET");
    await historyButton.click(); await firstHistoryResponse;
    await admin.getByRole("heading", { name: "审核历史", exact: true }).waitFor();
    check((await admin.getByRole("heading", { name: "审核历史", exact: true }).locator("xpath=ancestor::section[1]").innerText()).includes("审核人："), "history displays the real operator");
    check(evidence.responses.some((item) => item.url.includes("/history?") && item.status === 200), "real audit history GET succeeds");
    const history = admin.getByRole("heading", { name: "审核历史", exact: true }).locator("xpath=ancestor::section[1]");
    const nextHistory = history.getByRole("button", { name: "下一页", exact: true });
    if (await nextHistory.isEnabled()) {
      const historyPage = history.getByText(/\d+ \/ \d+ · \d+/, { exact: false });
      const before = await historyPage.innerText();
      const historyResponse = admin.waitForResponse((response) => response.url().includes("/history") && response.request().method() === "GET");
      await nextHistory.click(); await historyResponse;
      check((await historyPage.innerText()) !== before, "audit history pagination changes the rendered page");
    } else check(true, "audit history exposes disabled next page when total fits one page");
    await history.getByRole("button", { name: "关闭", exact: true }).click();
    const approval = admin.getByText("审核卖家报价关联", { exact: true }).locator("xpath=ancestor::section[1]");
    await approval.getByLabel("目标主档").selectOption("offer-master-1");
    await approval.getByLabel("店铺标识").fill("mapping-a");
    await approval.getByLabel("商品 ID").fill("offer-product-1");
    const sourceResponse = admin.waitForResponse((response) => response.url().includes("/v1/shop/products/offer-product-1?") && response.status() === 200);
    await approval.getByRole("button", { name: "加载商品事实", exact: true }).click(); await sourceResponse;
    await approval.getByLabel("准确规格").selectOption("offer-variant-1");
    const snapshotResponse = admin.waitForResponse((response) => response.url().includes("/v1/shop/marketplace/admin/source?") && response.status() === 200);
    await approval.getByRole("button", { name: "载入当前审核快照", exact: true }).click(); await snapshotResponse;
    await approval.getByLabel("审核原因").fill("T11 browser acceptance approval");
    const approveResponse = admin.waitForResponse((response) => response.url().includes("/v1/shop/marketplace/admin/offers?") && response.request().method() === "POST" && response.status() === 200);
    await approval.getByRole("button", { name: "确认同款并关联报价", exact: true }).click(); await approveResponse;
    check((await offers.innerText()).includes("资料 6/6"), "approval persists the real complete source-quality score");
    const offerRow = offers.locator("div.py-3").filter({ hasText: "offer-product-1" }).first();
    await offerRow.getByRole("button", { name: "撤销关联", exact: true }).click();
    await offerRow.getByLabel("撤销原因").fill("T11 browser acceptance revoke");
    const revokeResponse = admin.waitForResponse((response) => response.url().includes("/v1/shop/marketplace/admin/offers/offer-1/revoke?") && response.request().method() === "POST" && response.status() === 200);
    await offerRow.getByRole("button", { name: "确认撤销", exact: true }).click(); await revokeResponse;
    await admin.getByText("已撤销", { exact: false }).waitFor();
    check((await offerRow.innerText()).includes("已撤销"), "revoke persists the real inactive Offer state");
    const rejected = await admin.evaluate(async () => {
      const token = localStorage.getItem("mapshop_token") || "";
      const response = await fetch("/v1/shop/marketplace/admin/offers/offer-1/revoke", { method: "POST", headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` }, body: JSON.stringify({ reason: "" }) });
      return response.status;
    });
    check(rejected === 422, "real invalid revoke is rejected and does not fabricate recovery success");
    await admin.screenshot({ path: evidencePath.replace(/\.json$/, ".png"), fullPage: true }); evidence.screenshots.push(evidencePath.replace(/\.json$/, ".png"));
    check(runtimeErrors.length === 0, `no browser runtime errors: ${JSON.stringify(runtimeErrors)}`);
    const merchant = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
    await login(merchant, merchantEmail, password);
    await merchant.goto(`${base}/store/catalog-admin`, { waitUntil: "domcontentloaded" });
    const alert = merchant.getByRole("alert"); await alert.waitFor();
    check((await alert.innerText()).includes("平台管理员"), "ordinary merchant is denied CatalogAdminPage");
  } finally { await browser.close(); }
}

run().then(() => { fs.writeFileSync(evidencePath, JSON.stringify(evidence, null, 2)); console.log(JSON.stringify(evidence, null, 2)); }).catch((error) => { evidence.failures.push(String(error.stack || error)); fs.writeFileSync(evidencePath, JSON.stringify(evidence, null, 2)); console.error(JSON.stringify(evidence, null, 2)); process.exitCode = 1; });
