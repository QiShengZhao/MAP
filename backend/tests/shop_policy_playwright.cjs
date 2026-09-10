/* Real local ERP -> gateway/owners -> Shopfront acceptance. No mock payloads. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || 'playwright');
const ERP = 'http://127.0.0.1:5197';
const SHOP = 'http://127.0.0.1:5198/store';
const evidence = { checks: [], responses: [], runtimeErrors: [] };
const root = '/tmp/map-shop-policy-acceptance';
fs.mkdirSync(root, { recursive: true });
const texts = { a: 'Published merchant A returns acceptance text.', b: 'Published merchant B distinct returns acceptance text.', draft: 'Unpublished merchant draft secret policy text.' };

async function publishThroughERP(browser, suffix) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1100 } });
  const page = await context.newPage();
  try {
    await page.goto(`${ERP}/login`);
    await page.locator('input').nth(0).fill(`policy-${suffix}@example.com`);
    await page.locator('input').nth(1).fill('Str0ng!Passw0rd');
    await page.getByRole('button', { name: '登录', exact: true }).last().click();
    await page.waitForURL(url => !url.pathname.endsWith('/login'));
    await page.goto(`${ERP}/store?tab=profile`);
    const setup = page.getByRole('region', { name: '售后政策配置' });
    await setup.getByLabel('政策站点代码').fill(`policy-${suffix}`);
    await setup.getByLabel('政策站点名称').fill(`Policy ${suffix}`);
    await setup.getByLabel('售后政策页面标题').fill(`Returns policy ${suffix}`);
    await setup.getByRole('button', { name: '创建售后政策草稿' }).click();
    await setup.getByRole('link', { name: '打开装修编辑器配置政策' }).click();
    await page.getByRole('heading', { name: '店铺装修', exact: true }).waitFor();
    await page.getByRole('button', { name: '富文本', exact: true }).click();
    const saved = page.waitForResponse(r => r.url().endsWith('/draft') && r.request().method() === 'PUT' && r.request().postData()?.includes(texts[suffix]));
    await page.getByLabel('正文', { exact: true }).fill(texts[suffix]);
    assert.equal((await saved).status(), 200);
    await page.waitForFunction(() => document.querySelector('[role="status"]')?.textContent?.includes('草稿已保存'));
    if (suffix !== 'draft') {
      const published = page.waitForResponse(r => r.url().endsWith('/publish') && r.request().method() === 'POST');
      await page.getByRole('button', { name: '发布', exact: true }).click();
      assert.equal((await published).status(), 200);
    }
    evidence.checks.push({ name: `ERP ${suffix} ${suffix === 'draft' ? 'draft only' : 'published'}`, passed: true });
  } finally { await context.close(); }
}

(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  try {
    for (const suffix of ['a', 'b', 'draft']) await publishThroughERP(browser, suffix);
    const context = await browser.newContext({ viewport: { width: 1440, height: 1100 } });
    await context.addInitScript(() => localStorage.setItem('mapshop_lang', 'zh-CN'));
    const page = await context.newPage();
    page.on('pageerror', error => evidence.runtimeErrors.push(error.message));
    for (const suffix of ['a', 'b', 'draft']) {
      const slug = `policy-shop-${suffix}`;
      await page.goto(`${SHOP}/shop/${slug}`);
      const policyResponse = page.waitForResponse(r => r.url().includes('/v1/shop/storefront/pages/returns') && new URL(r.url()).searchParams.get('shop') === slug);
      await page.locator(`a[href="/store/shop/${slug}/policy/returns"]`).click();
      const response = await policyResponse;
      const payload = await response.json();
      evidence.responses.push({ shop: slug, status: response.status(), payload });
      await page.locator('article[data-policy-shop], p[role="status"], div[role="alert"]').first().waitFor();
      const article = page.locator(`article[data-policy-shop="${slug}"]`);
      const rendered = await article.count() ? await article.innerText() : '';
      const expected = suffix === 'draft' ? response.status() === 404 && !(await page.locator('article[data-policy-shop]').count()) : response.status() === 200 && rendered.includes(texts[suffix]);
      evidence.checks.push({ name: `Shop ${suffix} ${suffix === 'draft' ? 'unpublished state' : 'exact published text'}`, passed: expected });
      const otherTexts = Object.entries(texts).filter(([key]) => key !== suffix).map(([, value]) => value);
      evidence.checks.push({ name: `Shop ${suffix} isolation`, passed: otherTexts.every(text => !rendered.includes(text)) && !JSON.stringify(payload).includes(texts[suffix === 'a' ? 'b' : 'a']) });
      await page.screenshot({ path: `${root}/shop-${suffix}.png`, fullPage: true });
    }
    // A genuine browser network failure, not a synthetic HTTP success/body.
    await page.route('**/v1/shop/storefront/pages/returns**', route => route.abort('connectionfailed'));
    await page.goto(`${SHOP}/shop/policy-shop-a/policy/returns`);
    await page.getByRole('alert').waitFor();
    evidence.checks.push({ name: 'policy network error, no stale article', passed: !(await page.locator('article[data-policy-shop]').count()) });
    await page.screenshot({ path: `${root}/shop-error.png`, fullPage: true });
    await page.unroute('**/v1/shop/storefront/pages/returns**');
    const retry = page.waitForResponse(r => r.url().includes('/v1/shop/storefront/pages/returns'));
    await page.getByRole('alert').getByRole('button').click();
    evidence.checks.push({ name: 'retry reaches real policy API', passed: (await retry).status() === 200 });
    const recovered = page.locator('article[data-policy-shop="policy-shop-a"]');
    await recovered.waitFor();
    const recoveredText = await recovered.innerText();
    evidence.checks.push({ name: 'retry renders actual A text without B text',
      passed: recoveredText.includes(texts.a) && !recoveredText.includes(texts.b) });
    await page.screenshot({ path: `${root}/shop-retry-desktop.png`, fullPage: true });
    // Only the buyer storefront has a mobile viewport. ERP remains desktop.
    await page.setViewportSize({ width: 390, height: 844 });
    await recovered.scrollIntoViewIfNeeded();
    const mobile = await recovered.evaluate(el => ({
      text: el.innerText, width: window.innerWidth,
      documentWidth: document.documentElement.scrollWidth,
      left: el.getBoundingClientRect().left, right: el.getBoundingClientRect().right,
    }));
    evidence.checks.push({ name: 'buyer 390px exact A policy body fits document',
      passed: mobile.width === 390 && mobile.documentWidth <= 391 && mobile.left >= 0
        && mobile.right <= 391 && mobile.text.includes(texts.a) && !mobile.text.includes(texts.b) });
    evidence.mobile = mobile;
    await page.screenshot({ path: `${root}/shop-a-mobile-390.png`, fullPage: true });
    await context.close();
    evidence.checks.push({ name: 'no Shopfront runtime exceptions', passed: evidence.runtimeErrors.length === 0 });
    console.log(JSON.stringify(evidence.checks, null, 2));
    if (evidence.checks.some(check => !check.passed)) process.exitCode = 1;
  } catch (error) {
    evidence.fatal = String(error.stack || error);
    console.error(evidence.fatal);
    process.exitCode = 1;
  } finally {
    fs.writeFileSync(`${root}/evidence.json`, JSON.stringify(evidence, null, 2));
    await browser.close();
  }
})();
