// Run against a populated, isolated local Shopfront. No order or payment is submitted.
import assert from "node:assert/strict";
import { mkdir, mkdtemp, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { chromium } from "playwright";

const base = new URL(process.env.SHOP_UI_BASE || "http://127.0.0.1:5180/store/");
assert(["localhost", "127.0.0.1"].includes(base.hostname) && base.pathname === "/store/");
const output = process.env.SHOP_UI_EVIDENCE || await mkdtemp(join(tmpdir(), "shopfront-browse-"));
await mkdir(output, { recursive: true });
const results = [];
const browser = await chromium.launch({ channel: "chrome" });

async function browse(width, height, locale) {
  const mobile = width < 768;
  const name = `${locale}-${width}`;
  const context = await browser.newContext({
    viewport: { width, height }, isMobile: mobile, hasTouch: mobile, locale, deviceScaleFactor: 1,
  });
  const page = await context.newPage();
  page.setDefaultTimeout(12000);
  const errors = [];
  page.on("pageerror", err => errors.push(err.message));
  page.on("response", res => {
    const url = new URL(res.url());
    if (url.pathname.startsWith("/v1/shop/") && res.status() >= 400) errors.push([url.pathname, res.status()]);
  });
  await page.addInitScript(lang => localStorage.setItem("mapshop_lang", lang), locale);
  const capture = async step => {
    await page.evaluate(async () => {
      await document.fonts.ready;
      const images = [...document.querySelectorAll(".product-card-media img")];
      await Promise.all(images.filter(image => image.getBoundingClientRect().top < innerHeight)
        .map(image => image.decode()));
    });
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), name + " overflow at " + step);
    await page.screenshot({ path: join(output, name + "-" + step + ".png"), animations: "disabled" });
  };
  const card = page.locator("main .marketplace-product-card").first();
  const top = async el => (await el.boundingBox()).y;
  const fits = async el => {
    const rect = await el.boundingBox();
    const dock = await page.locator(".shop-bottom-nav").first().boundingBox();
    return rect.y >= 0 && rect.y + rect.height <= (dock?.y ?? height);
  };
  try {
    await page.goto(base.href, { waitUntil: "networkidle" });
    await card.waitFor();
    const input = page.locator('form[role="search"] input[name="q"]');
    assert.equal(await input.count(), 1);
    assert.equal(await page.locator("html").getAttribute("lang"), locale);
    const firstVisit = await top(card);
    assert(firstVisit < height, name + " first visit hides all products");
    await capture("first");
    const choice = page.waitForResponse(r => r.url().endsWith("/analytics-consent") && r.request().method() === "POST");
    await page.locator(".analytics-consent-actions button").last().click();
    const receipt = await choice;
    assert.equal(receipt.status(), 200);
    assert.equal((await receipt.json()).consent, "denied");
    await page.locator(".analytics-consent-panel").waitFor({ state: "hidden" });
    const home = await top(card);
    assert(await fits(card.locator(".product-card-offer")), name + " first offer clipped");
    await capture("home");
    const query = (await card.locator("h3").innerText()).trim();
    assert(query.length > 0);
    await input.fill(query);
    await input.press("Enter");
    await page.locator('[data-search-region="results"] article').first().waitFor();
    assert.equal(new URL(page.url()).searchParams.get("q"), query);
    assert.equal(await input.count(), 1);
    assert.equal(await card.locator("h3").innerText(), query);
    assert(await input.evaluate(el => document.activeElement !== el), name + " search still owns focus");
    const search = await top(card);
    assert(await fits(card.locator(".product-card-offer")), name + " search price is below the fold");
    await capture("search");
    await page.locator(".shop-brand a").click();
    const category = page.locator(".marketplace-category-list a").first();
    const href = await category.getAttribute("href");
    await category.click();
    await page.locator(".catalog-heading").waitFor();
    assert.equal(new URL(page.url()).pathname, href);
    await page.locator(".catalog-heading small:not([hidden])").waitFor();
    assert.equal(await page.locator(".marketplace-product-skeleton").count(), 0);
    await capture("category");
    await page.goto(new URL("shop", base).href);
    await page.locator("#catalog-sort").selectOption("price_asc");
    await page.waitForURL(url => url.searchParams.get("sort") === "price_asc");
    if (mobile) {
      const trigger = page.locator(".catalog-filter-trigger");
      await trigger.click();
      await page.locator("#catalog-in-stock").check();
      await page.keyboard.press("Escape");
      await page.locator(".catalog-dialog").waitFor({ state: "hidden" });
      assert(!new URL(page.url()).searchParams.has("in_stock"));
      assert(await trigger.evaluate(el => document.activeElement === el));
      await trigger.click();
      await page.locator("#catalog-in-stock").check();
      await capture("filters");
      await page.locator(".catalog-apply").click();
    } else {
      // The desktop checkbox is controlled by the router, which commits asynchronously.
      await page.locator("#catalog-in-stock").click();
      await page.locator("#catalog-in-stock:checked").waitFor();
    }
    const chip = page.locator('[data-remove-filter="in_stock"]');
    await chip.waitFor();
    const listing = page.url();
    assert.equal(new URL(listing).searchParams.get("in_stock"), "true");
    assert.equal(new URL(listing).searchParams.get("sort"), "price_asc");
    const link = page.locator(".marketplace-product-card .product-card-media").nth(11);
    await link.waitFor();
    await capture("listing");
    await link.evaluate(el => el.scrollIntoView({ block: "center", behavior: "instant" }));
    await page.waitForFunction(() => scrollY > 0);
    const before = await page.evaluate(() => scrollY);
    await link.click();
    await page.locator(".marketplace-product-panel").waitFor();
    await page.goBack();
    await chip.waitFor();
    assert.equal(page.url(), listing);
    await page.waitForFunction(y => Math.abs(scrollY - y) <= 2, before);
    await chip.click();
    await page.waitForURL(url => !url.searchParams.has("in_stock"));
    assert.equal(await page.locator("#catalog-sort").inputValue(), "price_asc");
    const item = page.locator(".marketplace-product-card:has(button.product-card-action)").first();
    const product = await item.locator("h3").innerText();
    await item.locator("button.product-card-action").click();
    const drawer = page.locator("#cart-drawer");
    await drawer.waitFor();
    assert((await drawer.innerText()).includes(product));
    await page.keyboard.press("Escape");
    await drawer.waitFor({ state: "hidden" });
    assert.deepEqual(errors, []);
    results.push({ name, firstVisit, home, search, restoredScroll: before });
  } catch (error) {
    await page.screenshot({ path: join(output, name + "-failure.png") });
    console.error(name, errors);
    throw error;
  } finally {
    await context.close();
  }
}

try {
  for (const view of [[1440, 920, "zh-CN"], [390, 844, "en"], [390, 844, "zh-CN"], [390, 844, "ar"]]) {
    await browse(...view);
  }
  await writeFile(join(output, "results.json"), JSON.stringify(results, null, 2));
  console.table(results);
  console.log("Shopfront browser checks passed. Screenshots in", output);
} finally {
  await browser.close();
}
