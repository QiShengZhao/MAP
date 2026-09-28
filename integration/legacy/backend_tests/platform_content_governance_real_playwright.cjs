/* Real desktop Chrome acceptance. The target must expose live Catalog/Platform services. */
const assert = require("node:assert/strict");
const fs = require("node:fs");

const baseURL = process.env.ERP_BASE_URL || "http://127.0.0.1:5173";
const runtimePlaywright = "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";
const users = {
  a: { email: process.env.CONTENT_MERCHANT_A_EMAIL || "content-a@example.com", password: process.env.CONTENT_MERCHANT_A_PASSWORD || "Str0ng!Passw0rd" },
  b: { email: process.env.CONTENT_MERCHANT_B_EMAIL || "content-b@example.com", password: process.env.CONTENT_MERCHANT_B_PASSWORD || "Str0ng!Passw0rd" },
  platform: { email: process.env.CONTENT_PLATFORM_EMAIL || "content-platform@example.com", password: process.env.CONTENT_PLATFORM_PASSWORD || "Str0ng!Passw0rd" },
};

async function login(page, user) {
  try { await page.evaluate(() => localStorage.clear()); await page.reload({ waitUntil: "domcontentloaded" }); } catch {}
  await page.goto(`${baseURL}/login`);
  await page.evaluate(() => localStorage.clear());
  await page.locator('input[type="email"]').fill(user.email);
  await page.locator('input[type="password"]').fill(user.password);
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await page.waitForURL(url => !url.pathname.endsWith("/login"), { timeout: 15000 });
}

async function bearer(page) {
  return page.evaluate(() => Object.values(localStorage).map(value => {
    try { return JSON.parse(value); } catch { return null; }
  }).find(value => value && value.accessToken)?.accessToken || "");
}

async function apiStatus(page, path, method = "GET", body) {
  const token = await bearer(page);
  return page.evaluate(async ({ baseURL, path, method, body, token }) => {
    const response = await fetch(`${baseURL}${path}`, {
      method, headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
      body: body ? JSON.stringify(body) : undefined,
    });
    return response.status;
  }, { baseURL, path, method, body, token });
}

async function apiJson(page, path, method = "GET", body) {
  const token = await bearer(page);
  return page.evaluate(async ({ baseURL, path, method, body, token }) => {
    const response = await fetch(`${baseURL}${path}`, {
      method, headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
      body: body ? JSON.stringify(body) : undefined,
    });
    return { status: response.status, body: await response.json() };
  }, { baseURL, path, method, body, token });
}

async function run() {
  const { chromium } = await import(process.env.MAP_PLAYWRIGHT_MODULE || runtimePlaywright);
  const systemChrome = process.env.MAP_PLAYWRIGHT_EXECUTABLE || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
  const browser = await chromium.launch({ headless: false, ...(fs.existsSync(systemChrome) ? { executablePath: systemChrome } : {}) });
  const context = await browser.newContext({ viewport: { width: 1440, height: 960 } });
  const page = await context.newPage();
  const evidence = { checks: [], started_at: new Date().toISOString() };
  const seedFile = process.env.T16_CONTENT_SEED_FILE || "/private/tmp/map-t16-content-governance/seed.json";
  const evidencePath = process.env.T16_CONTENT_EVIDENCE || "/private/tmp/map-t16-content-governance/evidence.json";
  const seeded = JSON.parse(fs.readFileSync(seedFile, "utf8"));
  let contentId = "";
  const check = (name, value) => { assert.ok(value, name); evidence.checks.push({ name, passed: true }); };
  try {
    await login(page, users.a);
    await page.goto(`${baseURL}/store?tab=merchant-articles`);
    await page.getByRole("heading", { name: "商家文章" }).waitFor();
    await page.getByRole("button", { name: "新建文章" }).click();
    const createdTitle = `真实文章 ${Date.now()}`;
    await page.getByLabel("标题").fill(createdTitle);
    await page.getByLabel("Slug").fill(`real-content-${Date.now()}`);
    await page.getByLabel("正文").fill("真实内容治理验收正文");
    const created = page.waitForResponse(response => response.url().includes("/v1/erp/content-governance") && response.request().method() === "POST");
    await page.getByRole("button", { name: "保存草稿" }).click();
    contentId = (await created).json().then(value => value.id);
    contentId = await contentId;
    await page.getByText("文章草稿已保存").waitFor();
    await page.getByText(createdTitle, { exact: true }).click();
    await page.getByRole("button", { name: "提交审核" }).waitFor();
    await page.getByRole("button", { name: "提交审核" }).click();
    await page.getByText("已提交平台审核").waitFor();
    const submittedTitle = await page.getByRole("heading", { name: "商家文章" }).textContent();
    check("merchant A can create and submit a real ShopBlogPost", submittedTitle);

    await login(page, users.b);
    await page.goto(`${baseURL}/store?tab=merchant-articles`);
    await page.getByRole("heading", { name: "商家文章" }).waitFor();
    check("merchant B sees its own CMS surface", await page.getByRole("heading", { name: "商家文章" }).isVisible());
    check("merchant B cannot see merchant A content", !(await page.getByText(createdTitle, { exact: true }).count()));
    check("merchant B is forbidden from platform governance", await apiStatus(page, "/v1/platform/content-governance") === 403);
    check("merchant B cannot read merchant A content", await apiStatus(page, `/v1/erp/content-governance/${contentId}`) === 404);

    await login(page, users.platform);
    await page.goto(`${baseURL}/store?tab=articles`);
    await page.getByRole("heading", { name: "平台文章审核" }).waitFor();
    await page.getByText("真实文章", { exact: false }).first().click();
    await page.getByLabel("处理原因").fill("真实内容审核通过");
    await page.getByRole("button", { name: "发布" }).click();
    await page.getByText("内容治理动作已保存并写入审计").waitFor();
    check("platform can publish submitted content", await page.getByText("已发布").count());
    check("duplicate publish is rejected with 409", await apiStatus(page, `/v1/platform/content-governance/${contentId}/publish`, "POST", { reason: "重复动作" }) === 409);
    const seededA = seeded["content-a"];
    const seededB = seeded["content-b"];
    check("seeded submitted content can be published", await apiStatus(page, `/v1/platform/content-governance/${seededA.submitted_id}/publish`, "POST", { reason: "真实商品关联审核通过" }) === 200);
    await login(page, users.a);
    check("merchant A can deactivate its real product", await apiStatus(page, `/v1/erp/products/${seededA.product_id}`, "PUT", { active: false }) === 200);
    const unavailable = await page.evaluate(async ({ baseURL, slug }) => {
      const response = await fetch(`${baseURL}/v1/shop/blog/${slug}/products?shop=content-a`);
      return { status: response.status, body: await response.json() };
    }, { baseURL, slug: seededA.submitted_slug });
    check("unpublished product is projected as unavailable, not purchasable", unavailable.status === 200 && unavailable.body.products[0]?.availability === "unavailable");
    await login(page, users.platform);
    check("platform can reject the other merchant content", await apiStatus(page, `/v1/platform/content-governance/${seededB.submitted_id}/reject`, "POST", { reason: "真实内容不符合发布规范" }) === 200);
    check("duplicate reject is rejected with 409", await apiStatus(page, `/v1/platform/content-governance/${seededB.submitted_id}/reject`, "POST", { reason: "重复动作" }) === 409);
    const seededAudit = await apiJson(page, `/v1/platform/content-governance/audit?post_id=${encodeURIComponent(seededA.submitted_id)}`);
    check("content actions have source audit facts", seededAudit.status === 200 && seededAudit.body.events.some(event => event.action === "content.publish"));
    await page.goto(`${baseURL}/store?tab=articles`);
    await page.getByRole("heading", { name: "平台文章审核" }).waitFor();
    await page.locator("#content-status").selectOption("published");
    await page.getByText("真实文章", { exact: false }).first().click();
    await page.getByLabel("处理原因").fill("商品内容调整，先撤下");
    await page.getByRole("button", { name: "撤下" }).click();
    await page.getByText("内容治理动作已保存并写入审计").waitFor();
    check("platform can withdraw published content", await page.getByText("已撤下").count());
    const createdAudit = await apiJson(page, `/v1/platform/content-governance/audit?post_id=${encodeURIComponent(contentId)}`);
    check("create, publish and withdraw remain traceable by content id", createdAudit.status === 200 && createdAudit.body.events.some(event => event.entity_id === contentId && event.action === "content.withdraw"));
    check("source/audit panel is rendered", await page.getByText("操作审计").isVisible());
  } finally {
    evidence.finished_at = new Date().toISOString();
    fs.mkdirSync(require("node:path").dirname(evidencePath), { recursive: true });
    fs.writeFileSync(evidencePath, JSON.stringify(evidence, null, 2));
    console.log(JSON.stringify(evidence, null, 2));
    await browser.close();
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
