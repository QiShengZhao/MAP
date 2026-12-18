// Local, real gateway. Use two different merchants with one shared product slug.
// Only guest data in disposable browser contexts is changed. No orders are submitted.
import assert from "node:assert/strict";
import { mkdir, mkdtemp, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { chromium } from "playwright";

const base = new URL(process.env.SHOP_UI_BASE || "http://127.0.0.1:5173/store/");
assert(["127.0.0.1", "localhost"].includes(base.hostname) && base.pathname === "/store/");
const { SHOP_UI_SELLER: first, SHOP_UI_OTHER_SELLER: second, SHOP_UI_PRODUCT: slug } = process.env;
for (const key of [first, second, slug]) assert(key && !/[/?#]/.test(key), "Set both sellers and a shared product slug");
assert(first !== second && ![first, second].some(key => ["self", "platform"].includes(key)));
const dir = process.env.SHOP_UI_EVIDENCE || await mkdtemp(join(tmpdir(), "shopfront-multi-"));
await mkdir(dir, { recursive: true });
const results = [];
const browser = await chromium.launch({ channel: "chrome" });

async function check(width) {
  const mobile = width < 768;
  const context = await browser.newContext({ locale: "zh-CN", viewport: { width, height: mobile ? 844 : 920 },
    isMobile: mobile, hasTouch: mobile });
  const page = await context.newPage();
  page.setDefaultTimeout(9000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const goto = path => page.goto(new URL(path, base).href, { waitUntil: "networkidle" });
  const capture = async name => {
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), name + " overflow");
    await page.screenshot({ path: join(dir, width + "-" + name + ".png"), animations: "disabled" });
  };
  const read = async path => {
    const response = await context.request.get(new URL("/v1/shop/" + path, base).href);
    assert(response.ok(), path + " returned " + response.status());
    return response.json();
  };
  const path = "product/" + encodeURIComponent(slug);
  const facts = async (shop, lang) => {
    const { shop: merchant } = await read("shops/" + shop + "?lang=" + lang);
    const product = await read("products/" + encodeURIComponent(slug) + "?shop=" + shop + "&lang=" + lang);
    assert.equal(product.slug, slug);
    assert.equal(product.currency, "USD");
    return { shop, merchant, product };
  };
  try {
    const stores = await Promise.all([facts(first, "zh-CN"), facts(second, "zh-CN")]);
    assert.notEqual(stores[0].product.id, stores[1].product.id);
    assert.notEqual(stores[0].merchant.tenant_id, stores[1].merchant.tenant_id);
    await goto("shops");
    const receipt = page.waitForResponse(r => r.url().endsWith("/analytics-consent") && r.request().method() === "POST");
    await page.locator(".analytics-consent-actions button").last().click();
    assert.equal((await (await receipt).json()).consent, "denied");
    await page.locator(".analytics-consent-panel").waitFor({ state: "hidden" });
    for (const { shop, merchant } of stores) {
      const link = page.locator('.merchant-directory-grid a[href$="/shop/' + shop + '"]');
      assert.equal(await link.locator("h2").innerText(), merchant.store_name);
    }
    await capture("directory");
    for (const { shop, merchant, product } of stores) {
      await goto("shop/" + shop);
      const scope = page.locator('[data-shop-slug="' + shop + '"]');
      assert.equal(await scope.getAttribute("data-shop-tenant"), merchant.tenant_id);
      assert.equal(await scope.locator("h1").innerText(), merchant.store_name);
      if (!merchant.is_self_operated) assert.equal(await scope.locator("[data-self-brand]").count(), 0);
      if (shop === second) {
        const release = scope.locator("[data-storefront-revision]");
        await release.waitFor();
        assert.equal(await scope.locator(".merchant-store-products").count(), 0);
        const cta = release.locator('a[href$="/shop/' + shop + '?catalog=1"]').first();
        await release.locator('a.btn-primary[href$="/' + path + '?shop=' + shop + '"]').waitFor();
        await capture("published");
        await cta.click();
        await scope.locator(".merchant-store-products").waitFor();
        assert.equal(await release.count(), 0);
      }
      const url = "/store/" + path + "?shop=" + shop;
      const card = scope.locator('a.product-card-media[href="' + url + '"]');
      await card.waitFor();
      const search = scope.locator('input[name="q"]');
      await search.fill(product.name);
      await search.press("Enter");
      await page.waitForURL(url => url.pathname.endsWith("/shop/" + shop) && url.searchParams.get("q") === product.name);
      await card.click();
      await page.waitForURL(new URL(url, base).href);
      assert.equal(await page.locator("[data-pdp-title]").innerText(), product.name);
      assert.equal(await page.locator("[data-pdp-seller]").innerText(), merchant.store_name);
      const delivery = page.locator("[data-pdp-delivery-summary]");
      await delivery.locator("select").selectOption("US");
      await delivery.locator('[data-status="quote-current"]').waitFor();
      const wish = page.locator(".pdp-adjustments button:has(svg.lucide-heart)");
      await wish.click();
      await page.locator(".pdp-adjustments button[aria-pressed=true]:has(svg.lucide-heart)").waitFor();
      await page.locator('[data-action="add-to-cart"]').click();
      await page.locator("#cart-drawer .cart-line").first().waitFor();
    }
    await goto("wishlist");
    await page.reload({ waitUntil: "networkidle" });
    const cards = page.locator("main .marketplace-product-card");
    await cards.nth(1).waitFor();
    assert.equal(await cards.count(), 2);
    for (const { shop, product, merchant } of stores) {
      const card = cards.filter({ has: page.locator('a.product-card-media[href$="?shop=' + shop + '"]') });
      assert.equal(await card.locator("h3").innerText(), product.name);
      assert.equal(await card.locator(".product-card-seller").innerText(), merchant.store_name);
    }
    await capture("wishlist");
    const german = await Promise.all([facts(first, "de"), facts(second, "de")]);
    await page.locator(".shop-language select").selectOption("de");
    for (const { shop, product } of german) {
      await cards.filter({ has: page.locator('a.product-card-media[href$="?shop=' + shop + '"]') })
        .getByRole("heading", { name: product.name, exact: true }).waitFor();
    }
    await goto("cart");
    await page.locator(".cart-group").nth(1).waitFor();
    assert.equal(await page.locator(".cart-group").count(), 2);
    await capture("cart");
    for (const { shop, merchant, product } of german) {
      const group = page.locator(".cart-group").filter({ has: page.locator('.cart-line a[href$="?shop=' + shop + '"]') });
      assert.equal(await group.locator(".cart-line a").innerText(), product.name);
      assert((await group.locator(".cart-seller").innerText()).includes(merchant.store_name));
      await group.locator('[data-action="checkout-group"]').click();
      await page.locator('[data-cart-review="ready"]').waitFor();
      await page.locator('[data-total-state="ready"]').waitFor();
      assert.deepEqual(JSON.parse(new URL(page.url()).searchParams.get("group")), [shop, "USD"]);
      const summary = page.locator("[data-checkout-summary]");
      assert((await summary.locator("summary").innerText()).includes(merchant.store_name));
      await summary.locator("summary").click();
      assert.equal(await summary.locator("li").count(), 1);
      assert((await summary.locator("li").innerText()).includes(product.name));
      await page.locator(".checkout-cart-link").click();
      await page.locator(".cart-group").nth(1).waitFor();
    }
    assert.deepEqual(errors, []);
    results.push({ width, shops: stores.map(s => s.shop), products: stores.map(s => s.product.id) });
  } catch (error) {
    console.error(width, page.url(), errors);
    await page.screenshot({ path: join(dir, width + "-failure.png") });
    throw error;
  } finally {
    await context.close();
  }
}
try {
  for (const width of [1440, 390]) await check(width);
  await writeFile(join(dir, "results.json"), JSON.stringify(results, null, 2));
  console.log("Cross-store product, published links, search, wishlist and grouped checkout passed", results);
} finally {
  await browser.close();
}
