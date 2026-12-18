/* Real buyer acceptance: same-slug tenant isolation and live offer projection. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const runtimePlaywright = "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";
const base = process.env.T16_JOURNAL_FRONTEND_URL || "http://127.0.0.1:5398/store";
const seedFile = process.env.T16_JOURNAL_SEED_FILE || "/private/tmp/map-t16-buyer-content/seed.json";
const evidencePath = process.env.T16_JOURNAL_EVIDENCE || "/private/tmp/map-t16-buyer-content/evidence-final.json";
const evidence = { checks: [], responses: [], runtimeErrors: [], viewports: [] };
function check(name, value) { evidence.checks.push({ name, passed: Boolean(value) }); assert.ok(value, name); }
function fixture(key) { return JSON.parse(fs.readFileSync(seedFile, "utf8"))[key]; }
function localState(country) { return JSON.stringify({ version: 1, country, recent: [], searches: [] }); }

async function readProducts(page, shop) {
  const pending = page.waitForResponse(r => r.url().includes(`/v1/shop/blog/shared-guide/products?`) && r.url().includes(`shop=${shop}`));
  await page.goto(`${base}/shop/${shop}/journal/shared-guide`, { waitUntil: "networkidle" });
  const response = await pending;
  assert.equal(new URL(response.url()).searchParams.get("lang"), "en");
  const body = await (await response).json();
  evidence.responses.push({ shop, url: response.url(), body });
  return body;
}

async function articleAssertions(page, shop, country) {
  const body = await readProducts(page, shop);
  const article = page.locator("article").filter({ hasText: `${shop} real journal body` });
  await article.waitFor({ state: "visible", timeout: 45000 });
  const text = await article.innerText();
  check(`${shop} published article keeps exact merchant body`, text.includes(`${shop} real journal body`));
  check(`${shop} same-slug article does not show the other tenant body`, !text.includes(shop === "journal-live-a" ? "journal-live-b real journal body" : "journal-live-a real journal body"));
  const available = body.products.find(p => p.availability === "available");
  check(`${shop} exact SKU projection is current and seller slug is preserved`, available?.seller?.store_slug === shop && available.variant_id === fixture(shop).states.available.variant_id && available.selected_variant?.id === available.variant_id && available.price_cents === 2300 && available.stock === 7 && available.purchasable === true);
  const shelf = page.getByRole("complementary", { name: "Products featured in this article" });
  await shelf.waitFor();
  check(`${shop} available offers have real product links`, await shelf.locator(`a[data-related-availability="available"]`).count() >= 1);
  for (const state of ["out_of_stock", "unavailable"]) {
    const cards = shelf.locator(`[data-related-availability="${state}"]`);
    if (await cards.count()) check(`${shop} ${state} card is explicitly not purchasable`, await cards.first().getAttribute("data-related-purchasable") === "false");
  }
  for (const product of body.products.filter(p => p.availability !== "available")) {
    check(`${shop} ${product.unavailable_reason} response strips stale commercial facts`, !("price_cents" in product) && !("currency" in product) && !("stock" in product) && !("in_stock" in product) && !("variants" in product) && product.purchasable === false);
  }
  evidence.viewports.push({ shop, country, viewport: page.viewportSize() });
  return { body, shelf };
}

(async () => {
  const { chromium } = await import(process.env.MAP_PLAYWRIGHT_MODULE || runtimePlaywright);
  const executablePath = process.env.MAP_PLAYWRIGHT_EXECUTABLE || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
  const browser = await chromium.launch({ headless: false, ...(fs.existsSync(executablePath) ? { executablePath } : {}) });
  try {
    const desktop = await browser.newContext({ locale: "en-US", viewport: { width: 1440, height: 960 } });
    await desktop.addInitScript(({ country }) => localStorage.setItem("mapshop_shopping_v1", JSON.stringify({ version: 1, country, recent: [], searches: [] })), { country: "US" });
    const page = await desktop.newPage();
    page.on("pageerror", e => evidence.runtimeErrors.push(e.message));
    const listResponse = page.waitForResponse(r => r.url().includes("/v1/shop/blog?") && r.url().includes("shop=journal-live-a"));
    await page.goto(`${base}/shop/journal-live-a/journal`, { waitUntil: "networkidle" });
    const list = await (await listResponse).json();
    check("published list returns only published content", list.total === 1 && list.posts.length === 1 && list.posts[0].slug === "shared-guide" && !list.posts.some(p => p.slug === "private-draft"));
    await page.locator('[data-journal-shop="journal-live-a"] > a').waitFor();
    await articleAssertions(page, "journal-live-a", "US");
    const aArticle = page.locator('article[data-journal-shop="journal-live-a"]');
    const caResponse = page.waitForResponse(r => r.url().includes("/v1/shop/blog/shared-guide/products?") && r.url().includes("country=CA"));
    await page.locator('select[autocomplete="country"]').selectOption("CA");
    const ca = await (await caResponse).json();
    const caCard = aArticle.locator('[data-related-unavailable]').filter({ hasText: "This destination is not available for this item." });
    await caCard.first().waitFor();
    check("unsupported destination is real-time unavailable", ca.products.some(p => p.unavailable_reason === "destination_unavailable" && !("price_cents" in p)));
    check("destination-unavailable card keeps article readable and has no price/link", (await aArticle.innerText()).includes("journal-live-a real journal body") && await caCard.first().locator("xpath=ancestor::*[@data-related-product][1]").locator("a").count() === 0 && await caCard.first().locator("xpath=ancestor::*[@data-related-product][1]").locator("[data-related-price]").count() === 0);
    await page.screenshot({ path: "/private/tmp/map-t16-buyer-content/desktop-ca.png", fullPage: true });
    const b = await readProducts(page, "journal-live-b");
    check("second merchant same slug remains isolated", b.products.some(p => p.seller?.store_slug === "journal-live-b") && (await page.locator('article[data-journal-shop="journal-live-b"]').innerText()).includes("journal-live-b real journal body"));
    await desktop.close();

    const mobile = await browser.newContext({ locale: "en-US", viewport: { width: 390, height: 844 } });
    await mobile.addInitScript(({ country }) => localStorage.setItem("mapshop_shopping_v1", JSON.stringify({ version: 1, country, recent: [], searches: [] })), { country: "US" });
    const mobilePage = await mobile.newPage();
    mobilePage.on("pageerror", e => evidence.runtimeErrors.push(e.message));
    await articleAssertions(mobilePage, "journal-live-a", "US");
    check("390px buyer journal has no horizontal overflow", await mobilePage.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
    await mobilePage.screenshot({ path: "/private/tmp/map-t16-buyer-content/mobile-us.png", fullPage: true });
    await mobile.close();
    check("no Shopfront runtime exceptions", evidence.runtimeErrors.length === 0);
  } finally {
    evidence.finished_at = new Date().toISOString();
    fs.mkdirSync(path.dirname(evidencePath), { recursive: true });
    fs.writeFileSync(evidencePath, JSON.stringify(evidence, null, 2));
    console.log(JSON.stringify(evidence, null, 2));
    await browser.close();
  }
})().catch(error => { evidence.fatal = String(error.stack || error); console.error(evidence.fatal); process.exitCode = 1; });
