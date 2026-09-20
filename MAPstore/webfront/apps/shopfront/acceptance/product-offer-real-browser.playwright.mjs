import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require("/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs");
const baseURL = process.env.SHOPFRONT_T06_BASE || "http://127.0.0.1:5173";
const noSellerProduct = process.env.SHOPFRONT_T06_NO_SELLER_PRODUCT;
const merchants = [
  { name: "merchant-a", product: process.env.SHOPFRONT_T06_PRODUCT_A, shop: process.env.SHOPFRONT_T06_SHOP_A },
  { name: "merchant-b", product: process.env.SHOPFRONT_T06_PRODUCT_B, shop: process.env.SHOPFRONT_T06_SHOP_B },
];

for (const [index, merchant] of merchants.entries()) {
  const suffix = String.fromCharCode(65 + index);
  assert.ok(merchant.product, `Missing SHOPFRONT_T06_PRODUCT_${suffix}`);
  assert.ok(merchant.shop, `Missing SHOPFRONT_T06_SHOP_${suffix}`);
}
assert.notEqual(merchants[0].shop, merchants[1].shop, "T06 requires two distinct real merchants");
assert.ok(noSellerProduct, "Missing SHOPFRONT_T06_NO_SELLER_PRODUCT");

const browser = await chromium.launch({ channel: "chrome", headless: true });
const evidence = [];
try {
  for (const viewport of [{ width: 1440, height: 1000 }, { width: 390, height: 844 }]) {
    for (const merchant of merchants) {
      const context = await browser.newContext({ viewport });
      const page = await context.newPage();
      try {
        const productPath = `/store/product/${encodeURIComponent(merchant.product)}?shop=${encodeURIComponent(merchant.shop)}`;
        const offersResponsePromise = page.waitForResponse(
          candidate => candidate.url().includes("/v1/shop/marketplace/product-offers/") && candidate.request().method() === "GET",
          { timeout: 10000 },
        );
        const response = await page.goto(new URL(productPath, baseURL).href, { waitUntil: "domcontentloaded" });
        assert.ok(response && response.ok(), `${merchant.name} product page did not load`);
        await page.getByRole("heading", { level: 1 }).waitFor();

        const sellerLink = page.locator(`a[data-seller-link="${merchant.shop}"]`);
        await sellerLink.waitFor();
        assert.ok((await sellerLink.getAttribute("href"))?.includes(`/shop/${merchant.shop}`));
        const offersResponse = await offersResponsePromise;
        assert.ok(offersResponse.ok(), `${merchant.name} offers API failed`);
        const offersData = await offersResponse.json();
        assert.ok(offersData.offers.length >= 2, "real Offer API did not return both merchants");
        const exactOffer = offersData.offers.find(offer => offer.shop === merchant.shop);
        assert.ok(exactOffer, `${merchant.name} exact offer is missing`);
        const exactProductLink = page.locator(`[data-offer-product-link="${exactOffer.id}"]`);
        const exactShopLink = page.locator(`[data-offer-shop-link="${exactOffer.id}"]`);
        await exactProductLink.waitFor(); await exactShopLink.waitFor();
        assert.ok((await exactProductLink.getAttribute("href"))?.includes(`variant=${encodeURIComponent(exactOffer.variant_id)}`));
        assert.ok((await exactShopLink.getAttribute("href"))?.includes(`/shop/${exactOffer.shop}`));

        const invalidPage = await context.newPage();
        try {
          await invalidPage.goto(new URL(`${productPath}&variant=t06-invalid-sku`, baseURL).href, { waitUntil: "domcontentloaded" });
          await invalidPage.getByRole("alert").waitFor();
          assert.ok(await invalidPage.getByRole("alert").getByRole("button").count(), `${merchant.name} invalid SKU lacks reset`);
          const addButton = invalidPage.getByRole("button", { name: /add to cart|加入购物车/i });
          if (await addButton.count()) assert.equal(await addButton.isDisabled(), true);
        } finally {
          await invalidPage.close();
        }

        const countrySelectors = page.locator('select[autocomplete="country"]');
        assert.ok(await countrySelectors.count() >= 1, `${merchant.name} destination selector missing`);
        const country = page.locator('select[autocomplete="country"]:visible').first();
        await country.selectOption("DE");
        const quoteAlert = page.locator('[role="alert"][data-status="quote-unavailable"], [role="alert"][data-status="destination-unavailable"]');
        await quoteAlert.waitFor({ timeout: 10000 });
        assert.doesNotMatch((await quoteAlert.textContent()) || "", /\b0(?:\.00)?\b|free|免费/i, `${merchant.name} failure shows a free/zero quote`);

        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), true, `${merchant.name} overflows at ${viewport.width}px`);
        evidence.push(`${viewport.width}px ${merchant.name}: real seller link, offers API, invalid SKU guard, quote failure boundary, no horizontal overflow`);
      } finally {
        await context.close();
      }
    }
    const noSellerContext = await browser.newContext({ viewport });
    const noSellerPage = await noSellerContext.newPage();
    try {
      await noSellerPage.goto(new URL(`/store/product/${encodeURIComponent(noSellerProduct)}`, baseURL).href, { waitUntil: "domcontentloaded" });
      await noSellerPage.getByRole("heading", { level: 1 }).waitFor();
      assert.equal(await noSellerPage.locator("[data-seller-link]").count(), 0, "seller identity was fabricated without shop context");
      evidence.push(`${viewport.width}px no-seller product: no fabricated seller link`);
    } finally {
      await noSellerContext.close();
    }
  }
} finally {
  await browser.close();
}

console.log(JSON.stringify({ status: "passed", evidence }, null, 2));
