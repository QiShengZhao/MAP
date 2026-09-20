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

  await open(page, "shops?lang=en");
  await page.locator(".merchant-directory-heading h1").waitFor({ state: "visible" });
  const consentDialog = page.getByRole("dialog", { name: "Analytics preferences" });
  const declineAnalytics = page.getByRole("button", { name: "Decline analytics" });
  await declineAnalytics.waitFor({ state: "visible" });
  const consentWrite = page.waitForResponse(response => response.url().includes("/v1/shop/analytics-consent")
    && response.request().method() !== "GET" && response.ok());
  await Promise.all([consentWrite, declineAnalytics.click()]);
  await consentDialog.waitFor({ state: "hidden" });
  check("analytics decline uses a successful real consent API write", true);
  check("analytics decline closes the blocking preference dialog", !(await consentDialog.isVisible()));
  await waitForCards(page, ".merchant-directory-card", "merchant directory desktop");
  await noOverflow(page, "merchant directory desktop");
  await screenshot(page, "merchant-directory-desktop-analytics-declined");

  const storeHref = await page.locator(".merchant-directory-card").first().getAttribute("href");
  const storeUrl = storeHref ? new URL(storeHref, page.url()) : undefined;
  check("merchant directory provides a real shop link", Boolean(storeUrl?.pathname.includes("/shop/")));
  await page.locator(".merchant-directory-card").first().click();
  await page.locator(".merchant-store-header").waitFor({ state: "visible" });
  await waitForCards(page, ".merchant-store-products .marketplace-product-card", "merchant product list desktop");
  await noOverflow(page, "merchant storefront desktop");
  await screenshot(page, "merchant-storefront-desktop-analytics-declined");

  await open(page, "shop?lang=en");
  await page.locator(".marketplace-catalog-page").waitFor({ state: "visible" });
  await page.waitForFunction(() => !document.querySelector('[aria-busy="true"]'));
  check("global catalog has no cards when the isolated fixture has no marketplace offers", await page.locator(".marketplace-catalog-grid .marketplace-product-card").count() === 0);
  await noOverflow(page, "catalog desktop");
  await screenshot(page, "catalog-empty-desktop");

  await open(page, storeUrl?.pathname || "");
  const productLink = page.locator(".merchant-store-products .marketplace-product-card a").first();
  const productHref = await productLink.getAttribute("href");
  const productUrl = productHref ? new URL(productHref, page.url()) : undefined;
  check("merchant product list provides a real product link", Boolean(productUrl?.pathname.includes("/product/")));
  await productLink.click();
  await page.locator(".marketplace-product-page").waitFor({ state: "visible" });
  const productName = await page.locator(".marketplace-product-panel > h1").innerText();
  await noOverflow(page, "product detail desktop");
  await screenshot(page, "product-detail-desktop");

  const addToCart = page.locator(".marketplace-product-panel > .mt-6 > button.btn-primary:enabled").first();
  await addToCart.waitFor({ state: "visible" });
  await addToCart.click();
  const cartDrawer = page.getByRole("dialog", { name: "Cart" });
  await cartDrawer.waitFor({ state: "visible" });
  const cartItem = cartDrawer.locator("li").filter({ hasText: productName });
  await cartItem.waitFor({ state: "visible" });
  check("cart drawer contains the clicked product identity", await cartItem.count() === 1);
  check("cart drawer records quantity one for the clicked product", (await cartItem.locator('[aria-live="polite"]').innerText()).trim() === "1");
  const productId = decodeURIComponent(productUrl?.pathname.split("/").at(-1) || "");
  const persistedCart = await page.evaluate(() => JSON.parse(localStorage.getItem("mapshop_cart") || "[]"));
  check("cart persists the clicked product identity and quantity", persistedCart.some(item => item.productId === productId && item.qty === 1));
  await screenshot(page, "product-detail-after-add-to-cart");

  for (const [name, path] of [
    ["merchant-directory-mobile", "shops?lang=en"],
    ["merchant-storefront-mobile", storeUrl?.pathname || ""],
    ["catalog-mobile", "shop?lang=en"],
  ]) {
    await page.setViewportSize({ width: 390, height: 844 });
    await open(page, path);
    const ready = name.includes("directory") ? ".merchant-directory-heading h1"
      : name.includes("storefront") ? ".merchant-store-header" : ".marketplace-catalog-page";
    await page.locator(ready).waitFor({ state: "visible" });
    await noOverflow(page, name);
    await screenshot(page, name);
  }
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page, `${productUrl?.pathname || ""}${productUrl?.search || ""}`);
  await page.locator(".marketplace-product-page").waitFor({ state: "visible" });
  await noOverflow(page, "product detail mobile");
  await screenshot(page, "product-detail-mobile-analytics-declined");

  await open(page, "shops?lang=en&q=__map_visual_acceptance_no_match__");
  await page.getByText("Nothing here yet", { exact: true }).waitFor({ state: "visible" });
  check("merchant directory empty state comes from a real unmatched query", true);
  await screenshot(page, "merchant-directory-empty");

  const errorContext = await browser.newContext({ viewport: { width: 390, height: 844 } });
  const errorPage = await errorContext.newPage();
  await errorPage.addInitScript(() => localStorage.setItem("mapshop_lang", "en"));
  await errorPage.route("**/v1/shop/shops**", route => route.abort("connectionfailed"));
  await open(errorPage, "shops?lang=en");
  await errorPage.locator('[role="alert"]').waitFor({ state: "visible" });
  check("merchant directory error state is visible after a genuine network interruption", true);
  await noOverflow(errorPage, "merchant directory error mobile");
  await screenshot(errorPage, "merchant-directory-error-mobile");
  await errorContext.close();

  check("real marketplace catalog response succeeded", evidence.responses.some(response => response.status === 200 && response.url.includes("/marketplace/products")));
  check("real merchant directory response succeeded", evidence.responses.some(response => response.status === 200 && response.url.includes("/shops")));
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
