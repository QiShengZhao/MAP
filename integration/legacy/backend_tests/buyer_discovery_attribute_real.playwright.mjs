import assert from "node:assert/strict";
import fs from "node:fs";
import { chromium } from "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";

const base = process.env.SHOPFRONT_URL || "http://127.0.0.1:5900";
const evidence = { viewports: [], errors: [] };

function catalogResponse(response, path) {
  return response.url().includes(path) && response.request().method() === "GET";
}

async function firstRealOption(select) {
  await select.waitFor();
  const options = await select.locator("option").evaluateAll((nodes) => nodes
    .map((node) => ({ value: node.value, label: node.textContent || "" }))
    .filter((option) => option.value));
  assert.ok(options.length, `server returned at least one real attribute option: ${await select.evaluate((node) => node.outerHTML)}`);
  return options[0].value;
}

async function cardCount(page) {
  return page.locator(".marketplace-product-card").count();
}

async function exercise(viewport) {
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  const context = await browser.newContext({ viewport });
  const page = await context.newPage();
  page.on("pageerror", (error) => evidence.errors.push(String(error)));
  page.on("console", (message) => {
    if (message.type() === "error") evidence.errors.push(message.text());
  });
  const record = { viewport, search: {}, category: {} };
  try {
    let response = await Promise.all([
      page.waitForResponse((item) => catalogResponse(item, "/v1/shop/marketplace/products")),
      page.goto(`${base}/store/search?q=T09&in_stock=true&page=2`, { waitUntil: "domcontentloaded" }),
    ]).then(([item]) => item);
    let payload = await response.json();
    assert.equal(payload.page, 2);
    assert.ok(payload.total > 0);
    assert.ok(Array.isArray(payload.facets?.attributes));
    await page.waitForFunction(() => document.querySelectorAll(".marketplace-product-card").length > 0);
    assert.ok(await cardCount(page) > 0);
    const keySelect = page.getByLabel("类目属性 / Attribute");
    const key = await firstRealOption(keySelect);
    await keySelect.selectOption(key);
    await page.waitForFunction(() => document.querySelectorAll('select[aria-label="属性值 / Value"] option[value]:not([value=""])').length > 0);
    const valueSelect = page.getByLabel("属性值 / Value");
    const value = await firstRealOption(valueSelect);
    response = await Promise.all([
      page.waitForResponse((item) => catalogResponse(item, "/v1/shop/marketplace/products")
        && item.url().includes(`attribute_key=${encodeURIComponent(key)}`)
        && item.url().includes(`attribute_value=${encodeURIComponent(value)}`)
        && item.url().includes("page=1")),
      valueSelect.selectOption(value),
    ]).then(([item]) => item);
    payload = await response.json();
    const filteredUrl = new URL(page.url());
    assert.equal(filteredUrl.searchParams.get("q"), "T09");
    assert.equal(filteredUrl.searchParams.get("in_stock"), "true");
    assert.equal(filteredUrl.searchParams.get("attribute_key"), key);
    assert.equal(filteredUrl.searchParams.get("attribute_value"), value);
    assert.equal(filteredUrl.searchParams.get("page"), null);
    assert.equal(payload.page, 1);
    assert.equal(payload.total, 26, `marketplace attribute response ${response.url()}: ${JSON.stringify(payload)}`);
    await page.waitForFunction(() => document.querySelectorAll(".marketplace-product-card").length > 0);
    assert.ok(await cardCount(page) > 0);
    record.search = { key, value, total: payload.total, url: page.url() };

    const missing = `missing-${Date.now()}`;
    response = await Promise.all([
      page.waitForResponse((item) => catalogResponse(item, "/v1/shop/marketplace/products")
        && item.url().includes(`attribute_key=${encodeURIComponent(key)}`)
        && item.url().includes(`attribute_value=${encodeURIComponent(missing)}`)),
      page.goto(`${base}/store/search?q=T09&attribute_key=${encodeURIComponent(key)}&attribute_value=${encodeURIComponent(missing)}`, { waitUntil: "domcontentloaded" }),
    ]).then(([item]) => item);
    payload = await response.json();
    assert.equal(payload.total, 0);
    await page.waitForFunction(() => document.querySelectorAll(".marketplace-product-card").length === 0);
    assert.equal(await cardCount(page), 0);
    assert.ok(page.url().includes(`attribute_key=${encodeURIComponent(key)}`));
    await Promise.all([
      page.waitForResponse((item) => catalogResponse(item, "/v1/shop/marketplace/products")
        && !item.url().includes("attribute_key=") && !item.url().includes("attribute_value=")),
      page.getByRole("button", { name: "查看全部" }).click(),
    ]);
    await page.waitForFunction(() => document.querySelectorAll(".marketplace-product-card").length > 0);
    assert.ok(await cardCount(page) > 0);

    response = await Promise.all([
      page.waitForResponse((item) => catalogResponse(item, "/v1/shop/products") && item.url().includes("page=2")),
      page.goto(`${base}/store/c/platform-electronics?page=2`, { waitUntil: "domcontentloaded" }),
    ]).then(([item]) => item);
    payload = await response.json();
    assert.equal(payload.page, 2);
    assert.ok(Array.isArray(payload.facets?.attributes));
    const categoryKeySelect = page.getByLabel("类目属性 / Attribute");
    const categoryKey = await firstRealOption(categoryKeySelect);
    await categoryKeySelect.selectOption(categoryKey);
    await page.waitForFunction(() => document.querySelectorAll('select[aria-label="属性值 / Value"] option[value]:not([value=""])').length > 0);
    const categoryValueSelect = page.getByLabel("属性值 / Value");
    const categoryValue = await firstRealOption(categoryValueSelect);
    response = await Promise.all([
      page.waitForResponse((item) => catalogResponse(item, "/v1/shop/products")
        && item.url().includes(`attribute_key=${encodeURIComponent(categoryKey)}`)
        && item.url().includes(`attribute_value=${encodeURIComponent(categoryValue)}`)
        && item.url().includes("page=1")),
      categoryValueSelect.selectOption(categoryValue),
    ]).then(([item]) => item);
    payload = await response.json();
    assert.equal(payload.page, 1);
    assert.ok(payload.total > 0);
    await page.waitForFunction(() => document.querySelectorAll(".marketplace-product-card").length > 0);
    assert.ok(await cardCount(page) > 0);
    record.category = { key: categoryKey, value: categoryValue, total: payload.total, url: page.url() };
  } finally {
    await context.close();
    await browser.close();
  }
  evidence.viewports.push(record);
}

for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
  await exercise(viewport);
}
assert.deepEqual(evidence.errors, []);
fs.mkdirSync(new URL(".", `file://${process.env.T09_DISCOVERY_EVIDENCE || "/private/tmp/map-t09-buyer-discovery-attribute/evidence.json"}`), { recursive: true });
fs.writeFileSync(process.env.T09_DISCOVERY_EVIDENCE || "/private/tmp/map-t09-buyer-discovery-attribute/evidence.json", JSON.stringify(evidence, null, 2));
console.log(JSON.stringify(evidence, null, 2));
