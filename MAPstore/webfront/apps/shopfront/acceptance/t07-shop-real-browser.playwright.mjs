import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";
import { chromium, request } from "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";

const base = (process.env.T07_SHOP_BASE || "http://127.0.0.1:5599/store").replace(/\/$/, "");
const origin = new URL(base).origin;
const evidenceDir = process.env.T07_ARTIFACT_DIR || `/tmp/map-t07-shop-real-browser-${Date.now()}`;
mkdirSync(evidenceDir, { recursive: true });
const evidence = { base, checks: [], responses: [], errors: [], expectedFailures: [], screenshots: [], boundary: "real isolated Catalog/CMS/Shopfront APIs; no route interception, mocks, or payment" };
const check = (name, value) => { assert.ok(value, name); evidence.checks.push(name); };
const track = (page) => {
  page.on("pageerror", error => evidence.errors.push(`pageerror: ${error.message}`));
  page.on("console", message => {
    if (message.type() !== "error") return;
    const text = message.text();
    if (text.includes("status of 502") && page.url().includes("/shop/t07-a")) evidence.expectedFailures.push(`controlled category failure: ${text}`);
    else if (text.includes("status of 404") && page.url().includes("/shop/t07-c")) evidence.expectedFailures.push(`controlled suspended shop 404: ${text}`);
    else evidence.errors.push(`console: ${text}`);
  });
  page.on("response", response => {
    if (response.url().includes("/v1/shop/")) evidence.responses.push({ status: response.status(), url: response.url() });
  });
};
const noOverflow = page => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);

const browser = await chromium.launch({ channel: "chrome", headless: true });
const pages = [];
try {
  const cms = await request.newContext();
  const cmsResponse = await cms.get(`${origin}/v1/shop/content?type=cms_page`);
  assert.equal(cmsResponse.status(), 200);
  const cmsBody = await cmsResponse.json();
  const cmsItems = cmsBody.items || cmsBody;
  check("published CMS about policy contact are served by real Catalog API", ["about", "policy", "contact"].every(handle => cmsItems.some(item => item.handle === handle && item.active !== false)));
  await cms.dispose();

  const desktop = await browser.newPage({ viewport: { width: 1440, height: 1000 } }); pages.push(desktop); track(desktop);
  const categoryResponse = desktop.waitForResponse(response => response.url().includes("/v1/shop/categories") && response.url().includes("shop=t07-a"));
  await desktop.goto(`${base}/shop/t07-a`, { waitUntil: "domcontentloaded" });
  await desktop.getByRole("heading", { name: "T07 merchant a", exact: true }).waitFor();
  check("A slug and tenant identity are rendered", await desktop.locator('[data-shop-slug="t07-a"]').count() === 1 && Boolean(await desktop.locator('[data-shop-tenant]').getAttribute("data-shop-tenant")));
  const firstCategory = await categoryResponse;
  check("A category failure is a real Catalog 502", firstCategory.status() === 502 && await desktop.locator('[data-storefront-category-state="unavailable"]').count() === 1);
  const retryResponse = desktop.waitForResponse(response => response.url().includes("/v1/shop/categories") && response.url().includes("shop=t07-a") && response.status() === 200);
  await desktop.getByRole("button", { name: /Try again|重试/ }).click();
  await retryResponse;
  await desktop.getByRole("button", { name: "T07 Essentials", exact: true }).waitFor();
  const productsResponse = desktop.waitForResponse(response => response.url().includes("/v1/shop/products") && response.url().includes("category=t07-a-category"));
  await desktop.getByRole("button", { name: "T07 Essentials", exact: true }).click();
  await productsResponse;
  await desktop.getByText("TEST behavior A product 1", { exact: true }).waitFor();
  check("A category retry preserves slug and loads real Catalog products", new URL(desktop.url()).pathname.endsWith("/shop/t07-a") && new URL(desktop.url()).searchParams.get("category") === "t07-a-category");
  check("platform navigation and cart remain present", await desktop.locator('nav[aria-label] a[href]').count() > 0 && await desktop.locator('header button[aria-label*="cart" i], header button[aria-label*="购物车"]').count() > 0);
  check("A desktop has no horizontal overflow", await noOverflow(desktop));
  await desktop.screenshot({ path: `${evidenceDir}/shop-a-desktop-1440.png`, fullPage: true }); evidence.screenshots.push(`${evidenceDir}/shop-a-desktop-1440.png`);

  const mobile = await browser.newPage({ viewport: { width: 390, height: 844 } }); pages.push(mobile); track(mobile);
  await mobile.goto(`${base}/shop/t07-a`, { waitUntil: "domcontentloaded" });
  await mobile.getByRole("heading", { name: "T07 merchant a", exact: true }).waitFor();
  check("A buyer mobile has no horizontal overflow", await noOverflow(mobile));
  check("mobile platform navigation and cart remain present", await mobile.locator('nav[aria-label] a[href]').count() > 0 && await mobile.locator('header button[aria-label*="cart" i], header button[aria-label*="购物车"]').count() > 0);
  await mobile.screenshot({ path: `${evidenceDir}/shop-a-mobile-390.png`, fullPage: true }); evidence.screenshots.push(`${evidenceDir}/shop-a-mobile-390.png`);

  const empty = await browser.newPage({ viewport: { width: 1440, height: 1000 } }); pages.push(empty); track(empty);
  await empty.goto(`${base}/shop/t07-b`, { waitUntil: "domcontentloaded" });
  await empty.getByRole("heading", { name: "T07 merchant b", exact: true }).waitFor();
  await empty.getByText(/Nothing here yet|暂无商品/).waitFor();
  check("B active empty shop is real and has no A catalog leakage", (await empty.locator('[data-shop-slug="t07-b"]').count() === 1) && !(await empty.locator("body").innerText()).includes("TEST behavior A product 1"));
  check("B empty desktop has no horizontal overflow", await noOverflow(empty));

  const closed = await browser.newPage({ viewport: { width: 390, height: 844 } }); pages.push(closed); track(closed);
  const closedResponse = await closed.goto(`${base}/shop/t07-c`, { waitUntil: "domcontentloaded" });
  await closed.getByText(/Shop not found|店铺不存在/).waitFor();
  check("C suspended shop is fail-closed with real 404", closedResponse?.status() === 404 || !(await closed.locator('[data-shop-slug="t07-c"]').count()));
  check("C does not expose A products", !(await closed.locator("body").innerText()).includes("TEST behavior A product 1"));
  check("controlled category 502 and suspended shop 404 are both recorded", evidence.expectedFailures.length === 2 && evidence.expectedFailures.some(item => item.includes("category failure")) && evidence.expectedFailures.some(item => item.includes("suspended shop 404")));
  check("all browser pages have no unexpected runtime or console errors", evidence.errors.length === 0);
  evidence.ok = true;
} catch (error) {
  evidence.ok = false; evidence.failure = error.stack || String(error); process.exitCode = 1;
} finally {
  for (const page of pages) await page.close();
  writeFileSync(`${evidenceDir}/evidence.json`, JSON.stringify(evidence, null, 2));
  console.log(JSON.stringify(evidence, null, 2));
  await browser.close();
}
