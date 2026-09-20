import assert from "node:assert/strict";
import { chromium } from "/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs";

const baseUrl = process.env.T07_BASE_URL || "http://127.0.0.1:5173";
const alpha = process.env.T07_SHOP_ALPHA;
const empty = process.env.T07_SHOP_EMPTY;
const closed = process.env.T07_SHOP_CLOSED;
if (!alpha || !empty || !closed) throw new Error("T07_SHOP_ALPHA, T07_SHOP_EMPTY and T07_SHOP_CLOSED are required");

const browser = await chromium.launch({ channel: "chrome", headless: true });
const results = [];
let categoryFailureObserved = false;
try {
  for (const viewport of [{ name: "desktop", width: 1440, height: 1000 }, { name: "mobile", width: 390, height: 844 }]) {
    const page = await browser.newPage({ viewport: { width: viewport.width, height: viewport.height } });
    const apiCalls = [];
    const apiResponses = [];
    page.on("request", request => {
      if (request.url().includes("/v1/shop/categories") || request.url().includes("/v1/shop/products")) apiCalls.push(request.url());
    });
    page.on("response", response => {
      if (response.url().includes("/v1/shop/")) apiResponses.push(`${response.status()} ${response.url()}`);
    });
    await page.goto(`${baseUrl}/shop/${encodeURIComponent(alpha)}`, { waitUntil: "domcontentloaded" });
    try {
      await page.locator('[data-shop-slug]').waitFor();
    } catch (error) {
      console.error(JSON.stringify({ viewport: viewport.name, url: page.url(), body: (await page.locator("body").innerText()).slice(0, 2000), apiResponses }, null, 2));
      throw error;
    }
    assert.equal(await page.locator("[data-shop-slug]").getAttribute("data-shop-slug"), alpha);
    assert.ok(await page.getByRole("link", { name: /Returns|退货/ }).getAttribute("href"));
    assert.ok(await page.getByRole("link", { name: /Journal|日志/ }).getAttribute("href"));
    assert.ok(await page.getByRole("link", { name: /Cart|购物车/ }).count(), "platform cart remains available");
    const publishedStorefront = page.locator("[data-storefront-revision]");
    if (await publishedStorefront.count()) {
      const about = publishedStorefront.locator("[data-storefront-about]");
      const contact = publishedStorefront.locator("[data-storefront-contact]");
      const policy = publishedStorefront.locator("[data-storefront-policy]");
      if (await about.count()) assert.ok((await about.innerText()).trim(), "published about content is not empty");
      if (await contact.count()) {
        const href = await contact.getAttribute("href");
        assert.ok(href?.trim(), "CMS contact link has a real target");
        assert.ok(href.includes(`shop=${alpha}`), "CMS contact link preserves the merchant slug");
      }
      if (await policy.count()) {
        const href = await policy.getAttribute("href");
        assert.ok(href?.trim(), "CMS policy link has a real target");
        assert.ok(href.includes(`/shop/${alpha}/`), "CMS policy link preserves the merchant slug");
      }
    }
    const categoryFailure = page.locator('[data-storefront-category-state="unavailable"]');
    if (await categoryFailure.count()) {
      categoryFailureObserved = true;
      await categoryFailure.getByRole("button", { name: /Try again|重试/ }).click();
      await page.locator("[data-storefront-category-nav]").waitFor();
      results.push(`${viewport.name}: category failure -> real retry`);
    }
    const categoryNav = page.locator("[data-storefront-category-nav]");
    if (await categoryNav.count()) {
      const category = categoryNav.locator("button").nth(1);
      const categoryId = await page.evaluate(() => {
        const nav = document.querySelector('[data-storefront-category-nav]');
        return nav?.querySelectorAll('button')[1]?.getAttribute('data-category-id') || '';
      });
      await category.click();
      await page.waitForLoadState("domcontentloaded");
      assert.equal(new URL(page.url()).searchParams.get("category"), categoryId);
    }
    await page.locator('input[name="q"]').fill("real");
    await page.getByRole("button", { name: /Search|搜索/ }).click();
    await page.waitForLoadState("domcontentloaded");
    assert.equal(new URL(page.url()).pathname, `/shop/${alpha}`);
    assert.ok(apiCalls.some(url => new URL(url).searchParams.get("shop") === alpha));
    assert.equal(await page.locator("body").evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
    await page.close();
    results.push(viewport.name);
  }

  const emptyPage = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
  await emptyPage.goto(`${baseUrl}/shop/${encodeURIComponent(empty)}`, { waitUntil: "domcontentloaded" });
  assert.match(await emptyPage.locator("body").innerText(), /No products|暂无商品|empty/i);
  assert.equal(await emptyPage.locator("[data-storefront-category-nav]").count(), 0);
  await emptyPage.close();

  assert.equal(categoryFailureObserved, true, "real Catalog category failure and retry were not observed");

  const closedPage = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
  await closedPage.goto(`${baseUrl}/shop/${encodeURIComponent(closed)}`, { waitUntil: "domcontentloaded" });
  assert.equal(await closedPage.locator("[data-shop-slug]").count(), 0);
  assert.match(await closedPage.locator("body").innerText(), /not found|不存在|找不到/i);
  await closedPage.close();
  console.log(JSON.stringify({ ok: true, viewports: results, alpha, empty, closed }));
} finally {
  await browser.close();
}
