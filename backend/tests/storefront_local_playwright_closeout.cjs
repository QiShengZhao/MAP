/* Final Playwright-only closeout for the existing isolated storefront page. */
const assert = require("node:assert/strict");
const { chromium } = require("playwright");

const ERP = "http://127.0.0.1:5175";
const credentials = { email: "storefront-merchant@example.com", password: "Str0ng!Passw0rd" };
const responses = [];
const pageErrors = [];

function observe(page) {
  page.on("pageerror", (error) => pageErrors.push({ message: error.message, stack: error.stack }));
  page.on("console", (message) => {
    if (message.type() === "error" && !message.text().includes("404 (Not Found)")) pageErrors.push({ message: message.text() });
  });
  page.on("response", (response) => {
    if (response.url().includes("/v1/erp/storefront") || response.url().includes("/v1/shop/storefront/previews")) {
      responses.push({ status: response.status(), method: response.request().method(), url: response.url(), contentType: response.headers()["content-type"] });
    }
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

async function selectHero(page) {
  const hero = page.locator('ol[aria-label="模块排序"] li').filter({ hasText: "主视觉" }).first();
  await hero.getByRole("button").first().click();
  await page.locator("input").first().waitFor();
}

async function setTitleAndSave(page, title) {
  const saved = page.waitForResponse((response) => response.request().method() === "PUT" && response.url().includes("/v1/erp/storefront/pages/") && response.url().endsWith("/draft") && response.status() === 200);
  await page.locator("input").first().fill(title);
  await saved;
  await page.waitForFunction(() => document.querySelector('[role="status"]')?.textContent?.includes("草稿已保存"), undefined, { timeout: 10000 });
}

(async () => {
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  try {
    const editor = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
    observe(editor);
    await login(editor);
    assert.equal(editor.url(), `${ERP}/store/design`);
    await selectHero(editor);
    await setTitleAndSave(editor, "Acceptance iframe hero");

    // The iframe must load the real backend HTML frame and then its real shopfront bundle.
    const frameResponse = editor.waitForResponse((response) => response.url().includes("/v1/shop/storefront/previews/") && response.url().endsWith("/frame"));
    await editor.getByRole("button", { name: "预览", exact: true }).click();
    const previewResponse = await frameResponse;
    assert.match(previewResponse.headers()["content-type"] ?? "", /^text\/html/);
    assert.match(previewResponse.headers()["content-security-policy"] ?? "", /frame-ancestors 'self'/);
    assert.equal(previewResponse.headers()["x-frame-options"], undefined);
    const iframe = editor.locator('iframe[title="店铺草稿预览"]');
    await iframe.waitFor();
    await editor.waitForFunction(() => Array.from(document.querySelectorAll("iframe")).some((element) => element.getAttribute("src")?.includes("/v1/shop/storefront/previews/")));
    await editor.waitForTimeout(1000);
    const previewFrame = editor.frames().find((frame) => frame !== editor.mainFrame() && frame.url().includes("/v1/shop/storefront/previews/"));
    assert.ok(previewFrame, "preview must remain in the real frame route");
    await previewFrame.waitForFunction(() => document.body.innerText.includes("Acceptance iframe hero"), undefined, { timeout: 15000 });
    const previewText = await previewFrame.locator("body").innerText();
    assert.match(previewText, /Acceptance iframe hero/);
    assert.doesNotMatch(previewText.trim(), /^\{/);
    await editor.screenshot({ path: "/private/tmp/map-storefront-preview-rendered-in-erp.png", fullPage: true });

    // Restore the original release through the rendered historical release control.
    const releaseOne = editor.locator("span").filter({ hasText: /^修订 1(?:\s|·|$)/ }).first();
    await releaseOne.waitFor({ timeout: 10000 });
    const restoreResponse = editor.waitForResponse((response) => response.request().method() === "POST" && response.url().endsWith("/restore") && response.status() === 200);
    await releaseOne.locator("xpath=following-sibling::div").getByRole("button", { name: "恢复", exact: true }).click();
    await restoreResponse;
    await editor.getByText("已从选定发布版本恢复。", { exact: true }).waitFor({ timeout: 10000 });

    // Schedule an immutable draft publish with a real restore-release target.
    await editor.getByRole("button", { name: "定时发布", exact: true }).first().click();
    const datetimeInputs = editor.locator('input[type="datetime-local"]');
    await datetimeInputs.first().fill("2030-01-02T03:04");
    await editor.locator("select").last().selectOption("1");
    await datetimeInputs.nth(1).fill("2030-01-03T03:04");
    const scheduleResponse = editor.waitForResponse((response) => response.request().method() === "POST" && response.url().endsWith("/schedule") && response.status() === 200);
    await editor.getByRole("button", { name: "确认排期", exact: true }).click();
    await scheduleResponse;
    await editor.waitForFunction(() => document.body.innerText.includes("已排期至"), undefined, { timeout: 10000 });

    // Make a stale browser page write after another browser page saves a newer revision.
    const stale = await browser.newPage();
    observe(stale);
    await login(stale);
    await selectHero(editor);
    await selectHero(stale);
    await setTitleAndSave(editor, "Acceptance conflict winner");
    await stale.locator("input").first().fill("Acceptance conflict loser");
    await stale.waitForFunction(() => document.body.innerText.includes("检测到其他编辑者的改动"), undefined, { timeout: 10000 });
    assert.ok(responses.some(({ status, url }) => status === 409 && url.endsWith("/draft")), "stale editor must receive a real draft 409");
    await stale.getByRole("button", { name: "加载服务端版本", exact: true }).click();
    await stale.waitForFunction(() => !document.body.innerText.includes("检测到其他编辑者的改动"), undefined, { timeout: 10000 });
    await stale.screenshot({ path: "/private/tmp/map-storefront-conflict-resolved.png", fullPage: true });

    const failures = responses.filter(({ status }) => status >= 400 && status !== 409);
    assert.deepEqual(failures, [], JSON.stringify(failures, null, 2));
    assert.equal(pageErrors.length, 0, JSON.stringify(pageErrors, null, 2));
    console.log(JSON.stringify({ ok: true, responses, screenshots: ["/private/tmp/map-storefront-preview-rendered-in-erp.png", "/private/tmp/map-storefront-conflict-resolved.png"] }, null, 2));
  } finally {
    await browser.close();
  }
})().catch((error) => { console.error(error.stack || error); process.exit(1); });
