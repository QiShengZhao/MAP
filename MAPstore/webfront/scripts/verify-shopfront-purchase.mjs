// Use an isolated gateway, a basic store and simple products. Never submit an order.
import assert from "node:assert/strict";
import { mkdir, mkdtemp, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { chromium } from "playwright";

const base = new URL(process.env.SHOP_UI_BASE || "http://127.0.0.1:5180/store/");
assert(["localhost", "127.0.0.1"].includes(base.hostname) && base.pathname === "/store/");
const { SHOP_UI_PRODUCT: product, SHOP_UI_ALT_PRODUCT: other, SHOP_UI_PLATFORM_PRODUCT: second } = process.env;
for (const slug of [product, other, second]) assert(slug && !/[/?#]/.test(slug), "Set the three product slugs as described in README");
const output = process.env.SHOP_UI_EVIDENCE || await mkdtemp(join(tmpdir(), "shopfront-purchase-"));
await mkdir(output, { recursive: true });
const results = [];
const browser = await chromium.launch({ channel: "chrome" });

async function purchase(width, height, locale) {
  const name = locale + "-" + width;
  const context = await browser.newContext({ viewport: { width, height }, locale, isMobile: width < 768, hasTouch: width < 768 });
  const page = await context.newPage();
  page.setDefaultTimeout(9000);
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  page.on("response", res => {
    const url = new URL(res.url());
    if (!url.pathname.startsWith("/v1/shop/") || res.status() < 400) return;
    if (res.status() === 404 && url.pathname === "/v1/shop/storefront/pages/platform") return; // undecorated store
    if (res.status() === 422 && url.pathname === "/v1/shop/quote" && url.searchParams.get("country") === "DE") return;
    errors.push([url.pathname, res.status()]);
  });
  await page.addInitScript(lang => localStorage.setItem("mapshop_lang", lang), locale);
  const capture = async step => {
    await page.evaluate(() => document.fonts.ready);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), name + " overflow at " + step);
    await page.screenshot({ path: join(output, name + "-" + step + ".png"), animations: "disabled" });
  };
  const goto = route => page.goto(new URL(route, base).href, { waitUntil: "networkidle" });
  const drawer = page.locator("#cart-drawer");
  const delivery = page.locator("[data-pdp-delivery-summary]");
  const state = status => delivery.locator('[data-status="' + status + '"]').waitFor();
  const unknown = async status => {
    await state(status);
    assert.equal(await delivery.locator("[data-shipping-fee], [data-delivery-estimate]").count(), 0);
  };
  const summary = page.locator("[data-checkout-summary] summary");
  const assertGroup = async (shop, currency) => {
    await summary.waitFor();
    assert.deepEqual(JSON.parse(new URL(page.url()).searchParams.get("group")), [shop, currency]);
    assert((await summary.innerText()).includes(currency));
  };
  const unobstructed = async selector => {
    const target = page.locator(selector);
    await target.waitFor();
    assert(await target.evaluate(node => {
      const r = node.getBoundingClientRect();
      const support = document.querySelector(".support-launch").getBoundingClientRect();
      return r.height >= 44 && node.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2))
        && (support.bottom <= r.top || support.top >= r.bottom || support.left >= r.right || support.right <= r.left);
    }), name + " obstructed action " + selector);
  };
  try {
    await goto("shop");
    const receipt = page.waitForResponse(res => res.url().endsWith("/analytics-consent") && res.request().method() === "POST");
    await page.locator(".analytics-consent-actions button").last().click();
    assert.equal((await (await receipt).json()).consent, "denied");
    await page.locator(".analytics-consent-panel").waitFor({ state: "hidden" });
    const card = page.locator("main .marketplace-product-card").first();
    await card.waitFor();
    const firstProduct = (await card.boundingBox()).y;
    assert(firstProduct < height - 72);
    assert.equal(await page.locator('a[href^="/store/shops"],a[href^="/store/shop/"],a[href*="shop="]').count(), 0);
    await capture("catalog");
    const search = page.locator('form[role="search"] input[name="q"]');
    const term = await card.locator("h3").innerText();
    await search.fill(term);
    await search.press("Enter");
    await page.waitForURL(url => url.pathname === "/store/search" && url.searchParams.get("q") === term);
    await page.locator('[data-search-region="results"] article').first().waitFor();
    await goto("product/" + product);
    assert.equal(await page.locator("[data-pdp-seller], [data-pdp-offers]").count(), 0);
    await unknown("destination-required");
    const country = delivery.locator("select");
    await country.selectOption("US");
    await state("quote-current");
    await capture("product");
    await country.selectOption("DE");
    await unknown("destination-unavailable");
    // Drop exactly one real request. Never substitute a successful quote.
    await page.route("**/v1/shop/quote?**", route => route.abort("failed"), { times: 1 });
    await country.selectOption("US");
    await unknown("quote-unavailable");
    await delivery.locator('[data-status="quote-unavailable"] button').click();
    await state("quote-current");
    const actions = page.locator("[data-pdp-actions]");
    await actions.evaluate(node => node.scrollIntoView({ block: "center", behavior: "instant" }));
    await unobstructed('[data-action="add-to-cart"]');
    await unobstructed('[data-action="buy-now"]');
    await actions.evaluate(node => window.scrollBy({ top: node.getBoundingClientRect().bottom, behavior: "instant" }));
    const sticky = '[data-pdp-sticky][aria-hidden="false"] button';
    await page.locator(sticky).waitFor();
    await page.locator(sticky).evaluate(node => Promise.all(node.parentElement.parentElement.getAnimations().map(a => a.finished)));
    await unobstructed(sticky);
    await capture("sticky");
    await page.locator(sticky).click();
    await drawer.waitFor();
    assert((await drawer.locator(".cart-currency-title").innerText()).includes("USD"));
    assert.equal(await drawer.locator(".btn-primary").count(), 1);
    await drawer.locator(".cart-line-controls [role=group] button").last().click();
    await capture("drawer");
    await drawer.locator('.cart-drawer-primary[data-action="checkout-group"]').click();
    await assertGroup("", "USD");
    await page.locator('[data-cart-review="ready"]').waitFor();
    await page.locator('[data-total-state="ready"]').waitFor();
    assert.equal(await page.locator(".shop-header-search").count(), 0);
    assert.equal(await summary.locator("strong bdi").first().innerText(), "USD");
    assert((await summary.locator('[data-currency-role="payment"] span').innerText()).includes("2"));
    const box = await summary.boundingBox();
    assert(box.y >= 0 && box.y + box.height < height);
    await capture("checkout");
    await summary.click();
    await page.locator("[data-checkout-summary] li").waitFor();
    assert.equal(await page.locator("[data-checkout-summary] li").count(), 1);
    await page.locator(".checkout-fields input[name=email]").fill("example@example.com");
    assert(await page.locator(".checkout-field").evaluateAll(labels => labels.length >= 7 && labels.every(label =>
      label.querySelector("span").innerText.trim() && label.querySelector("[autocomplete]")?.labels[0] === label)));
    const destination = page.locator(".checkout-fields select");
    assert.equal(await destination.inputValue(), "US");
    await destination.selectOption("DE");
    await page.locator('.checkout-layout [data-status="destination-unavailable"]').waitFor();
    assert(await page.locator('.checkout-layout button[type=submit]').isDisabled());
    assert.equal(await page.locator("[data-checkout-total] strong").count(), 0);
    await destination.selectOption("US");
    await page.locator('[data-total-state="ready"]').waitFor();
    await page.locator(".checkout-cart-link").click();
    await page.locator('.cart-line-image[data-image-state="loaded"]').waitFor();
    await page.locator('[data-cart-review="ready"]').waitFor();
    await page.locator('.cart-group-summary [aria-live="polite"]').waitFor();
    await capture("cart");

    // A second USD item joins the original basket, while EUR has its own checkout.
    for (const path of [other, second]) {
      await goto("product/" + path);
      await page.locator("[data-pdp-image-stage] [data-image-placeholder]").waitFor();
      await page.locator('[data-action="add-to-cart"]').click();
      await drawer.waitFor();
    }
    assert.equal(await drawer.locator(".cart-drawer-group-cta").count(), 2);
    await drawer.locator('[data-action="review-groups"]').click();
    await page.locator(".cart-group").nth(1).waitFor();
    assert.equal(await page.locator(".cart-group .cart-subtotal strong").count(), 2);
    await capture("groups");
    await page.locator(".cart-group [data-action=checkout-group]").nth(1).click();
    await assertGroup("", "EUR");
    assert.equal(await page.locator("[data-checkout-summary] li").count(), 1);
    await page.locator(".checkout-cart-link").click();
    await page.locator(".cart-group [data-action=checkout-group]").first().click();
    await assertGroup("", "USD");
    assert.equal(await page.locator("[data-checkout-summary] li").count(), 2);
    assert.deepEqual(errors, []);
    results.push({ name, firstProduct, summaryBottom: box.y + box.height, groups: 2 });
  } catch (error) {
    await page.screenshot({ path: join(output, name + "-failure.png") });
    console.error(name, page.url(), errors);
    throw error;
  } finally {
    await context.close();
  }
}

try {
  for (const view of [[1440, 920, "zh-CN"], [1440, 920, "en"], [390, 844, "zh-CN"], [390, 844, "en"], [390, 844, "ar"], [320, 720, "de"]]) await purchase(...view);
  await writeFile(join(output, "results.json"), JSON.stringify(results, null, 2));
  console.table(results);
} finally {
  await browser.close();
}
