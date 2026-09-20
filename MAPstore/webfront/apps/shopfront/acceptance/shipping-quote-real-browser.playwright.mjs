import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { mkdirSync, writeFileSync } from "node:fs";

const { chromium } = createRequire(import.meta.url)(process.env.MAP_PLAYWRIGHT_MODULE || "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright");
const base = process.env.SHOPFRONT_SHIPPING_BASE;
const product = process.env.SHOPFRONT_SHIPPING_PRODUCT;
const shop = process.env.SHOPFRONT_SHIPPING_SHOP;
if (!base || !product || !shop) throw new Error("Set SHOPFRONT_SHIPPING_BASE, SHOPFRONT_SHIPPING_PRODUCT, and SHOPFRONT_SHIPPING_SHOP to an existing isolated service/product; this script never fabricates API responses.");
const origin = base.replace(/\/$/, "");
const artifactDir = process.env.SHOPFRONT_SHIPPING_ARTIFACT_DIR || `/tmp/map-t12-shipping-quote-real-browser-${Date.now()}`;
mkdirSync(artifactDir, { recursive: true });
const browser = await chromium.launch({ channel: "chrome", headless: true });
const contexts = [];
const pages = [];
const quotes = [];
const evidence = { base, product, shop, quotes, artifact_dir: artifactDir, boundary: "real quote API observed; no route.fulfill, fake quote, payment, or charge" };
const quoteResponse = (page, surface, expected = {}) => page.waitForResponse(response => {
  try {
    const url = new URL(response.url());
    return url.pathname === "/v1/shop/quote"
      && (!expected.country || url.searchParams.get("country") === expected.country)
      && (!expected.items || url.searchParams.get("items") === expected.items);
  } catch { return false; }
}).then(async response => {
  const payload = await response.json();
  const record = { surface, url: response.url(), status: response.status(), payload };
  quotes.push(record);
  assert.equal(response.status(), 200, `quote request failed: ${record.url}`);
  assert(Number.isInteger(payload.shipping_fee_cents) && payload.shipping_fee_cents >= 0, `quote must return a known non-negative integer fee: ${record.url}`);
  assert.equal(payload.currency, "USD", `quote currency must match the fixture settlement currency: ${record.url}`);
  assert.equal(payload.total_cents, payload.subtotal_cents + payload.shipping_fee_cents + payload.tax.payable_cents, `quote total must reconcile from its returned components: ${record.url}`);
  if (payload.shipping_fee_cents === 0) {
    assert(payload.zone_details?.free_shipping_threshold_cents > 0 && payload.subtotal_cents >= payload.zone_details.free_shipping_threshold_cents, `zero shipping must be explained by a reached free-shipping threshold: ${record.url}`);
  }
  return record;
});
const quoteFailure = (page, surface, expected = {}) => page.waitForResponse(response => {
  try {
    const url = new URL(response.url());
    return url.pathname === "/v1/shop/quote"
      && (!expected.country || url.searchParams.get("country") === expected.country)
      && (!expected.items || url.searchParams.get("items") === expected.items);
  } catch { return false; }
}).then(async response => {
  const payload = await response.json();
  const record = { surface, url: response.url(), status: response.status(), payload };
  quotes.push(record);
  assert.equal(response.status(), 422, `unsupported destination must be rejected by the real quote API: ${record.url}`);
  assert.match(String(payload.detail || ""), /shipping not available/i, `unsupported destination response must explain delivery availability: ${record.url}`);
  return record;
});
const selectCountryAndCapture = async (page, country, surface) => {
  const request = quoteResponse(page, surface, { country });
  await page.locator('main select[autocomplete="country"]').first().selectOption(country);
  return request;
};
const clickAndCapture = async (page, locator, surface) => {
  const request = quoteResponse(page, surface);
  await locator.click();
  return request;
};
try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } }); contexts.push(context);
  await context.addInitScript(() => localStorage.setItem("mapshop_lang", "en"));
  const page = await context.newPage();
  pages.push(page);
  await page.goto(`${origin}/store/product/${encodeURIComponent(product)}?shop=${encodeURIComponent(shop)}`);
  await page.getByRole("heading").first().waitFor();
  const catalogCurrency = page.locator('[data-currency-role="catalog"]');
  assert.match(await catalogCurrency.textContent() || "", /Catalog currency:\s*USD/, "product detail must identify the catalog currency");
  assert.equal(await page.locator('[data-currency-role="reference"]').count(), 0, "no reference currency may be rendered without a conversion source");
  await selectCountryAndCapture(page, "US", "product-destination-US");
  await clickAndCapture(page, page.getByRole("button", { name: "Red" }), "product-sku-red");
  await clickAndCapture(page, page.getByRole("button", { name: "Increase quantity" }), "product-quantity-2");
  await page.getByRole("button", { name: "Add to cart" }).click();
  await page.goto(`${origin}/store/cart`);
  await page.getByRole("heading", { name: /cart/i }).waitFor();
  assert.match(await page.locator('[data-currency-role="checkout-group"]').first().textContent() || "", /USD/, "cart group must identify its checkout currency");
  const cartItem = await page.evaluate(() => JSON.parse(localStorage.getItem("mapshop_cart") || "[]")[0]);
  const nextCartItems = `${cartItem.productId}~${cartItem.variant_id}:${cartItem.qty + 1}`;
  const cartQuote = quoteResponse(page, "cart-quantity-3", { country: "US", items: nextCartItems });
  await page.getByRole("button", { name: "Increase quantity" }).click();
  await cartQuote;
  await page.getByRole("button", { name: "Check out this group" }).click();
  await page.getByRole("heading", { name: "Checkout", exact: true }).waitFor();
  assert.match(await page.locator('[data-currency-role="payment"]').textContent() || "", /USD/, "checkout must identify the actual payment currency");
  assert.equal(await page.locator('main select[autocomplete="country"]').inputValue(), "US", "checkout must preserve the quoted US destination");
  assert.equal(await page.locator('[data-address-country="US"]').count(), 1, "US checkout must expose its address context");
  assert.equal(await page.locator('[data-address-field="postal"]').getAttribute("inputmode"), "numeric", "US postal input must use a numeric hint");
  await page.locator('input[autocomplete="email"]').first().fill("buyer@example.com");
  await page.getByRole("textbox", { name: "Name" }).fill("T12 Buyer");
  await page.getByRole("textbox", { name: "City" }).fill("Los Angeles");
  await page.locator('input[autocomplete="address-line1"]').fill("123 Long Cross-Border Commerce Avenue, Suite 1200");
  await page.locator('[data-address-field="region"]').fill("CA");
  await page.locator('[data-address-field="postal"]').fill("90001");
  await selectCountryAndCapture(page, "CA", "checkout-destination-CA");
  assert.equal(await page.locator('[data-status="quote-current"]').count(), 1, "checkout must expose the current quote after refresh");
  assert.equal(await page.locator('[data-address-country="CA"]').count(), 1, "CA checkout must expose its address context");
  assert.equal(await page.locator('[data-address-field="region"]').inputValue(), "", "country changes must not retain the prior country's region");
  assert.equal(await page.locator('[data-address-field="postal"]').inputValue(), "", "country changes must not retain the prior country's postal code");
  assert.equal(await page.locator('[data-address-field="postal"]').getAttribute("inputmode"), "text", "CA postal input must use a text hint");
  await page.locator('[data-address-field="region"]').fill("ON");
  await page.locator('[data-address-field="postal"]').fill("K1A 0B1");
  const deItems = nextCartItems;
  const deUnavailable = quoteFailure(page, "checkout-destination-DE-unavailable", { country: "DE", items: deItems });
  await page.locator('main select[autocomplete="country"]').first().selectOption("DE");
  await deUnavailable;
  await page.locator('[data-status="destination-unavailable"]').waitFor();
  assert.equal(await page.locator('[data-address-country="DE"]').count(), 1, "DE checkout must expose its address context");
  assert.equal(await page.locator('[data-address-field="postal"]').getAttribute("inputmode"), "numeric", "DE postal input must use a numeric hint");
  assert.equal(await page.locator('[data-status="quote-current"]').count(), 0, "unavailable DE must not expose a current quote");
  assert.equal(await page.getByRole("button", { name: "Place order" }).isDisabled(), true, "unavailable DE must block order placement");
  const caRecovery = quoteResponse(page, "checkout-destination-CA-address-recovery", { country: "CA", items: deItems });
  await page.locator('main select[autocomplete="country"]').first().selectOption("CA");
  await caRecovery;
  await page.locator('[data-status="quote-current"]').waitFor();
  await context.setOffline(true);
  await page.getByRole("link", { name: /review.*cart/i }).click();
  await page.getByRole("heading", { name: /cart/i }).waitFor();
  await page.getByRole("button", { name: "Increase quantity" }).click();
  const failedCartItem = await page.evaluate(() => JSON.parse(localStorage.getItem("mapshop_cart") || "[]")[0]);
  const failedCartItems = `${failedCartItem.productId}~${failedCartItem.variant_id}:${failedCartItem.qty}`;
  await page.getByRole("button", { name: "Check out this group" }).click();
  await page.getByRole("heading", { name: "Checkout", exact: true }).waitFor();
  await page.locator('[data-status="quote-refreshing"]').waitFor();
  assert.equal(await page.locator('[data-status="quote-current"]').count(), 0, "failed refresh must hide the previous quote");
  assert.equal(await page.getByRole("button", { name: "Place order" }).isDisabled(), true, "failed refresh must lock checkout");
  await page.screenshot({ path: `${artifactDir}/checkout-stale-offline.png`, fullPage: true });
  await context.setOffline(false);
  const recoveryQuote = quoteResponse(page, "checkout-quantity-4-recovery", { country: "CA", items: failedCartItems });
  await page.reload();
  await page.getByRole("heading", { name: "Checkout", exact: true }).waitFor();
  await recoveryQuote;
  assert.equal(await page.locator('[data-status="quote-current"]').count(), 1, "checkout must recover only after a fresh quote");
  const desktop = await page.evaluate(() => ({ width: innerWidth, scrollWidth: document.documentElement.scrollWidth }));
  assert(desktop.scrollWidth <= desktop.width, `desktop checkout overflow: ${JSON.stringify(desktop)}`);
  await page.screenshot({ path: `${artifactDir}/checkout-desktop-1440.png`, fullPage: true });
  const state = await context.storageState();
  const mobile = await browser.newContext({ viewport: { width: 390, height: 844 }, storageState: state }); contexts.push(mobile);
  await mobile.addInitScript(() => localStorage.setItem("mapshop_lang", "en"));
  const mobilePage = await mobile.newPage(); pages.push(mobilePage);
  const mobileQuote = mobilePage.waitForResponse(response => {
    try {
      const url = new URL(response.url());
      return url.pathname === "/v1/shop/quote"
        && url.searchParams.get("country") === "CA"
        && url.searchParams.get("items") === failedCartItems;
    } catch { return false; }
  }).then(response => {
    const record = { surface: "checkout-mobile-reload", url: response.url(), status: response.status() };
    quotes.push(record);
    assert.equal(record.status, 200, `mobile quote request failed: ${record.url}`);
    return record;
  });
  await mobilePage.goto(page.url()); await mobilePage.getByRole("heading", { name: "Checkout", exact: true }).waitFor();
  const mobileLayout = await mobilePage.evaluate(() => ({ width: innerWidth, scrollWidth: document.documentElement.scrollWidth }));
  assert(mobileLayout.scrollWidth <= mobileLayout.width, `mobile checkout overflow: ${JSON.stringify(mobileLayout)}`);
  await mobileQuote;
  const rtl = await browser.newContext({ viewport: { width: 390, height: 844 }, storageState: state }); contexts.push(rtl);
  await rtl.addInitScript(() => localStorage.setItem("mapshop_lang", "ar"));
  const rtlPage = await rtl.newPage(); pages.push(rtlPage);
  await rtlPage.goto(`${origin}/store/product/${encodeURIComponent(product)}?shop=${encodeURIComponent(shop)}`);
  await rtlPage.getByRole("heading").first().waitFor();
  const rtlProductLayout = await rtlPage.evaluate(() => ({ dir: document.documentElement.dir, width: innerWidth, scrollWidth: document.documentElement.scrollWidth }));
  assert.equal(rtlProductLayout.dir, "rtl", "Arabic storefront must set document direction to RTL");
  assert(rtlProductLayout.scrollWidth <= rtlProductLayout.width, `RTL product overflow: ${JSON.stringify(rtlProductLayout)}`);
  assert.match(await rtlPage.locator('[data-currency-role="catalog"]').textContent() || "", /USD/, "RTL product detail must preserve the catalog currency label");
  const rtlUnavailable = quoteFailure(rtlPage, "rtl-product-unavailable-DE", { country: "DE" });
  await rtlPage.locator('main select[autocomplete="country"]').first().selectOption("DE");
  await rtlUnavailable;
  await rtlPage.locator('[data-status="destination-unavailable"]').waitFor();
  assert.equal(await rtlPage.locator('[data-status="quote-current"]').count(), 0, "unavailable RTL destination must not show a current quote");
  const rtlAvailable = quoteResponse(rtlPage, "rtl-product-recovery-CA", { country: "CA" });
  await rtlPage.locator('main select[autocomplete="country"]').first().selectOption("CA");
  await rtlAvailable;
  const rtlCartQuote = quoteResponse(rtlPage, "rtl-cart-CA", { country: "CA" });
  await rtlPage.goto(`${origin}/store/cart`);
  await rtlPage.getByRole("heading").first().waitFor();
  await rtlCartQuote;
  assert.match(await rtlPage.locator('[data-currency-role="checkout-group"]').first().textContent() || "", /USD/, "RTL cart must identify the checkout currency");
  const rtlCartLayout = await rtlPage.evaluate(() => ({ dir: document.documentElement.dir, width: innerWidth, scrollWidth: document.documentElement.scrollWidth }));
  assert(rtlCartLayout.scrollWidth <= rtlCartLayout.width, `RTL cart overflow: ${JSON.stringify(rtlCartLayout)}`);
  const rtlCheckoutQuote = quoteResponse(rtlPage, "rtl-checkout-CA", { country: "CA" });
  await rtlPage.locator('[data-action="checkout-group"]').first().click();
  await rtlPage.getByRole("heading").first().waitFor();
  await rtlCheckoutQuote;
  await rtlPage.locator('[data-status="quote-current"]').waitFor();
  assert.match(await rtlPage.locator('[data-currency-role="payment"]').textContent() || "", /USD/, "RTL checkout must identify the payment currency");
  assert.match(await rtlPage.locator("body").innerText(), /US\$|USD|\$/, "RTL checkout must render a currency-formatted amount");
  assert.equal(await rtlPage.locator('[data-status="quote-current"]').count(), 1, "RTL checkout must show the recovered current quote");
  assert.equal(await rtlPage.locator('main select[autocomplete="country"]').inputValue(), "CA", "RTL checkout must preserve the recovered destination");
  assert.equal(await rtlPage.locator('[data-address-country="CA"]').count(), 1, "RTL checkout must expose the CA address context");
  await rtlPage.locator('input[autocomplete="address-line1"]').fill("شارع التجارة العابرة للحدود، مبنى 1200، الطابق الثالث");
  await rtlPage.locator('[data-address-field="region"]').fill("ON");
  await rtlPage.locator('[data-address-field="postal"]').fill("K1A 0B1");
  const rtlCheckoutLayout = await rtlPage.evaluate(() => ({ dir: document.documentElement.dir, width: innerWidth, scrollWidth: document.documentElement.scrollWidth }));
  assert(rtlCheckoutLayout.scrollWidth <= rtlCheckoutLayout.width, `RTL checkout overflow: ${JSON.stringify(rtlCheckoutLayout)}`);
  await rtlPage.screenshot({ path: `${artifactDir}/checkout-rtl-390.png`, fullPage: true });
  assert(quotes.length >= 13, `expected real quote requests after destination/SKU/quantity/cart/US-CA-DE/offline-recovery/mobile/RTL changes, saw ${quotes.length}`);
  assert(new Set(quotes.map(quote => new URL(quote.url).searchParams.get("items"))).size >= 3, "SKU/quantity changes must alter the server quote identity");
  assert(quotes.some(quote => new URL(quote.url).searchParams.get("country") === "US"), "US quote was not observed");
  assert(quotes.some(quote => new URL(quote.url).searchParams.get("country") === "CA"), "CA quote was not observed");
  assert(quotes.some(quote => new URL(quote.url).searchParams.get("country") === "DE" && quote.status === 422), "DE unavailable quote was not observed");
  assert(quotes.every(quote => new URL(quote.url).searchParams.get("shop") === shop), "every quote must stay scoped to the selected merchant");
  evidence.desktop = desktop; evidence.mobile = mobileLayout; evidence.passed = true;
  writeFileSync(`${artifactDir}/evidence.json`, JSON.stringify(evidence, null, 2));
  await mobilePage.screenshot({ path: `${artifactDir}/checkout-mobile-390.png`, fullPage: true });
  console.log(JSON.stringify({ passed: true, base, product, shop, quote_requests: quotes.length, desktop, mobile: mobileLayout, artifact_dir: artifactDir, boundary: evidence.boundary }));
} catch (error) {
  evidence.passed = false; evidence.error = String(error?.stack || error);
  for (const [index, page] of pages.entries()) { try { await page.screenshot({ path: `${artifactDir}/failure-${index}.png`, fullPage: true }); } catch {} }
  writeFileSync(`${artifactDir}/evidence.json`, JSON.stringify(evidence, null, 2));
  throw error;
} finally { for (const context of contexts) await context.close(); await browser.close(); }
