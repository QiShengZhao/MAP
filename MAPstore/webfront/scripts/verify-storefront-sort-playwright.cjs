/* T08 real ERP desktop evidence. Uses existing isolated real API and ERP services. */
const assert = require('node:assert/strict');
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || '/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const ERP = process.env.T08_ERP_BASE || 'http://127.0.0.1:5275';
const credentials = { email: 'storefront-merchant@example.com', password: 'Str0ng!Passw0rd' };
const responses = [], errors = [];
async function login(page) {
  await page.goto(`${ERP}/login`, { waitUntil: 'domcontentloaded' });
  await page.locator('input').nth(0).fill(credentials.email); await page.locator('input').nth(1).fill(credentials.password);
  await page.getByRole('button', { name: '登录', exact: true }).last().click(); await page.waitForURL((url) => !url.pathname.endsWith('/login'), { timeout: 15000 });
  await page.goto(`${ERP}/store/design`, { waitUntil: 'domcontentloaded' }); await page.locator('h1').first().waitFor({ timeout: 15000 });
  if (await page.getByRole('heading', { name: '创建首个店铺页面', exact: true }).count()) {
    const inputs = page.locator('input'); await inputs.nth(0).fill('t08-store'); await inputs.nth(1).fill('T08 隔离排序店铺'); await inputs.nth(2).fill('local-storefront'); await inputs.nth(3).fill('T08 键盘排序验收');
    await page.locator('select').last().selectOption('product_grid'); await page.getByRole('button', { name: '创建并开始装修', exact: true }).click();
  }
  await page.getByRole('heading', { name: '店铺装修', exact: true }).waitFor();
}
(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
    page.on('pageerror', (error) => errors.push(`pageerror: ${error.message}`)); page.on('console', (message) => { if (message.type() === 'error' && !message.text().includes('404 (Not Found)')) errors.push(`console: ${message.text()}`); });
    page.on('response', (response) => { if (response.url().includes('/v1/erp/storefront')) responses.push({ method: response.request().method(), status: response.status(), url: response.url() }); });
    await login(page); await page.getByTestId('storefront-preset-product_grid').click();
    await page.locator('[role="status"]').filter({ hasText: '草稿已保存' }).waitFor({ timeout: 10000 });
    const modules = page.locator('ol[aria-label="模块排序"] li'); assert.equal(await modules.count(), 2);
    await modules.first().getByRole('button', { name: '上移', exact: true }).isDisabled().then((disabled) => assert.equal(disabled, true));
    await modules.last().getByRole('button', { name: '下移', exact: true }).isDisabled().then((disabled) => assert.equal(disabled, true));
    await modules.first().focus(); await page.keyboard.press('Alt+ArrowDown'); await page.locator('[role="status"]').filter({ hasText: '模块已移动到第 2 项' }).waitFor();
    assert.match(await modules.first().innerText(), /商品网格/);
    await modules.last().focus(); await page.keyboard.press('Alt+ArrowDown'); await page.locator('[role="status"]').filter({ hasText: '模块已在底部，无法继续移动' }).waitFor();
    assert.ok(responses.some(({ method, status, url }) => method === 'PUT' && status === 200 && url.endsWith('/draft')));
    assert.equal(errors.length, 0, JSON.stringify(errors));
    await page.screenshot({ path: `/private/tmp/map-t08-sort-erp-1440-${Date.now()}.png`, fullPage: true });
    console.log(JSON.stringify({ ok: true, assertions: 8, responses, errors }, null, 2));
  } finally { await browser.close(); }
})().catch((error) => { console.error(error.stack || error); process.exit(1); });
