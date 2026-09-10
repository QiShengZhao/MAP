/* Reproduces a real in-flight draft save without mocking its response. */
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const ERP = "http://127.0.0.1:5175";

async function login(page) {
  await page.goto(`${ERP}/login`, { waitUntil: "networkidle" });
  await page.locator("input").nth(0).fill("storefront-merchant@example.com");
  await page.locator("input").nth(1).fill("Str0ng!Passw0rd");
  await page.getByRole("button", { name: "登录", exact: true }).last().click();
  await page.waitForURL((url) => !url.pathname.endsWith("/login"));
  await page.goto(`${ERP}/store/design`, { waitUntil: "networkidle" });
}

(async () => {
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  const page = await browser.newPage();
  let releaseFirstRequest;
  let firstRequestSeen;
  let drafts = 0;
  const firstRequest = new Promise((resolve) => { firstRequestSeen = resolve; });
  const release = new Promise((resolve) => { releaseFirstRequest = resolve; });
  await page.route("**/v1/erp/storefront/pages/*/draft", async (route) => {
    drafts += 1;
    if (drafts === 1) { firstRequestSeen(); await release; }
    await route.continue();
  });
  try {
    await login(page);
    const hero = page.locator('ol[aria-label="模块排序"] li').filter({ hasText: "主视觉" }).first();
    await hero.getByRole("button").first().click();
    const title = page.locator("input").first();
    await title.fill("Acceptance in-flight first");
    await firstRequest;
    await title.fill("Acceptance in-flight final");
    releaseFirstRequest();
    await page.waitForFunction(() => document.querySelector('[role="status"]')?.textContent?.includes("草稿已保存"), undefined, { timeout: 15000 });
    assert.ok(drafts >= 2, `expected two real saves, received ${drafts}`);
    await page.reload({ waitUntil: "networkidle" });
    await hero.getByRole("button").first().click();
    assert.equal(await page.locator("input").first().inputValue(), "Acceptance in-flight final");
    console.log(JSON.stringify({ ok: true, drafts, persistedTitle: "Acceptance in-flight final" }));
  } finally {
    await browser.close();
  }
})().catch((error) => { console.error(error.stack || error); process.exit(1); });
