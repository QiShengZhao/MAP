/* Isolated real SQLite fixture + actual gateway APIs; no fabricated responses. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || 'playwright');
const base = 'http://127.0.0.1:5198/store';
const root = '/tmp/map-shop-journal-acceptance';
fs.mkdirSync(root, { recursive: true });
const evidence = { checks: [], responses: [], runtimeErrors: [] };
function check(name, passed) { evidence.checks.push({ name, passed }); }

(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 1100 } });
    await context.addInitScript(() => localStorage.setItem('mapshop_lang', 'zh-CN'));
    const page = await context.newPage();
    page.on('pageerror', error => evidence.runtimeErrors.push(error.message));
    const waitBlog = (slug, products = false) => page.waitForResponse(r => {
      const url = new URL(r.url());
      return url.pathname === `/v1/shop/blog${slug ? '/' + slug : ''}${products ? '/products' : ''}`;
    });
    await page.goto(`${base}/shop/journal-shop-a`);
    const listed = waitBlog('');
    await page.locator('a[href="/store/shop/journal-shop-a/journal"]').click();
    const listResponse = await listed;
    const list = await listResponse.json();
    check('shop entry, A list 12 of 14 published only', listResponse.status() === 200 && list.total === 14 && list.posts.length === 12 && list.posts.every(p => p.slug !== 'private-draft'));
    await page.locator('[data-journal-shop="journal-shop-a"] > a').first().waitFor();
    const firstIds = list.posts.map(p => p.id);
    const next = waitBlog('');
    await page.getByRole('button', { name: '下一页', exact: true }).click();
    const nextList = await (await next).json();
    check('page 2 has 2 distinct articles', nextList.posts.length === 2 && nextList.posts.every(p => !firstIds.includes(p.id)));
    await page.getByRole('button', { name: '上一页', exact: true }).click();
    for (const suffix of ['a', 'b']) {
      const shop = `journal-shop-${suffix}`;
      if (suffix === 'b') await page.goto(`${base}/shop/${shop}/journal`);
      const postResponse = waitBlog('shared-guide');
      const productsResponse = waitBlog('shared-guide', true);
      await page.locator(`a[href="/store/shop/${shop}/journal/shared-guide"]`).click();
      const post = await (await postResponse).json();
      const products = await (await productsResponse).json();
      evidence.responses.push({ shop, post, products });
      const article = page.locator(`article[data-journal-shop="${shop}"]`);
      await article.getByText(`Isolated merchant ${suffix.toUpperCase()} journal body.`, { exact: true }).waitFor();
      check(`${shop} same-slug body isolation`, !(await article.innerText()).includes(`Isolated merchant ${suffix === 'a' ? 'B' : 'A'} journal body.`));
      const product = products.products[0];
      check(`${shop} exact seller/SKU facts`, product.seller.store_slug === shop && product.product_id === `journal-product-${suffix}` && product.variant_id === `journal-sku-${suffix}` && product.selected_variant.id === `journal-sku-${suffix}` && product.price_cents === 2300);
      const href = `/store/product/shared-product?shop=${shop}&variant=journal-sku-${suffix}`;
      const link = article.locator(`a[href="${href}"]`);
      await link.waitFor();
      check(`${shop} visible precise SKU`, (await link.innerText()).includes(`JOURNAL-${suffix.toUpperCase()}`));
      await page.screenshot({ path: `${root}/${shop}.png`, fullPage: true });
      await link.click();
      await page.waitForURL(url => url.pathname.endsWith('/product/shared-product'));
      check(`${shop} product navigation retains tenant and variant`, new URL(page.url()).searchParams.get('shop') === shop && new URL(page.url()).searchParams.get('variant') === `journal-sku-${suffix}`);
      if (suffix === 'a') await page.goto(`${base}/shop/journal-shop-a/journal`);
    }
    const draft = waitBlog('private-draft');
    await page.goto(`${base}/shop/journal-shop-a/journal/private-draft`);
    check('draft returns actual 404', (await draft).status() === 404);
    await page.getByRole('alert').waitFor();
    check('draft body not displayed', !(await page.locator('body').innerText()).includes('DO NOT PUBLISH'));
    for (const detail of [false, true]) {
      const path = detail ? '/shared-guide' : '';
      const pattern = detail ? '**/v1/shop/blog/shared-guide?*' : '**/v1/shop/blog?*';
      await page.route(pattern, route => route.abort('connectionfailed'));
      await page.goto(`${base}/shop/journal-shop-a/journal${path}`);
      await page.getByRole('alert').waitFor();
      check(`${detail ? 'article' : 'list'} network error shown`, true);
      await page.unroute(pattern);
      const retried = waitBlog(detail ? 'shared-guide' : '');
      await page.getByRole('alert').getByRole('button').click();
      assert.equal((await retried).status(), 200);
      if (detail) await page.getByText('Isolated merchant A journal body.', { exact: true }).waitFor();
      else await page.locator('[data-journal-shop="journal-shop-a"] > a').first().waitFor();
      check(`${detail ? 'article' : 'list'} retry restores actual data`, true);
    }
    // Independently test the related-products transport, not just the article.
    await page.route('**/v1/shop/blog/shared-guide/products?*', route => route.abort('connectionfailed'));
    const failedShelf = page.waitForEvent('requestfailed', r => r.url().includes('/shared-guide/products'));
    await page.goto(`${base}/shop/journal-shop-a/journal/shared-guide`);
    await failedShelf;
    await page.getByText('Isolated merchant A journal body.', { exact: true }).waitFor();
    const shelf = page.getByRole('complementary', { name: '本文推荐的商品', exact: true });
    await shelf.getByRole('alert').waitFor();
    assert.equal(await shelf.locator('a').count(), 0);
    await page.screenshot({ path: `${root}/related-products-error.png`, fullPage: true });
    await page.unroute('**/v1/shop/blog/shared-guide/products?*');
    // Delay the real retry transport so the loading state is observable.
    // No fabricated HTTP payload is supplied.
    await page.route('**/v1/shop/blog/shared-guide/products?*', async route => {
      await new Promise(resolve => setTimeout(resolve, 700));
      await route.continue();
    });
    const recoveredShelf = waitBlog('shared-guide', true);
    await shelf.getByRole('alert').getByRole('button').click();
    await shelf.getByRole('status').waitFor();
    assert.equal(await shelf.locator('a').count(), 0);
    const recoveredResponse = await recoveredShelf;
    assert.equal(recoveredResponse.status(), 200);
    assert.equal(new URL(recoveredResponse.url()).searchParams.get('lang'), 'zh-CN');
    const restored = shelf.locator('a[href="/store/product/shared-product?shop=journal-shop-a&variant=journal-sku-a"]');
    await restored.waitFor();
    check('related product error/loading/retry restores real A SKU without B', (await restored.innerText()).includes('JOURNAL-A') && !(await shelf.innerText()).includes('JOURNAL-B'));
    await page.screenshot({ path: `${root}/related-products-retry.png`, fullPage: true });
    check('no runtime exceptions', evidence.runtimeErrors.length === 0);
    console.log(JSON.stringify(evidence.checks, null, 2));
    if (evidence.checks.some(c => !c.passed)) process.exitCode = 1;
    await context.close();
  } catch (error) {
    evidence.fatal = String(error.stack || error); console.error(evidence.fatal); process.exitCode = 1;
  } finally {
    fs.writeFileSync(`${root}/evidence.json`, JSON.stringify(evidence, null, 2));
    await browser.close();
  }
})();
