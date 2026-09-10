import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || "playwright");
const base = process.env.SKU_UI_BASE || "http://127.0.0.1:5186";
assert(["localhost", "127.0.0.1"].includes(new URL(base).hostname), "UI fixtures must run locally");
const browser = await chromium.launch({ headless: true, ...(process.env.SKU_UI_CHROME ? { executablePath: process.env.SKU_UI_CHROME } : {}) });
const page = await browser.newPage({ viewport: { width: 1440, height: 1050 } });
const errors = [];
page.on("pageerror", (error) => errors.push(error.message));
const product = {
  id: "sku-ui-fixture", name: "SKU UI 测试商品（非业务数据）", price_cents: 1200, currency: "USD",
  category_id: "fixture-category", stock: 20, safety_stock: 5, active: true, option_names: [],
  variant_count: 0, active_variant_count: 0, variant_stock: 0, image_url: "", storefront_ready: false,
  source_channel: "self", replenishment: "low", listing_status: "not_listed", stock_source: "spu",
  description: "零售商品详情夹具", names: { en: "Retail fixture" }, descriptions: { en: "Retail description" },
  weight_g: 200, purchase_price_cents: 800,
};
let variants = [];
const writes = [];
const productWrites = [];
let rejectSubmission = true;
let rejectDetail = false;
await page.addInitScript(() => localStorage.setItem("map.erp.session", JSON.stringify({
  accessToken: "local-ui-fixture-only", refreshToken: "", tenantId: "fixture", role: "owner",
  tenants: [{ id: "fixture", name: "UI 测试", role: "owner" }], userEmail: "fixture@example.invalid",
})));
await page.route("**/v1/**", async (route) => {
  const pathname = new URL(route.request().url()).pathname;
  if (pathname === `/v1/erp/products/${product.id}` && route.request().method() === "PUT") {
    const body = route.request().postDataJSON();
    productWrites.push(body);
    Object.assign(product, body);
    return route.fulfill({ json: { ok: true } });
  }
  if (pathname.endsWith("/variants/matrix")) {
    const body = route.request().postDataJSON();
    writes.push(body);
    if (rejectSubmission) return route.fulfill({ status: 409, json: { detail: "测试冲突：SKU 已存在" } });
    variants = body.variants.map((row, index) => ({ ...row, id: `fixture-${index}` }));
    product.option_names = body.option_names;
    product.variant_count = variants.length;
    return route.fulfill({ json: { ok: true, created: variants.length, variants } });
  }
  if (route.request().method() !== "GET") {
    assert(!pathname.includes("/products"), `Unexpected product write: ${pathname}`);
    return route.fulfill({ json: { ok: true } });
  }
  if (pathname === "/v1/erp/products") return route.fulfill({ json: { total: 1, items: [product] } });
  if (pathname === `/v1/erp/products/${product.id}`) return rejectDetail
    ? route.fulfill({ status: 404, json: { detail: "Fixture product not found" } })
    : route.fulfill({ json: { product, variants, images: [], channels: [] } });
  if (pathname === "/v1/erp/categories") return route.fulfill({ json: { categories: [{ id: "fixture-category", name: "测试分类" }] } });
  if (pathname === "/v1/erp/suppliers") return route.fulfill({ json: { suppliers: [], total: 0 } });
  return route.fulfill({ json: { items: [], unread_count: 0 } });
});

try {
  await page.goto(`${base}/stock`);
  assert.equal(await page.getByRole("link", { name: "B2B 定价", exact: true }).count(), 0);
  await page.getByPlaceholder("搜索商品名…").fill("测试");
  await page.getByRole("button", { name: "管理 SPU / SKU" }).click();
  assert.equal(new URL(page.url()).searchParams.get("product_id"), product.id);
  const sections = page.getByRole("navigation", { name: "商品管理分区" });
  await page.getByRole("button", { name: "编辑", exact: true }).click();
  const nameInput = page.getByRole("textbox", { name: "商品名", exact: true });
  assert.equal(await nameInput.inputValue(), product.name);
  await nameInput.fill("分区切换不丢失的零售商品草稿");
  await sections.getByRole("button", { name: "商品图册", exact: true }).click();
  await page.getByText("暂无图片，点击右上角上传", { exact: true }).waitFor();
  await sections.getByRole("button", { name: "基本信息", exact: true }).click();
  assert.equal(await nameInput.inputValue(), "分区切换不丢失的零售商品草稿");
  const refreshed = page.waitForResponse((response) => new URL(response.url()).pathname === `/v1/erp/products/${product.id}`);
  await page.getByRole("button", { name: "刷新商品", exact: true }).click();
  await refreshed;
  assert.equal(await nameInput.inputValue(), "分区切换不丢失的零售商品草稿");
  page.once("dialog", (dialog) => dialog.dismiss());
  await page.getByRole("button", { name: "返回商品列表", exact: true }).click();
  assert.equal(new URL(page.url()).searchParams.get("product_id"), product.id);
  await page.getByRole("button", { name: "取消", exact: true }).click();
  await sections.getByRole("button", { name: /^SKU 规格/ }).click();
  await page.getByRole("button", { name: "批量构建 SKU" }).click();
  await page.getByLabel("维度 1 的选项", {exact:true}).fill("黑色,白色");
  await page.getByLabel("维度 2 的选项", {exact:true}).fill("S,M,L");
  await page.getByRole("button", { name: "2 · 生成预览" }).click();
  const matrix = page.locator("fieldset").filter({has:page.getByRole("button", {name:"2 · 生成预览"})});
  assert.equal(await matrix.getByRole("textbox", { name: "SKU 编码", exact: true }).count(), 6);
  assert.equal(writes.length, 0);
  const firstSku = matrix.getByRole("textbox", { name: "SKU 编码", exact: true }).first();
  const secondSku = matrix.getByRole("textbox", { name: "SKU 编码", exact: true }).nth(1);
  const originalSecond = await secondSku.inputValue();
  await secondSku.fill(await firstSku.inputValue());
  assert(await page.getByRole("button", { name: "3 · 提交 6 个 SKU" }).isDisabled());
  await secondSku.fill(originalSecond);
  await matrix.getByRole("spinbutton", { name: "库存", exact: true }).first().fill("-1");
  assert(await page.getByRole("button", { name: "3 · 提交 6 个 SKU" }).isDisabled());
  await matrix.getByRole("spinbutton", { name: "库存", exact: true }).first().fill("20");
  await sections.getByRole("button", { name: "基本信息", exact: true }).click();
  await sections.getByRole("button", { name: /^SKU 规格/ }).click();
  assert.equal(await secondSku.inputValue(), originalSecond);
  if (process.env.SKU_UI_SCREENSHOT) {
    await matrix.scrollIntoViewIfNeeded();
    await page.screenshot({ path: process.env.SKU_UI_SCREENSHOT });
  }
  await page.getByRole("button", { name: "3 · 提交 6 个 SKU" }).click();
  await page.getByRole("alert").filter({ hasText: "测试冲突：SKU 已存在" }).waitFor();
  assert.equal(await firstSku.inputValue(), writes[0].variants[0].sku);
  assert.equal(writes.length, 1);
  rejectSubmission = false;
  await page.getByRole("button", { name: "3 · 提交 6 个 SKU" }).click();
  await page.getByText("已生成 6 个 SKU", { exact: true }).waitFor();
  assert.equal(writes.length, 2);
  assert.equal(writes[1].variants.length, 6);
  await page.getByPlaceholder("搜索 SKU 或规格值…").fill(originalSecond);
  await page.getByText("显示 1 / 6", { exact: true }).waitFor();
  await page.getByRole("button", { name: "返回商品列表", exact: true }).click();
  assert.equal(await page.getByPlaceholder("搜索商品名…").inputValue(), "测试");
  await page.goBack();
  await page.getByRole("heading", { name: "SKU 规格矩阵（6）", exact: true }).waitFor();
  assert.equal(await page.getByPlaceholder("搜索 SKU 或规格值…").inputValue(), "");
  await page.reload();
  await page.getByRole("heading", { name: "SKU 规格矩阵（6）", exact: true }).waitFor();
  assert.equal(new URL(page.url()).searchParams.get("section"), "sku");
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForFunction(() => document.querySelector("aside").getBoundingClientRect().right <= 1);
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
  if (process.env.SKU_UI_MOBILE_SCREENSHOT) await page.screenshot({ path: process.env.SKU_UI_MOBILE_SCREENSHOT, animations: "disabled" });
  await page.setViewportSize({ width: 1440, height: 1050 });
  await page.goto(`${base}/stock?product_id=${product.id}&section=overview`);
  await page.getByRole("button", { name: "编辑", exact: true }).click();
  assert.equal(await nameInput.inputValue(), product.name);
  assert.equal(await page.getByRole("spinbutton", { name: "商品售价（分）", exact: true }).inputValue(), "1200");
  await page.getByRole("textbox", { name: "商品描述", exact: true }).fill("直接链接编辑商品描述");
  await page.getByRole("button", { name: "保存", exact: true }).click();
  await page.getByText("商品信息已更新", { exact: true }).waitFor();
  assert.equal(productWrites.length, 1);
  assert.equal(productWrites[0].name, product.name);
  assert.equal(productWrites[0].description, "直接链接编辑商品描述");
  assert.equal(productWrites[0].price_cents, 1200);
  assert.equal(productWrites[0].category_id, "fixture-category");
  assert.deepEqual(productWrites[0].names, { en: "Retail fixture" });
  rejectDetail = true;
  await page.reload();
  await page.getByText("商品加载失败，商品可能已删除或当前账号无权访问。请重试或返回列表。", { exact: true }).waitFor();
  assert.equal(await page.getByRole("button", { name: "编辑", exact: true }).count(), 0);
  rejectDetail = false;
  await page.getByRole("button", { name: "重试", exact: true }).click();
  await page.getByRole("button", { name: "编辑", exact: true }).waitFor();
  assert.deepEqual(errors, []);
  console.log("Retail product workspace fixtures passed: sections and draft retention, back confirmation, list filter retention, browser history, reload/deep-link editing, 404/retry, SKU preview/no-write, duplicates, negative inventory, failure retention, one batch request, search, mobile overflow");
} finally {
  await browser.close();
}
