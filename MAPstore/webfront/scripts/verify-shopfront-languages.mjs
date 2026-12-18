// Check live switching with a *fixed* browser locale. No order or payment is submitted.
import assert from "node:assert/strict";
import { mkdir, mkdtemp, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { chromium } from "playwright";
import { LANGUAGE_MARKETS } from "../apps/shopfront/src/i18n/markets.ts";

const base = new URL(process.env.SHOP_UI_BASE || "http://127.0.0.1:5173/store/");
assert(["127.0.0.1", "localhost"].includes(base.hostname) && base.pathname === "/store/");
const { SHOP_UI_SELLER: shop, SHOP_UI_PRODUCT: product, SHOP_UI_ARTICLE: article } = process.env;
assert(shop && product, "Set SHOP_UI_SELLER and SHOP_UI_PRODUCT to an in-stock USD offer");
const url = new URL("product/" + encodeURIComponent(product), base);
url.searchParams.set("shop", shop);
const dir = process.env.SHOP_UI_EVIDENCE || await mkdtemp(join(tmpdir(), "shopfront-languages-"));
await mkdir(dir, { recursive: true });
const browser = await chromium.launch({ channel: "chrome" });
const results = [];
async function localizedResponse(response, lang) {
  assert.equal(new URL(response.url()).searchParams.get("lang"), lang);
  assert.equal(await response.request().headerValue("accept-language"), lang);
  assert(response.ok());
  return response.json();
}

async function initialLanguage() {
  const context = await browser.newContext({ locale: "zh-HK", viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
  const page = await context.newPage();
  page.setDefaultTimeout(8000);
  try {
    const first = page.waitForResponse(res => new URL(res.url()).pathname === "/v1/shop/products/" + product);
    await page.goto(url.href);
    await localizedResponse(await first, "zh-TW");
    const picker = page.locator(".shop-language select");
    await page.locator('html[lang="zh-TW"] [data-pdp-title]').waitFor();
    assert.equal(await picker.inputValue(), "zh-TW");
    // A late bundle must not override a newer choice or its persistence.
    let resume;
    const pending = new Promise(resolve => { resume = resolve; });
    await page.route(/\/assets\/fr-[^/]+\.js$/, async route => { await pending; await route.continue(); });
    const start = page.waitForRequest(/\/assets\/fr-[^/]+\.js$/);
    await picker.selectOption("fr");
    await start;
    assert.equal(await page.locator("html").getAttribute("lang"), "zh-TW");
    await picker.selectOption("zh-CN");
    await page.locator('html[lang="zh-CN"] [data-pdp-title]').waitFor();
    resume();
    await page.waitForLoadState("networkidle");
    assert.equal(await picker.inputValue(), "zh-CN");
    await page.reload();
    await page.locator('html[lang="zh-CN"] [data-pdp-title]').waitFor();
  } finally {
    await context.close();
  }
}

const clean = text => text.replace(/[\u061c\u200e\u200f\s]/g, "");
async function switchLanguages(width) {
  const context = await browser.newContext({ viewport: { width, height: 900 }, locale: "en-US", isMobile: width < 768, hasTouch: width < 768 });
  const page = await context.newPage();
  page.setDefaultTimeout(7000);
  const failures = [];
  page.on("pageerror", error => failures.push(error.message));
  const picker = page.locator(".shop-language select");
  const destination = page.locator("[data-pdp-delivery-summary] select");
  const amount = page.locator("[data-pdp-price-summary]");
  const loadProduct = lang => page.waitForResponse(response => {
    const target = new URL(response.url());
    return target.pathname === "/v1/shop/products/" + product && target.searchParams.get("lang") === lang && response.ok();
  });
  try {
    const first = loadProduct("en");
    await page.goto(url.href, { waitUntil: "networkidle" });
    const offer = await localizedResponse(await first, "en");
    assert.equal(offer.currency, "USD");
    const receipt = page.waitForResponse(res => res.url().endsWith("/analytics-consent") && res.request().method() === "POST");
    await page.locator(".analytics-consent-actions button").last().click();
    assert.equal((await (await receipt).json()).consent, "denied");
    await page.locator(".analytics-consent-panel").waitFor({ state: "hidden" });
    await destination.selectOption("US");
    await page.locator('[data-pdp-delivery-summary] [data-status="quote-current"]').waitFor();
    const langs = await picker.locator("option").evaluateAll(options => options.map(option => option.value));
    assert.deepEqual(langs.sort(), Object.keys(LANGUAGE_MARKETS).sort());
    for (const lang of ["zh-CN", ...langs.filter(l => l !== "zh-CN" && l !== "en"), "en"]) {
      const { default: dict } = await import("../apps/shopfront/src/i18n/" + lang + ".ts");
      const title = dict["product.addToCart"];
      const name = new Intl.DisplayNames([lang], { type: "region" }).of("US");
      const requested = lang === "en" ? null : loadProduct(lang);
      await picker.selectOption(lang);
      const localized = requested ? await localizedResponse(await requested, lang) : offer;
      await page.waitForFunction(([lang, title]) => document.documentElement.lang === lang
        && document.querySelector('[data-action="add-to-cart"]')?.textContent.trim() === title, [lang, title]);
      await page.waitForFunction(name => document.querySelector("[data-pdp-title]")?.textContent === name, localized.name);
      await page.locator('[data-pdp-delivery-summary] [data-status="quote-current"]').waitFor();
      const actual = await destination.locator("option:checked").innerText();
      assert.equal(actual, name, lang + " shipping destination");
      assert.equal(await destination.inputValue(), "US");
      assert.equal(await page.locator("html").getAttribute("dir"), ["ar", "he"].includes(lang) ? "rtl" : "ltr");
      const price = new Intl.NumberFormat(lang, { style: "currency", currency: "USD" }).format(offer.price_cents / 100);
      assert(clean(await amount.innerText()).includes(clean(price)), lang + " price");
      assert.equal(await page.locator(".support-launch").getAttribute("aria-label"), dict["support.platform"]);
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), lang + " overflow");
      if (["zh-CN","zh-TW","de","ar"].includes(lang)) {
        await page.screenshot({ path: join(dir, width + "-" + lang + ".png"), animations: "disabled" });
      }
      results.push({ width, lang, name, price, product: localized.name });
    }
    await picker.selectOption("zh-CN");
    await page.locator('html[lang="zh-CN"] [data-pdp-title]').waitFor();
    await page.locator('[data-action="add-to-cart"]').click();
    await page.locator(".cart-drawer-primary").click();
    const summary = page.locator("[data-checkout-summary] summary");
    await summary.waitFor();
    const email = page.locator("main input[name=email]");
    await email.fill("sample@example.com");
    const group = page.url();
    for (const lang of ["de", "ar", "zh-TW", "zh-CN"]) {
      const { default: dict } = await import("../apps/shopfront/src/i18n/" + lang + ".ts");
      await picker.selectOption(lang);
      await page.waitForFunction(label => document.querySelector("main h1")?.textContent === label, dict["checkout.title"]);
      assert.equal(await email.inputValue(), "sample@example.com");
      assert.equal(page.url(), group);
      assert.equal(await page.locator('main select[name=country]').inputValue(), "US");
      assert((await summary.innerText()).includes("USD"));
      const region = new Intl.DisplayNames([lang], { type: "region" }).of("US");
      assert.equal(await page.locator("main select[name=country] option:checked").innerText(), region + " (US)");
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    }
    await page.locator('.checkout-layout [data-status="quote-current"]').waitFor();
    await page.screenshot({ path: join(dir, width + "-checkout.png"), animations: "disabled" });
    const categories = page.waitForResponse(res => {
      const target = new URL(res.url());
      return target.pathname === "/v1/shop/categories" && target.searchParams.get("shop") === shop;
    });
    await page.goto(new URL("shop/" + encodeURIComponent(shop), base).href, { waitUntil: "networkidle" });
    await page.locator("main .marketplace-product-card").first().waitFor();
    assert.equal(await picker.inputValue(), "zh-CN");
    const payload = await localizedResponse(await categories, "zh-CN");
    const shortcuts = page.locator(".merchant-category-shortcuts [data-category-id]");
    await shortcuts.first().waitFor();
    for (const button of await shortcuts.all()) {
      const id = await button.getAttribute("data-category-id");
      const category = (payload.categories ?? payload).find(row => row.id === id);
      assert.equal(await button.innerText(), category.name);
    }
    await page.screenshot({ path: join(dir, width + "-shop.png"), animations: "disabled" });
    if (process.env.SHOP_UI_PLATFORM === "1") {
      const store = process.env.SHOP_UI_BRAND_SELLER || "platform";
      const { default: dict } = await import("../apps/shopfront/src/i18n/zh-CN.ts");
      const result = page.waitForResponse(res => new URL(res.url()).pathname === "/v1/shop/shops/" + store);
      await page.goto(new URL("shop/" + encodeURIComponent(store), base).href, { waitUntil: "networkidle" });
      const { shop: current } = await localizedResponse(await result, "zh-CN");
      assert.equal(await page.locator(".merchant-store-identity h1").innerText(), current.store_name);
      const brand = page.locator("[data-self-brand]");
      if (process.env.SHOP_UI_BRAND_SELLER || await brand.count()) {
        assert.equal(current.is_self_operated, true);
        await page.locator(".merchant-intro summary").click();
        await brand.waitFor();
        const number = (await brand.getAttribute("data-self-brand")).slice(-2);
        assert.equal(await brand.locator(".self-store-brand-name").innerText(), current.brand_name);
        assert.equal(await brand.locator("h2").innerText(), dict["brand." + number + ".title"]);
        await brand.scrollIntoViewIfNeeded();
      }
      await page.screenshot({ path: join(dir, width + "-brand.png"), animations: "disabled" });
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    }
    if (article) {
      const path = "shop/" + encodeURIComponent(shop) + "/journal/" + encodeURIComponent(article);
      const shelf = page.locator("article aside");
      for (const lang of ["zh-CN", "de", "ar"]) {
        const { default: dict } = await import("../apps/shopfront/src/i18n/" + lang + ".ts");
        const related = page.waitForResponse(res => new URL(res.url()).pathname === "/v1/shop/blog/" + article + "/products");
        if (lang === "zh-CN") await page.goto(new URL(path, base).href);
        else await picker.selectOption(lang);
        const { products } = await localizedResponse(await related, lang);
        await shelf.locator("[data-related-price]").first().waitFor();
        assert.equal(await shelf.getAttribute("aria-label"), dict["merchant.featuredLabel"]);
        assert.equal(await shelf.locator("h2").innerText(), dict["merchant.featured"]);
        const offer = products.find(row => row.availability === "available");
        assert(offer?.name && (await shelf.innerText()).includes(offer.name));
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      }
    }
    assert.deepEqual(failures, []);
  } catch (error) {
    console.error("Last successful switch", results.at(-1), await picker.inputValue().catch(() => null));
    await page.screenshot({ path: join(dir, width + "-failure.png") });
    throw error;
  } finally {
    await context.close();
  }
}

try {
  await initialLanguage();
  for (const width of [1440, 390]) await switchLanguages(width);
  await writeFile(join(dir, "results.json"), JSON.stringify(results, null, 2));
  console.log("Verified zh-HK startup, delayed loading, reload, " + results.length + " product switches, 8 checkout switches and store categories.");
  if (article) console.log("Verified 6 journal and product shelf views.");
} finally {
  await browser.close();
}
