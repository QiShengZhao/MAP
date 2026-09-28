/* Local real ERP artwork selection/history/publication and buyer image decoding. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || 'playwright');
const ERP = 'http://127.0.0.1:5197';
const SHOP = 'http://127.0.0.1:5198/store';
const root = '/tmp/map-shop-artwork-acceptance';
const globalImage = '/store/images/marketplace/global-discovery-v1.jpg';
const craftedImage = '/store/images/marketplace/crafted-parcel-v1.jpg';
const evidence = { checks: [], draftStatuses: [], publishStatuses: [] };
fs.mkdirSync(root, { recursive: true });
const check = (name, passed) => evidence.checks.push({ name, passed });

(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 1100 } });
    const page = await context.newPage();
    const publications = [];
    page.on('request', request => { if (request.method() === 'POST' && request.url().endsWith('/publish')) publications.push(request.url()); });
    await page.goto(`${ERP}/login`);
    await page.locator('input').nth(0).fill('policy-a@example.com');
    await page.locator('input').nth(1).fill('Str0ng!Passw0rd');
    await page.getByRole('button', { name: '登录', exact: true }).last().click();
    await page.waitForURL(url => !url.pathname.endsWith('/login'));
    await page.goto(`${ERP}/store/design`);
    await page.getByRole('heading', { name: /^(创建首个店铺页面|店铺装修)$/ }).waitFor();
    if (await page.getByLabel('站点代码 *', { exact: true }).isVisible()) {
    await page.getByLabel('站点代码 *', { exact: true }).fill('artwork');
    await page.getByLabel('站点名称 *', { exact: true }).fill('TEST artwork storefront');
    await page.getByLabel('页面 slug *', { exact: true }).fill('policy-shop-a');
    await page.getByLabel('页面标题 *', { exact: true }).fill('TEST artwork page');
    await page.getByRole('button', { name: '创建并开始装修', exact: true }).click();
    }
    await page.getByRole('heading', { name: '店铺装修', exact: true }).waitFor();
    const existingHero = page.locator('ol[aria-label="模块排序"]').getByRole('button', { name: '主视觉', exact: true });
    if (await existingHero.count()) await existingHero.first().click();
    else await page.getByRole('button', { name: '主视觉', exact: true }).click();
    await page.locator('input[aria-describedby="storefront-config-title-help"]').fill('TEST crafted artwork hero');
    const imageInput = page.locator('input[aria-describedby="storefront-config-image_url-help"]');
    async function savedImage(url, action) {
      const saved = page.waitForResponse(response => {
        if (!response.url().endsWith('/draft') || response.request().method() !== 'PUT') return false;
        return response.request().postDataJSON().modules.some(module => module.type === 'hero' && module.config.image_url === url);
      });
      await action();
      const response = await saved;
      evidence.draftStatuses.push(response.status());
      assert.equal(response.status(), 200);
      assert.equal(await imageInput.inputValue(), url);
      await page.waitForFunction(() => document.querySelector('[role="status"]')?.textContent?.includes('草稿已保存'));
    }
    const picker = page.getByRole('region', { name: '装饰插画素材' });
    for (const label of ['使用环球探索插画', '使用匠心包装插画']) {
      const thumbnail = picker.getByRole('button', { name: label }).locator('img');
      await thumbnail.scrollIntoViewIfNeeded();
      await thumbnail.evaluate(el => el.decode());
      check(`${label} bundled thumbnail loaded`, await thumbnail.evaluate(el => el.naturalWidth > 0));
    }
    await savedImage(globalImage, () => picker.getByRole('button', { name: '使用环球探索插画' }).click());
    await savedImage(craftedImage, () => picker.getByRole('button', { name: '使用匠心包装插画' }).click());
    check('crafted artwork selection writes actual URL', await imageInput.inputValue() === craftedImage);
    await savedImage(globalImage, () => page.getByRole('button', { name: '撤销', exact: true }).click());
    check('undo restores global artwork URL', true);
    await savedImage(craftedImage, () => page.getByRole('button', { name: '重做', exact: true }).click());
    check('redo restores crafted artwork URL', true);
    await page.reload();
    await imageInput.waitFor();
    check('reload retains saved crafted URL', await imageInput.inputValue() === craftedImage);
    check('selection/history/reload do not auto-publish', publications.length === 0);
    await page.screenshot({ path: `${root}/erp-artwork-saved.png`, fullPage: true });
    const published = page.waitForResponse(response => response.request().method() === 'POST' && response.url().endsWith('/publish'));
    await page.getByRole('button', { name: '发布', exact: true }).click();
    const publication = await published;
    evidence.publishStatuses.push(publication.status());
    assert.equal(publication.status(), 200);
    check('explicit manual publication only', publications.length === 1);
    await context.close();
    for (const width of [1440, 390]) {
      const buyerContext = await browser.newContext({ viewport: { width, height: width === 1440 ? 1100 : 844 } });
      const buyer = await buyerContext.newPage();
      const imageResponse = buyer.waitForResponse(response => new URL(response.url()).pathname === craftedImage);
      await buyer.goto(`${SHOP}/shop/policy-shop-a`);
      await buyer.getByRole('heading', { name: 'TEST crafted artwork hero', exact: true }).waitFor();
      const img = buyer.locator(`img[src="${craftedImage}"]`);
      await img.waitFor();
      await img.evaluate(el => el.decode());
      check(`${width}px actual crafted image loads`, (await imageResponse).status() === 200 && await img.evaluate(el => el.complete && el.naturalWidth > 0 && el.naturalHeight > 0));
      check(`${width}px no old global image or horizontal overflow`, await buyer.locator(`img[src="${globalImage}"]`).count() === 0 && await buyer.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      await buyer.screenshot({ path: `${root}/buyer-artwork-${width}.png`, fullPage: true });
      await buyerContext.close();
    }
    console.log(JSON.stringify(evidence, null, 2));
    if (evidence.checks.some(check => !check.passed)) process.exitCode = 1;
  } catch (error) {
    evidence.fatal = String(error.stack || error); console.error(evidence.fatal); process.exitCode = 1;
  } finally {
    fs.writeFileSync(`${root}/evidence.json`, JSON.stringify(evidence, null, 2));
    await browser.close();
  }
})();
