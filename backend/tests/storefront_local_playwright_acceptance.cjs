/*
 * Isolated local acceptance only. Start storefront_local_acceptance_harness.py
 * and the ERP Vite server first; this script never calls backend APIs directly.
 */
const assert = require("node:assert/strict");
const { chromium } = require("playwright");

const ERP = "http://127.0.0.1:5175";
const credentials = { email: "storefront-merchant@example.com", password: "Str0ng!Passw0rd" };
const responses = [];
const pageErrors = [];

function track(page) {
  page.on("pageerror", (error) => pageErrors.push({ message: error.message, stack: error.stack }));
  page.on("console", (message) => {
    if (message.type() === "error" && !message.text().includes("404 (Not Found)")) pageErrors.push({ message: message.text() });
  });
  page.on("response", (response) => {
    if (response.url().includes("/v1/erp/storefront")) responses.push({ status: response.status(), url: response.url() });
  });
}

async function login(page) {
  await page.goto(`${ERP}/login`, { waitUntil: "networkidle" });
  await page.locator("input").nth(0).fill(credentials.email);
  await page.locator("input").nth(1).fill(credentials.password);
  await page.getByRole("button", { name: "登录", exact: true }).last().click();
  await page.waitForURL((url) => !url.pathname.endsWith("/login"), { timeout: 15000 });
  await page.goto(`${ERP}/store/design`, { waitUntil: "networkidle" });
  await page.getByRole("heading", { name: "店铺装修", exact: true }).waitFor();
}

async function waitSaved(page) {
  await page.waitForFunction(() => document.querySelector('[role="status"]')?.textContent?.includes("草稿已保存"), undefined, { timeout: 10000 });
}

async function selectHero(page) {
  const hero = page.locator('ol[aria-label="模块排序"] li').filter({ hasText: "主视觉" }).first();
  await hero.getByRole("button").first().click();
  await page.locator("input").first().waitFor();
}

async function waitToast(page, text) {
  await page.getByText(text, { exact: true }).waitFor({ timeout: 10000 });
}

(async () => {
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
    track(page);
    await login(page);
    assert.equal(page.url(), `${ERP}/store/design`, "merchant direct editor route must not redirect");
    const initialModuleCount = await page.locator('ol[aria-label="模块排序"] li').count();

    // First actual content revision: add and configure a hero module.
    await page.getByRole("button", { name: "主视觉", exact: true }).click();
    await page.locator("input").first().fill("Acceptance original hero");
    await waitSaved(page);

    // Exercise add, duplicate, visibility, and sort against persisted drafts.
    await page.getByRole("button", { name: "商品网格", exact: true }).click();
    await page.locator("input").first().fill("Acceptance product grid");
    await waitSaved(page);
    await page.getByRole("button", { name: "复制", exact: true }).click();
    await waitSaved(page);
    await page.getByRole("button", { name: "隐藏", exact: true }).click();
    await waitSaved(page);
    const modules = page.locator('ol[aria-label="模块排序"] li');
    assert.equal(await modules.count(), initialModuleCount + 3, "add/add/copy must persist three new modules without depending on prior local acceptance data");
    await modules.last().getByRole("button", { name: "上移", exact: true }).click();
    await waitSaved(page);

    // Preview must load the backend frame route and render HTML rather than JSON.
    const hero = page.locator('ol[aria-label="模块排序"] li').filter({ hasText: "主视觉" }).first();
    await hero.getByRole("button").first().click();
    const heroSave = page.waitForResponse((response) => response.request().method() === "PUT" && response.url().endsWith("/draft") && response.status() === 200);
    await page.locator("input").first().fill("Acceptance iframe hero");
    await heroSave;
    await waitSaved(page);
    await page.getByRole("button", { name: "预览", exact: true }).click();
    const previewFrame = page.locator('iframe[title="店铺草稿预览"]');
    await previewFrame.waitFor({ timeout: 10000 });
    await page.waitForTimeout(1000);
    const frame = page.frames().find((candidate) => candidate.url().includes("/v1/shop/storefront/previews/"));
    assert.ok(frame, "preview iframe must use the backend frame route");
    await frame.waitForLoadState("domcontentloaded");
    await frame.waitForFunction(() => document.body.innerText.includes("Acceptance iframe hero"), undefined, { timeout: 15000 });
    const previewText = await frame.locator("body").innerText();
    assert.match(previewText, /Acceptance iframe hero/, "preview iframe must render the persisted hero text");
    assert.doesNotMatch(previewText.trim(), /^\s*\{/, "preview must not be raw JSON");
    await page.screenshot({ path: "/private/tmp/map-storefront-preview-html.png", fullPage: true });

    // Publish first release, then a changed second release, then restore release one.
    await page.getByRole("button", { name: "发布", exact: true }).click();
    await waitToast(page, "已发布当前店铺版本。");
    await selectHero(page);
    await page.locator("input").first().fill("Acceptance second hero");
    await waitSaved(page);
    await page.getByRole("button", { name: "发布", exact: true }).click();
    await waitToast(page, "已发布当前店铺版本。");
    const revisionTexts = await page.locator("span").allTextContents();
    const releaseRevisions = revisionTexts.flatMap((text) => [...text.matchAll(/修订\s+(\d+)/g)].map((match) => Number(match[1])));
    const firstRelease = Math.min(...releaseRevisions);
    assert.ok(Number.isFinite(firstRelease), "two real releases must appear in history");
    const firstReleaseRow = page.locator("div").filter({ has: page.getByText(new RegExp(`^修订 ${firstRelease}(?:\\s|·|$)`)) }).last();
    await firstReleaseRow.getByRole("button", { name: "恢复", exact: true }).click();
    await waitToast(page, "已从选定发布版本恢复。");

    // Schedule a real draft publish and a restore target through the UI.
    await page.getByRole("button", { name: "定时发布", exact: true }).first().click();
    const datetimeInputs = page.locator('input[type="datetime-local"]');
    await datetimeInputs.first().fill("2030-01-02T03:04");
    await page.locator("select").last().selectOption(String(firstRelease));
    await datetimeInputs.nth(1).fill("2030-01-03T03:04");
    await page.getByRole("button", { name: "确认排期", exact: true }).click();
    await page.waitForFunction(() => document.body.innerText.includes("已排期至"), undefined, { timeout: 10000 });

    // Two real browser pages use the same merchant to produce a server-side stale revision.
    const stale = await browser.newPage();
    track(stale);
    await login(stale);
    await selectHero(page);
    await selectHero(stale);
    await page.locator("input").first().fill("Acceptance conflict winner");
    await waitSaved(page);
    await stale.locator("input").first().fill("Acceptance conflict loser");
    await stale.waitForFunction(() => document.body.innerText.includes("检测到其他编辑者的改动"), undefined, { timeout: 10000 });
    await stale.getByRole("button", { name: "加载服务端版本", exact: true }).click();
    await stale.waitForFunction(() => !document.body.innerText.includes("检测到其他编辑者的改动"), undefined, { timeout: 10000 });
    await stale.screenshot({ path: "/private/tmp/map-storefront-conflict-resolved.png", fullPage: true });

    assert.equal(pageErrors.length, 0, JSON.stringify(pageErrors, null, 2));
    const unexpectedResponses = responses.filter(({ status }) => status >= 400 && status !== 409);
    assert.deepEqual(unexpectedResponses, [], JSON.stringify(unexpectedResponses, null, 2));
    assert.ok(responses.some(({ url }) => url.includes("/preview")), "browser must call preview");
    assert.ok(responses.some(({ url }) => url.includes("/publish")), "browser must call publish");
    assert.ok(responses.some(({ url }) => url.includes("/restore")), "browser must call restore");
    assert.ok(responses.some(({ url }) => url.includes("/schedule")), "browser must call schedule");
    assert.ok(responses.some(({ status }) => status === 409), "browser conflict flow must receive a real 409");
    console.log(JSON.stringify({ ok: true, responseCount: responses.length, storefrontResponses: responses, screenshots: ["/private/tmp/map-storefront-preview-html.png", "/private/tmp/map-storefront-conflict-resolved.png"] }, null, 2));
  } finally {
    await browser.close();
  }
})().catch((error) => { console.error(error.stack || error); process.exit(1); });
