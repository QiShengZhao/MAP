/* T09 real buyer discovery acceptance: no route interception or mock data. */
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { chromium } from "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";

const base = process.env.T09_SHOPFRONT_BASE || "http://127.0.0.1:5899";
const evidencePath = process.env.T09_DISCOVERY_EVIDENCE || "/private/tmp/map-t09-buyer-discovery/evidence.json";
const evidence = { assertions: [], responses: [], screenshots: [], failures: [] };
fs.mkdirSync(path.dirname(evidencePath), { recursive: true });
const check = (condition, name) => { evidence.assertions.push({ name, passed: Boolean(condition) }); assert.ok(condition, name); };
const initial = "/store/search?q=T09&category=mapping-a-electronics&min_price_cents=2000&max_price_cents=3000&in_stock=true&min_rating=1&page=2";

async function load(page, url) {
  const response = page.waitForResponse(item => item.url().includes("/v1/shop/marketplace/products") && item.request().method() === "GET" && item.status() === 200);
  await page.goto(`${base}${url}`, { waitUntil: "domcontentloaded" });
  await response;
  await page.getByRole("search").waitFor();
}

async function exerciseCategory(page, viewportName) {
  const response = page.waitForResponse(item => item.url().includes("/v1/shop/products?") && item.request().method() === "GET" && item.status() === 200);
  await page.goto(`${base}/store/c/platform-electronics?page=2`, { waitUntil: "domcontentloaded" });
  await response;
  const brand = page.getByRole("combobox", { name: "品牌 / Brand" });
  await brand.waitFor();
  check(new URL(page.url()).searchParams.get("page") === "2", `${viewportName}: category page restores pagination from URL`);
  check(await brand.locator("option", { hasText: "Northstar" }).count() === 1, `${viewportName}: category page renders real brand facet`);
  const filtered = page.waitForResponse(item => item.url().includes("/v1/shop/products?") && item.url().includes("brand=Northstar") && item.url().includes("page=1") && item.status() === 200);
  await brand.selectOption("Northstar");
  const filteredResponse = await filtered;
  check((await filteredResponse.json()).total === 13, `${viewportName}: category Catalog API filters brand before pagination`);
  check(new URL(page.url()).searchParams.get("brand") === "Northstar" && !new URL(page.url()).searchParams.has("page"), `${viewportName}: category brand change resets URL page`);
  check((await page.locator(".marketplace-product-card").count()) === 13, `${viewportName}: category shows complete server-filtered brand result`);
  const recovery = page.waitForResponse(item => item.url().includes("/v1/shop/products?") && !item.url().includes("brand=") && item.status() === 200);
  await page.getByRole("button", { name: "查看全部", exact: true }).click();
  await recovery;
  await page.waitForFunction(() => document.querySelectorAll(".marketplace-product-card").length === 24);
  check(!new URL(page.url()).searchParams.has("brand") && (await page.locator(".marketplace-product-card").count()) === 24, `${viewportName}: category brand clear recovers real catalog page`);
}

async function exercise(page, viewportName) {
  const runtimeErrors = [];
  page.on("pageerror", error => runtimeErrors.push(error.message));
  page.on("console", message => { if (message.type() === "error") runtimeErrors.push(message.text()); });
  page.on("response", response => { if (response.url().includes("/v1/shop/marketplace/products")) evidence.responses.push({ viewport: viewportName, status: response.status(), url: response.url() }); });
  await load(page, initial);
  check(new URL(page.url()).searchParams.get("page") === "2", `${viewportName}: initial page is restored from URL`);
  for (const key of ["q", "category", "min_price_cents", "max_price_cents", "in_stock", "min_rating"]) check(new URL(page.url()).searchParams.has(key), `${viewportName}: ${key} remains in URL`);
  const brand = page.getByRole("combobox", { name: "品牌 / Brand" });
  await brand.waitFor();
  check(await brand.locator("option", { hasText: "Northstar" }).count() === 1, `${viewportName}: real brand facet is rendered`);
  const filtered = page.waitForResponse(response => response.url().includes("brand=Northstar") && response.url().includes("page_size=24") && response.status() === 200);
  await brand.selectOption("Northstar");
  const filteredResponse = await filtered;
  const filteredBody = await filteredResponse.json();
  check(filteredBody.total === 13 && filteredBody.page === 1, `${viewportName}: Catalog API filters brand before pagination`);
  const after = new URL(page.url()).searchParams;
  check(after.get("brand") === "Northstar", `${viewportName}: brand is written to URL`);
  check(!after.has("page"), `${viewportName}: changing brand resets page to first page`);
  check(after.get("q") === "T09" && after.get("category") === "mapping-a-electronics" && after.get("in_stock") === "true", `${viewportName}: existing filters survive brand change`);
  check((await page.locator(".marketplace-product-card").count()) === 13, `${viewportName}: server-filtered brand result is complete`);
  const emptyResponse = page.waitForResponse(response => response.url().includes("brand=NoSuchBrand") && response.status() === 200);
  await page.goto(`${base}/store/search?q=T09&brand=NoSuchBrand`, { waitUntil: "domcontentloaded" });
  await emptyResponse;
  await page.waitForFunction(() => document.querySelectorAll(".marketplace-product-card").length === 0);
  check((await page.locator(".marketplace-product-card").count()) === 0, `${viewportName}: empty brand result has no product cards`);
  check(new URL(page.url()).searchParams.get("brand") === "NoSuchBrand", `${viewportName}: empty URL is shareable`);
  const recovery = page.waitForResponse(response => response.url().includes("/v1/shop/marketplace/products") && !response.url().includes("brand=") && response.status() === 200);
  await page.getByRole("button", { name: "查看全部", exact: true }).click();
  await recovery;
  check(!new URL(page.url()).searchParams.has("brand"), `${viewportName}: empty result recovers by clearing brand`);
  check((await page.locator(".marketplace-product-card").count()) > 0, `${viewportName}: recovery renders real products`);
  check(runtimeErrors.length === 0, `${viewportName}: no browser runtime errors: ${JSON.stringify(runtimeErrors)}`);
  evidence.screenshots.push(`${evidencePath.replace(/\.json$/, "")}-${viewportName}.png`);
  await page.screenshot({ path: evidence.screenshots.at(-1), fullPage: true });
}

const browser = await chromium.launch({ channel: "chrome", headless: true });
try {
  const desktop = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
  await exercise(desktop, "desktop-1440");
  await exerciseCategory(desktop, "desktop-1440");
  const mobile = await browser.newPage({ viewport: { width: 390, height: 844 } });
  await exercise(mobile, "mobile-390");
  await exerciseCategory(mobile, "mobile-390");
  fs.writeFileSync(evidencePath, JSON.stringify(evidence, null, 2));
  console.log(JSON.stringify(evidence, null, 2));
} catch (error) {
  evidence.failures.push(String(error.stack || error));
  fs.writeFileSync(evidencePath, JSON.stringify(evidence, null, 2));
  console.error(JSON.stringify(evidence, null, 2));
  process.exitCode = 1;
} finally { await browser.close(); }
