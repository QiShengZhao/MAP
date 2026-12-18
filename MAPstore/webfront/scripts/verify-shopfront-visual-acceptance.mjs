import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || "playwright");
const base = process.env.SHOPFRONT_VISUAL_BASE || "http://127.0.0.1:5198/store";
const output = process.env.SHOPFRONT_VISUAL_EVIDENCE || "/tmp/map-shopfront-visual-acceptance";
const parsedBase = new URL(base);
assert(["127.0.0.1", "localhost"].includes(parsedBase.hostname), "Acceptance only targets a local Shopfront");

await mkdir(output, { recursive: true });
const evidence = {
  source: "real local Shopfront and gateway APIs; no route.fulfill or fixture responses",
  base,
  checks: [],
  responses: [],
  runtimeErrors: [],
};

function check(name, value) {
  evidence.checks.push({ name, passed: Boolean(value) });
  assert.ok(value, name);
}

async function noOverflow(page, name) {
  check(`${name}: no horizontal overflow`, await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth));
}

async function screenshot(page, name) {
  await page.screenshot({ path: `${output}/${name}.png`, fullPage: true, animations: "disabled" });
}

async function waitForCards(page, selector, name) {
  await page.locator(selector).first().waitFor({ state: "visible" });
  check(`${name}: has real cards`, await page.locator(selector).count() > 0);
}

async function open(page, path) {
  await page.goto(new URL(path, `${base}/`).toString(), { waitUntil: "domcontentloaded", timeout: 30_000 });
}

async function checkStoreLinks(page, name) {
  const invalid = await page.locator("a[href]").evaluateAll(links => links.filter(link =>
    link.origin === location.origin && (
      /\/shops(?:\/|$)|\/shop\/[^/]+/.test(link.pathname)
      || new URL(link.href).searchParams.has("shop")
    )
  ).map(link => link.href));
  check(`${name}: links stay in the default store`, invalid.length === 0);
}

const catalogPath = "/v1/shop/marketplace/products";
const catalogCards = ".marketplace-catalog-grid .marketplace-product-card";
const homeCards = ".home-page .marketplace-discovery .marketplace-product-card";
const browser = await chromium.launch({ headless: true, channel: "chrome" });
let page;
try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  page = await context.newPage();
  page.setDefaultTimeout(15_000);
  await page.addInitScript(() => localStorage.setItem("mapshop_lang", "en"));
  page.on("pageerror", error => evidence.runtimeErrors.push(error.message));
  page.on("response", response => {
    const url = new URL(response.url());
    if (url.pathname.startsWith("/v1/shop/") || response.status() >= 400) evidence.responses.push({ url: response.url(), status: response.status() });
  });

  await open(page, "?lang=en");
  await page.locator(".home-page h1").waitFor({ state: "visible" });
  const consentDialog = page.locator('#analytics-consent[role="dialog"]');
  const declineAnalytics = page.getByRole("button", { name: "Decline analytics" });
  await declineAnalytics.waitFor({ state: "visible" });
  const consentWrite = page.waitForResponse(response => response.url().includes("/v1/shop/analytics-consent")
    && response.request().method() !== "GET" && response.ok());
  await Promise.all([consentWrite, declineAnalytics.click()]);
  await consentDialog.waitFor({ state: "hidden" });
  check("analytics decline uses a successful real consent API write", true);
  check("analytics decline closes the blocking preference dialog", !(await consentDialog.isVisible()));
  await waitForCards(page, homeCards, "home desktop");
  await checkStoreLinks(page, "home desktop");
  await noOverflow(page, "home desktop");
  await screenshot(page, "home-desktop-analytics-declined");

  const catalogLink = page.locator('.shop-main-links nav a[href$="/shop"]');
  check("desktop navigation opens the catalog", await catalogLink.isVisible());
  await catalogLink.click();
  await page.locator(".marketplace-catalog-page").waitFor({ state: "visible" });
  await waitForCards(page, catalogCards, "catalog desktop");
  await checkStoreLinks(page, "catalog desktop");
  await noOverflow(page, "catalog desktop");
  await screenshot(page, "catalog-desktop-analytics-declined");

  const available = page.locator(catalogCards).filter({ has: page.locator(".product-card-action") });
  const direct = available.filter({ has: page.locator("button.product-card-action") });
  const productLink = (await direct.count() ? direct : available).first().locator(".product-card-media");
  const productUrl = new URL(await productLink.getAttribute("href"), page.url());
  check("catalog provides a direct product link", /\/product\/[^/]+$/.test(productUrl.pathname) && !productUrl.searchParams.has("shop"));
  const token = decodeURIComponent(productUrl.pathname.split("/").at(-1));
  const [detailResponse] = await Promise.all([
    page.waitForResponse(response => {
      const url = new URL(response.url());
      return decodeURIComponent(url.pathname) === "/v1/shop/products/" + token
        && url.searchParams.get("shop") === "platform" && response.ok();
    }),
    productLink.click(),
  ]);
  const product = await detailResponse.json();
  await page.locator(".marketplace-product-page").waitFor({ state: "visible" });
  const productName = await page.locator(".marketplace-product-panel > h1").innerText();
  check("product details match the selected catalog record", product.id && productName === product.name && [product.slug, product.id].includes(token));
  await checkStoreLinks(page, "product detail desktop");
  await noOverflow(page, "product detail desktop");
  await screenshot(page, "product-detail-desktop");

  const addToCart = page.locator('.marketplace-product-panel [data-action="add-to-cart"]:enabled');
  await addToCart.waitFor({ state: "visible" });
  await addToCart.click();
  const cartDrawer = page.locator('[role="dialog"][data-cart-drawer]');
  await cartDrawer.waitFor({ state: "visible" });
  const cartItem = cartDrawer.locator("li").filter({ hasText: productName });
  await cartItem.waitFor({ state: "visible" });
  check("cart drawer contains the clicked product identity", await cartItem.count() === 1);
  check("cart drawer records quantity one for the clicked product", (await cartItem.locator('[aria-live="polite"]').innerText()).trim() === "1");
  await checkStoreLinks(page, "cart drawer");
  const persistedCart = await page.evaluate(() => JSON.parse(localStorage.getItem("mapshop_cart") || "[]"));
  check("cart persists the selected product ID and quantity in the default store", persistedCart.some(item => item.productId === product.id && item.qty === 1 && !item.shop));
  await screenshot(page, "product-detail-after-add-to-cart");

  await page.setViewportSize({ width: 390, height: 844 });
  await open(page, "?lang=en");
  await waitForCards(page, homeCards, "home mobile");
  await checkStoreLinks(page, "home mobile");
  await noOverflow(page, "home mobile");
  await screenshot(page, "home-mobile");
  await page.locator(".shop-bottom-nav button").click();
  const menu = page.locator("#shop-menu");
  await menu.waitFor({ state: "visible" });
  await checkStoreLinks(page, "mobile category menu");
  await noOverflow(page, "mobile category menu");
  await screenshot(page, "categories-mobile");
  await menu.locator('nav a[href$="/shop"]').first().click();
  await waitForCards(page, catalogCards, "catalog mobile");
  await checkStoreLinks(page, "catalog mobile");
  await noOverflow(page, "catalog mobile");
  await screenshot(page, "catalog-mobile");
  await open(page, productUrl.href);
  await page.locator(".marketplace-product-page").waitFor({ state: "visible" });
  await checkStoreLinks(page, "product detail mobile");
  await noOverflow(page, "product detail mobile");
  await screenshot(page, "product-detail-mobile-analytics-declined");

  const noMatch = "mapvisualnomatch" + Date.now();
  const search = page.locator('form[role="search"] input[name="q"]');
  await search.fill(noMatch);
  await search.press("Enter");
  const empty = page.locator('[data-search-state="empty"] [data-search-region="results"][data-result-count="0"]');
  await empty.waitFor({ state: "visible" });
  check("unmatched search offers a route back to the catalog", await empty.locator('a[href$="/shop"]').isVisible());
  await checkStoreLinks(page, "empty search");
  await noOverflow(page, "empty search");
  await screenshot(page, "search-empty-mobile");

  const intercept = url => url.pathname === catalogPath;
  await page.route(intercept, route => route.abort("connectionfailed"));
  await open(page, "shop?lang=en");
  const retry = page.locator(".marketplace-catalog-page").getByRole("button", { name: "Try again", exact: true });
  await retry.waitFor({ state: "visible" });
  check("catalog error state is actionable after a genuine network interruption", await retry.isEnabled());
  await noOverflow(page, "catalog error mobile");
  await screenshot(page, "catalog-error-mobile");
  await page.unroute(intercept);
  await retry.click();
  await waitForCards(page, catalogCards, "catalog recovery mobile");

  const catalogRequests = evidence.responses.filter(response => new URL(response.url).pathname === catalogPath);
  check("real default store catalog response succeeded", catalogRequests.some(response => response.status === 200));
  check("all catalog queries select the default store", catalogRequests.every(response => new URL(response.url).searchParams.get("shop") === "platform"));
  check("no store directory request was made", !evidence.responses.some(response => new URL(response.url).pathname === "/v1/shop/shops"));
  check("no Shopfront runtime errors", evidence.runtimeErrors.length === 0);
  evidence.passed = true;
} catch (error) {
  evidence.passed = false;
  evidence.fatal = String(error.stack || error);
  console.error(evidence.fatal);
  process.exitCode = 1;
} finally {
  if (page) await screenshot(page, "last-state").catch(() => undefined);
  await writeFile(`${output}/evidence.json`, JSON.stringify(evidence, null, 2));
  await browser.close();
}
