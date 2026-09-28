/*
 * Isolated T10-batch-03 acceptance. Start storefront_local_acceptance_harness.py
 * on 8000 and ERP Vite on 5185 first. This script uses only browser UI and
 * real local business endpoints; it never routes, mocks, or calls APIs itself.
 */
const assert = require("node:assert/strict");
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || "playwright");
const fs = require("node:fs");

const ERP = process.env.ERP_ORIGIN || "http://127.0.0.1:5185";
const credentials = { email: process.env.ERP_TEST_EMAIL || "storefront-merchant@example.com", password: process.env.ERP_TEST_PASSWORD || "Str0ng!Passw0rd" };
const evidencePath = process.env.ERP_DIFF_EVIDENCE || "/tmp/map-storefront-release-diff-evidence.json";
const evidence = { requests: [], assertions: [] };

function check(condition, message) {
  assert.ok(condition, message);
  evidence.assertions.push(message);
}

function track(page) {
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error" && !message.text().includes("404 (Not Found)")) errors.push(message.text());
  });
  page.on("response", (response) => {
    if (response.url().includes("/v1/erp/storefront")) evidence.requests.push({ method: response.request().method(), status: response.status(), url: response.url() });
  });
  return errors;
}

async function login(page) {
  await page.goto(`${ERP}/login`, { waitUntil: "networkidle" });
  await page.locator("input").nth(0).fill(credentials.email);
  await page.locator("input").nth(1).fill(credentials.password);
  await page.getByRole("button", { name: "登录", exact: true }).last().click();
  await page.waitForURL((url) => !url.pathname.endsWith("/login"), { timeout: 15000 });
  await page.goto(`${ERP}/store/design`, { waitUntil: "networkidle" });
}

async function createFirstPage(page) {
  await page.getByPlaceholder("如 acme-store").fill("release-diff-shop");
  await page.getByPlaceholder("如 Acme Store").fill("Release Diff Shop");
  await page.getByPlaceholder("如 home").fill("home");
  await page.getByPlaceholder("如 店铺首页").fill("Release diff acceptance");
  await page.getByRole("button", { name: "创建并开始装修", exact: true }).click();
  await page.getByRole("heading", { name: "店铺装修", exact: true }).waitFor();
  await page.getByRole("button", { name: "主视觉", exact: true }).waitFor();
}

async function waitSaved(page) {
  await page.getByRole("status").filter({ hasText: "草稿已保存" }).waitFor({ timeout: 15000 });
}

async function waitToast(page, text) {
  await page.getByText(text, { exact: true }).waitFor({ timeout: 15000 });
}

(async () => {
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1200 } });
    const pageErrors = track(page);
    await login(page);
    await createFirstPage(page);

    await page.getByRole("button", { name: "主视觉", exact: true }).click();
    const firstSaved = page.waitForResponse((response) => response.request().method() === "PUT" && response.url().endsWith("/draft") && response.request().postData()?.includes("Release diff first title"));
    await page.locator("input").first().fill("Release diff first title");
    check((await firstSaved).status() === 200, "first title persisted before publication");
    await waitSaved(page);
    await page.getByRole("button", { name: "发布", exact: true }).click();
    await waitToast(page, "已发布当前店铺版本。");

    const hero = page.locator('ol[aria-label="模块排序"] li').filter({ hasText: "主视觉" }).first();
    await hero.getByRole("button").first().click();
    const saved = page.waitForResponse((response) => response.request().method() === "PUT" && response.url().endsWith("/draft") && response.status() === 200);
    await page.locator("input").first().fill("Release diff second title");
    await saved;
    await waitSaved(page);
    const secondDiff = page.waitForResponse((response) => response.url().includes("/releases/2/diff") && response.status() === 200);
    await page.getByRole("button", { name: "发布", exact: true }).click();
    await waitToast(page, "已发布当前店铺版本。");
    const diffPayload = await (await secondDiff).json();

    const panel = page.getByRole("region", { name: "版本差异与发布日志" });
    await panel.getByText("模块配置 title 已修改", { exact: false }).waitFor({ timeout: 15000 });
    await panel.getByText(/"Release diff first title" → "Release diff second title"/).waitFor({ timeout: 15000 });
    check(await panel.getByText("模块配置 title 已修改", { exact: false }).isVisible(), "two real releases expose the persisted title difference");

    const actorText = await panel.locator("li").filter({ hasText: "操作人：" }).first().innerText();
    check(Boolean(diffPayload.release?.published_by) && actorText.includes(diffPayload.release.published_by), "publication log actor matches the persisted release actor");
    const releaseActor = await panel.locator("select").first().locator("option").first().textContent();
    check(Boolean(releaseActor && !releaseActor.includes("操作人未记录")), "immutable release history carries its creating actor");

    const restoreButtons = page.getByRole("button", { name: "恢复", exact: true });
    check(await restoreButtons.count() >= 2, "two real releases are available for restore");
    await restoreButtons.last().click();
    await waitToast(page, "已从选定发布版本恢复。");
    await panel.getByText(/恢复版本/).first().waitFor({ timeout: 15000 });
    check(await panel.getByText(/恢复版本/).first().isVisible(), "restoring an immutable release adds a release-log event");

    check(pageErrors.length === 0, `no browser errors: ${JSON.stringify(pageErrors)}`);
    const failures = evidence.requests.filter((request) => request.status >= 400);
    assert.deepEqual(failures, [], `unexpected storefront responses: ${JSON.stringify(failures)}`);
    check(evidence.requests.some((request) => request.url.includes("/releases/") && request.url.includes("/diff")), "browser reads release diff through the real ERP route");
    check(evidence.requests.some((request) => request.url.includes("/publication-log")), "browser reads publication log through the real ERP route");
    check(evidence.requests.some((request) => request.url.includes("/restore")), "browser restores through the real ERP route");
    await page.screenshot({ path: evidencePath.replace(/\.json$/, ".png"), fullPage: true });
    console.log(JSON.stringify({ ok: true, ...evidence }, null, 2));
  } finally {
    fs.writeFileSync(evidencePath, JSON.stringify(evidence, null, 2));
    await browser.close();
  }
})().catch((error) => { console.error(error.stack || error); process.exit(1); });
