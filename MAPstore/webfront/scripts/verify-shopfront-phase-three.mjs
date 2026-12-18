// Local real-service acceptance only. Disposable guest data, no order creation.
import assert from "node:assert/strict";
import { mkdir, mkdtemp, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { chromium } from "playwright";

const base = new URL(process.env.SHOP_UI_BASE || "http://127.0.0.1:5173/store/");
assert(["127.0.0.1", "localhost"].includes(base.hostname) && base.pathname === "/store/");
const slugs = [process.env.SHOP_UI_PRODUCT, process.env.SHOP_UI_RECENT];
assert(slugs.every(s => s && !/[/?#]/.test(s)) && slugs[0] !== slugs[1], "Provide two different local product slugs");
const output = process.env.SHOP_UI_EVIDENCE || await mkdtemp(join(tmpdir(), "shopfront-phase-three-"));
await mkdir(output, { recursive: true });
const browser = await chromium.launch({ channel: "chrome" });
const results = [];

async function run(width, height, locale) {
  const mobile = width < 768;
  const device = mobile ? "mobile" : "desktop";
  const context = await browser.newContext({ viewport: { width, height }, locale, isMobile: mobile, hasTouch: mobile });
  const page = await context.newPage();
  page.setDefaultTimeout(9000);
  const errors = [], signals = [], batches = [], detailGets = [];
  const cards = page.waitForResponse(r => new URL(r.url()).pathname === "/v1/shop/wishlist/products");
  page.on("pageerror", e => errors.push(e.message));
  page.on("response", r => {
    const url = new URL(r.url());
    if (url.pathname.startsWith("/v1/shop/") && !r.ok()) errors.push([url.pathname, r.status()]);
    if (url.pathname === "/v1/shop/track") {
      const body = r.request().postDataJSON();
      if (r.request().headers().referer) errors.push("Unexpected telemetry referrer");
      signals.push(body);
    }
    if (url.pathname === "/v1/shop/wishlist/products") batches.push([url.searchParams.get("shop"), r.request().postDataJSON().product_ids]);
    if (url.pathname.startsWith("/v1/shop/products/")) detailGets.push(url.pathname);
  });
  const capture = async label => {
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "horizontal overflow");
    await page.screenshot({ path: join(output, device + "-" + label + ".png"), animations: "disabled" });
  };
  const setConsent = async consent => {
    const reply = page.waitForResponse(r => r.url().endsWith("/analytics-consent") && r.request().method() === "POST");
    await page.locator(".analytics-consent-actions button").nth(consent === "granted" ? 0 : 1).click();
    assert.equal((await (await reply).json()).consent, consent);
    await page.locator(".analytics-consent-panel").waitFor({ state: "hidden" });
  };
  const focused = selector => page.waitForFunction(s => document.activeElement?.matches(s), selector);
  const schema = () => page.locator('script[type="application/ld+json"]').evaluateAll(nodes => nodes.map(n => JSON.parse(n.textContent)));
  const privatePage = async () => {
    await page.locator('meta[name="robots"][content*="noindex"]').waitFor({ state: "attached" });
    assert.equal(await page.locator('link[rel="canonical"],meta[property="og:url"]').count(), 0);
    assert(!(await schema()).some(n => n["@type"] === "Product"));
  };
  try {
    const history = await Promise.all(slugs.map(async slug => {
      const response = await context.request.get(new URL("/v1/shop/products/" + encodeURIComponent(slug) + "?shop=platform", base).href);
      assert(response.ok());
      const p = await response.json();
      assert(p.id && p.slug === slug && (!p.seller || p.seller.store_slug === "platform"));
      return p;
    }));
    const product = history[0];
    const path = "/store/product/" + encodeURIComponent(product.slug || product.id);
    await page.addInitScript(({ locale, ids }) => {
      localStorage.setItem("mapshop_lang", locale);
      if (sessionStorage.getItem("seeded")) return;
      sessionStorage.setItem("seeded", "1");
      const recent = [...ids.map(id => ({ id })), { id: "unrelated", shop: "other-store" }];
      localStorage.setItem("mapshop_shopping_v1", JSON.stringify({ version: 1, recent }));
    }, { locale, ids: history.map(p => p.id) });
    await page.goto(base.href + "?utm_source=private-marker", { waitUntil: "networkidle" });
    await page.locator("[data-recommendations] article").first().waitFor();
    assert.deepEqual(batches, [["platform", history.map(p => p.id)]]);
    assert.deepEqual(detailGets, []);
    const batch = await (await cards).json();
    assert.equal(batch.products.length, 2);
    assert(batch.products.every(p => p.seller.store_slug === "platform"));
    assert.equal(await page.locator("[data-recent-products] article").count(), 2);
    const picks = await page.locator("[data-recommendations] h3 a").evaluateAll(links => links.map(a => a.pathname));
    assert(picks.length > 0 && picks.length <= 6 && new Set(picks).size === picks.length);
    assert(picks.every(p => p.startsWith("/store/product/") && !history.some(item => p.endsWith("/" + encodeURIComponent(item.slug || item.id)))));
    assert.equal(await page.locator(".marketplace-intro-art").getAttribute("fetchpriority"), "high");
    assert.equal(await page.evaluate(() => performance.getEntriesByType("resource").filter(r => r.name.includes("global-marketplace-v2")).length), 1);
    const home = new URL(await page.locator('link[rel="canonical"]').getAttribute("href"));
    assert.equal(home.pathname + home.search, "/store/");
    assert.equal((await schema()).filter(n => n["@type"] === "Organization").length, 1);
    assert.equal(signals.length, 0);
    assert.equal(await page.evaluate(() => localStorage.getItem("mapshop.analytics.sid")), null);
    await page.keyboard.press("Tab");
    await focused(".skip-to-content");
    await capture("skip");
    await page.keyboard.press("Enter");
    await focused("#shop-main");
    await setConsent("granted");
    if (mobile) {
      const menu = page.locator(".shop-bottom-nav button[aria-haspopup=dialog]").first();
      await menu.focus();
      await menu.press("Enter");
      await focused("#shop-menu button");
      await page.keyboard.press("Shift+Tab");
      await focused("#shop-menu :focus");
      await page.keyboard.press("Escape");
      assert(await menu.evaluate(n => n === document.activeElement));
    } else {
      const departments = page.locator('[aria-controls="market-departments"]').first();
      await departments.press("ArrowDown");
      await focused("#market-departments :focus");
      await page.keyboard.press("Escape");
      assert(await departments.evaluate(n => n === document.activeElement));
    }
    const recent = page.locator("[data-recent]");
    const query = (await recent.locator("[data-recent-products] h3").first().innerText()).trim();
    await recent.evaluate(node => node.scrollIntoView({ block: "start", behavior: "instant" }));
    await page.waitForLoadState("networkidle");
    await capture("recommendations");
    await recent.locator(".home-history-heading button").click();
    await recent.waitFor({ state: "detached" });
    assert.deepEqual(await page.evaluate(() => JSON.parse(localStorage.getItem("mapshop_shopping_v1")).recent), [{id: "unrelated", shop: "other-store"}]);

    const search = page.locator('form[role="search"] input[name="q"]');
    await search.fill(query);
    await search.press("Enter");
    const result = page.locator('[data-search-region="results"] h3 a[href="' + path + '"]').first();
    await result.waitFor();
    await privatePage();
    await page.waitForLoadState("networkidle");
    await result.click();
    const delivery = page.locator("[data-pdp-delivery-summary]");
    await delivery.locator("select").selectOption("US");
    await delivery.locator('[data-status="quote-current"]').waitFor();
    const ld = (await schema()).filter(n => n["@type"] === "Product");
    assert.equal(ld.length, 1);
    assert.equal(ld[0].name, await page.locator("[data-pdp-title]").innerText());
    assert.equal(ld[0].offers.priceCurrency, product.currency);
    assert.equal(ld[0].offers.price, ((product.gross_cents ?? product.price_cents) / 100).toFixed(2));
    assert.equal(ld[0].url, new URL(path, home).href);
    assert.equal(await page.locator('link[rel="canonical"]').getAttribute("href"), ld[0].url);
    await page.locator('[data-action="add-to-cart"]').click();
    await focused("#cart-drawer button");
    await page.keyboard.press("Shift+Tab");
    await focused("#cart-drawer :focus");
    await page.keyboard.press("Tab");
    await focused("[data-cart-drawer-close]");
    // SPA navigation can leave networkidle satisfied while an Order request is still in flight.
    const checkoutSignal = page.waitForResponse(response =>
      new URL(response.url()).pathname === "/v1/shop/track" &&
      response.request().postDataJSON()?.event === "begin_checkout");
    await Promise.all([checkoutSignal, page.locator('#cart-drawer [data-action="checkout-group"]').click()]);
    await page.locator('[data-cart-review="ready"]').waitFor();
    await page.locator('[data-total-state="ready"]').waitFor();
    await privatePage();
    await page.waitForLoadState("networkidle");
    await capture("checkout");
    for (const event of ["search", "search_click", "product_view", "add_to_cart", "begin_checkout"]) {
      assert.equal(signals.filter(s => s.event === event).length, 1, event);
    }
    assert.equal(signals.filter(s => s.event === "page_view" && s.meta.placement === "cart_drawer").length, 1);
    assert.equal(new Set(signals.map(s => s.session_id)).size, 1);
    assert.equal(new Set(signals.map(s => s.idempotency_key)).size, signals.length);
    for (const s of signals) {
      assert(s.session_id && s.consent === "granted" && s.context.device === device && s.context.placement === "platform");
      assert(!JSON.stringify(s).includes(query) && !JSON.stringify(s).includes("private-marker"));
      assert(!("query" in s.meta) && !/[?#]/.test(s.path));
    }
    const count = signals.length;
    await page.locator(".analytics-consent-entry").click();
    await setConsent("denied");
    await page.goto(new URL("shop", base).href, { waitUntil: "networkidle" });
    assert.equal(signals.length, count);
    assert.equal(await page.evaluate(() => localStorage.getItem("mapshop.analytics.sid")), null);
    assert.deepEqual(errors, []);
    results.push({ device, width, locale, picks: picks.length, historyRequests: batches.length, authorizedEvents: count });
  } catch (error) {
    await page.screenshot({ path: join(output, device + "-failure.png") });
    console.error(device, new URL(page.url()).pathname, errors, signals.map(s => s.event), await page.evaluate(() => document.activeElement?.outerHTML.slice(0, 110)));
    throw error;
  } finally { await context.close(); }
}

try {
  await run(1440, 920, "zh-CN");
  await run(390, 844, "en");
  await writeFile(join(output, "report.json"), JSON.stringify(results, null, 2));
  console.log(results);
} finally { await browser.close(); }
