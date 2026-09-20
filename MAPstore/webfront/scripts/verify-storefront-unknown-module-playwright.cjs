/* T05/T08 real browser evidence. Existing isolated real API, ERP, and Shopfront services must be running. */
const assert = require('node:assert/strict');
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || '/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const ERP = process.env.T05_ERP_BASE || 'http://127.0.0.1:5375';
const SHOP = process.env.T05_SHOP_BASE || 'http://127.0.0.1:5298/store';
const credentials = { email: 'storefront-merchant@example.com', password: 'Str0ng!Passw0rd' };
const errors = [], responses = [];
(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  try {
    const editor = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
    for (const page of [editor]) { page.on('pageerror', (error) => errors.push(`pageerror: ${error.message}`)); page.on('console', (message) => { if (message.type() === 'error' && !message.text().includes('404 (Not Found)')) errors.push(`console: ${message.text()}`); }); page.on('response', (response) => { if (response.url().includes('/v1/erp/storefront')) responses.push({ method: response.request().method(), status: response.status(), url: response.url() }); }); }
    await editor.goto(`${ERP}/login`, { waitUntil: 'domcontentloaded' }); await editor.locator('input').nth(0).fill(credentials.email); await editor.locator('input').nth(1).fill(credentials.password); await editor.getByRole('button', { name: '登录', exact: true }).last().click(); await editor.waitForURL((url) => !url.pathname.endsWith('/login'), { timeout: 15000 }); await editor.goto(`${ERP}/store/design`, { waitUntil: 'domcontentloaded' }); await editor.locator('h1').first().waitFor({ timeout: 15000 });
    if (await editor.getByRole('heading', { name: '创建首个店铺页面', exact: true }).count()) { const inputs = editor.locator('input'); await inputs.nth(0).fill('t05-compat'); await inputs.nth(1).fill('T05 compatibility'); await inputs.nth(2).fill('local-storefront'); await inputs.nth(3).fill('T05 compatibility'); await editor.locator('select').last().selectOption('brand'); await editor.getByRole('button', { name: '创建并开始装修', exact: true }).click(); }
    await editor.getByRole('heading', { name: '店铺装修', exact: true }).waitFor(); await editor.getByTestId('storefront-preset-brand').click(); await editor.locator('[role="status"]').filter({ hasText: '草稿已保存' }).waitFor({ timeout: 10000 }); await editor.getByRole('button', { name: '发布', exact: true }).click(); await editor.getByText('已发布当前店铺版本。', { exact: true }).last().waitFor({ timeout: 10000 });
    const buyer = await browser.newPage({ viewport: { width: 390, height: 844 } }); buyer.on('pageerror', (error) => errors.push(`pageerror: ${error.message}`)); buyer.on('console', (message) => { if (message.type() === 'error' && !message.text().includes('404 (Not Found)')) errors.push(`console: ${message.text()}`); }); await buyer.goto(`${SHOP}/shop/local-storefront`, { waitUntil: 'domcontentloaded' }); await buyer.getByText('让店铺先讲清楚自己', { exact: true }).waitFor({ timeout: 15000 });
    const text = await buyer.locator('body').innerText(); assert.match(text, /店铺暂无商品|暂无商品|No products/); assert.equal(await buyer.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true); assert.equal(errors.length, 0, JSON.stringify(errors));
    await editor.screenshot({ path: `/private/tmp/map-t05-compat-editor-1440-${Date.now()}.png`, fullPage: true }); await buyer.screenshot({ path: `/private/tmp/map-t05-compat-shopfront-390-${Date.now()}.png`, fullPage: true }); console.log(JSON.stringify({ ok: true, assertions: 5, responses, errors }, null, 2));
  } catch (error) { console.error(JSON.stringify({ ok: false, responses, errors, failure: error.stack || String(error) }, null, 2)); process.exitCode = 1; } finally { await browser.close(); }
})().catch((error) => { console.error(error.stack || error); process.exit(1); });
