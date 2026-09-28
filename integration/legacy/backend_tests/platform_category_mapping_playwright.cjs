/* Real browser acceptance for platform CatalogAdminPage category mappings. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || "playwright");

const base = process.env.PLATFORM_MAPPING_SHOPFRONT || "http://127.0.0.1:5897";
const evidencePath = process.env.PLATFORM_MAPPING_EVIDENCE || "/private/tmp/map-platform-category-mapping/evidence.json";
const tracePath = process.env.PLATFORM_MAPPING_TRACE || "/private/tmp/map-platform-category-mapping/mapping-request-trace.json";
const password = "Str0ng!Passw0rd";
const evidence = { responses: [], assertions: [] };
fs.mkdirSync(path.dirname(evidencePath), { recursive: true });
function check(condition, message) { assert.ok(condition, message); evidence.assertions.push(message); }
function track(page) {
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("console", message => { if (message.type() === "error" && !message.text().includes("404")) errors.push(message.text()); });
  page.on("response", response => { if (response.url().includes("/v1/")) evidence.responses.push({ method: response.request().method(), status: response.status(), url: response.url() }); });
  return errors;
}
async function login(page, email) {
  await page.goto(`${base}/store/account`, { waitUntil: "domcontentloaded" });
  await page.locator("#account-email").waitFor();
  await page.locator("#account-email").fill(email);
  await page.locator("#account-password").fill(password);
  await page.locator("form").filter({ has: page.locator("#account-email") }).getByRole("button", { name: "登录", exact: true }).click();
  await page.waitForTimeout(500);
}
async function selectOption(page, label, value) {
  await page.getByRole("region", { name: "平台类目映射" }).getByLabel(label).selectOption(value);
}

(async () => {
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  try {
    const adminContext = await browser.newContext();
    const merchantContext = await browser.newContext();
    const admin = await adminContext.newPage();
    const merchant = await merchantContext.newPage();
    const errors = [...track(admin), ...track(merchant)];
    await login(admin, "mapping-admin@example.com");
    await admin.goto(`${base}/store/catalog-admin`, { waitUntil: "domcontentloaded" });
    await admin.getByRole("heading", { name: "平台商品主档审核", exact: true }).waitFor();
    await admin.getByRole("heading", { name: "平台类目映射", exact: true }).waitFor();
    const mappingRegion = admin.getByRole("region", { name: "平台类目映射" });
    await mappingRegion.getByLabel("平台类目").locator("option[value='platform-electronics']").waitFor({ state: "attached" });
    await mappingRegion.getByLabel("商家店铺").locator("option[value='mapping-a']").waitFor({ state: "attached" });
    check(await mappingRegion.getByLabel("平台类目").locator("option[value='platform-electronics']").count() === 1, "admin real GET renders platform category option");
    check(await mappingRegion.getByLabel("商家店铺").locator("option[value='mapping-a']").count() === 1, "admin real GET renders merchant shop options");
    await selectOption(admin, "平台类目", "platform-electronics");
    await selectOption(admin, "商家店铺", "mapping-a");
    await selectOption(admin, "商家类目", "mapping-a-electronics");
    const putCreate = admin.waitForResponse(r => r.request().method() === "PUT" && r.url().includes("platform-category-mappings") && r.status() === 200);
    await admin.getByRole("button", { name: "创建映射", exact: true }).click();
    await putCreate;
    const mappingList = mappingRegion.locator("div.mt-4.divide-y");
    const row = mappingList.locator(":scope > div").filter({ hasText: "platform-electronics" }).first();
    await row.getByRole("button", { name: "编辑", exact: true }).waitFor();
    check((await row.innerText()).includes("mapping-a-electronics"), "created mapping is actually displayed after PUT");
    await row.getByRole("button", { name: "编辑", exact: true }).click();
    await selectOption(admin, "商家类目", "mapping-a-accessories");
    const putUpdate = admin.waitForResponse(r => r.request().method() === "PUT" && r.url().includes("platform-category-mappings") && r.status() === 200);
    await admin.getByRole("button", { name: "更新映射", exact: true }).click();
    await putUpdate;
    await admin.locator("section").filter({ hasText: "平台类目映射" }).getByText("mapping-a-accessories", { exact: false }).waitFor();
    check((await row.locator("span").first().innerText()).includes("mapping-a-accessories"), "updated mapping display shows the persisted new merchant category");
    const aMapping = await admin.evaluate(async () => {
      const response = await fetch("/v1/shop/marketplace/platform-category-mappings?page=1&page_size=50", { headers: { Authorization: `Bearer ${localStorage.getItem("mapshop_token") || ""}` } });
      const body = await response.json();
      return body.mappings.find(mapping => mapping.merchant_tenant_id && mapping.merchant_category_id === "mapping-a-accessories");
    });
    check(Boolean(aMapping?.id), "GET exposes the persisted mapping id before DELETE");
    const bPut = await admin.evaluate(async () => {
      const response = await fetch("/v1/shop/marketplace/platform-category-mappings", { method: "PUT", headers: { "Content-Type": "application/json", Authorization: `Bearer ${localStorage.getItem("mapshop_token") || ""}` }, body: JSON.stringify({ platform_category_id: "platform-electronics", merchant_shop: "mapping-b", merchant_category_id: "mapping-b-electronics" }) });
      return { status: response.status, body: await response.json() };
    });
    check(bPut.status === 200 && Boolean(bPut.body.id), "second merchant mapping is created through the real PUT");
    await login(merchant, "mapping-a@example.com");
    await merchant.goto(`${base}/store/catalog-admin`, { waitUntil: "domcontentloaded" });
    await merchant.getByRole("alert").waitFor();
    check((await merchant.getByRole("alert").innerText()).includes("平台管理员"), "ordinary merchant receives unauthorized CatalogAdminPage response");
    const merchantDelete = await merchant.evaluate(async (mappingId) => {
      const response = await fetch(`/v1/shop/marketplace/platform-category-mappings/${mappingId}`, { method: "DELETE", headers: { Authorization: `Bearer ${localStorage.getItem("mapshop_token") || ""}` } });
      return { status: response.status, body: await response.text() };
    }, aMapping.id);
    check(merchantDelete.status === 403, `ordinary merchant cannot delete a platform mapping (${merchantDelete.status})`);
    const cross = await admin.evaluate(async () => {
      const response = await fetch("/v1/shop/marketplace/platform-category-mappings", { method: "PUT", headers: { "Content-Type": "application/json", Authorization: `Bearer ${localStorage.getItem("mapshop_token") || ""}` }, body: JSON.stringify({ platform_category_id: "platform-electronics", merchant_shop: "mapping-a", merchant_category_id: "mapping-b-electronics" }) });
      return { status: response.status, body: await response.text() };
    });
    check(cross.status === 404, `cross-merchant category write is rejected with 404 (${cross.status})`);
    const visible = await mappingRegion.innerText();
    check(!visible.includes("mapping-b-electronics"), "cross-merchant category never appears in admin mapping display");
    const deleteButton = row.getByRole("button", { name: "删除", exact: true });
    const del = admin.waitForResponse(r => r.request().method() === "DELETE" && r.url().includes("platform-category-mappings") && r.status() === 200);
    await deleteButton.click();
    await del;
    const afterA = await admin.evaluate(async () => {
      const response = await fetch("/v1/shop/marketplace/platform-category-mappings?page=1&page_size=50&_after_a=1", { headers: { Authorization: `Bearer ${localStorage.getItem("mapshop_token") || ""}` } });
      return { status: response.status, body: await response.json() };
    });
    check(afterA.status === 200 && afterA.body.mappings.length === 1 && afterA.body.mappings[0].merchant_category_id === "mapping-b-electronics", "GET after deleting merchant A retains only merchant B mapping");
    const repeatedDelete = await admin.evaluate(async (mappingId) => {
      const response = await fetch(`/v1/shop/marketplace/platform-category-mappings/${mappingId}`, { method: "DELETE", headers: { Authorization: `Bearer ${localStorage.getItem("mapshop_token") || ""}` } });
      return response.status;
    }, aMapping.id);
    check(repeatedDelete === 404, `repeated DELETE is an explicit not-found (${repeatedDelete})`);
    const bDelete = await admin.evaluate(async (mappingId) => {
      const response = await fetch(`/v1/shop/marketplace/platform-category-mappings/${mappingId}`, { method: "DELETE", headers: { Authorization: `Bearer ${localStorage.getItem("mapshop_token") || ""}` } });
      return response.status;
    }, bPut.body.id);
    check(bDelete === 200, "remaining merchant B mapping is deleted through the real DELETE");
    const refreshedMappings = await admin.evaluate(async () => {
      const response = await fetch("/v1/shop/marketplace/platform-category-mappings?page=1&page_size=50&_after_all=1", { headers: { Authorization: `Bearer ${localStorage.getItem("mapshop_token") || ""}` } });
      return { status: response.status, body: await response.json() };
    });
    check(refreshedMappings.status === 200 && Array.isArray(refreshedMappings.body.mappings) && refreshedMappings.body.mappings.length === 0, "GET after all DELETE operations returns an empty mapping list");
    await admin.reload({ waitUntil: "domcontentloaded" });
    await admin.getByRole("heading", { name: "平台类目映射", exact: true }).waitFor();
    await admin.getByText("暂无映射。", { exact: true }).waitFor();
    check((await mappingRegion.innerText()).includes("暂无映射"), "DELETE removes mappings and actual UI shows empty state after reload");
    const trace = { requests: JSON.parse(fs.readFileSync(tracePath, "utf8")) };
    evidence.mappingTrace = trace.requests;
    check(trace.requests.some(request => request.method === "DELETE" && request.status === 200 && request.db_mapping_count === 1), "request trace records committed DELETE with the other merchant row remaining");
    check(trace.requests.some(request => request.method === "DELETE" && request.status === 200 && request.db_mapping_count === 0), "request trace records committed final DELETE with zero database rows");
    check(errors.length === 0, `no browser runtime errors: ${JSON.stringify(errors)}`);
    const failures = evidence.responses.filter(r => r.status >= 400 && ![403, 404].includes(r.status));
    assert.deepEqual(failures, [], `unexpected non-isolation ERP responses: ${JSON.stringify(failures)}`);
    await admin.screenshot({ path: evidencePath.replace(/\.json$/, ".png"), fullPage: true });
    console.log(JSON.stringify({ ok: true, ...evidence }, null, 2));
  } finally {
    fs.writeFileSync(evidencePath, JSON.stringify(evidence, null, 2));
    await browser.close();
  }
})().catch(error => { console.error(error.stack || error); process.exitCode = 1; });
