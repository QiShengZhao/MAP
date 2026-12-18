// Validate the running local Shopfront against a real gateway containing another seller.
// Only disposable guest state is changed. No order is submitted.
import assert from "node:assert/strict";
import { mkdir, mkdtemp, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { chromium } from "playwright";

const base = new URL(process.env.SHOP_UI_BASE || "http://127.0.0.1:5173/store/");
assert(["127.0.0.1", "localhost"].includes(base.hostname) && base.pathname === "/store/");
const { SHOP_UI_OTHER_SELLER: other, SHOP_UI_PRODUCT: slug } = process.env;
for (const key of [other, slug]) assert(key && !/[/?#]/.test(key), "Set a second seller and a shared product slug");
assert(!["platform", "self"].includes(other));
const output = process.env.SHOP_UI_EVIDENCE || await mkdtemp(join(tmpdir(), "shopfront-single-"));
await mkdir(output, { recursive: true });
const path = "product/" + encodeURIComponent(slug);
const results = [];
const browser = await chromium.launch({ channel: "chrome" });
async function run(width) {
  const mobile = width < 768;
  const context = await browser.newContext({ locale: "zh-CN", viewport: { width, height: mobile ? 844 : 920 },
    isMobile: mobile, hasTouch: mobile });
  const page = await context.newPage();
  page.setDefaultTimeout(9500);
  const errors = [];
  const observed = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("request", request => {
    const url = new URL(request.url());
    const route = url.pathname;
    if (!route.startsWith("/v1/shop/")) return;
    if (/\/shops(?:\/|$)|\/product-offers\/|\/orders$/.test(route)) errors.push(route);
    if (url.searchParams.has("shop") && url.searchParams.get("shop") !== "platform") errors.push(route);
    if (/\/(?:marketplace\/products|wishlist\/products|products\/[^/]+|quote|payment-methods)$/.test(route)) {
      observed.push(route);
      if (url.searchParams.get("shop") !== "platform") errors.push("Unscoped " + route);
    }
  });
  const product = async (shop, lang) => {
    const res = await context.request.get(new URL("/v1/shop/products/" + encodeURIComponent(slug), base).href, { params: { shop, lang } });
    assert(res.ok(), "Expected two available products with one shared URL slug");
    const item = await res.json();
    assert.equal(item.slug, slug);
    return item;
  };
  const visit = async route => page.goto(new URL(route, base).href, { waitUntil: "networkidle" });
  const capture = async step => {
    assert.equal(await page.locator('a[href^="/store/shops"],a[href^="/store/shop/"],a[href*="shop="],.product-card-seller,[data-pdp-seller]').count(), 0);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), step + " overflow");
    await page.screenshot({ path: join(output, width + "-" + step + ".png"), animations: "disabled" });
  };
  try {
    const local = await product("platform", "zh-CN");
    const foreign = await product(other, "zh-CN");
    assert.notEqual(local.id, foreign.id);
    assert.notEqual(local.name, foreign.name);
    await visit("");
    const receipt = page.waitForResponse(r => r.url().endsWith("/analytics-consent") && r.request().method() === "POST");
    await page.locator(".analytics-consent-actions button").last().click();
    assert.equal((await (await receipt).json()).consent, "denied");
    await page.locator(".analytics-consent-panel").waitFor({ state: "hidden" });
    await capture("home");
    if (process.env.SHOP_UI_PUBLISHED === "1") {
      const release = page.locator("main [data-storefront-revision]");
      await release.locator('a[href="/store/shop"]').first().waitFor();
      await release.locator('a[href="/store/' + path + '"]').first().waitFor();
      await release.locator(".marketplace-product-card").first().waitFor();
      const canonical = new URL(await page.locator('link[rel="canonical"]').getAttribute("href"));
      assert.equal(canonical.pathname + canonical.search, "/store/");
      assert.equal(await page.locator('meta[property="og:title"]').getAttribute("content"), await page.title());
      const hero = release.locator("[data-storefront-hero] h2").first();
      if (await hero.count()) assert((await page.title()).includes((await hero.innerText()).trim()));
    }
    for (const old of ["shops", "shop/" + other, "shop/" + other + "/journal", path + "?shop=" + other]) {
      await visit(old);
      await page.waitForURL(new URL("shop", base).href);
      await page.locator(".marketplace-product-card").first().waitFor();
      assert(!(await page.locator("main").innerText()).includes(foreign.name));
    }
    assert(!observed.some(item => item.endsWith("/products/" + slug)), "foreign bookmarks must never open a local product");
    await visit("search?" + new URLSearchParams({ q: foreign.name }));
    assert.equal(await page.locator('main h3').filter({ hasText: foreign.name }).count(), 0);
    await visit(path + "?shop=platform");
    await page.waitForURL(new URL(path, base).href);
    assert.equal(await page.locator("[data-pdp-title]").innerText(), local.name);
    const delivery = page.locator("[data-pdp-delivery-summary]");
    await delivery.locator("select").selectOption("US");
    await delivery.locator('[data-status="quote-current"]').waitFor();
    await capture("product");
    await page.evaluate(({ other, foreign, local }) => {
      localStorage.setItem("mapshop_wishlist", JSON.stringify([foreign.id, local.id]));
      localStorage.setItem("mapshop_cart", JSON.stringify([{ shop: other, productId: foreign.id,
        slug: foreign.slug, name: foreign.name, currency: foreign.currency, price_cents: foreign.price_cents, qty: 1 }]));
    }, { other, foreign, local });
    await visit("wishlist");
    const cards = page.locator("main .marketplace-product-card");
    await cards.first().waitFor();
    assert.equal(await cards.count(), 1);
    assert.equal(await cards.locator("h3").innerText(), local.name);
    assert.deepEqual(await page.evaluate(() => JSON.parse(localStorage.getItem("mapshop_wishlist"))), [foreign.id]);
    await capture("wishlist");
    await page.locator(".shop-language select").selectOption("de");
    const german = await product("platform", "de");
    await cards.getByRole("heading", { name: german.name, exact: true }).waitFor();
    await cards.locator("a.product-card-media").click();
    await page.locator('[data-action="add-to-cart"]').click();
    await page.locator("#cart-drawer .cart-line").first().waitFor();
    await visit("cart");
    await page.locator('[data-cart-review="ready"]').waitFor();
    assert.equal(await page.locator(".cart-group").count(), 1);
    assert.equal(await page.locator(".cart-line a").innerText(), german.name);
    const saved = await page.evaluate(() => JSON.parse(localStorage.getItem("mapshop_cart")));
    assert(saved.some(row => row.shop === other && row.productId === foreign.id));
    await capture("cart");
    await page.locator('.cart-group [data-action="checkout-group"]').click();
    await page.locator('[data-total-state="ready"]').waitFor();
    assert.deepEqual(JSON.parse(new URL(page.url()).searchParams.get("group")), ["", "USD"]);
    assert.equal(await page.locator("[data-checkout-summary] li").count(), 1);
    await capture("checkout");
    await visit("checkout?" + new URLSearchParams({ group: JSON.stringify([other, "USD"]) }));
    assert.equal(await page.locator('[data-total-state="ready"], button[type=submit][form=checkout]').count(), 0);
    assert(!observed.some(route => route.endsWith("/products/" + foreign.id)));
    for (const route of ["/marketplace/products", "/wishlist/products", "/quote"]) assert(observed.includes("/v1/shop" + route), route);
    assert.deepEqual(errors, []);
    results.push({ width, local: local.id, excluded: foreign.id });
  } catch (error) {
    console.error(width, page.url(), errors);
    await page.screenshot({ path: join(output, width + "-failure.png") });
    throw error;
  } finally { await context.close(); }
}
try {
  for (const width of [1440, 390]) await run(width);
  await writeFile(join(output, "results.json"), JSON.stringify(results, null, 2));
  console.log("Single-store navigation, legacy data and checkout passed", results);
} finally { await browser.close(); }
