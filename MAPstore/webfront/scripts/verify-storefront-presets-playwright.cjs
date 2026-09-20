/* T07 real browser evidence. Existing ERP/Shopfront and real isolated API services must be running. */
const assert = require('node:assert/strict');
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || '/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const ERP = process.env.T07_ERP_BASE || 'http://127.0.0.1:5175';
const SHOP = process.env.T07_SHOP_BASE || 'http://127.0.0.1:5198/store';
const credentials = { email: 'storefront-merchant@example.com', password: 'Str0ng!Passw0rd' };
const errors = [], responses = [], checks = [];
const evidenceDir = `/private/tmp/map-t07-real-playwright-${Date.now()}`;
function check(name, value) { assert.ok(value, name); checks.push(name); }
function track(page) {
  page.on('pageerror', (error) => errors.push(`pageerror: ${error.message}`));
  page.on('console', (message) => { if (message.type() === 'error' && !message.text().includes('404 (Not Found)')) errors.push(`console: ${message.text()}`); });
  page.on('response', (response) => { if (response.url().includes('/v1/erp/storefront')) responses.push({ status: response.status(), url: response.url() }); });
}
async function login(page) {
  await page.goto(`${ERP}/login`, { waitUntil: 'domcontentloaded' });
  await page.locator('input').nth(0).fill(credentials.email); await page.locator('input').nth(1).fill(credentials.password);
  await page.getByRole('button', { name: '登录', exact: true }).last().click(); await page.waitForURL((url) => !url.pathname.endsWith('/login'), { timeout: 15000 });
  await page.goto(`${ERP}/store/design`, { waitUntil: 'domcontentloaded' });
  await page.locator('h1').first().waitFor({ timeout: 15000 });
  if (await page.getByRole('heading', { name: '创建首个店铺页面', exact: true }).count()) {
    const inputs = page.locator('input');
    await inputs.nth(0).fill('t07-store'); await inputs.nth(1).fill('T07 隔离验收店铺');
    await inputs.nth(2).fill('local-storefront'); await inputs.nth(3).fill('T07 受控预设验收');
    await page.locator('select').last().selectOption('product_grid');
    await page.getByRole('button', { name: '创建并开始装修', exact: true }).click();
  }
  await page.getByRole('heading', { name: '店铺装修', exact: true }).waitFor();
}
async function save(page) { await page.locator('[role="status"]').filter({ hasText: '草稿已保存' }).waitFor({ timeout: 10000 }); }
async function templateSelect(page) {
  const index = await page.locator('select').evaluateAll((selects) => selects.findIndex((select) => [...select.options].some((option) => option.value === 'brand' && [...select.options].some((candidate) => candidate.value === 'campaign'))));
  if (index < 0) throw new Error('template select not found');
  return page.locator('select').nth(index);
}
(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  try {
    const editor = await browser.newPage({ viewport: { width: 1440, height: 1100 } }); track(editor); await login(editor);
    check('ERP desktop editor is reachable', editor.url().endsWith('/store/design'));
    check('all three preset controls exist', await editor.locator('[data-testid^="storefront-preset-"]').count() === 3);
    for (const [id, title] of [['product_grid', '从商品开始发现'], ['brand', '让店铺先讲清楚自己'], ['campaign', '把本次主题放在前面']]) {
      await editor.getByTestId(`storefront-preset-${id}`).click(); check(`${id} selection changes template`, await (await templateSelect(editor)).inputValue() === id);
      await save(editor); check(`${id} save uses real draft response`, responses.some(({ url, status }) => url.endsWith('/draft') && status === 200));
      await editor.getByRole('button', { name: '预览', exact: true }).click(); const frame = editor.frameLocator('iframe[title="店铺草稿预览"]');
      await frame.locator('body').waitFor({ timeout: 15000 }); await frame.getByText(title, { exact: true }).waitFor(); check(`${id} preview renders persisted content`, true);
      await editor.getByRole('button', { name: '发布', exact: true }).click(); await editor.getByText('已发布当前店铺版本。', { exact: true }).last().waitFor({ timeout: 10000 }); await editor.getByText(`已发布 ${checks.filter((name) => name.endsWith('publish uses real response')).length + 1}`, { exact: false }).waitFor({ timeout: 10000 }); check(`${id} publish uses real response`, responses.some(({ url, status }) => url.endsWith('/publish') && status === 200));
    }
    await editor.screenshot({ path: `${evidenceDir}/erp-editor-1440.png`, fullPage: true });
    const desktop = await browser.newPage({ viewport: { width: 1440, height: 1100 } }); track(desktop); await desktop.goto(`${SHOP}/shop/local-storefront`, { waitUntil: 'domcontentloaded' }); await desktop.getByText('把本次主题放在前面', { exact: true }).waitFor({ timeout: 15000 });
    const desktopText = await desktop.locator('body').innerText(); check('buyer desktop renders published preset', desktopText.includes('把本次主题放在前面')); check('platform navigation remains', await desktop.getByRole('link', { name: /首页|商城/ }).count() > 0); check('cart entry remains', await desktop.getByRole('link', { name: /购物车/ }).count() + await desktop.getByRole('button', { name: /购物车/ }).count() > 0); check('real empty product state', /暂无商品|没有商品|空/.test(desktopText)); check('no fabricated commercial metrics', !/¥\s*\d|销量\s*\d|折扣|倒计时/.test(desktopText)); await desktop.screenshot({ path: `${evidenceDir}/buyer-desktop-1440.png`, fullPage: true });
    const mobile = await browser.newPage({ viewport: { width: 390, height: 844 } }); track(mobile); await mobile.goto(`${SHOP}/shop/local-storefront`, { waitUntil: 'domcontentloaded' }); await mobile.getByText('把本次主题放在前面', { exact: true }).waitFor({ timeout: 15000 }); check('buyer mobile has no horizontal overflow', await mobile.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)); check('mobile platform navigation remains', await mobile.getByRole('link', { name: /首页|商城/ }).count() > 0); await mobile.screenshot({ path: `${evidenceDir}/buyer-mobile-390.png`, fullPage: true });
    check('no runtime or console errors', errors.length === 0); console.log(JSON.stringify({ ok: true, checkCount: checks.length, checks, responses, screenshots: [`${evidenceDir}/erp-editor-1440.png`, `${evidenceDir}/buyer-desktop-1440.png`, `${evidenceDir}/buyer-mobile-390.png`], errors }, null, 2));
  } catch (error) { console.error(JSON.stringify({ ok: false, checkCount: checks.length, checks, responses, evidenceDir, errors, failure: error.stack || String(error) }, null, 2)); process.exitCode = 1; } finally { await browser.close(); }
})().catch((error) => { console.error(error.stack || error); process.exit(1); });
