/* T03 ERP-only preview reliability evidence. Requires a real isolated API and ERP Vite service. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright");

const origin = process.env.T03_ERP_BASE || "http://127.0.0.1:15208";
const evidencePath = process.env.T03_ERP_PREVIEW_EVIDENCE || `/private/tmp/map-t03-erp-preview-${Date.now()}.json`;
const evidence = { origin, scope: "desktop ERP editor with buyer Shopfront mobile preview", viewport: { width: 1440, height: 1000 }, assertions: [], responses: [], errors: [], expectedFailures: [], verified: false };
const check = (name) => { evidence.assertions.push(name); console.log("PASS", name); };

async function login(page) {
  await page.goto(`${origin}/login`, { waitUntil: "domcontentloaded" });
  await page.locator("#erp-email").fill("storefront-merchant@example.com");
  await page.locator("#erp-password").fill("Str0ng!Passw0rd");
  const response = page.waitForResponse((item) => item.url().includes("/v1/auth/login"));
  await page.getByRole("button", { name: "登录", exact: true }).last().click({ force: true });
  assert.equal((await response).status(), 200);
  await page.waitForURL((url) => url.pathname !== "/login");
  await page.goto(`${origin}/store/design`, { waitUntil: "domcontentloaded" });
  await page.getByRole("heading", { name: "店铺装修", exact: true }).waitFor({ timeout: 15000 });
  await page.waitForFunction(() => !document.body.innerText.includes("正在读取当前店铺的装修草稿") && !document.body.innerText.includes("正在发现当前店铺页面"), undefined, { timeout: 15000 });
}

async function authJson(page, path, init = {}) {
  return page.evaluate(async ({ path, init }) => {
    const session = JSON.parse(localStorage.getItem("map.erp.session") || "{}");
    const response = await fetch(path, { ...init, headers: { ...(init.headers || {}), authorization: `Bearer ${session.accessToken}`, "content-type": "application/json" } });
    return { status: response.status, body: await response.text() };
  }, { path, init });
}

(async () => {
  const browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--no-proxy-server", "--proxy-bypass-list=<-loopback>"] });
  try {
    const page = await browser.newPage({ viewport: evidence.viewport });
    let revoked = false;
    let previewPayload = null;
    page.on("pageerror", (error) => evidence.errors.push(`page:${error.message}`));
    page.on("console", (message) => { if (message.type() !== "error") return; const text = message.text(); if (/Failed to load resource.*404|404 \(\)|frame-ancestors/.test(text)) evidence.expectedFailures.push(`console:${text}`); else evidence.errors.push(`console:${text}`); });
    page.on("response", async (response) => {
      if (!/\/v1\/(erp\/storefront|shop\/storefront\/previews)/.test(response.url())) return;
      evidence.responses.push({ status: response.status(), method: response.request().method(), url: response.url(), contentType: response.headers()["content-type"] || "" });
      if (response.request().method() === "POST" && /\/preview$/.test(response.url()) && response.status() === 200) {
        try { previewPayload = await response.json(); } catch { /* evidence assertion below catches a missing payload */ }
      }
    });

    await login(page);
    const workspace = await page.evaluate(async () => {
      const session = JSON.parse(localStorage.getItem("map.erp.session") || "{}");
      const headers = { authorization: `Bearer ${session.accessToken}` };
      const pages = await (await fetch("/v1/erp/storefront/pages", { headers })).json();
      const selected = pages.pages?.[0];
      if (!selected) throw new Error("isolated real API returned no storefront page");
      return { page: selected, pages };
    });
    const legalModules = [{ id: `t03-preview-hero-${Date.now()}`, type: "hero", config: { title: "T03 buyer preview ready", subtitle: "Real preview snapshot", image_url: "", cta_url: "" }, visibility: { enabled: true, countries: [] } }];
    const draft = await page.evaluate(async ({ pageId, modules }) => {
      const session = JSON.parse(localStorage.getItem("map.erp.session") || "{}");
      const headers = { authorization: `Bearer ${session.accessToken}` };
      const current = await (await fetch(`/v1/erp/storefront/pages/${pageId}/workspace`, { headers })).json();
      const response = await fetch(`/v1/erp/storefront/pages/${pageId}/draft`, { method: "PUT", headers: { ...headers, "content-type": "application/json" }, body: JSON.stringify({ base_revision: current.draft.revision, schema_version: current.draft.schema_version, template: current.draft.template, modules }) });
      return { status: response.status, body: await response.text() };
    }, { pageId: workspace.page.id, modules: legalModules });
    assert.equal(draft.status, 200, draft.body);
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.locator('ol[aria-label="模块排序"] li').first().waitFor({ timeout: 15000 });
    await page.getByRole("button", { name: "移动", exact: true }).click();
    await page.getByRole("button", { name: "预览", exact: true }).click();
    const iframe = page.locator('iframe[title="店铺草稿预览"]');
    await iframe.waitFor({ timeout: 15000 });
    const previewFrame = page.frames().find((frame) => frame !== page.mainFrame() && frame.url().includes("/v1/shop/storefront/previews/"));
    assert.ok(previewFrame, "real preview frame exists");
    await previewFrame.waitForFunction(() => {
      const text = document.body?.textContent || "";
      return !!document.querySelector("[data-storefront-preview]") || (!!document.querySelector("main") && !/Loading storefront preview…?/.test(text));
    }, undefined, { timeout: 15000 });
    assert.match(await previewFrame.locator("body").innerText(), /T03 buyer preview ready/);
    check("real preview preflight and frame render buyer content successfully");
    assert.ok(evidence.responses.some((item) => item.method === "POST" && item.status === 200 && /\/preview$/.test(item.url)));
    assert.ok(evidence.responses.some((item) => item.method === "GET" && item.status === 200 && /\/frame$/.test(item.url)));
    assert.ok(evidence.responses.some((item) => item.method === "GET" && item.status === 200 && /\/previews\/[^/]+$/.test(item.url)));
    check("real POST, HTML frame GET, and snapshot GET all return 200");
    assert.equal(await page.locator("div.w-\\[390px\\]").count(), 1);
    check("390px is buyer Shopfront preview inside desktop ERP, not mobile ERP");

    assert.ok(previewPayload?.preview_id, "real preview response has an id");
    const revoke = await authJson(page, `/v1/erp/storefront/pages/${workspace.page.id}/previews/${encodeURIComponent(previewPayload.preview_id)}`, { method: "DELETE" });
    assert.equal(revoke.status, 200, revoke.body);
    revoked = true;
    await iframe.evaluate((element) => { element.src = element.src; });
    await page.getByText("买家预览暂不可用，未显示旧内容。", { exact: true }).waitFor({ timeout: 15000 });
    assert.equal(await page.getByTestId("storefront-preview-reload").isVisible(), true);
    check("revoked real preview enters an explicit fail-closed retry state");

    await page.reload({ waitUntil: "domcontentloaded" });
    await page.locator('ol[aria-label="模块排序"] li').first().waitFor({ timeout: 15000 });
    assert.equal(await page.locator('iframe[title="店铺草稿预览"]').count(), 0);
    assert.doesNotMatch(await page.locator("body").innerText(), /Loading storefront preview/);
    check("editor reload clears stale frame state without a permanent loading shell");

    const second = await page.evaluate(async ({ siteId }) => {
      const session = JSON.parse(localStorage.getItem("map.erp.session") || "{}");
      const response = await fetch("/v1/erp/storefront/pages", { method: "POST", headers: { authorization: `Bearer ${session.accessToken}`, "content-type": "application/json" }, body: JSON.stringify({ site_id: siteId, slug: `t03-switch-${Date.now()}`, title: "T03 Switch Page", template: "product_grid" }) });
      return { status: response.status, body: await response.text() };
    }, { siteId: workspace.pages.site.id });
    assert.equal(second.status, 200, second.body);
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.locator('select[aria-label="选择店铺页面"]').selectOption({ label: "T03 Switch Page" });
    await page.waitForFunction(() => !document.body.innerText.includes("正在读取当前店铺的装修草稿") && !document.body.innerText.includes("正在发现当前店铺页面"), undefined, { timeout: 15000 });
    assert.doesNotMatch(await page.locator("body").innerText(), /Loading storefront preview/);
    check("real page switch removes the previous preview and does not retain loading state");
    assert.deepEqual(evidence.errors, [], JSON.stringify(evidence.errors));
    check("ERP desktop page and frame have no unexpected console or page errors");
    await page.screenshot({ path: `/private/tmp/map-t03-erp-preview-${Date.now()}.png`, fullPage: true });
    evidence.verified = true;
  } finally {
    fs.writeFileSync(evidencePath, JSON.stringify(evidence, null, 2));
    await browser.close();
  }
})().catch((error) => { evidence.failure = String(error); fs.writeFileSync(evidencePath, JSON.stringify(evidence, null, 2)); console.error(error.stack || error); process.exitCode = 1; });
